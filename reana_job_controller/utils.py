# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2017, 2018, 2019, 2020, 2022, 2023, 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Job controller utils."""

import base64
import csv
import errno
import fcntl
import logging
import os
import re
import socket
import stat
import subprocess
import sys
import threading
from logging import Formatter, LogRecord

from io import StringIO
from typing import List, Tuple

from reana_commons import workspace as workspace_utils
from reana_commons.config import REANA_USER_SECRET_MOUNT_PATH
from reana_db.database import Session
from reana_db.utils import lock_workflows


class MultilineFormatter(Formatter):
    """Logging formatter for multiline logs."""

    def format(self, record: LogRecord):
        """Format multiline log message.

        :param record: LogRecord object.
        :type record: logging.LogRecord

        :return: Formatted log message.
        :rtype: str
        """
        save_msg = str(record.msg)
        output = ""
        lines = save_msg.splitlines()
        for line in lines:
            record.msg = line
            output += super().format(record) + "\n"
        output = output.strip()
        record.msg = save_msg
        record.message = output

        return output


def singleton(cls):
    """Singelton decorator."""
    instances = {}

    def getinstance(**kwargs):
        if cls not in instances:
            instances[cls] = cls(**kwargs)
        return instances[cls]

    return getinstance


def singleton_per_host(cls):
    """Keep one instance of a connection class for every host name and port.

    A workflow may use several compute backends reached through SSH, each of
    them from the threads of its job manager and of its job monitor.
    """
    instances = {}
    lock = threading.Lock()

    def getinstance(hostname=None, port=None, **kwargs):
        with lock:
            if (hostname, port) not in instances:
                instances[hostname, port] = cls(hostname=hostname, port=port, **kwargs)
            return instances[hostname, port]

    return getinstance


def update_workflow_logs(workflow_uuid, log_message):
    """Append a message to the logs of a workflow, logging any error."""
    try:
        logging.info("Storing workflow logs: {}".format(workflow_uuid))
        _append_workflow_logs(workflow_uuid, "\n" + log_message)
    except Exception as e:
        logging.error("Exception while saving logs: {}".format(str(e)), exc_info=True)


CERN_USER_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,31}")
"""Accepted format of ``CERN_USER`` (a POSIX user name)."""


def _get_keytab_path(keytab_file):
    """Return the path of a keytab file secret, or raise ``ValueError``."""
    keytab_path = os.path.normpath(
        os.path.join(REANA_USER_SECRET_MOUNT_PATH, keytab_file)
    )
    if (
        not keytab_file
        or os.path.dirname(keytab_path)
        != os.path.normpath(REANA_USER_SECRET_MOUNT_PATH)
        or not os.path.isfile(keytab_path)
    ):
        raise ValueError(
            "CERN_KEYTAB must name a file secret, not {!r}.".format(keytab_file)
        )
    return keytab_path


def _append_workflow_logs(workflow_uuid, logs):
    """Append text to the logs of a workflow.

    Lock the workflow first, so that the logs that a concurrent change of the
    same workflow appends are kept.
    """
    try:
        workflows = lock_workflows([workflow_uuid])
        if not workflows:
            raise ValueError(f"Workflow {workflow_uuid} doesn't exist in database.")
        workflow = workflows[0]
        workflow.logs = (workflow.logs or "") + logs
        Session.commit()
    except Exception:
        Session.rollback()
        raise


def initialize_krb5_token(workflow_uuid):
    """Create kerberos ticket from mounted keytab_file."""
    cern_user = os.environ.get("CERN_USER")
    keytab_file = os.environ.get("CERN_KEYTAB", "")

    if cern_user:
        try:
            if not CERN_USER_PATTERN.fullmatch(cern_user):
                raise ValueError("CERN_USER is not a valid user name.")
            cmd = [
                "kinit",
                "-kt",
                _get_keytab_path(keytab_file),
                "{}@CERN.CH".format(cern_user),
            ]
            subprocess.check_output(cmd)
        except (subprocess.CalledProcessError, ValueError) as err:
            msg = "Kerberos authentication failed: {}".format(err)
            _append_workflow_logs(workflow_uuid, msg + "\n")
            logging.error(msg, exc_info=True)
            sys.exit(1)
    else:
        msg = "CERN_USER is not set."
        logging.error(msg, exc_info=True)
        _append_workflow_logs(workflow_uuid, msg + "\n")
        logging.error(msg, exc_info=True)


def csv_parser(
    input_csv: str,
    fieldnames: [List, Tuple],
    delimiter: str = "\t",
    replacements: dict = None,
    skip_initial_space: bool = False,
    skip_trailing_space: bool = False,
):
    """
    Parse CSV formatted input.

    :param input_csv: CSV formatted input
    :type input_csv: str
    :param fieldnames: corresponding field names
    :type fieldnames: [List, Tuple]
    :param delimiter: delimiter between entries
    :type delimiter: str
    :param replacements: fields to be replaced
    :type replacements: dict
    :param skip_initial_space: ignore whitespace immediately following the delimiter
    :type skip_initial_space: bool
    :param skip_trailing_space: ignore whitespace at the end of each csv row
    :type skip_trailing_space: bool
    """
    if skip_trailing_space:
        input_csv = "\n".join((line.strip() for line in input_csv.splitlines()))

    replacements = replacements or {}
    with StringIO(input_csv) as csv_input:
        csv_reader = csv.DictReader(
            csv_input,
            fieldnames=fieldnames,
            delimiter=delimiter,
            skipinitialspace=skip_initial_space,
        )
        for row in csv_reader:
            yield {
                key: value if value not in replacements.keys() else replacements[value]
                for key, value in row.items()
            }


def motley_cue_auth_strategy_factory(hostname):
    """
    Paramiko auth strategy factory that provides oauth based ssh token authentication.

    This auth strategy has been developed against the motley cue implementation of
    oauth based ssh token authentication on the server side.

    :param hostname: hostname of the ssh node
    :type hostname: str
    """
    # Using a factory to avoid a general dependency on libmytoken, paramiko and pyjwt
    from libmytoken import get_access_token_from_jwt_mytoken
    from paramiko.auth_strategy import AuthSource
    from time import time
    import jwt
    import requests

    class MotleyCueTokenAuth(AuthSource):
        def __init__(self):
            self._access_token = None
            self._access_token_expires_on = 0
            self.hostname = hostname
            self.username = self._get_deployed_username()
            super().__init__(username=self.username)

        @property
        def access_token(self):
            if not (self._access_token and self._is_access_token_valid()):
                self._refresh_access_token()
            return self._access_token

        def authenticate(self, transport):
            return transport.auth_interactive(
                username=self.username, handler=self.motley_cue_auth_handler
            )

        def _is_access_token_valid(self):
            return (
                self._access_token_expires_on - time() > 100
            )  # token should be at least valid for 100 s

        def _get_access_token_expiry_date(self):
            decoded_token = jwt.decode(
                self._access_token,
                options={"verify_signature": False, "verify_aud": False},
            )
            return decoded_token["exp"]

        def _get_deployed_username(self):
            headers = {"Authorization": f"Bearer {self.access_token}"}
            req = requests.get(
                f"https://{self.hostname}/user/deploy", headers=headers, verify=True
            )
            req.raise_for_status()
            return req.json()["credentials"]["ssh_user"]

        def motley_cue_auth_handler(self, title, instructions, prompt_list):
            return [
                self.access_token if (echo and "Access Token" in prompt) else ""
                for prompt, echo in prompt_list
            ]

        def _refresh_access_token(self):
            self._access_token = get_access_token_from_jwt_mytoken(
                os.environ.get("HELMHOLTZ_TOP")
            )
            self._access_token_expires_on = self._get_access_token_expiry_date()

    return MotleyCueTokenAuth()


@singleton_per_host
class SSHClient:
    """SSH Client."""

    import paramiko

    def __init__(
        self,
        hostname=None,
        port=None,
        timeout=None,
        banner_timeout=None,
        auth_timeout=None,
        auth_strategy=None,
        gss_host=None,
        host_keys=None,
        gss_deleg_creds=True,
    ):
        """Initialize ssh client.

        :param host_keys: Accepted host keys of the server, one per line, in
            the format of ``ssh-keyscan``. If empty, any host key is accepted.
        :param gss_deleg_creds: Whether to delegate Kerberos credentials.
        """
        self.gss_deleg_creds = gss_deleg_creds
        self.gss_host = gss_host or hostname
        if hostname:
            # resolve IPv4 address of DNS load-balanced Slurm nodes to ease connection troubles
            try:
                resolved_hostname = socket.gethostbyname_ex(hostname)[2][0]
                self.hostname = resolved_hostname
                if not gss_host:
                    canonical_hostname = socket.getfqdn(resolved_hostname)
                    if canonical_hostname != resolved_hostname:
                        self.gss_host = canonical_hostname
            except Exception:
                self.hostname = hostname
        else:
            self.hostname = hostname
        self.port = port
        self.timeout = timeout
        self.banner_timeout = banner_timeout
        self.auth_timeout = auth_timeout
        self.auth_strategy = auth_strategy
        self.ssh_client = self.paramiko.SSHClient()
        self.disabled_algorithms = None
        if host_keys:
            self._trust_host_keys(host_keys)
        else:
            self.ssh_client.set_missing_host_key_policy(self.paramiko.AutoAddPolicy())
        self.establish_connection()

    def _trust_host_keys(self, host_keys):
        """Accept only the given host keys for the server.

        The keys are checked by public key rather than by host name, so that
        they cover all the nodes behind a load-balanced host name. Only the host
        key algorithms of the given keys are negotiated, so that the server
        presents one of them.
        """
        accepted_keys = []
        for line in host_keys.splitlines():
            key = self._parse_host_key(line)
            if key is not None:
                accepted_keys.append(key)
        if not accepted_keys:
            raise ValueError("No SSH host keys found.")
        accepted = {(key.get_name(), key.asbytes()) for key in accepted_keys}
        paramiko = self.paramiko

        class AcceptedHostKeysPolicy(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client, hostname, key):
                if (key.get_name(), key.asbytes()) not in accepted:
                    raise paramiko.SSHException(
                        f"Host key {key.get_name()} {key.fingerprint} of server "
                        f"{hostname} is not among the accepted host keys."
                    )

        # Negotiate RSA keys with SHA-2 signatures only, never with SHA-1.
        algorithms = {
            algorithm
            for key in accepted_keys
            for algorithm in (
                ("rsa-sha2-512", "rsa-sha2-256")
                if key.get_name() == "ssh-rsa"
                else (key.get_name(),)
            )
        }
        self.disabled_algorithms = {
            "keys": [
                algorithm
                for algorithm in self.paramiko.Transport._preferred_keys
                if algorithm not in algorithms
            ]
        }
        self.ssh_client.set_missing_host_key_policy(AcceptedHostKeysPolicy())

    def _parse_host_key(self, line):
        """Parse a host key line, skipping any host names and comments."""
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            return None
        if fields[0].startswith("@"):
            raise ValueError(f"Unsupported SSH host key marker: {line.strip()}")
        for key_type, key_data in zip(fields, fields[1:]):
            try:
                return self.paramiko.PKey.from_type_string(
                    key_type, base64.b64decode(key_data, validate=True)
                )
            except Exception:
                continue
        raise ValueError(f"Invalid SSH host key: {line.strip()}")

    def establish_connection(self):
        """Establish the connection."""
        # self.paramiko.util.log_to_file('/tmp/paramiko.log')
        self.ssh_client.connect(
            hostname=self.hostname,
            allow_agent=False,
            auth_timeout=self.auth_timeout,
            banner_timeout=self.banner_timeout,
            gss_auth=True,
            gss_deleg_creds=self.gss_deleg_creds,
            gss_host=self.gss_host,
            gss_trust_dns=False,
            look_for_keys=False,
            port=self.port,
            timeout=self.timeout,
            auth_strategy=self.auth_strategy,
            disabled_algorithms=self.disabled_algorithms,
        )

    @staticmethod
    def _send_input(stdin, data):
        """Send the whole standard input of a command, returning any error.

        A command that exits before reading its input closes the connection.
        """
        error = None
        for send in (lambda: stdin.write(data), stdin.close):
            try:
                send()
            except (OSError, EOFError) as send_error:
                error = error or send_error
        return error

    def exec_command(self, command, stdin_data=None):
        """Execute a command and return its standard output.

        :param stdin_data: Optional text passed to the command on its standard
            input. Unlike the command, it is not logged when the command fails.
        """
        if not self.ssh_client.get_transport().active:
            self.establish_connection()
        try:
            stdin, stdout, stderr = self.ssh_client.exec_command(command)
            input_error = None
            if stdin_data is not None:
                input_error = self._send_input(stdin, stdin_data)
            exit_status = stdout.channel.recv_exit_status()
            if exit_status != 0:
                # Prefer the error of the command to the one of sending its input.
                message = stderr.read().decode("utf-8")
                if stdin_data and stdin_data.strip():
                    message = message.replace(stdin_data.strip(), "[hidden]")
                raise Exception(
                    message or f"The command exited with status {exit_status}."
                ) from input_error
            if input_error:
                raise input_error
            return stdout.read().decode("utf-8")
        except Exception as e:
            logging.error(
                "Exception while executing cmd: {} \n{}".format(command, str(e)),
                exc_info=True,
            )
            raise


def open_regular_file(fd, mode):
    """Return a file object for a descriptor of a regular file, or raise.

    Workspace files are opened with ``O_NONBLOCK``, so that a FIFO cannot block
    the job controller; the flag is cleared again for regular files.
    """
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Not a regular file.")
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
    except Exception:
        os.close(fd)
        raise
    return os.fdopen(fd, mode)


def is_refused_symlink(error):
    """Return whether an error means that a symbolic link was refused."""
    return isinstance(error, OSError) and error.errno == errno.ELOOP


def read_workspace_text(workspace, relative_path):
    """Read a text file of the workspace without following symbolic links."""
    with workspace_utils.open_file(workspace, relative_path, "rb") as text_file:
        return text_file.read().decode("utf-8", errors="replace")


def walk_workspace(workspace, visit):
    """Call ``visit`` for every workspace entry, never following symbolic links.

    Directories are opened relative to their parent with ``O_NOFOLLOW``.
    ``visit`` gets the descriptor of the directory holding the entry, the
    entry's workspace-relative path, the ``os.DirEntry``, and whether the entry
    is a directory, which is visited before its content. ``visit`` can
    return ``False`` for a directory to skip its content.
    """
    root_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        _walk_workspace_directory(root_fd, "", visit)
    finally:
        os.close(root_fd)


def _walk_workspace_directory(dir_fd, relative_dir, visit):
    """Visit the entries of an open workspace directory, recursively."""
    with os.scandir(dir_fd) as scanned:
        entries = list(scanned)
    for entry in entries:
        relative_path = os.path.join(relative_dir, entry.name)
        if not entry.is_dir(follow_symlinks=False):
            visit(dir_fd, relative_path, entry, False)
            continue
        if visit(dir_fd, relative_path, entry, True) is False:
            continue
        try:
            child_fd = os.open(
                entry.name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=dir_fd,
            )
        except OSError as error:
            # Skip only a directory that was removed or replaced meanwhile.
            if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                raise
            logging.warning("Skipping workspace entry %s: %s", relative_path, error)
            continue
        try:
            _walk_workspace_directory(child_fd, relative_path, visit)
        finally:
            os.close(child_fd)


def symlink_target_in_workspace(workspace, relative_dir, target):
    """Return where a workspace symbolic link points, or None if it leaves it.

    :returns: The workspace-relative path of the target, resolved lexically.
    """
    if os.path.isabs(target):
        resolved = os.path.normpath(target)
        root = os.path.normpath(workspace)
        if resolved != root and not resolved.startswith(root + os.sep):
            return None
        relative_target = os.path.relpath(resolved, root)
    else:
        relative_target = os.path.normpath(os.path.join(relative_dir, target))
    if relative_target == os.pardir or relative_target.startswith(os.pardir + os.sep):
        return None
    return relative_target


def resolve_workspace_entry(workspace, relative_path):
    """Return the workspace path that an entry leads to, or None if it leaves it.

    Symbolic links are resolved as by the operating system. The returned path
    must still be opened without following links, as it may change meanwhile.
    """
    root = os.path.realpath(workspace)
    resolved = os.path.realpath(os.path.join(root, relative_path))
    if not resolved.startswith(root + os.sep):
        return None
    return os.path.relpath(resolved, root)


def replace_workspace_symlink(workspace, relative_path, target):
    """Make a workspace entry a symbolic link to ``target``, never following links.

    An existing link with the same target is kept. Any other file is replaced,
    but not a directory, which is reported with ``IsADirectoryError``.
    """
    relative_dir, name = os.path.split(relative_path)
    if name in ("", os.curdir, os.pardir):
        raise ValueError("Invalid workspace path {!r}.".format(relative_path))
    if relative_dir:
        workspace_utils.makedirs(workspace, relative_dir)
    dir_fd = workspace_utils.open_fd(workspace, relative_dir)
    try:
        try:
            if os.readlink(name, dir_fd=dir_fd) == target:
                return
        except OSError:
            pass
        temporary_name = ".reana-{}".format(os.urandom(8).hex())
        os.symlink(target, temporary_name, dir_fd=dir_fd)
        try:
            os.replace(temporary_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temporary_name, dir_fd=dir_fd)
            except OSError:
                pass
            raise
    finally:
        os.close(dir_fd)


def replace_workspace_file(workspace, relative_path, write):
    """Write a workspace file through a temporary file, never following links.

    ``write`` gets a binary file object. The previous file is replaced only after
    ``write`` succeeds, and errors are propagated. A replaced regular file keeps
    its permission bits; a new file gets the usual creation mode.
    """
    relative_dir, name = os.path.split(relative_path)
    if name in ("", os.curdir, os.pardir):
        raise ValueError("Invalid workspace path {!r}.".format(relative_path))
    if relative_dir:
        workspace_utils.makedirs(workspace, relative_dir)
    dir_fd = workspace_utils.open_fd(workspace, relative_dir)
    try:
        temporary_name = ".reana-{}".format(os.urandom(8).hex())
        try:
            previous = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            previous = None
        # The replacement is written privately, and gets the permission bits of
        # the replaced file only once complete, without set-ID or sticky bits.
        replaced_mode = None
        if previous is not None and stat.S_ISREG(previous.st_mode):
            replaced_mode = stat.S_IMODE(previous.st_mode) & 0o777
        fd = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600 if replaced_mode is not None else 0o666,
            dir_fd=dir_fd,
        )
        try:
            with os.fdopen(fd, "wb") as temporary_file:
                write(temporary_file)
                if replaced_mode is not None:
                    os.fchmod(temporary_file.fileno(), replaced_mode)
            os.replace(temporary_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temporary_name, dir_fd=dir_fd)
            except OSError:
                pass
            raise
    finally:
        os.close(dir_fd)
