# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Tests of the Compute4PUNCH job manager."""

import functools
import json
import os
from stat import S_IFDIR, S_IFREG
from unittest import mock

import pytest

from reana_job_controller.compute4punch_job_manager import Compute4PUNCHJobManager
from reana_job_controller.job_monitor import JobMonitorCompute4PUNCH, query_c4p_jobs
from reana_job_controller.utils import resolve_workspace_entry

MODULE = "reana_job_controller.compute4punch_job_manager"


@pytest.fixture
def job_manager(workspace_with_links):
    """Mock a job manager of a workspace holding links and a FIFO."""
    workspace, _ = workspace_with_links
    return mock.Mock(
        workflow_workspace=workspace,
        workflow_uuid="uuid",
        c4p_abs_workspace_path="/remote",
        c4p_rel_workspace_path="remote",
    )


def _remote_files(tree):
    """Mock an SFTP client of remote directories, given as nested dictionaries."""
    sftp = mock.Mock()
    sftp.get_channel.return_value.closed = False

    def find(path):
        node = tree
        for name in filter(None, os.path.relpath(path, "/remote").split(os.sep)):
            node = node if name == os.curdir else node[name]
        return node

    sftp.listdir_attr.side_effect = lambda path: [
        mock.Mock(filename=name, st_mode=S_IFDIR if isinstance(node, dict) else S_IFREG)
        for name, node in find(path).items()
    ]

    def getfo(path, local_file):
        if isinstance(find(path), Exception):
            raise find(path)
        local_file.write(find(path))

    sftp.getfo.side_effect = getfo
    return sftp


def _read(*names):
    """Read a file."""
    with open(os.path.join(*names), "rb") as output:
        return output.read()


def test_upload_follows_links_only_to_workspace_files(job_manager, monkeypatch):
    """Upload links to workspace files as files, and report all other links."""
    update_workflow_logs = mock.Mock()
    monkeypatch.setattr(f"{MODULE}.update_workflow_logs", update_workflow_logs)
    workspace = job_manager.workflow_workspace
    for name, target in {
        "chain": "inside-link",
        "dangling": "missing",
        "dir-link": "code",
        "loop": "loop",
        "through-dir-link": "dir-link/analysis.py",
    }.items():
        os.symlink(target, os.path.join(workspace, name))
    job_manager._get_input_modes = functools.partial(
        Compute4PUNCHJobManager._get_input_modes, job_manager
    )
    uploaded = {}
    sftp = job_manager.c4p_connection.ssh_client.open_sftp.return_value
    sftp.stat.side_effect = FileNotFoundError
    sftp.putfo.side_effect = lambda local_file, path: uploaded.update(
        {path: local_file.read()}
    )

    job_inputs = Compute4PUNCHJobManager._get_job_inputs(job_manager)
    Compute4PUNCHJobManager._upload_job_inputs(job_manager, job_inputs)

    analysis, data = b"print('analysis')\n", b"data\n"
    assert uploaded == {
        "/remote/absolute-inside-link": data,
        "/remote/chain": analysis,
        "/remote/code/analysis.py": analysis,
        "/remote/data.txt": data,
        "/remote/inside-link": analysis,
        "/remote/through-dir-link": analysis,
    }
    assert sorted(job_inputs) == sorted(
        ["code"] + [os.path.relpath(path, "/remote") for path in uploaded]
    )
    sftp.mkdir.assert_called_once_with("code")
    uuid, message = update_workflow_logs.call_args.args
    assert uuid == "uuid"
    assert message.endswith(
        ": code/up-link, dangling, dir-link, loop, outside-dir, outside-link\n"
    )


@pytest.mark.parametrize(
    "path, expected",
    [
        ("data.txt", "data.txt"),
        ("missing", "missing"),
        ("inside-link", "code/analysis.py"),
        ("absolute-inside-link", "data.txt"),
        ("parent-of-link", "real/data.txt"),
        ("outside-link", None),
        ("outside-dir/secret", None),
        ("code/up-link", None),
        ("root-link", None),
    ],
)
def test_resolve_workspace_entry(workspace_with_links, path, expected):
    """Resolve links as the operating system, within the workspace only."""
    workspace, _ = workspace_with_links
    os.makedirs(os.path.join(workspace, "real", "sub"))
    os.symlink("real/sub", os.path.join(workspace, "alias"))
    os.symlink("alias/../data.txt", os.path.join(workspace, "parent-of-link"))
    os.symlink(".", os.path.join(workspace, "root-link"))
    assert resolve_workspace_entry(workspace, path) == expected


def test_upload_reports_directory_errors(job_manager):
    """Report remote directories that cannot be created, closing the session."""
    sftp = job_manager.c4p_connection.ssh_client.open_sftp.return_value
    sftp.stat.side_effect = FileNotFoundError
    sftp.mkdir.side_effect = PermissionError("read-only")
    with pytest.raises(PermissionError, match="read-only"):
        Compute4PUNCHJobManager._upload_job_inputs(job_manager, ["code"])
    sftp.close.assert_called_once_with()


def test_upload_refuses_inputs_replaced_by_links(job_manager):
    """Refuse an input that leaves the workspace since it was collected."""
    with pytest.raises(ValueError, match="leaves the workspace"):
        Compute4PUNCHJobManager._upload_job_inputs(job_manager, ["outside-link"])
    sftp = job_manager.c4p_connection.ssh_client.open_sftp.return_value
    sftp.putfo.assert_not_called()
    sftp.close.assert_called_once_with()


def test_download_never_writes_through_links(workspace_with_links):
    """Replace links by output files, whatever the links point to."""
    workspace, outside = workspace_with_links
    connection = mock.Mock()
    sftp = connection.ssh_client.open_sftp.return_value = _remote_files(
        {
            "cluster.log": b"skipped",
            "data.txt": b"new data\n",
            "absolute-inside-link": b"old data\n",
            "outside-link": b"output\n",
            "results": {"plots": {"plot.png": b"plot"}},
        }
    )

    assert Compute4PUNCHJobManager.get_outputs(connection, "/remote", workspace) == []

    assert _read(workspace, "data.txt") == b"new data\n"
    assert _read(workspace, "absolute-inside-link") == b"old data\n"
    assert _read(workspace, "outside-link") == b"output\n"
    assert _read(workspace, "results", "plots", "plot.png") == b"plot"
    assert not os.path.exists(os.path.join(workspace, "cluster.log"))
    assert _read(outside, "secret") == b"OUTSIDE-WORKSPACE\n"
    sftp.close.assert_called_once_with()


def test_download_continues_after_failed_outputs(workspace_with_links):
    """Return the outputs that cannot be stored, and store the other ones."""
    workspace, outside = workspace_with_links
    connection = mock.Mock()
    connection.ssh_client.open_sftp.return_value = _remote_files(
        {
            "code": b"a file instead of a directory",
            "data.txt": {"file": b"a directory instead of a file"},
            "dangling": FileNotFoundError("remote link to a missing file"),
            "outside-dir": {"new": b"a directory instead of a link"},
            "result.txt": b"result\n",
        }
    )

    failed = Compute4PUNCHJobManager.get_outputs(connection, "/remote", workspace)

    assert failed == ["code", "data.txt/file", "dangling", "outside-dir"]
    assert _read(workspace, "result.txt") == b"result\n"
    assert _read(workspace, "data.txt") == b"data\n"
    assert os.listdir(outside) == ["secret"]


@pytest.mark.parametrize("closed", [True, False])
def test_download_raises_only_connection_errors(tmp_path, closed):
    """Let the transfer be tried again only if the connection was lost."""
    connection = mock.Mock()
    sftp = connection.ssh_client.open_sftp.return_value
    sftp.get_channel.return_value.closed = closed
    sftp.listdir_attr.side_effect = OSError("no listing")
    arguments = (connection, "/remote", str(tmp_path))
    if closed:
        with pytest.raises(OSError, match="no listing"):
            Compute4PUNCHJobManager.get_outputs(*arguments)
    else:
        assert Compute4PUNCHJobManager.get_outputs(*arguments) == ["/remote"]
    sftp.close.assert_called_once_with()


@pytest.mark.parametrize(
    "logs, expected",
    [
        ({"logs/1.0.out": b"out ", "logs/1.0.err": b"err"}, "out err"),
        ({"logs/1.0.out": b"\xff", "logs/1.0.err": b""}, "\ufffd"),
        ({"logs/1.0.out": b"out"}, "could not be read"),
        ({"logs": b"a file instead of a directory"}, "could not be read"),
        ({}, "could not be read"),
    ],
)
def test_get_logs(tmp_path, logs, expected):
    """Return the job logs, or why they cannot be read."""
    for name, content in logs.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(content)
    job_logs = Compute4PUNCHJobManager.get_logs("1.0", workspace=str(tmp_path))
    assert expected in job_logs


@pytest.mark.parametrize(
    "outputs, log, status, expected_log",
    [
        ([], "job log", "finished", "job log"),
        ([], ValueError("bad log"), "finished", "could not be read: bad log"),
        (["b", "a"], "job log", "failed", "stored in the workspace: a, b"),
        (["a"], ValueError("bad log"), "failed", "stored in the workspace: a"),
        (EOFError("lost"), None, None, None),
    ],
)
def test_monitor_finishes_every_completed_job(
    monkeypatch, outputs, log, status, expected_log
):
    """Finish jobs whatever happens to the outputs and logs of the other ones."""
    module = "reana_job_controller.job_monitor"
    statuses, logs = {}, {}
    job_db = {
        name: {"backend_job_id": f"{name}.0", "obj": mock.Mock(), "deleted": False}
        for name in ("first", "second")
    }
    monitor = mock.Mock()
    monitor.job_manager_cls.get_outputs.side_effect = [outputs, []]
    monitor.job_manager_cls.get_logs.side_effect = [log] * (log is not None) + [
        "second"
    ]
    monitor_class = JobMonitorCompute4PUNCH.__closure__[0].cell_contents
    monitor._finish_job = functools.partial(monitor_class._finish_job, monitor)
    completed = {"JobStatus": "4", "ExitCode": "0"}
    for name, value in {
        "SSHClient": mock.Mock(),
        "motley_cue_auth_strategy_factory": mock.Mock(),
        "filter_jobs_to_watch": lambda *args, **kwargs: True,
        "query_c4p_jobs": lambda *ids, **kwargs: dict.fromkeys(ids, completed),
        "update_job_status": statuses.__setitem__,
        "store_job_logs": lambda logs, job_id, stored=logs: stored.update(
            {job_id: logs}
        ),
        "time.sleep": mock.Mock(side_effect=KeyboardInterrupt),
    }.items():
        monkeypatch.setattr(f"{module}.{name}", value)

    with pytest.raises(KeyboardInterrupt):
        monitor_class.watch_jobs(monitor, job_db)

    assert statuses.get("first") == status
    assert job_db["first"]["deleted"] is (status is not None)
    if status:
        assert expected_log in logs["first"]
    assert statuses["second"] == "finished"
    assert logs["second"] == "second"


def test_query_c4p_jobs_skips_empty_poll():
    """Never query the whole queue or history when the workflow has no jobs."""
    connection = mock.Mock()
    assert query_c4p_jobs(ssh_client=connection) == {}
    connection.exec_command.assert_not_called()


@pytest.mark.parametrize("in_history", [False, True])
def test_query_c4p_jobs_preserves_hold_text(in_history):
    """A quoted, multiline hold reason must not consume the next job."""
    reason = '"transfer"\tfailed\non disk'
    held = {
        "ClusterId": 1,
        "ProcId": 0,
        "JobStatus": 5,
        "HoldReasonCode": 13,
        "HoldReason": reason,
    }
    done = {"ClusterId": 2, "ProcId": 0, "JobStatus": 4, "ExitCode": 0}
    connection = mock.Mock()
    # condor_q can return an empty string when there are no matching jobs.
    queue = "" if in_history else json.dumps([held])
    history = [held, done] if in_history else [done]
    connection.exec_command.return_value = queue + "\n" + json.dumps(history)
    jobs = query_c4p_jobs("1.0", "2.0", ssh_client=connection)
    command = connection.exec_command.call_args.args[0]
    queue_cmd, history_cmd = command.split(" && ")
    assert queue_cmd.startswith("condor_q 1.0 2.0 ")
    assert history_cmd.startswith("condor_history 1.0 2.0 ")
    for part in (queue_cmd, history_cmd):
        assert "-json" in part.split()
        assert {
            "HoldReason",
            "HoldReasonCode",
            "LastJobStatus",
            "LastHoldReason",
            "LastHoldReasonCode",
        } <= set(part.split("-attributes ")[1].split(","))
    assert set(jobs) == {"1.0", "2.0"}
    assert jobs["1.0"] == {
        "JobId": "1.0",
        "ClusterId": "1",
        "ProcId": "0",
        "JobStatus": "5",
        "ExitCode": None,
        "HoldReasonCode": "13",
        "HoldReason": reason,
    }
    assert jobs["2.0"]["ExitCode"] == "0"
    assert jobs["2.0"]["HoldReason"] is None


def _monitor_jobs(*names):
    """Create a Compute4PUNCH monitor and its running jobs without a thread."""
    monitor_class = JobMonitorCompute4PUNCH.__closure__[0].cell_contents
    monitor = monitor_class.__new__(monitor_class)
    monitor.job_manager_cls = Compute4PUNCHJobManager
    job_db = {
        name: {
            "backend_job_id": f"{index}.0",
            "compute_backend": "compute4punch",
            "status": "running",
            "deleted": False,
            "obj": mock.Mock(workflow_workspace="/workspace"),
        }
        for index, name in enumerate(names, start=1)
    }
    return monitor, job_db


@pytest.mark.parametrize(
    "state, code, reason, expected",
    [
        ("3", None, None, "was removed"),
        ("3", "16", None, "was removed"),
        ("3", "16", "Spooling input data files", "was removed"),
        ("3", None, "Disk full", "was removed: Disk full"),
        ("3", "13", "Disk full", "was held with reason code 13: Disk full"),
        ("5", None, "Disk full", "was held: Disk full"),
    ],
)
def test_monitor_logs_held_and_removed_jobs(state, code, reason, expected):
    """Keep terminal hold reasons but ignore stale input spooling on removal."""
    module = "reana_job_controller.job_monitor"
    monitor, job_db = _monitor_jobs("job")
    job = {"JobStatus": state, "HoldReason": reason, "HoldReasonCode": code}
    with (
        mock.patch.object(Compute4PUNCHJobManager, "get_outputs", return_value=[]),
        mock.patch.object(Compute4PUNCHJobManager, "get_logs", return_value="output"),
        mock.patch.object(Compute4PUNCHJobManager, "remove_job") as remove,
        mock.patch(f"{module}.update_job_status") as update,
        mock.patch(f"{module}.store_job_logs") as store,
    ):
        monitor._finish_job(job_db, "job", "1.0", "failed", mock.Mock(), job)
    assert remove.called is (state == "5")
    update.assert_called_once_with("job", "failed")
    store.assert_called_once_with(logs=f"output\nJob 1.0 {expected}", job_id="job")


@pytest.mark.parametrize(
    "last_status, last_code, current, expected",
    [
        (
            5,
            13,
            {"HoldReasonCode": None, "HoldReason": None},
            "was held with reason code 13: Transfer failed",
        ),
        (5, 16, {}, "was removed"),
        (1, 13, {}, "was removed"),
        (5, 13, {"HoldReasonCode": 12}, "was held with reason code 12"),
        (5, 13, {"HoldReason": "Disk full"}, "was removed: Disk full"),
    ],
)
def test_monitor_removed_job_history(last_status, last_code, current, expected):
    """Recover the last hold only when the job was removed directly from it."""
    module = "reana_job_controller.job_monitor"
    monitor, job_db = _monitor_jobs("job")
    monitor.job_manager_cls = mock.Mock()
    monitor.job_manager_cls.get_outputs.return_value = []
    monitor.job_manager_cls.get_logs.return_value = "output"
    removed = {
        "ClusterId": 1,
        "ProcId": 0,
        "JobStatus": 3,
        "LastJobStatus": last_status,
        "LastHoldReasonCode": last_code,
        "LastHoldReason": "Transfer failed",
        **current,
    }
    with (
        mock.patch(f"{module}.SSHClient") as ssh,
        mock.patch(f"{module}.motley_cue_auth_strategy_factory"),
        mock.patch(f"{module}.update_job_status") as update,
        mock.patch(f"{module}.store_job_logs") as store,
        mock.patch(f"{module}.time.sleep", side_effect=KeyboardInterrupt),
    ):
        ssh.return_value.exec_command.return_value = json.dumps([removed])
        with pytest.raises(KeyboardInterrupt):
            monitor.watch_jobs(job_db)
    monitor.job_manager_cls.remove_job.assert_not_called()
    update.assert_called_once_with("job", "failed")
    store.assert_called_once_with(logs=f"output\nJob 1.0 {expected}", job_id="job")


@pytest.mark.parametrize("failure", ["transfer", "removal", "lost_reply"])
def test_monitor_handles_held_and_completed_jobs(failure):
    """Retry a held job without delaying the other jobs in the same poll."""
    module = "reana_job_controller.job_monitor"
    monitor, job_db = _monitor_jobs("retry", "held", "spooling", "completed")
    with (
        mock.patch(f"{module}.SSHClient") as ssh,
        mock.patch(f"{module}.motley_cue_auth_strategy_factory"),
        mock.patch(f"{module}.query_c4p_jobs") as query,
        mock.patch.object(
            Compute4PUNCHJobManager,
            "get_outputs",
            side_effect=[EOFError("lost") if failure == "transfer" else [], [], [], []],
        ),
        mock.patch.object(Compute4PUNCHJobManager, "get_logs", return_value="output"),
        mock.patch(f"{module}.update_job_status") as update,
        mock.patch(f"{module}.store_job_logs") as store,
        mock.patch(f"{module}.time.sleep", side_effect=KeyboardInterrupt),
    ):
        remove = ssh.return_value.exec_command
        if failure != "transfer":
            remove.side_effect = [EOFError("lost"), "", ""]
        query.return_value = {
            "1.0": {"JobStatus": "5", "HoldReasonCode": "12"},
            "2.0": {
                "JobStatus": "5",
                "HoldReasonCode": "13",
                "HoldReason": "Transfer failed\nat a/a/b",
            },
            "3.0": {"JobStatus": "5", "HoldReasonCode": "16"},
            "4.0": {"JobStatus": "4", "ExitCode": "0"},
        }
        with pytest.raises(KeyboardInterrupt):
            monitor.watch_jobs(job_db)

        assert not job_db["retry"]["deleted"]
        assert update.call_args_list == [
            mock.call("held", "failed"),
            mock.call("completed", "finished"),
        ]
        if failure == "lost_reply":
            query.return_value["1.0"]["JobStatus"] = "3"
        with pytest.raises(KeyboardInterrupt):
            monitor.watch_jobs(job_db)

    commands = [mock.call("condor_rm 2.0")]
    if failure != "transfer":
        commands.insert(0, mock.call("condor_rm 1.0"))
    if failure != "lost_reply":
        commands.append(mock.call("condor_rm 1.0"))
    assert remove.call_args_list == commands
    assert job_db["retry"]["deleted"]
    assert update.call_args == mock.call("retry", "failed")
    assert store.call_args_list == [
        mock.call(
            logs="output\nJob 2.0 was held with reason code 13: Transfer failed\nat a/a/b",
            job_id="held",
        ),
        mock.call(logs="output", job_id="completed"),
        mock.call(logs="output\nJob 1.0 was held with reason code 12", job_id="retry"),
    ]


@pytest.mark.parametrize(
    "state, stopped_during",
    [
        ("3", "query"),
        (None, "query"),
        ("3", "download"),
        ("5", "download"),
        ("5", "logs"),
        ("5", "removal"),
    ],
)
def test_monitor_leaves_stopped_jobs_to_shutdown(state, stopped_during):
    """Leave a job's status and logs to shutdown, even during a transfer."""
    module = "reana_job_controller.job_monitor"
    monitor, job_db = _monitor_jobs("cancelled", "completed")
    cancelled = job_db["cancelled"]
    jobs = {"2.0": {"JobStatus": "4", "ExitCode": "0"}}
    if state:
        jobs["1.0"] = {"JobStatus": state, "HoldReasonCode": "13"}

    def stop_during(stage, result):
        def action(*args, **kwargs):
            if stage == stopped_during:
                cancelled["stopping"] = True
                if stage == "download":
                    # Shutdown finished before the transfer returned.
                    cancelled.update(status="stopped", deleted=True)
            return result

        return action

    manager = monitor.job_manager_cls = mock.Mock()
    manager.get_outputs.side_effect = stop_during("download", [])
    manager.get_logs.side_effect = stop_during("logs", "output")
    manager.remove_job.side_effect = stop_during("removal", None)
    with (
        mock.patch(f"{module}.SSHClient"),
        mock.patch(f"{module}.motley_cue_auth_strategy_factory"),
        mock.patch(f"{module}.query_c4p_jobs", side_effect=stop_during("query", jobs)),
        mock.patch(f"{module}.update_job_status") as update,
        mock.patch(f"{module}.store_job_logs") as store,
        mock.patch(f"{module}.time.sleep", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        monitor.watch_jobs(job_db)

    update.assert_called_once_with("completed", "finished")
    store.assert_called_once_with(logs="output", job_id="completed")
    assert cancelled["stopping"]
    assert cancelled["deleted"] is (stopped_during == "download")
    assert cancelled["status"] == ("stopped" if cancelled["deleted"] else "running")
    assert manager.get_outputs.call_count == (1 if stopped_during == "query" else 2)
    assert manager.get_logs.call_count == (
        1 if stopped_during in ("query", "download") else 2
    )
    assert manager.remove_job.called is (stopped_during == "removal")


def test_download_creates_a_missing_workspace(tmp_path):
    """Create the workspace directory if needed."""
    connection = mock.Mock()
    connection.ssh_client.open_sftp.return_value = _remote_files({"out.txt": b"out"})
    workspace = tmp_path / "new" / "workspace"
    Compute4PUNCHJobManager.get_outputs(connection, "/remote", str(workspace))
    assert (workspace / "out.txt").read_bytes() == b"out"
