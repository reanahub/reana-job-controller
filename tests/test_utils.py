# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

import base64
import logging
import os
import threading
import time
from unittest import mock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from flask import current_app
from reana_commons.errors import REANAWorkspaceError
from reana_db.utils import lock_workflows
from sqlalchemy import create_engine, text

import reana_job_controller.utils as utils
from reana_job_controller.compute4punch_job_manager import Compute4PUNCHJobManager
from reana_job_controller.config import SLURM_PARTITION
from reana_job_controller.job_monitor import (
    JobMonitorCompute4PUNCH,
    JobMonitorSlurmCERN,
)
from reana_job_controller.slurmcern_job_manager import SlurmJobManagerCERN
from reana_job_controller.utils import MultilineFormatter

"""REANA-Job-Controller utils tests."""


@pytest.mark.parametrize(
    "message,expected_output",
    [
        (
            "test",
            "name | INFO | test",
        ),
        (
            "test\n",
            "name | INFO | test",
        ),
        (
            "test\ntest",
            "name | INFO | test\nname | INFO | test",
        ),
        (
            "test\ntest\n\n\n",
            "name | INFO | test\nname | INFO | test\nname | INFO | \nname | INFO |",
        ),
        (
            "   test\ntest   ",
            "name | INFO |    test\nname | INFO | test",
        ),
        (
            "   t e s\tt\n     t e s t   ",
            "name | INFO |    t e s\tt\nname | INFO |      t e s t",
        ),
    ],
)
def test_multiline_formatter_format(message, expected_output):
    """Test MultilineFormatter formatting."""
    formatter = MultilineFormatter("%(name)s | " "%(levelname)s | %(message)s")
    assert (
        formatter.format(
            logging.LogRecord(
                "name",
                logging.INFO,
                "pathname",
                1,
                message,
                None,
                None,
            ),
        )
        == expected_output
    )


def test_ssh_client_uses_resolved_ipv4_for_connection_and_hostname_for_gss():
    """Test SSHClient keeps hostname as Kerberos target when PTR is unavailable."""
    ssh_client = mock.MagicMock()
    paramiko_mock = mock.MagicMock()
    paramiko_mock.SSHClient.return_value = ssh_client

    with (
        mock.patch.object(
            utils.SSHClient.__closure__[0].cell_contents, "paramiko", paramiko_mock
        ),
        mock.patch.object(
            utils.socket,
            "gethostbyname_ex",
            return_value=("slurm.example.org", [], ["10.0.0.10"]),
        ),
        mock.patch.object(utils.socket, "getfqdn", return_value="10.0.0.10"),
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            utils.SSHClient(hostname="slurm.example.org", port=22)
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()

    ssh_client.connect.assert_called_once_with(
        hostname="10.0.0.10",
        allow_agent=False,
        auth_timeout=None,
        banner_timeout=None,
        gss_auth=True,
        gss_deleg_creds=True,
        gss_host="slurm.example.org",
        gss_trust_dns=False,
        look_for_keys=False,
        port=22,
        timeout=None,
        auth_strategy=None,
        disabled_algorithms=None,
    )


def test_ssh_client_uses_reverse_dns_name_for_gss_when_available():
    """Test SSHClient uses selected IPv4 PTR name as Kerberos target."""
    ssh_client = mock.MagicMock()
    paramiko_mock = mock.MagicMock()
    paramiko_mock.SSHClient.return_value = ssh_client

    with (
        mock.patch.object(
            utils.SSHClient.__closure__[0].cell_contents, "paramiko", paramiko_mock
        ),
        mock.patch.object(
            utils.socket,
            "gethostbyname_ex",
            return_value=("slurm.example.org", [], ["10.0.0.11"]),
        ),
        mock.patch.object(
            utils.socket, "getfqdn", return_value="slurmgate01.example.org"
        ),
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            utils.SSHClient(hostname="slurm.example.org", port=22)
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()

    ssh_client.connect.assert_called_once_with(
        hostname="10.0.0.11",
        allow_agent=False,
        auth_timeout=None,
        banner_timeout=None,
        gss_auth=True,
        gss_deleg_creds=True,
        gss_host="slurmgate01.example.org",
        gss_trust_dns=False,
        look_for_keys=False,
        port=22,
        timeout=None,
        auth_strategy=None,
        disabled_algorithms=None,
    )


def test_ssh_client_prefers_explicit_gss_host():
    """Test SSHClient supports overriding the Kerberos target."""
    ssh_client = mock.MagicMock()
    paramiko_mock = mock.MagicMock()
    paramiko_mock.SSHClient.return_value = ssh_client

    with (
        mock.patch.object(
            utils.SSHClient.__closure__[0].cell_contents, "paramiko", paramiko_mock
        ),
        mock.patch.object(
            utils.socket,
            "gethostbyname_ex",
            return_value=("slurm.example.org", [], ["10.0.0.11"]),
        ),
        mock.patch.object(utils.socket, "getfqdn") as getfqdn,
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            utils.SSHClient(
                hostname="slurm.example.org",
                gss_host="slurmgate04.example.org",
                port=22,
            )
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()

    getfqdn.assert_not_called()
    ssh_client.connect.assert_called_once_with(
        hostname="10.0.0.11",
        allow_agent=False,
        auth_timeout=None,
        banner_timeout=None,
        gss_auth=True,
        gss_deleg_creds=True,
        gss_host="slurmgate04.example.org",
        gss_trust_dns=False,
        look_for_keys=False,
        port=22,
        timeout=None,
        auth_strategy=None,
        disabled_algorithms=None,
    )


def _connect_ssh_client(**kwargs):
    """Create an SSHClient with real Paramiko host key handling."""
    import paramiko

    ssh_client = paramiko.SSHClient()
    with (
        mock.patch.object(paramiko, "SSHClient", return_value=ssh_client),
        mock.patch.object(ssh_client, "connect") as connect,
        mock.patch.object(
            utils.socket,
            "gethostbyname_ex",
            return_value=("slurm.example.org", [], ["10.0.0.12"]),
        ),
        mock.patch.object(utils.socket, "getfqdn", return_value="10.0.0.12"),
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            utils.SSHClient(hostname="slurm.example.org", port="22", **kwargs)
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()
    return ssh_client, connect


def _ed25519_host_key():
    """Generate an Ed25519 host key line and its Paramiko key."""
    import paramiko

    line = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        )
        .decode()
    )
    key = paramiko.PKey.from_type_string(
        "ssh-ed25519", base64.b64decode(line.split()[1])
    )
    return line, key


@pytest.mark.parametrize(
    "hosts",
    [
        [("slurm.example.org", "22"), ("c4p.example.org", "22")],
        [("c4p.example.org", "22"), ("slurm.example.org", "22")],
        [("login.example.org", "22"), ("login.example.org", "2222")],
    ],
)
def test_ssh_client_keeps_one_connection_per_host(hosts):
    """Test backends of different hosts do not share a connection."""
    ssh_clients = [mock.MagicMock(), mock.MagicMock()]
    paramiko_mock = mock.MagicMock()
    paramiko_mock.SSHClient.side_effect = ssh_clients
    with (
        mock.patch.object(
            utils.SSHClient.__closure__[0].cell_contents, "paramiko", paramiko_mock
        ),
        mock.patch.object(utils.socket, "gethostbyname_ex", side_effect=OSError),
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            clients = [
                utils.SSHClient(hostname=host, port=port) for host, port in hosts
            ]
            again = [utils.SSHClient(hostname=host, port=port) for host, port in hosts]
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()

    assert clients == again
    assert clients[0] is not clients[1]
    for (hostname, port), ssh_client in zip(hosts, ssh_clients):
        ssh_client.connect.assert_called_once()
        assert ssh_client.connect.call_args.kwargs["hostname"] == hostname
        assert ssh_client.connect.call_args.kwargs["port"] == port


def test_ssh_client_can_keep_kerberos_credentials():
    """Test SSHClient does not delegate Kerberos credentials when told so."""
    _, connect = _connect_ssh_client(gss_deleg_creds=False)
    assert connect.call_args.kwargs["gss_auth"] is True
    assert connect.call_args.kwargs["gss_deleg_creds"] is False


@pytest.mark.parametrize("delegate", [True, False])
@pytest.mark.parametrize("module", ["slurmcern_job_manager", "job_monitor"])
def test_slurm_connections_follow_delegation_setting(monkeypatch, module, delegate):
    """Test every Slurm connection follows the credential delegation setting."""

    class ConnectionAttempt(Exception):
        """Stop once the connection is attempted."""

    ssh_client = mock.Mock(side_effect=ConnectionAttempt)
    module_path = f"reana_job_controller.{module}"
    monkeypatch.setattr(f"{module_path}.SSHClient", ssh_client)
    monkeypatch.setattr(
        f"{module_path}.SLURM_HEADNODE_GSS_DELEGATE_CREDENTIALS", delegate
    )
    with pytest.raises(ConnectionAttempt):
        if module == "job_monitor":
            monitor_class = JobMonitorSlurmCERN.__closure__[0].cell_contents
            monitor_class.watch_jobs(mock.Mock(), {})
        else:
            monkeypatch.setattr(f"{module_path}.initialize_krb5_token", mock.Mock())
            SlurmJobManagerCERN.execute(mock.MagicMock())
    assert ssh_client.call_args.kwargs["gss_deleg_creds"] is delegate


def test_ssh_client_accepts_any_host_key_by_default():
    """Test SSHClient keeps accepting any host key when none are configured."""
    import paramiko

    ssh_client, connect = _connect_ssh_client()

    assert isinstance(ssh_client._policy, paramiko.AutoAddPolicy)
    connect.assert_called_once()
    assert connect.call_args.kwargs["disabled_algorithms"] is None


def test_ssh_client_accepts_only_configured_host_keys():
    """Test SSHClient accepts every configured host key and rejects others."""
    import paramiko

    ecdsa_key = paramiko.ECDSAKey.generate()
    ed25519_line, ed25519_key = _ed25519_host_key()
    rotated_ed25519_line, rotated_ed25519_key = _ed25519_host_key()
    _, unknown_ed25519_key = _ed25519_host_key()
    host_keys = "\n".join(
        [
            "# slurm.example.org:22 SSH-2.0-OpenSSH_10.3",
            f"slurm.example.org ecdsa-sha2-nistp256 {ecdsa_key.get_base64()}",
            "",
            f"{ed25519_line} slurm head node",
            f"slurm.example.org,10.0.0.12 {rotated_ed25519_line}",
        ]
    )

    ssh_client, connect = _connect_ssh_client(host_keys=host_keys)

    assert not ssh_client.get_host_keys().keys()
    for key in (ecdsa_key, ed25519_key, rotated_ed25519_key):
        ssh_client._policy.missing_host_key(ssh_client, "10.0.0.12", key)
    with pytest.raises(paramiko.SSHException, match="not among the accepted"):
        ssh_client._policy.missing_host_key(
            ssh_client, "10.0.0.12", unknown_ed25519_key
        )
    disabled = connect.call_args.kwargs["disabled_algorithms"]["keys"]
    assert "ecdsa-sha2-nistp256" not in disabled
    assert "ssh-ed25519" not in disabled
    assert {"ecdsa-sha2-nistp384", "rsa-sha2-512", "ssh-rsa"} <= set(disabled)


def test_ssh_client_negotiates_rsa_host_keys_without_sha1():
    """Test SSHClient negotiates a pinned RSA key with SHA-2 signatures only."""
    import paramiko

    rsa_key = paramiko.RSAKey.generate(2048)

    ssh_client, connect = _connect_ssh_client(
        host_keys=f"ssh-rsa {rsa_key.get_base64()}"
    )

    disabled = connect.call_args.kwargs["disabled_algorithms"]["keys"]
    assert "rsa-sha2-512" not in disabled
    assert "rsa-sha2-256" not in disabled
    assert {"ssh-rsa", "ssh-ed25519"} <= set(disabled)


@pytest.mark.parametrize(
    "host_keys,error",
    [
        ("ssh-ed25519 abc", "Invalid SSH host key: ssh-ed25519 abc"),
        ("# no keys here", "No SSH host keys found"),
        (
            f"@revoked slurm.example.org {_ed25519_host_key()[0]}",
            "Unsupported SSH host key marker: @revoked",
        ),
    ],
)
def test_ssh_client_rejects_invalid_host_keys(host_keys, error):
    """Test SSHClient refuses to start with malformed host keys."""
    with pytest.raises(ValueError, match=error):
        _connect_ssh_client(host_keys=host_keys)


def test_ssh_client_exec_command_raises_remote_errors():
    """Test SSHClient propagates command execution failures."""
    ssh_client = mock.MagicMock()
    ssh_client.get_transport.return_value.active = True
    stdout = mock.MagicMock()
    stdout.channel.recv_exit_status.return_value = 1
    stderr = mock.MagicMock()
    stderr.read.return_value = b"remote command failed"
    ssh_client.exec_command.return_value = (mock.MagicMock(), stdout, stderr)
    paramiko_mock = mock.MagicMock()
    paramiko_mock.SSHClient.return_value = ssh_client

    with mock.patch.object(
        utils.SSHClient.__closure__[0].cell_contents, "paramiko", paramiko_mock
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            client = utils.SSHClient(hostname="slurm.example.org", port=22)
            with pytest.raises(Exception, match="remote command failed"):
                client.exec_command("failing command")
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()


@pytest.mark.parametrize(
    "exit_status, remote_error, input_error, expected_error",
    [
        (0, b"", None, None),
        (1, b"upload failed", None, "upload failed"),
        (1, b"upload failed", OSError("Socket is closed"), "upload failed"),
        (1, b"cannot use dummy-token", None, r"cannot use \[hidden\]"),
        (-1, b"", OSError("Socket is closed"), "exited with status -1"),
        (0, b"", OSError("Socket is closed"), "Socket is closed"),
    ],
)
def test_ssh_client_exec_command_passes_standard_input(
    caplog, exit_status, remote_error, input_error, expected_error
):
    """Test SSHClient passes standard input, never logging it, and reports errors."""
    ssh_client = mock.MagicMock()
    stdin, stdout, stderr = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
    stdin.write.side_effect = input_error
    stdout.channel.recv_exit_status.return_value = exit_status
    stdout.read.return_value = b"uploaded"
    stderr.read.return_value = remote_error
    ssh_client.exec_command.return_value = (stdin, stdout, stderr)
    paramiko_mock = mock.MagicMock()
    paramiko_mock.SSHClient.return_value = ssh_client

    with mock.patch.object(
        utils.SSHClient.__closure__[0].cell_contents, "paramiko", paramiko_mock
    ):
        utils.SSHClient.__closure__[1].cell_contents.clear()
        try:
            client = utils.SSHClient(hostname="login.example.org", port=22)
            if expected_error:
                with pytest.raises(Exception, match=expected_error):
                    client.exec_command("upload", stdin_data="dummy-token\n")
            else:
                output = client.exec_command("upload", stdin_data="dummy-token\n")
                assert output == "uploaded"
        finally:
            utils.SSHClient.__closure__[1].cell_contents.clear()

    ssh_client.exec_command.assert_called_once_with("upload")
    assert stdin.mock_calls == [mock.call.write("dummy-token\n"), mock.call.close()]
    assert "dummy-token" not in caplog.text


def test_compute4punch_uploads_mytoken_through_standard_input(monkeypatch):
    """Test the user token is not part of the remote command."""
    monkeypatch.setenv("HELMHOLTZ_TOP", "dummy-token")
    job_manager = mock.Mock()
    Compute4PUNCHJobManager._upload_mytoken(job_manager)
    job_manager.c4p_connection.exec_command.assert_called_once_with(
        "/usr/local/bin/reana_upload_mytoken", stdin_data="dummy-token\n"
    )


@pytest.mark.parametrize("module", ["compute4punch_job_manager", "job_monitor"])
def test_compute4punch_connections_verify_configured_host_keys(monkeypatch, module):
    """Test every Compute4PUNCH connection gets the configured host keys."""

    class ConnectionAttempt(Exception):
        """Stop once the connection is attempted."""

    ssh_client = mock.Mock(side_effect=ConnectionAttempt)
    module_path = f"reana_job_controller.{module}"
    monkeypatch.setattr(f"{module_path}.SSHClient", ssh_client)
    monkeypatch.setattr(f"{module_path}.motley_cue_auth_strategy_factory", mock.Mock())
    monkeypatch.setattr(f"{module_path}.C4P_LOGIN_NODE_HOST_KEYS", "ssh-ed25519 AAAA")
    with pytest.raises(ConnectionAttempt):
        if module == "job_monitor":
            monitor_class = JobMonitorCompute4PUNCH.__closure__[0].cell_contents
            monitor_class.watch_jobs(mock.Mock(), {})
        else:
            Compute4PUNCHJobManager(
                workflow_uuid="uuid", workflow_workspace="/workspace"
            )
    assert ssh_client.call_args.kwargs["host_keys"] == "ssh-ed25519 AAAA"


def test_slurm_partition_uses_current_cern_default():
    """Test default Slurm partition follows the current CERN cluster."""
    assert SLURM_PARTITION == "photon"


@pytest.fixture
def keytab_mount(tmp_path, monkeypatch):
    """Provide a secrets mount with one dummy keytab file."""
    (tmp_path / "dummy.keytab").write_bytes(b"dummy")
    monkeypatch.setattr(utils, "REANA_USER_SECRET_MOUNT_PATH", str(tmp_path))
    monkeypatch.setattr(utils, "_append_workflow_logs", mock.Mock())
    return tmp_path


def test_initialize_krb5_token_passes_values_as_arguments(keytab_mount, monkeypatch):
    """Credential values are passed to kinit as data, not as shell syntax."""
    monkeypatch.setenv("CERN_USER", "dummyuser")
    monkeypatch.setenv("CERN_KEYTAB", "dummy.keytab")
    with mock.patch.object(utils.subprocess, "check_output") as check_output:
        utils.initialize_krb5_token(workflow_uuid="dummy-uuid")

    check_output.assert_called_once_with(
        [
            "kinit",
            "-kt",
            str(keytab_mount / "dummy.keytab"),
            "dummyuser@CERN.CH",
        ]
    )


@pytest.mark.parametrize(
    "cern_user,keytab",
    [
        ("dummyuser;touch /tmp/marker", "dummy.keytab"),
        ("$(touch /tmp/marker)", "dummy.keytab"),
        ("dummyuser\n", "dummy.keytab"),
        ("dummyuser", "dummy.keytab; touch /tmp/marker"),
        ("dummyuser", "../../../etc/passwd"),
        ("dummyuser", "missing.keytab"),
        ("dummyuser", ""),
    ],
)
def test_initialize_krb5_token_rejects_unsafe_values(
    keytab_mount, monkeypatch, cern_user, keytab
):
    """Malformed user names and keytab references never reach kinit."""
    monkeypatch.setenv("CERN_USER", cern_user)
    monkeypatch.setenv("CERN_KEYTAB", keytab)
    with mock.patch.object(utils.subprocess, "check_output") as check_output:
        with pytest.raises(SystemExit):
            utils.initialize_krb5_token(workflow_uuid="dummy-uuid")

    check_output.assert_not_called()
    utils._append_workflow_logs.assert_called_once()


def test_read_workspace_text_refuses_links(workspace_with_links):
    """Read workspace files without following links at any level."""
    workspace, _ = workspace_with_links
    assert utils.read_workspace_text(workspace, "data.txt") == "data\n"
    for path in (
        "outside-link",
        "outside-dir/secret",
        "inside-link",
        "fifo",
        "../outside/secret",
    ):
        with pytest.raises(REANAWorkspaceError):
            utils.read_workspace_text(workspace, path)


def test_symlink_target_in_workspace():
    """Resolve link targets lexically, refusing those leaving the workspace."""
    workspace = "/var/reana/users/u/workflows/w"
    assert utils.symlink_target_in_workspace(workspace, "code", "a.py") == "code/a.py"
    assert utils.symlink_target_in_workspace(workspace, "", workspace + "/x") == "x"
    for relative_dir, target in (
        ("", "../other"),
        ("code", "../../other"),
        ("", "/etc/passwd"),
        ("", workspace + "-other/x"),
    ):
        assert (
            utils.symlink_target_in_workspace(workspace, relative_dir, target) is None
        )


def test_walk_workspace_does_not_follow_links(workspace_with_links):
    """Visit links as entries, without descending into linked directories."""
    workspace, _ = workspace_with_links
    visited = {}
    utils.walk_workspace(
        workspace,
        lambda dir_fd, path, entry, is_dir: visited.update(
            {path: (is_dir, entry.is_symlink())}
        ),
    )
    assert visited["code"] == (True, False)
    assert visited["outside-dir"] == (False, True)
    assert visited["code/up-link"] == (False, True)
    assert not any(path.startswith("outside-dir/") for path in visited)


def test_replace_workspace_file_does_not_write_through_links(tmp_path):
    """Replace a link in the workspace instead of writing through it."""
    workspace = tmp_path / "workspace"
    (workspace / "results").mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("unchanged\n")
    (workspace / "results" / "plot.png").symlink_to(victim)

    utils.replace_workspace_file(
        str(workspace), "results/plot.png", lambda f: f.write(b"new")
    )

    assert victim.read_text() == "unchanged\n"
    assert not (workspace / "results" / "plot.png").is_symlink()
    assert (workspace / "results" / "plot.png").read_bytes() == b"new"
    (workspace / "outside-dir").symlink_to(tmp_path)
    with pytest.raises(REANAWorkspaceError):
        utils.replace_workspace_file(
            str(workspace), "outside-dir/x.txt", lambda f: f.write(b"new")
        )
    assert not (tmp_path / "x.txt").exists()


def test_replace_workspace_symlink(tmp_path):
    """Keep identical links, replace other entries, refuse directories."""
    workspace = tmp_path / "workspace"
    (workspace / "data").mkdir(parents=True)
    (workspace / "link").symlink_to("data")
    (workspace / "file.txt").write_text("file\n")

    utils.replace_workspace_symlink(str(workspace), "link", "data")
    utils.replace_workspace_symlink(str(workspace), "file.txt", "data")
    utils.replace_workspace_symlink(str(workspace), "new/link", "../data")

    assert os.readlink(workspace / "link") == "data"
    assert os.readlink(workspace / "file.txt") == "data"
    assert os.readlink(workspace / "new" / "link") == "../data"
    with pytest.raises(IsADirectoryError):
        utils.replace_workspace_symlink(str(workspace), "data", "link")
    assert (workspace / "data").is_dir()
    assert not [name for name in os.listdir(workspace) if name.startswith(".reana-")]


def _stored_logs(workflow_id):
    """Return the committed logs of a workflow."""
    engine = create_engine(current_app.config["SQLALCHEMY_DATABASE_URI"])
    try:
        with engine.connect() as connection:
            return connection.execute(
                text("SELECT logs FROM __reana.workflow WHERE id_ = :id"),
                {"id": str(workflow_id)},
            ).scalar_one()
    finally:
        engine.dispose()


def test_workflow_logs_are_appended(session, sample_serial_workflow_in_db):
    """Append a message to the stored logs of a workflow."""
    workflow = sample_serial_workflow_in_db
    workflow.logs = "Started."
    session.commit()
    utils.update_workflow_logs(workflow.id_, "Job failed.")
    assert _stored_logs(workflow.id_) == "Started.\nJob failed."


def test_workflow_logs_appended_concurrently_are_kept(
    session, sample_serial_workflow_in_db
):
    """Wait for a concurrent change of the workflow and keep its logs."""
    workflow = sample_serial_workflow_in_db
    workflow.logs = ""
    session.commit()
    workflow_id = workflow.id_
    uri = current_app.config["SQLALCHEMY_DATABASE_URI"]
    locked = threading.Event()
    locking = threading.Event()
    errors = []

    def append_meanwhile():
        engine = create_engine(uri)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "SELECT 1 FROM __reana.workflow WHERE id_ = :id"
                        " FOR NO KEY UPDATE"
                    ),
                    {"id": str(workflow_id)},
                )
                locked.set()
                locking.wait(2)
                # Let the append reach the lock before changing the logs.
                time.sleep(0.3)
                connection.execute(
                    text(
                        "UPDATE __reana.workflow SET logs = logs || 'Engine logs.'"
                        " WHERE id_ = :id"
                    ),
                    {"id": str(workflow_id)},
                )
        except Exception as error:
            errors.append(error)
        finally:
            locked.set()
            engine.dispose()

    def lock(workflow_ids):
        locking.set()
        return lock_workflows(workflow_ids)

    thread = threading.Thread(target=append_meanwhile)
    thread.start()
    try:
        assert locked.wait(10)
        with mock.patch.object(utils, "lock_workflows", side_effect=lock):
            utils.update_workflow_logs(workflow_id, "Job failed.")
    finally:
        locking.set()
        thread.join(10)
    assert not thread.is_alive()
    assert not errors
    assert _stored_logs(workflow_id) == "Engine logs.\nJob failed."
