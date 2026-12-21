# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2018, 2019, 2020, 2021, 2022, 2025, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""REST API test for REANA-Job-Controller."""

import inspect
import json
import uuid

import pytest
from flask import current_app, url_for
from kubernetes.client.rest import ApiException
from mock import Mock, patch
from reana_commons.config import REANA_DEFAULT_SNAKEMAKE_ENV_IMAGE
from reana_commons.job_utils import serialise_job_command

from reana_job_controller.errors import ComputingBackendSubmissionValueError
from reana_job_controller.job_db import JOB_DB
from reana_job_controller.slurmcern_job_manager import SlurmJobManagerCERN


def test_delete_job(app, mocked_job):
    """Test valid job deletion."""
    with app.test_request_context(), app.test_client() as client:
        with patch(
            "reana_job_controller.kubernetes_job_manager."
            "current_k8s_batchv1_api_client",
            Mock(),
        ):
            res = client.delete(
                url_for("jobs.delete_job", job_id=mocked_job),
                query_string={
                    "compute_backend": current_app.config["DEFAULT_COMPUTE_BACKEND"]
                },
            )
            assert res.status_code == 204


def test_delete_unknown_job(app):
    """Test delete non existing job."""
    random_job = uuid.uuid4()
    with app.test_request_context(), app.test_client() as client:
        with patch(
            "reana_job_controller.kubernetes_job_manager."
            "current_k8s_batchv1_api_client",
            Mock(),
        ):
            res = client.delete(
                url_for("jobs.delete_job", job_id=random_job),
                query_string={
                    "compute_backend": current_app.config["DEFAULT_COMPUTE_BACKEND"]
                },
            )
            assert res.status_code == 404


def test_delete_job_failed_backend(app, mocked_job):
    """Test delete job simulating a compute backend error."""
    compute_backend_error_msg = "Something went wrong."
    expected_msg = {
        "message": "Connection to compute backend failed:\n{}".format(
            compute_backend_error_msg
        )
    }
    mocked_k8s_client = Mock()
    mocked_k8s_client.delete_namespaced_job = Mock(
        side_effect=ApiException(reason=compute_backend_error_msg)
    )
    with app.test_request_context(), app.test_client() as client:
        with patch(
            "reana_job_controller.kubernetes_job_manager"
            ".current_k8s_batchv1_api_client",
            mocked_k8s_client,
        ):
            res = client.delete(url_for("jobs.delete_job", job_id=mocked_job))
            assert res.json == expected_msg
            assert res.status_code == 502


def test_delete_slurm_job_failed_backend(app, monkeypatch):
    """Report a job that Slurm refuses to cancel, quoting its ID in the command."""
    job_id = str(uuid.uuid4())
    monkeypatch.setitem(JOB_DB, job_id, {"backend_job_id": "42;cluster"})
    monkeypatch.setitem(
        app.config["COMPUTE_BACKENDS"], "slurmcern", lambda: SlurmJobManagerCERN
    )
    with (
        patch("reana_job_controller.slurmcern_job_manager.SSHClient") as ssh_client,
        app.test_client() as client,
    ):
        exec_command = ssh_client.return_value.exec_command
        exec_command.side_effect = Exception("Access denied\n")
        response = client.delete(
            url_for("jobs.delete_job", job_id=job_id),
            query_string={"compute_backend": "slurmcern"},
        )

    exec_command.assert_called_once_with("scancel '42;cluster'")
    assert response.status_code == 502
    assert response.json == {
        "message": "Connection to compute backend failed:\nAccess denied"
    }


def test_delete_htcondor_job_cleans_file_transfer(app, monkeypatch):
    """Clean local HTCondor staging after explicitly deleting a job."""
    job_id = str(uuid.uuid4())
    job_manager = Mock()
    backend_manager = Mock()
    monkeypatch.setitem(
        JOB_DB,
        job_id,
        {
            "backend_job_id": 123,
            "obj": job_manager,
        },
    )
    monkeypatch.setitem(
        app.config["COMPUTE_BACKENDS"],
        "htcondorcern",
        lambda: backend_manager,
    )

    with app.test_client() as client:
        response = client.delete(
            url_for("jobs.delete_job", job_id=job_id),
            query_string={"compute_backend": "htcondorcern"},
        )

    assert response.status_code == 204
    backend_manager.stop.assert_called_once_with(123)
    job_manager.cleanup_file_transfer.assert_called_once_with()


def test_shutdown_cleans_htcondor_file_transfer(app):
    """Clean local HTCondor staging when the controller shuts down."""
    job_id = str(uuid.uuid4())
    job_manager = Mock(workflow_workspace="/workspace")
    backend_manager = Mock()
    job = {
        "backend_job_id": 123,
        "compute_backend": "htcondorcern",
        "obj": job_manager,
    }
    listed_jobs = [{job_id: {"status": "running"}}]

    with (
        patch.dict(JOB_DB, {job_id: job}, clear=True),
        patch.dict(
            "reana_job_controller.config.COMPUTE_BACKENDS",
            {"htcondorcern": lambda: backend_manager},
            clear=True,
        ),
        patch(
            "reana_job_controller.rest.retrieve_all_jobs",
            return_value=listed_jobs,
        ),
        patch("reana_job_controller.rest.store_job_logs"),
        patch("reana_job_controller.rest.update_job_status"),
        patch("reana_job_controller.rest.job_creation_condition.disable_creation"),
        app.test_client() as client,
    ):
        response = client.get(url_for("jobs.shutdown"))

    assert response.status_code == 200
    backend_manager.stop.assert_called_once_with(123)
    job_manager.cleanup_file_transfer.assert_called_once_with()


@pytest.mark.parametrize("stop_error", [None, RuntimeError("cannot stop")])
def test_shutdown_marks_jobs_that_are_being_stopped(app, stop_error):
    """Mark a job before stopping it, and take the mark back if that fails."""
    job_id = str(uuid.uuid4())
    job = {
        "backend_job_id": 123,
        "compute_backend": "htcondorcern",
        "deleted": False,
        "obj": Mock(workflow_workspace="/workspace"),
    }
    markers_when_stopping = []

    def stop(backend_job_id):
        markers_when_stopping.append((job["stopping"], job["deleted"]))
        if stop_error:
            raise stop_error

    with (
        patch.dict(JOB_DB, {job_id: job}, clear=True),
        patch.dict(
            "reana_job_controller.config.COMPUTE_BACKENDS",
            {"htcondorcern": lambda: Mock(stop=stop)},
            clear=True,
        ),
        patch(
            "reana_job_controller.rest.retrieve_all_jobs",
            return_value=[{job_id: {"status": "running"}}],
        ),
        patch("reana_job_controller.rest.store_job_logs"),
        patch("reana_job_controller.rest.update_job_status"),
        patch("reana_job_controller.rest.job_creation_condition.disable_creation"),
        app.test_client() as client,
    ):
        response = client.get(url_for("jobs.shutdown"))

    assert response.status_code == (500 if stop_error else 200)
    assert markers_when_stopping == [(True, False)]
    assert job["stopping"] is job["deleted"] is (stop_error is None)


@pytest.mark.parametrize("stop_error", [None, Exception("Access denied")])
def test_shutdown_cancels_slurm_jobs(app, stop_error):
    """Cancel Slurm jobs, and do not call them stopped if that fails."""
    job_id = str(uuid.uuid4())
    job = {
        "backend_job_id": "738157",
        "compute_backend": "slurmcern",
        "deleted": False,
        "obj": Mock(workflow_workspace="/workspace"),
    }
    with (
        patch.dict(JOB_DB, {job_id: job}, clear=True),
        patch.dict(
            "reana_job_controller.config.COMPUTE_BACKENDS",
            {"slurmcern": lambda: SlurmJobManagerCERN},
            clear=True,
        ),
        patch(
            "reana_job_controller.rest.retrieve_all_jobs",
            return_value=[{job_id: {"status": "running"}}],
        ),
        patch("reana_job_controller.slurmcern_job_manager.SSHClient") as ssh_client,
        patch("reana_job_controller.rest.store_job_logs"),
        patch("reana_job_controller.rest.update_job_status") as update_status,
        patch("reana_job_controller.rest.job_creation_condition.disable_creation"),
        app.test_client() as client,
    ):
        exec_command = ssh_client.return_value.exec_command
        exec_command.side_effect = stop_error
        response = client.get(url_for("jobs.shutdown"))

    exec_command.assert_called_once_with("scancel 738157")
    if stop_error:
        assert response.status_code == 500
        update_status.assert_not_called()
    else:
        assert response.status_code == 200
        update_status.assert_called_once_with(job_id, "stopped")


def _post_job(app, job_spec, backend):
    """Post ``job_spec`` to a test backend, stopping before job execution."""
    job_spec["compute_backend"] = "test"
    job_spec["cmd"] = serialise_job_command("ls")
    with (
        patch.dict(
            app.config,
            {
                "REANA_VETTED_CONTAINER_IMAGES": {"enabled": False, "allowlist": []},
                "SUPPORTED_COMPUTE_BACKENDS": ["test"],
                "COMPUTE_BACKENDS": {"test": lambda: backend},
            },
        ),
        patch("reana_job_controller.rest.get_cached_user_secrets", return_value={}),
        patch(
            "reana_job_controller.rest.job_creation_condition.start_creation",
            return_value=False,
        ),
        app.test_client() as client,
    ):
        return client.post(
            url_for("jobs.create_job"),
            content_type="application/json",
            data=json.dumps(job_spec),
        )


@pytest.mark.parametrize(
    "request_values, unset_variables, message",
    [
        (
            {"workflow_uuid": "other_workflow"},
            (),
            "The job does not belong to the current workflow.",
        ),
        (
            {"workflow_workspace": "other_workspace"},
            (),
            "The job workspace is not the workspace of the current workflow.",
        ),
        (
            {"workflow_workspace": "workflow_workspace/../other_workspace"},
            (),
            "The job workspace is not the workspace of the current workflow.",
        ),
        (
            {},
            ("REANA_WORKFLOW_UUID",),
            "The job controller does not know the current workflow.",
        ),
        (
            {},
            ("REANA_WORKFLOW_WORKSPACE",),
            "The job controller does not know the current workflow.",
        ),
    ],
)
@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_refuses_jobs_of_other_workflows(
    app, job_spec, monkeypatch, request_values, unset_variables, message
):
    """Refuse jobs that do not belong to the current workflow."""
    job_spec.update(request_values)
    for name in unset_variables:
        monkeypatch.delenv(name)
    backend = Mock()

    response = _post_job(app, job_spec, backend)

    assert response.status_code == 403
    assert response.json == {"message": message}
    backend.assert_not_called()


@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_uses_current_workspace(app, job_spec):
    """Give the backend the workspace of the current workflow."""
    job_spec["workflow_workspace"] = "workflow_workspace/"
    backend = Mock()

    _post_job(app, job_spec, backend)

    backend.assert_called_once()
    assert backend.call_args.kwargs["workflow_workspace"] == "workflow_workspace"


@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_refuses_other_workflows_before_logging(app, job_spec):
    """Refuse jobs of other workflows before writing errors to workflow logs."""
    job_spec["workflow_uuid"] = "other_workflow"
    job_spec["compute_backend"] = "unsupported"
    job_spec["cmd"] = serialise_job_command("ls")
    with (
        patch.dict(
            app.config,
            {
                "REANA_VETTED_CONTAINER_IMAGES": {"enabled": False, "allowlist": []},
                "SUPPORTED_COMPUTE_BACKENDS": ["test"],
            },
        ),
        patch("reana_job_controller.rest.update_workflow_logs") as update_workflow_logs,
        app.test_client() as client,
    ):
        response = client.post(
            url_for("jobs.create_job"),
            content_type="application/json",
            data=json.dumps(job_spec),
        )

    assert response.status_code == 403
    update_workflow_logs.assert_not_called()


@pytest.mark.parametrize(
    "cache_enabled, workspace, unset_variables, checked",
    [
        (False, "workflow_workspace", (), False),
        (True, "other_workspace", (), False),
        (True, None, (), False),
        (True, "workflow_workspace", ("REANA_WORKFLOW_UUID",), False),
        (True, "workflow_workspace", ("REANA_WORKFLOW_WORKSPACE",), False),
        (True, "workflow_workspace/", (), True),
    ],
)
def test_job_cache_looks_only_in_current_workspace(
    app, monkeypatch, cache_enabled, workspace, unset_variables, checked
):
    """Check the job cache only when enabled, and only in the current workspace."""
    for name in unset_variables:
        monkeypatch.delenv(name)
    query_string = {
        # Refused checks answer before parsing the job specification.
        "job_spec": json.dumps({}) if checked else "{",
        "workflow_json": json.dumps({}),
    }
    if workspace is not None:
        query_string["workflow_workspace"] = workspace
    with (
        patch("reana_job_controller.rest.config.CACHE_ENABLED", cache_enabled),
        patch(
            "reana_job_controller.rest.job_is_cached", return_value=None
        ) as job_is_cached,
        app.test_client() as client,
    ):
        response = client.get(
            url_for("jobs.check_if_cached"), query_string=query_string
        )

    assert response.status_code == 200
    assert response.json == {"cached": False, "result_path": None}
    if checked:
        job_is_cached.assert_called_once_with({}, {}, "workflow_workspace")
    else:
        job_is_cached.assert_not_called()


@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_unsupported_backend(app, job_spec):
    """Test create job with unsupported backend."""
    fake_backend = "unsupported"
    expected_msg = "Job submission failed. Backend {} is not supported.".format(
        fake_backend
    )
    job_spec["compute_backend"] = fake_backend
    job_spec["cmd"] = serialise_job_command("ls")
    with app.test_client() as client:
        res = client.post(
            url_for("jobs.create_job"),
            content_type="application/json",
            data=json.dumps(job_spec),
        )
        assert res.json == {"job": expected_msg}
        assert res.status_code == 500


@pytest.mark.parametrize(
    "image",
    [
        REANA_DEFAULT_SNAKEMAKE_ENV_IMAGE,
        "docker.io/library/ubuntu:24.04",
        "",
    ],
)
@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_rejects_unvetted_images(app, job_spec, image):
    """Test that job submission rejects images outside the allowlist."""
    job_spec["docker_img"] = image
    job_spec["cmd"] = serialise_job_command("ls")
    app.config["REANA_VETTED_CONTAINER_IMAGES"] = {
        "enabled": True,
        "allowlist": [],
    }

    with app.test_client() as client:
        response = client.post(
            url_for("jobs.create_job"),
            content_type="application/json",
            data=json.dumps(job_spec),
        )

    assert response.status_code == 403
    assert response.json == {"message": f"Image not allowed: {image}"}


@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_refuses_values_the_backend_cannot_submit(
    app, job_spec, monkeypatch
):
    """Values that a backend cannot submit as given must give HTTP 400."""
    job_spec["compute_backend"] = "test"
    job_spec["cmd"] = serialise_job_command("ls")
    job = Mock()
    job.execute.side_effect = ComputingBackendSubmissionValueError(
        "HTCondor submit command 'description' contains a value that cannot be "
        "submitted literally, such as '$$'"
    )
    monkeypatch.setitem(
        app.config,
        "REANA_VETTED_CONTAINER_IMAGES",
        {"enabled": False, "allowlist": []},
    )
    monkeypatch.setitem(app.config, "SUPPORTED_COMPUTE_BACKENDS", ["test"])
    monkeypatch.setitem(
        app.config, "COMPUTE_BACKENDS", {"test": lambda: Mock(return_value=job)}
    )

    with (
        patch(
            "reana_job_controller.rest.get_cached_user_secrets",
            return_value={},
        ),
        patch(
            "reana_job_controller.rest.job_creation_condition.start_creation",
            return_value=True,
        ),
        patch("reana_job_controller.rest.job_creation_condition.stop_creation"),
        app.test_client() as client,
    ):
        response = client.post(
            url_for("jobs.create_job"),
            content_type="application/json",
            data=json.dumps(job_spec),
        )

    assert response.status_code == 400
    assert "'description'" in response.json["message"]


@pytest.mark.parametrize(
    "vetting_config",
    [
        {"enabled": False, "allowlist": []},
        {
            "enabled": True,
            "allowlist": ["docker.io/library/ubuntu:24.04"],
        },
    ],
)
@patch("reana_job_controller.schemas.REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT", "10")
@patch(
    "reana_job_controller.schemas.REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT", "20"
)
def test_create_job_allows_vetted_images(app, job_spec, monkeypatch, vetting_config):
    """Test that allowed images pass vetting and reach job creation."""
    job_spec["compute_backend"] = "test"
    job_spec["docker_img"] = "docker.io/library/ubuntu:24.04"
    job_spec["cmd"] = serialise_job_command("ls")
    app.config["REANA_VETTED_CONTAINER_IMAGES"] = vetting_config
    monkeypatch.setitem(app.config, "SUPPORTED_COMPUTE_BACKENDS", ["test"])
    monkeypatch.setitem(app.config, "COMPUTE_BACKENDS", {"test": lambda: Mock})

    with (
        patch(
            "reana_job_controller.rest.get_cached_user_secrets",
            return_value={},
        ),
        patch(
            "reana_job_controller.rest.job_creation_condition.start_creation",
            return_value=False,
        ),
        app.test_client() as client,
    ):
        response = client.post(
            url_for("jobs.create_job"),
            content_type="application/json",
            data=json.dumps(job_spec),
        )

    assert response.status_code == 400
    assert response.json == {"message": "Cannot create new jobs, shutting down"}


@pytest.fixture
def status_publisher():
    """Mock the publisher of workflow status events, with no status relayed yet."""
    from reana_job_controller import rest

    rest.workflow_status_relayed.clear()
    rest.final_workflow_status_relayed.clear()
    with patch("reana_job_controller.rest.WorkflowStatusPublisher") as publisher_class:
        yield publisher_class
    rest.workflow_status_relayed.clear()
    rest.final_workflow_status_relayed.clear()


def _post_workflow_status(app, body):
    """Post a workflow status event to the job controller."""
    with app.test_client() as client:
        return client.post(
            url_for("jobs.publish_workflow_status"),
            data=body if isinstance(body, str) else json.dumps(body),
            content_type="application/json",
        )


@pytest.mark.parametrize(
    "logs, message, published_logs",
    [
        ("done", {"progress": {"total": {"total": 1, "job_ids": []}}}, "done"),
        (None, "Job submission failed for step: error", ""),
    ],
)
def test_publish_workflow_status(app, status_publisher, logs, message, published_logs):
    """Publish a status event of the current workflow to the message broker."""
    response = _post_workflow_status(
        app,
        {
            "workflow_uuid": "workflow_uuid",
            "status": 3,
            "logs": logs,
            "message": message,
        },
    )

    assert response.status_code == 200
    assert "connection" in status_publisher.call_args.kwargs
    assert status_publisher.call_args.kwargs["max_retries"] == 0
    publisher = status_publisher.return_value
    publisher.publish_workflow_status.assert_called_once_with(
        "workflow_uuid", 3, logs=published_logs, message=message
    )
    publisher.close.assert_called_once_with()


@pytest.mark.parametrize(
    "body",
    [
        "not JSON",
        [],
        {"status": 1},
        {"workflow_uuid": None, "status": 1},
        {"workflow_uuid": "workflow_uuid"},
        {"workflow_uuid": "workflow_uuid", "status": "2"},
        {"workflow_uuid": "workflow_uuid", "status": True},
        {"workflow_uuid": "workflow_uuid", "status": 99},
        {"workflow_uuid": "workflow_uuid", "status": []},
        {"workflow_uuid": "workflow_uuid", "status": {}},
        {"workflow_uuid": "workflow_uuid", "status": 1, "logs": 0},
        {"workflow_uuid": "workflow_uuid", "status": 1, "logs": False},
        {"workflow_uuid": "workflow_uuid", "status": 1, "logs": []},
        {"workflow_uuid": "workflow_uuid", "status": 1, "message": []},
    ],
)
def test_publish_workflow_status_refuses_malformed_events(app, status_publisher, body):
    """Refuse status events that are not well formed."""
    response = _post_workflow_status(app, body)
    assert response.status_code == 400
    status_publisher.assert_not_called()


def test_publish_workflow_status_of_another_workflow(
    app, status_publisher, monkeypatch
):
    """Refuse status events of other workflows, or with no current workflow."""
    event = {"workflow_uuid": "another_workflow_uuid", "status": 3}
    assert _post_workflow_status(app, event).status_code == 403

    monkeypatch.delenv("REANA_WORKFLOW_UUID")
    event["workflow_uuid"] = "workflow_uuid"
    assert _post_workflow_status(app, event).status_code == 403
    status_publisher.assert_not_called()


@pytest.mark.parametrize("failing", ["create", "publish"])
def test_publish_workflow_status_reports_broker_errors(app, status_publisher, failing):
    """Report status events that could not be published to the message broker."""
    if failing == "create":
        status_publisher.side_effect = OSError("no broker connection")
    else:
        publisher = status_publisher.return_value
        publisher.publish_workflow_status.side_effect = OSError("broker unavailable")
    response = _post_workflow_status(
        app, {"workflow_uuid": "workflow_uuid", "status": 1}
    )
    assert response.status_code == 503


def test_publish_workflow_status_despite_close_errors(app, status_publisher):
    """Report a published status event even if closing the connection fails."""
    status_publisher.return_value.close.side_effect = OSError("already closed")
    response = _post_workflow_status(
        app, {"workflow_uuid": "workflow_uuid", "status": 1}
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    "statuses, waits",
    [([], False), ([1], True), ([1, 3], True)],
)
def test_shutdown_waits_for_final_workflow_status(
    app, status_publisher, monkeypatch, statuses, waits
):
    """Keep serving at shutdown until the relayed workflow status is final."""
    from reana_job_controller import rest

    for status in statuses:
        event = {"workflow_uuid": "workflow_uuid", "status": status}
        assert _post_workflow_status(app, event).status_code == 200
    monkeypatch.setattr(rest.config, "WORKFLOW_STATUS_SHUTDOWN_WAIT", 7)
    with (
        patch.object(rest.final_workflow_status_relayed, "wait") as wait,
        patch("reana_job_controller.rest.retrieve_all_jobs", return_value=[]),
    ):
        with app.test_client() as client:
            assert client.get(url_for("jobs.shutdown")).status_code == 200
    if waits:
        wait.assert_called_once_with(timeout=7)
    else:
        wait.assert_not_called()
    assert rest.final_workflow_status_relayed.is_set() == (3 in statuses)


def test_publish_workflow_status_after_shutdown(app, status_publisher):
    """Relay the final workflow status while the job controller shuts down."""
    with patch("reana_job_controller.rest.retrieve_all_jobs", return_value=[]):
        with app.test_client() as client:
            assert client.get(url_for("jobs.shutdown")).status_code == 200
    response = _post_workflow_status(
        app, {"workflow_uuid": "workflow_uuid", "status": 3}
    )
    assert response.status_code == 200


def test_publish_workflow_status_connects_to_the_broker_once(app):
    """Answer at once when the message broker refuses connections."""
    from kombu.transport import pyamqp
    from reana_commons.publisher import BasePublisher

    if "max_retries" not in inspect.signature(BasePublisher.__init__).parameters:
        pytest.skip("reana-commons does not let publishers set their retries")
    with (
        patch.object(
            pyamqp.Transport,
            "establish_connection",
            side_effect=ConnectionRefusedError("refused"),
        ) as establish_connection,
        patch("kombu.utils.functional.sleep") as sleep,
    ):
        response = _post_workflow_status(
            app, {"workflow_uuid": "workflow_uuid", "status": 1}
        )
    assert response.status_code == 503
    assert establish_connection.call_count == 1
    sleep.assert_not_called()
