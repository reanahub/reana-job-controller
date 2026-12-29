# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2019, 2020, 2021, 2022, 2023, 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""REANA-Job-Controller Job Monitor tests."""

import uuid
import weakref

import mock
import pytest
from kubernetes.client.models import V1PodCondition

from reana_job_controller.job_monitor import (
    JobMonitorCompute4PUNCH,
    JobMonitorHTCondorCERN,
    JobMonitorKubernetes,
    JobMonitorSlurmCERN,
)


def test_if_singelton(app, mocked_job_managers):
    """Test if job monitor classes are singelton."""
    with mock.patch("reana_job_controller.job_monitor.threading"):
        first_k8s_instance = JobMonitorKubernetes(app=app)
        second_k8s_instance = JobMonitorKubernetes(app=app)
        assert first_k8s_instance is second_k8s_instance
        first_htc_instance = JobMonitorHTCondorCERN(app=app)
        second_htc_instance = JobMonitorHTCondorCERN(app=app)
        assert first_htc_instance is second_htc_instance


def test_initialisation(app):
    """Test initialisation of HTCondor job monitor."""
    with mock.patch("reana_job_controller.job_monitor.threading"):
        JobMonitorHTCondorCERN(app=app)
        JobMonitorKubernetes(app=app)
        JobMonitorSlurmCERN(app=app)


@pytest.mark.parametrize("exit_code,expected_status", [(0, "finished"), (1, "failed")])
def test_htcondor_finalises_job_after_promoting_output(exit_code, expected_status):
    """Publish the final job status only after output has been retrieved."""
    calls = mock.Mock()
    app = mock.MagicMock()
    manager = mock.MagicMock()
    manager.file_transfer_workspace = "/workspace/.file-transfer"
    manager.workflow_workspace = "/workspace"
    manager.promote_output.side_effect = calls.promote_output
    job = {
        "backend_job_id": 123,
        "deleted": False,
        "obj": manager,
    }

    def submit(function, *args, **kwargs):
        future = mock.Mock()
        if function == manager.spool_output:
            future.result.side_effect = calls.retrieve_output
        else:

            def read_logs():
                calls.read_logs()
                return "job logs"

            future.result.side_effect = read_logs
        return future

    app.htcondor_executor.submit.side_effect = submit
    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch(
            "reana_job_controller.job_monitor.store_job_logs",
            side_effect=calls.store_logs,
        ) as store_job_logs,
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status",
            side_effect=calls.update_status,
        ) as update_job_status,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        monitor.job_manager_cls = manager
        monitor._finalise_completed_job(
            "reana-job-id", job, {"ExitCode": exit_code}, app
        )

    assert calls.mock_calls == [
        mock.call.retrieve_output(),
        mock.call.read_logs(),
        mock.call.promote_output(),
        mock.call.store_logs("reana-job-id", "job logs"),
        mock.call.update_status("reana-job-id", expected_status),
    ]
    store_job_logs.assert_called_once_with("reana-job-id", "job logs")
    update_job_status.assert_called_once_with("reana-job-id", expected_status)
    assert app.htcondor_executor.submit.call_args_list[1] == mock.call(
        manager.get_logs,
        123,
        workspace=manager.file_transfer_workspace,
    )
    manager.stop.assert_not_called()
    assert job["deleted"] is True


def test_htcondor_fails_job_when_retrieving_output_fails():
    """Do not report success when retrieving the HTCondor output fails."""
    app = mock.MagicMock()
    manager = mock.MagicMock()
    manager.workflow_workspace = "/workspace"
    job = {
        "backend_job_id": 123,
        "deleted": False,
        "obj": manager,
    }
    future = mock.Mock()
    future.result.side_effect = RuntimeError("sandbox transfer failed")
    app.htcondor_executor.submit.return_value = future

    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.store_job_logs") as store_job_logs,
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status"
        ) as update_job_status,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        monitor.job_manager_cls = manager
        monitor._finalise_completed_job("reana-job-id", job, {"ExitCode": 0}, app)

    stored_logs = store_job_logs.call_args.args[1]
    assert "Failed to retrieve output" in stored_logs
    assert "sandbox transfer failed" in stored_logs
    update_job_status.assert_called_once_with("reana-job-id", "failed")
    assert app.htcondor_executor.submit.call_count == 1
    manager.stop.assert_called_once_with(123)
    manager.cleanup_file_transfer.assert_called_once_with()
    manager.promote_output.assert_not_called()
    assert job["deleted"] is True


def test_htcondor_fails_job_when_promoting_output_fails():
    """Do not report success when promoting the retrieved output fails."""
    app = mock.MagicMock()
    manager = mock.MagicMock()
    manager.file_transfer_workspace = "/workspace/.file-transfer"
    manager.workflow_workspace = "/workspace"
    manager.promote_output.side_effect = RuntimeError("workspace conflict")
    job = {"backend_job_id": 123, "deleted": False, "obj": manager}

    def submit(function, *args, **kwargs):
        future = mock.Mock()
        future.result.return_value = (
            None if function == manager.spool_output else "captured job logs"
        )
        return future

    app.htcondor_executor.submit.side_effect = submit

    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.store_job_logs") as store_job_logs,
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status"
        ) as update_job_status,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        monitor.job_manager_cls = manager
        monitor._finalise_completed_job("reana-job-id", job, {"ExitCode": 0}, app)

    stored_logs = store_job_logs.call_args.args[1]
    assert stored_logs.startswith("captured job logs\n")
    assert "Failed to promote output" in stored_logs
    assert "workspace conflict" in stored_logs
    update_job_status.assert_called_once_with("reana-job-id", "failed")
    assert app.htcondor_executor.submit.call_count == 2
    assert app.htcondor_executor.submit.call_args_list[1] == mock.call(
        manager.get_logs,
        123,
        workspace=manager.file_transfer_workspace,
    )
    manager.stop.assert_not_called()
    manager.cleanup_file_transfer.assert_called_once_with()
    assert job["deleted"] is True


def test_htcondor_fails_job_when_capturing_output_logs_fails():
    """Finalise the job even when reading the retrieved logs raises."""
    app = mock.MagicMock()
    manager = mock.MagicMock()
    manager.file_transfer_workspace = "/workspace/.file-transfer"
    job = {"backend_job_id": 123, "deleted": False, "obj": manager}

    def submit(function, *args, **kwargs):
        future = mock.Mock()
        if function == manager.spool_output:
            future.result.return_value = None
        else:
            future.result.side_effect = RuntimeError("cannot read sandbox logs")
        return future

    app.htcondor_executor.submit.side_effect = submit

    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.store_job_logs") as store_job_logs,
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status"
        ) as update_job_status,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        monitor.job_manager_cls = manager
        monitor._finalise_completed_job("reana-job-id", job, {"ExitCode": 0}, app)

    stored_logs = store_job_logs.call_args.args[1]
    assert "Failed to capture output logs" in stored_logs
    assert "cannot read sandbox logs" in stored_logs
    update_job_status.assert_called_once_with("reana-job-id", "failed")
    assert app.htcondor_executor.submit.call_count == 2
    manager.promote_output.assert_called_once_with()
    manager.cleanup_file_transfer.assert_not_called()
    assert job["deleted"] is True


def _watch_one_htcondor_iteration(monitor, job_db, app):
    """Run one monitor iteration before interrupting its polling loop."""
    with (
        mock.patch(
            "reana_job_controller.job_monitor.time.sleep",
            side_effect=KeyboardInterrupt,
        ),
        pytest.raises(KeyboardInterrupt),
    ):
        monitor.watch_jobs(job_db, app)


def test_htcondor_cleans_file_transfer_for_job_found_in_history():
    """Clean local staging when a missing queue job is found in history."""
    app = mock.MagicMock()
    query_future = mock.Mock()
    query_future.result.return_value = []
    history_future = mock.Mock()
    history_future.result.return_value = {"ClusterId": 123, "JobStatus": 4}
    app.htcondor_executor.submit.side_effect = [query_future, history_future]
    manager = mock.MagicMock()
    job = {
        "backend_job_id": 123,
        "compute_backend": "htcondorcern",
        "deleted": False,
        "obj": manager,
        "status": "running",
    }
    job_db = {"reana-job-id": job}

    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.store_job_logs") as store_logs,
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status"
        ) as update_status,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        monitor.job_manager_cls = mock.MagicMock()
        _watch_one_htcondor_iteration(monitor, job_db, app)

    update_status.assert_called_once_with("reana-job-id", "failed")
    store_logs.assert_called_once()
    manager.cleanup_file_transfer.assert_called_once_with()
    assert job["deleted"] is True


def test_htcondor_cleans_file_transfer_for_held_job():
    """Fail held jobs and clean their local staging directory."""
    app = mock.MagicMock()
    query_future = mock.Mock()
    query_future.result.return_value = [
        {
            "ClusterId": 123,
            "JobStatus": 5,
            "HoldReasonCode": 1,
            "HoldReason": "No space left",
        }
    ]
    app.htcondor_executor.submit.return_value = query_future
    manager = mock.MagicMock()
    job = {
        "backend_job_id": 123,
        "compute_backend": "htcondorcern",
        "deleted": False,
        "obj": manager,
        "status": "running",
    }
    job_db = {"reana-job-id": job}

    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.store_job_logs") as store_logs,
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status"
        ) as update_status,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        monitor.job_manager_cls = mock.MagicMock()
        _watch_one_htcondor_iteration(monitor, job_db, app)

    monitor.job_manager_cls.stop.assert_called_once_with(123)
    store_logs.assert_called_once_with(
        "reana-job-id", "HTCondor job 123 was held with reason code 1: No space left"
    )
    update_status.assert_called_once_with("reana-job-id", "failed")
    manager.cleanup_file_transfer.assert_called_once_with()
    assert job["deleted"] is True


def _run_htcondor_checks(checks, backend_job_ids=(123,), **job_details):
    """Run one monitor check per item and return the jobs, logs and statuses.

    Each item holds the answers of the HTCondor queue and of the history, where
    an exception stands for a failed query.
    """
    checks = iter(checks)
    answers = {}
    logs, statuses = {}, {}
    job_db = {
        "job-{}".format(backend_job_id): {
            "backend_job_id": backend_job_id,
            "compute_backend": "htcondorcern",
            "deleted": False,
            "obj": mock.MagicMock(),
            "status": "running",
            **job_details,
        }
        for backend_job_id in backend_job_ids
    }

    def next_check(*args):
        try:
            answers["queue"], answers["history"] = next(checks)
        except StopIteration:
            raise KeyboardInterrupt

    def answer(value):
        if isinstance(value, Exception):
            raise value
        return value

    def submit(function, *args, **kwargs):
        future = mock.Mock()
        future.result.side_effect = lambda: function(*args, **kwargs)
        return future

    app = mock.MagicMock()
    app.htcondor_executor.submit.side_effect = submit
    next_check()
    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch(
            "reana_job_controller.job_monitor.query_condor_jobs",
            side_effect=lambda *args: answer(answers["queue"]),
        ),
        mock.patch(
            "reana_job_controller.job_monitor.store_job_logs",
            side_effect=logs.__setitem__,
        ),
        mock.patch(
            "reana_job_controller.job_monitor.update_job_status",
            side_effect=statuses.__setitem__,
        ),
        mock.patch(
            "reana_job_controller.job_monitor.time.sleep", side_effect=next_check
        ) as sleep,
        mock.patch("reana_job_controller.job_monitor.HTCONDOR_MAX_MISSING_CHECKS", 3),
        mock.patch("reana_job_controller.job_monitor.HTCONDOR_POLL_INTERVAL", 7),
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        with (
            mock.patch.object(monitor, "job_manager_cls") as job_manager_cls,
            pytest.raises(KeyboardInterrupt),
        ):
            job_manager_cls.find_job_in_history.side_effect = lambda job_id: answer(
                answers["history"].get(job_id)
                if isinstance(answers["history"], dict)
                else answers["history"]
            )
            monitor.watch_jobs(job_db, app)
    assert {call.args for call in sleep.call_args_list} == {(7,)}
    return job_db, logs, statuses


@pytest.mark.usefixtures("mocked_job_managers")
@pytest.mark.parametrize("is_in_queue", [True, False])
def test_htcondor_fails_removed_job(is_in_queue):
    """Fail a removed job, even if HTCondor still keeps it in the queue."""
    removed = {"ClusterId": 123, "JobStatus": 3, "RemoveReason": "via condor_rm"}
    check = ([removed], {}) if is_in_queue else ([], {123: removed})

    job_db, logs, statuses = _run_htcondor_checks([check])

    assert statuses == {"job-123": "failed"}
    assert logs == {"job-123": "HTCondor job 123 was removed: via condor_rm"}
    assert job_db["job-123"]["deleted"] is True
    job_db["job-123"]["obj"].cleanup_file_transfer.assert_called_once_with()


@pytest.mark.usefixtures("mocked_job_managers")
@pytest.mark.parametrize("is_in_queue", [True, False])
def test_htcondor_does_not_fail_job_that_reana_is_stopping(is_in_queue):
    """Leave the status of a removed job to the shutdown that removed it."""
    removed = {"ClusterId": 123, "JobStatus": 3, "RemoveReason": "via condor_rm"}
    check = ([removed], {}) if is_in_queue else ([], {123: removed})

    job_db, logs, statuses = _run_htcondor_checks([check], stopping=True)

    assert (logs, statuses) == ({}, {})
    assert job_db["job-123"]["deleted"] is False


@pytest.mark.usefixtures("mocked_job_managers")
def test_htcondor_fails_job_missing_for_several_checks():
    """Fail a job that HTCondor does not know, but only after several checks."""
    missing = ([], {})

    _, _, statuses = _run_htcondor_checks([missing] * 2)
    assert statuses == {}

    job_db, logs, statuses = _run_htcondor_checks([missing] * 3)
    assert statuses == {"job-123": "failed"}
    assert "HTCondor job 123 was lost" in logs["job-123"]
    assert job_db["job-123"]["deleted"] is True
    job_db["job-123"]["obj"].cleanup_file_transfer.assert_called_once_with()


@pytest.mark.usefixtures("mocked_job_managers")
@pytest.mark.parametrize(
    "check",
    [
        pytest.param((RuntimeError("no queue"), {}), id="failed-queue-query"),
        pytest.param(([], RuntimeError("no history")), id="failed-history-query"),
    ],
)
def test_htcondor_does_not_count_failed_queries_as_missing(check):
    """Keep a job running for as long as HTCondor cannot be asked about it."""
    missing = ([], {})

    _, _, statuses = _run_htcondor_checks([missing, missing] + [check] * 5)

    assert statuses == {}


@pytest.mark.usefixtures("mocked_job_managers")
def test_htcondor_counts_only_consecutive_missing_checks():
    """Start counting again once a missing job has been seen."""
    missing = ([], {})
    running = ([{"ClusterId": 123, "JobStatus": 2}], {})

    _, _, statuses = _run_htcondor_checks([missing, missing, running] * 2)

    assert statuses == {}


@pytest.mark.usefixtures("mocked_job_managers")
def test_htcondor_failed_lookup_does_not_affect_other_jobs():
    """Check the remaining jobs even if the history lookup of one job fails."""
    held = {"ClusterId": 456, "JobStatus": 5, "HoldReasonCode": 33}

    _, logs, statuses = _run_htcondor_checks(
        [([held], {123: RuntimeError("no history")})], backend_job_ids=(123, 456)
    )

    assert statuses == {"job-456": "failed"}
    assert logs == {"job-456": "HTCondor job 456 was held with reason code 33."}


@pytest.mark.parametrize(
    "k8s_phase,k8s_container_state,expected_reana_status",
    [
        ("Pending", "ErrImagePull", "failed"),
        ("Pending", "InvalidImageName", "failed"),
        ("Succeeded", "Completed", "finished"),
        ("Failed", "Error", "failed"),
        ("Pending", ["Running", "ErrImagePull"], "failed"),
        ("Succeeded", "OOMKilled", "failed"),
    ],
)
def test_kubernetes_get_job_status(
    k8s_phase, k8s_container_state, expected_reana_status, app, kubernetes_job_pod
):
    """Test retrieval of job status."""
    with mock.patch("reana_job_controller.job_monitor.threading"):
        job_monitor_k8s = JobMonitorKubernetes(app=app)
        job_pod = kubernetes_job_pod(k8s_phase, k8s_container_state)
        assert job_monitor_k8s.get_job_status(job_pod) == expected_reana_status


def test_kubernetes_clean_job(app, mocked_job_managers):
    """Test clean jobs in the Kubernetes compute backend."""
    with mock.patch("reana_job_controller.job_monitor." "threading"):
        job_monitor_k8s = JobMonitorKubernetes(app=app)
        job_id = str(uuid.uuid4())
        job_metadata = {
            "deleted": False,
            "compute_backend": "kubernetes",
            "status": "finished",
            "backend_job_id": str(uuid.uuid4()),
        }
        job_monitor_k8s.job_db = {job_id: job_metadata}
        job_monitor_k8s.clean_job(job_metadata["backend_job_id"])
        kubernetes_job_manager = mocked_job_managers["kubernetes"]()
        assert kubernetes_job_manager.stop.called_once()
        assert job_monitor_k8s.job_db[job_id]["deleted"] is True


@pytest.mark.parametrize(
    "compute_backend,deleted,should_process",
    [
        ("slurm", False, False),
        ("htcondor", False, False),
        ("kubernetes", True, False),
        ("kubernetes", False, True),
    ],
)
def test_kubernetes_should_process_job(
    app, compute_backend, deleted, should_process, kubernetes_job_pod
):
    """Test should process job."""
    with mock.patch("reana_job_controller.job_monitor.threading"):
        job_monitor_k8s = JobMonitorKubernetes(app=app)
        job_id = str(uuid.uuid4())
        backend_job_id = str(uuid.uuid4())
        job_metadata = {
            "deleted": deleted,
            "compute_backend": compute_backend,
            "status": "running",
            "backend_job_id": backend_job_id,
        }
        job_monitor_k8s.job_db = {job_id: job_metadata}
        job_pod_event = kubernetes_job_pod(
            "Succeeded", "Completed", job_id=backend_job_id
        )

        assert bool(job_monitor_k8s.should_process_job(job_pod_event)) == should_process


@pytest.mark.parametrize(
    "conditions,is_call_expected,expected_message",
    [
        (
            [
                V1PodCondition(
                    type="PodScheduled",
                    status="True",
                ),
                V1PodCondition(
                    type="DisruptionTarget",
                    status="True",
                    reason="EvictionByEvictionAPI",
                    message="Eviction API: evicting",
                ),
                V1PodCondition(
                    type="Initialized",
                    status="True",
                ),
            ],
            True,
            "EvictionByEvictionAPI: Job backend_job_id was disrupted: Eviction API: evicting",
        ),
        (
            [
                V1PodCondition(
                    type="PodScheduled",
                    status="True",
                ),
                V1PodCondition(
                    type="Initialized",
                    status="True",
                ),
            ],
            False,
            "",
        ),
        (
            [],
            False,
            "",
        ),
    ],
)
def test_log_disruption_evicted(conditions, is_call_expected, expected_message):
    """Test logging of disruption target condition."""
    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.logging.warn") as log_mock,
    ):
        job_monitor_k8s = JobMonitorKubernetes(app=None)
        job_monitor_k8s.log_disruption(conditions, "backend_job_id")
        if is_call_expected:
            log_mock.assert_called_with(expected_message)
        else:
            log_mock.assert_not_called()


class _Logs(str):
    """Job logs that support weak references."""


class _StopMonitoring(BaseException):
    """Leave the endless loop of a job monitor, which catches exceptions."""


@pytest.fixture
def stored_logs():
    """Collect weak references to the logs that the job monitors store."""
    logs_references = []
    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch(
            "reana_job_controller.job_monitor.store_job_logs",
            new=lambda job_id, logs: logs_references.append(weakref.ref(logs)),
        ),
        mock.patch("reana_job_controller.job_monitor.update_job_status"),
        mock.patch(
            "reana_job_controller.job_monitor.logging.error",
            side_effect=_StopMonitoring,
        ),
    ):
        yield logs_references


def test_kubernetes_monitor_releases_stored_logs(app, mocked_job_managers, stored_logs):
    """Do not keep the logs of the last job while waiting for the next one."""
    logs_while_waiting = []

    def stream(*args, **kwargs):
        yield {"type": "MODIFIED", "object": mock.MagicMock()}
        logs_while_waiting.extend(logs() for logs in stored_logs)
        raise _StopMonitoring

    with (
        mock.patch("reana_job_controller.job_monitor.watch.Watch") as watch,
        mock.patch(
            "reana_job_controller.job_monitor.current_k8s_corev1_api_client",
            mock.Mock(),
        ),
    ):
        watch.return_value.stream = stream
        monitor = JobMonitorKubernetes(app=app)
        with mock.patch.multiple(
            monitor,
            job_manager_cls=mock.Mock(get_logs=lambda *a, **kw: _Logs("job logs")),
            should_process_job=mock.Mock(return_value=True),
            get_job_status=mock.Mock(return_value="finished"),
            get_backend_job_id=mock.Mock(return_value="backend-job-id"),
            get_reana_job_id=mock.Mock(return_value="reana-job-id"),
            clean_job=mock.Mock(),
        ):
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs({}, app)

    assert logs_while_waiting == [None]


def test_kubernetes_monitor_watches_only_job_pods_of_its_workflow(
    app, mocked_job_managers
):
    """Watch the job pods of the workflow, not its batch or session pods."""
    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.watch.Watch") as watch,
        mock.patch(
            "reana_job_controller.job_monitor.current_k8s_corev1_api_client",
            mock.Mock(),
        ),
        mock.patch(
            "reana_job_controller.job_monitor.logging.error",
            side_effect=_StopMonitoring,
        ),
    ):
        watch.return_value.stream.side_effect = RuntimeError("stop")
        monitor = JobMonitorKubernetes(app=app)
        with mock.patch.object(
            monitor, "workflow_uuid", "4f5a1b2c-0000-0000-0000-000000000000"
        ):
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs({}, app)

    watch.return_value.stream.assert_called_once()
    assert watch.return_value.stream.call_args.kwargs["label_selector"] == (
        "reana.io/workflow-uuid=4f5a1b2c-0000-0000-0000-000000000000,"
        "reana.io/runtime=job,app.kubernetes.io/instance=reana"
    )


@pytest.mark.parametrize("slurm_status", ["COMPLETED", "FAILED"])
def test_slurm_monitor_releases_stored_logs(
    app, mocked_job_managers, stored_logs, slurm_status
):
    """Do not keep the logs of the last job while waiting for the next one."""
    logs_while_waiting = []

    def query_job_status():
        yield f"JobId=0\n   JobState={slurm_status} Reason=None\n"
        logs_while_waiting.extend(logs() for logs in stored_logs)
        raise _StopMonitoring

    job_db = {
        f"reana-job-{number}": {
            "backend_job_id": number,
            "compute_backend": "slurmcern",
            "deleted": False,
            "obj": mock.Mock(),
            "status": "running",
        }
        for number in range(2)
    }
    with mock.patch("reana_job_controller.job_monitor.SSHClient") as ssh_client:
        ssh_client.return_value.exec_command.side_effect = query_job_status()
        monitor = JobMonitorSlurmCERN(app=app)
        with mock.patch.object(
            monitor,
            "job_manager_cls",
            mock.Mock(get_logs=lambda *a, **kw: _Logs("job logs")),
        ):
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs(job_db)

    assert logs_while_waiting == [None]


def test_kubernetes_monitor_finds_job_while_adding_job(
    app, mocked_job_managers, growing_job_db
):
    """Find the REANA job of a pod while another job is being added."""
    with mock.patch("reana_job_controller.job_monitor.threading"):
        monitor = JobMonitorKubernetes(app=app)
    with mock.patch.object(monitor, "job_db", growing_job_db("kubernetes")) as job_db:
        assert monitor.get_reana_job_id("1") == "first-job"
    assert "added-job" in job_db


def test_htcondor_monitor_handles_job_while_adding_job(
    mocked_job_managers, growing_job_db
):
    """Handle only the jobs that HTCondor was asked about."""
    job_db = growing_job_db("htcondorcern")
    app = mock.MagicMock()
    app.htcondor_executor.submit.return_value.result.return_value = [
        {"ClusterId": "1", "JobStatus": 5, "HoldReasonCode": 1}
    ]
    with (
        mock.patch("reana_job_controller.job_monitor.threading"),
        mock.patch("reana_job_controller.job_monitor.store_job_logs"),
        mock.patch("reana_job_controller.job_monitor.update_job_status") as update,
    ):
        monitor = JobMonitorHTCondorCERN(app=app)
        with mock.patch.object(monitor, "job_manager_cls"):
            _watch_one_htcondor_iteration(monitor, job_db, app)

    update.assert_called_once_with("first-job", "failed")
    app.htcondor_executor.submit.assert_called_once_with(mock.ANY, app, ["1"])
    assert "added-job" in job_db


@pytest.mark.parametrize(
    "job_status, slurm_answer, queries",
    [
        pytest.param("running", "   JobState=RUNNING", 1, id="running-job"),
        pytest.param("running", RuntimeError("no connection"), 1, id="failed-query"),
        pytest.param("finished", None, 0, id="no-job-left"),
    ],
)
def test_slurm_monitor_waits_between_checks(
    app, mocked_job_managers, job_status, slurm_answer, queries
):
    """Wait before checking again, whatever the result of the last check."""
    job = {
        "backend_job_id": "1",
        "compute_backend": "slurmcern",
        "deleted": False,
        "obj": mock.Mock(),
        "status": job_status,
    }
    job_db = mock.MagicMock()
    job_db.__getitem__.return_value = job
    # Leave the endless loop even if the monitor does not wait at all.
    job_db.copy.side_effect = [{"job": job}] * 2 + [_StopMonitoring]
    module = "reana_job_controller.job_monitor"
    with (
        mock.patch(f"{module}.threading"),
        mock.patch(f"{module}.SSHClient") as ssh_client,
        mock.patch(f"{module}.SLURM_POLL_INTERVAL", 7),
        mock.patch(f"{module}.time.sleep", side_effect=[None, _StopMonitoring]) as wait,
    ):
        exec_command = ssh_client.return_value.exec_command
        exec_command.side_effect = [slurm_answer] * 2
        with pytest.raises(_StopMonitoring):
            JobMonitorSlurmCERN(app=app).watch_jobs(job_db)

    assert wait.call_args_list == [mock.call(7)] * 2
    assert exec_command.call_count == 2 * queries


RUNNING = "JobId=1 JobName=JobState=FAILED\n   JobState=RUNNING Reason=None\n"
UNKNOWN = Exception("slurm_load_jobs error: Invalid job id specified\n")
UNREACHABLE = Exception(
    "slurm_load_jobs error: Unable to contact slurm controller (connect failure)\n"
)
NO_ACCOUNTING = Exception("Slurm accounting storage is disabled\n")
ACCOUNTING_DOWN = Exception("sacct: error: Problem talking to the database\n")
LOST = "job logs\nSlurm job 1 was lost, as Slurm does not know it any more."


@pytest.mark.parametrize(
    "answers, status, logs",
    [
        pytest.param([UNKNOWN, "COMPLETED\n"], "finished", "job logs", id="finished"),
        pytest.param(
            [UNKNOWN, "CANCELLED by 1000\n"], "failed", "job logs", id="cancelled"
        ),
        pytest.param([UNKNOWN, ""] * 2, None, None, id="missing-twice"),
        pytest.param([UNKNOWN, ""] * 3, "failed", LOST, id="not-in-accounting"),
        pytest.param([UNKNOWN, "RUNNING\n"] * 3, "failed", LOST, id="outdated-state"),
        pytest.param([UNKNOWN, NO_ACCOUNTING] * 3, "failed", LOST, id="no-accounting"),
        pytest.param(
            [UNKNOWN, "SUSPENDED\n", UNKNOWN, "COMPLETED\n"],
            "finished",
            "job logs",
            id="suspended-is-not-final",
        ),
        pytest.param(
            [UNKNOWN, ACCOUNTING_DOWN] * 4 + [UNKNOWN, "COMPLETED\n"],
            "finished",
            "job logs",
            id="accounting-unreachable",
        ),
        pytest.param([UNREACHABLE] * 5, None, None, id="slurm-unreachable"),
        pytest.param(
            [UNKNOWN, "", UNKNOWN, "", RUNNING, UNKNOWN, ""], None, None, id="back"
        ),
        pytest.param(
            [UNKNOWN, "", UNREACHABLE, UNKNOWN, "", UNREACHABLE, UNKNOWN, ""],
            "failed",
            LOST,
            id="failed-queries-do-not-count",
        ),
    ],
)
def test_slurm_monitor_finds_out_how_forgotten_jobs_ended(
    app, mocked_job_managers, answers, status, logs
):
    """Ask the accounting about forgotten jobs, and give up after some checks."""
    job = {
        "backend_job_id": "1",
        "compute_backend": "slurmcern",
        "deleted": False,
        "obj": mock.Mock(),
        "status": "running",
    }

    def wait(seconds):
        if job["deleted"]:
            raise _StopMonitoring

    module = "reana_job_controller.job_monitor"
    with (
        mock.patch(f"{module}.threading"),
        mock.patch(f"{module}.SSHClient") as ssh_client,
        mock.patch(f"{module}.SLURM_MAX_MISSING_CHECKS", 3),
        mock.patch(f"{module}.time.sleep", side_effect=wait),
        mock.patch(f"{module}.store_job_logs") as store_logs,
        mock.patch(f"{module}.update_job_status") as update_status,
    ):
        exec_command = ssh_client.return_value.exec_command
        exec_command.side_effect = [*answers, _StopMonitoring]
        monitor = JobMonitorSlurmCERN(app=app)
        with mock.patch.object(monitor, "job_manager_cls") as job_manager:
            job_manager.get_logs.return_value = "job logs"
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs({"job": job})

    if status is None:
        assert exec_command.call_count == len(answers) + 1
        update_status.assert_not_called()
    else:
        assert exec_command.call_count == len(answers)
        update_status.assert_called_once_with("job", status)
        store_logs.assert_called_once_with("job", logs)
        job_manager.get_outputs.assert_called_once_with()


@pytest.mark.parametrize(
    "answer", [Exception("Permission denied"), "", "JobId=1 JobName=job"]
)
def test_slurm_monitor_checks_other_jobs_after_failed_query(
    app, mocked_job_managers, answer
):
    """Check the other jobs even if one of them cannot be checked."""
    job_db = {
        f"job-{number}": {
            "backend_job_id": number,
            "compute_backend": "slurmcern",
            "deleted": False,
            "obj": mock.Mock(),
            "status": "running",
        }
        for number in (1, 2)
    }
    module = "reana_job_controller.job_monitor"
    with (
        mock.patch(f"{module}.threading"),
        mock.patch(f"{module}.SSHClient") as ssh_client,
        mock.patch(f"{module}.time.sleep", side_effect=_StopMonitoring),
        mock.patch(f"{module}.store_job_logs") as store_logs,
        mock.patch(f"{module}.update_job_status") as update_status,
    ):
        exec_command = ssh_client.return_value.exec_command
        exec_command.side_effect = [answer, "   JobState=COMPLETED"]
        monitor = JobMonitorSlurmCERN(app=app)
        with mock.patch.object(monitor, "job_manager_cls") as job_manager:
            job_manager.get_logs.return_value = ""
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs(job_db)

    update_status.assert_called_once_with("job-2", "finished")
    store_logs.assert_called_once_with("job-2", "")
    assert job_db["job-1"]["deleted"] is False


@pytest.mark.parametrize("stopped_during", ["query", "download"])
@pytest.mark.parametrize("state", ["CANCELLED", "COMPLETED"])
def test_slurm_monitor_leaves_stopped_jobs_to_shutdown(
    app, mocked_job_managers, state, stopped_during
):
    """Leave the status of a cancelled job to the shutdown that cancelled it."""
    job = {
        "backend_job_id": "1",
        "compute_backend": "slurmcern",
        "deleted": False,
        "obj": mock.Mock(),
        "status": "running",
    }

    def query(command):
        job["stopping"] = stopped_during == "query"
        return f"   JobState={state}"

    def download():
        job["stopping"] = True

    module = "reana_job_controller.job_monitor"
    with (
        mock.patch(f"{module}.threading"),
        mock.patch(f"{module}.SSHClient") as ssh_client,
        mock.patch(f"{module}.time.sleep", side_effect=_StopMonitoring),
        mock.patch(f"{module}.store_job_logs") as store_logs,
        mock.patch(f"{module}.update_job_status") as update_status,
    ):
        ssh_client.return_value.exec_command.side_effect = query
        monitor = JobMonitorSlurmCERN(app=app)
        with mock.patch.object(monitor, "job_manager_cls") as job_manager:
            job_manager.get_outputs.side_effect = download
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs({"job": job})

    ssh_client.return_value.exec_command.assert_called_once()
    assert job_manager.get_outputs.called is (stopped_during == "download")
    store_logs.assert_not_called()
    update_status.assert_not_called()


def test_slurm_monitor_handles_job_while_adding_job(
    app, mocked_job_managers, stored_logs, growing_job_db
):
    """Handle the added job in the next iteration of the monitor."""
    job_db = growing_job_db("slurmcern")
    with (
        mock.patch("reana_job_controller.job_monitor.SSHClient") as ssh_client,
        mock.patch("reana_job_controller.job_monitor.time.sleep"),
    ):
        exec_command = ssh_client.return_value.exec_command
        exec_command.side_effect = ["   JobState=COMPLETED", _StopMonitoring]
        monitor = JobMonitorSlurmCERN(app=app)
        with mock.patch.object(
            monitor,
            "job_manager_cls",
            mock.Mock(get_logs=lambda *a, **kw: _Logs("job logs")),
        ):
            with pytest.raises(_StopMonitoring):
                monitor.watch_jobs(job_db)

    assert job_db["first-job"]["deleted"] is True
    assert ["job 2'" in str(call) for call in exec_command.mock_calls] == [False, True]


def test_compute4punch_monitor_handles_job_while_adding_job(growing_job_db):
    """Ask Compute4PUNCH about the current jobs while another one is being added."""
    job_db = growing_job_db("compute4punch")
    module = "reana_job_controller.job_monitor"
    monitor_class = JobMonitorCompute4PUNCH.__closure__[0].cell_contents
    with (
        mock.patch(f"{module}.SSHClient"),
        mock.patch(f"{module}.motley_cue_auth_strategy_factory"),
        mock.patch(f"{module}.query_c4p_jobs") as query_jobs,
        mock.patch(f"{module}.time.sleep", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        monitor_class.watch_jobs(mock.Mock(), job_db)

    query_jobs.assert_called_once_with("1", ssh_client=mock.ANY)
    assert "added-job" in job_db
