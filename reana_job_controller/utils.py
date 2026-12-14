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
import logging
import os
import re
import socket
import subprocess
import sys
from logging import Formatter, LogRecord

from io import StringIO
from typing import List, Tuple

from reana_commons.config import REANA_USER_SECRET_MOUNT_PATH
from reana_db.database import Session
from reana_db.models import Workflow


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


def is_apptainer_image(image):
    """Return whether the image is a /cvmfs path or a ``.sif`` file run by Apptainer."""
    return image.startswith("/cvmfs/") or image.endswith(".sif")


def is_unvettable_image(image):
    """Return whether the image is a ``.sif`` file that users can change."""
    return image.endswith(".sif") and not image.startswith("/cvmfs/")


def update_workflow_logs(workflow_uuid, log_message):
    """Update workflow logs."""
    try:
        logging.info("Storing workflow logs: {}".format(workflow_uuid))
        workflow = Session.query(Workflow).filter_by(id_=workflow_uuid).one_or_none()
        workflow.logs += "\n" + log_message
        Session.commit()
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
            Workflow.update_workflow_status(
                db_session=Session,
                workflow_uuid=workflow_uuid,
                status=None,
                new_logs=msg,
            )
            logging.error(msg, exc_info=True)
            sys.exit(1)
    else:
        msg = "CERN_USER is not set."
        logging.error(msg, exc_info=True)
        Workflow.update_workflow_status(
            db_session=Session, workflow_uuid=workflow_uuid, status=None, new_logs=msg
        )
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


@singleton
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
    ):
        """Initialize ssh client.

        :param host_keys: Accepted host keys of the server, one per line, in
            the format of ``ssh-keyscan``. If empty, any host key is accepted.
        """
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
            gss_host=self.gss_host,
            gss_trust_dns=False,
            look_for_keys=False,
            port=self.port,
            timeout=self.timeout,
            auth_strategy=self.auth_strategy,
            disabled_algorithms=self.disabled_algorithms,
        )

    def exec_command(self, command):
        """Execute command and return exit code."""
        if not self.ssh_client.get_transport().active:
            self.establish_connection()
        try:
            stdin, stdout, stderr = self.ssh_client.exec_command(command)
            if stdout.channel.recv_exit_status() != 0:
                raise Exception(stderr.read().decode("utf-8"))
            return stdout.read().decode("utf-8")
        except Exception as e:
            logging.error(
                "Exception while executing cmd: {} \n{}".format(command, str(e)),
                exc_info=True,
            )
            raise
