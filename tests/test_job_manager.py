# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""REANA-Job-Controller Job Manager tests."""

import base64
import json
import os
import shlex
import stat
import subprocess
import uuid
from types import SimpleNamespace

import mock
import pytest
from reana_commons.config import (
    KRB5_INIT_CONTAINER_NAME,
    KRB5_RENEW_CONTAINER_NAME,
    WORKFLOW_RUNTIME_USER_GID,
    WORKFLOW_RUNTIME_USER_UID,
)
from reana_db.models import Job, JobStatus
from reana_commons.errors import (
    REANAWorkspaceError,
    REANAKubernetesCPULimitExceeded,
    REANAKubernetesWrongCPUFormat,
    REANAKubernetesMemoryLimitExceeded,
    REANAKubernetesUIDBelowMinimum,
    REANAKubernetesWrongMemoryFormat,
)
from reana_job_controller.job_manager import JobManager
from reana_job_controller.kubernetes_job_manager import (
    KubernetesJobManager,
    _get_compatible_kerberos_k8s_config,
)
from reana_job_controller.slurmcern_job_manager import (
    UPLOAD_PREFIX,
    SlurmJobManagerCERN,
)


def _build_user_secret(value, secret_type):
    """Build a mock Kubernetes user secret entry."""
    return {
        "value": base64.b64encode(value.encode()).decode(),
        "type": secret_type,
    }


def test_job_manager_reserves_job_uuid_during_initialisation():
    """Make the REANA job UUID available before backend submission."""
    job_manager = JobManager()

    assert str(uuid.UUID(job_manager.job_id)) == job_manager.job_id


@pytest.mark.parametrize("kerberos", [False, True])
def test_execute_kubernetes_job(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    kerberos_user_secrets,
    corev1_api_client_with_user_secrets,
    monkeypatch,
    kerberos,
):
    """Test execution of Kubernetes job."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    env_var_key = "key"
    env_var_value = "value"
    expected_env_var = {env_var_key: env_var_value}
    expected_image = "docker.io/library/busybox"
    expected_command = "ls"
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.REANA_USER_ID", str(user0.id_)
    )
    job_manager = KubernetesJobManager(
        docker_img=expected_image,
        cmd=expected_command,
        env_vars=expected_env_var,
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
        kerberos=kerberos,
    )

    with mock.patch(
        "reana_job_controller.kubernetes_job_manager." "current_k8s_batchv1_api_client"
    ) as kubernetes_client:
        with mock.patch(
            "reana_commons.k8s.secrets." "current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(kerberos_user_secrets),
        ):
            kubernetes_job_id = job_manager.execute()
            created_job = (
                session.query(Job)
                .filter_by(backend_job_id=kubernetes_job_id)
                .one_or_none()
            )
            assert created_job
            assert created_job.docker_img == expected_image
            assert created_job.cmd == json.dumps(expected_command)
            assert json.dumps(expected_env_var) in created_job.env_vars
            assert created_job.status == JobStatus.created
            kubernetes_client.create_namespaced_job.assert_called_once()
            body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
            init_containers = body["spec"]["template"]["spec"]["initContainers"]
            containers = body["spec"]["template"]["spec"]["containers"]
            env_vars = containers[0]["env"]
            image = containers[0]["image"]
            command = containers[0]["args"]
            container_security_context = containers[0]["securityContext"]
            security_context = body["spec"]["template"]["spec"]["securityContext"]
            expected_labels = {
                "reana.io/workflow-uuid": str(workflow_uuid),
                "reana.io/user-uuid": str(user0.id_),
                "reana.io/job-uuid": str(created_job.id_),
                "reana.io/runtime": "job",
                "app.kubernetes.io/instance": "reana",
            }
            assert body["metadata"]["labels"] == expected_labels
            assert body["spec"]["template"]["metadata"]["labels"] == expected_labels
            assert {"name": env_var_key, "value": env_var_value} in env_vars
            assert image == expected_image
            assert security_context.run_as_user == int(WORKFLOW_RUNTIME_USER_UID)
            assert security_context.run_as_group == int(WORKFLOW_RUNTIME_USER_GID)
            assert container_security_context["runAsNonRoot"] is True
            assert container_security_context["allowPrivilegeEscalation"] is False
            assert container_security_context["capabilities"] == {"drop": ["ALL"]}
            assert container_security_context["seccompProfile"] == {
                "type": "RuntimeDefault"
            }
            if kerberos:
                assert len(containers) == 2  # main job + sidecar
                assert len(init_containers) == 1
                assert init_containers[0]["name"] == KRB5_INIT_CONTAINER_NAME
                assert init_containers[0]["securityContext"] == {
                    "runAsGroup": int(WORKFLOW_RUNTIME_USER_GID),
                    "runAsUser": int(WORKFLOW_RUNTIME_USER_UID),
                    "runAsNonRoot": True,
                    "allowPrivilegeEscalation": False,
                    "capabilities": {"drop": ["ALL"]},
                    "seccompProfile": {"type": "RuntimeDefault"},
                }
                assert len(env_vars) == 7  # KRB5CCNAME is added
                assert command[0].startswith("trap ")
                assert command[0].endswith(f"; umask 0002; {expected_command}")
                assert "kinit -R" in containers[1]["args"][0]
                assert containers[1]["name"] == KRB5_RENEW_CONTAINER_NAME
                assert containers[1]["securityContext"] == {
                    "runAsGroup": int(WORKFLOW_RUNTIME_USER_GID),
                    "runAsUser": int(WORKFLOW_RUNTIME_USER_UID),
                    "runAsNonRoot": True,
                    "allowPrivilegeEscalation": False,
                    "capabilities": {"drop": ["ALL"]},
                    "seccompProfile": {"type": "RuntimeDefault"},
                }
            else:
                assert len(containers) == 1
                assert len(init_containers) == 0
                # custom env + REANA_WORKSPACE + REANA_WORKFLOW_UUID + DASK_SCHEDULER_URI + two secrets
                assert len(env_vars) == 6
                assert command == [f"umask 0002; {expected_command}"]


def test_execute_kubernetes_job_with_kueue_keeps_runtime_labels(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    kerberos_user_secrets,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Put the Kueue queue next to the runtime labels on the Job only."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.KUEUE_ENABLED", True
    )
    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.REANA_USER_ID", str(user0.id_)
    )
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        workflow_uuid=workflow_uuid,
        workflow_workspace=next(sample_workflow_workspace(str(workflow_uuid))),
    )

    with (
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "current_k8s_batchv1_api_client"
        ) as kubernetes_client,
        mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(kerberos_user_secrets),
        ),
    ):
        job_manager.execute()

    body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
    pod_labels = body["spec"]["template"]["metadata"]["labels"]
    assert body["metadata"]["labels"] == {
        **pod_labels,
        "kueue.x-k8s.io/queue-name": "local-queue-job",
    }
    assert pod_labels["reana.io/job-uuid"] == job_manager.job_id
    assert "kueue.x-k8s.io/queue-name" not in pod_labels


def test_slurm_pull_image_reuses_existing_container():
    """Test Slurm Docker image pulls populate the shared SIF cache idempotently."""
    job_manager = SlurmJobManagerCERN(
        docker_img="docker.io/reanahub/reana-env-root6:6.18.04",
        cmd="root --version",
    )
    job_manager.slurm_connection = mock.MagicMock()
    job_manager.slurm_home_path = "/slurmhome/johndoe"
    stem = (
        "reana-env-root6_6.18.04-"
        "e589c4b1fa0f663994116d5a25c69d1a1bacab92f1764dfd82a8c5cfe8a37ada"
    )

    job_manager._pull_image()

    job_manager.slurm_connection.exec_command.assert_called_once_with(
        "mkdir -p /slurmhome/johndoe/.reana/sif-cache && "
        "cd /slurmhome/johndoe/.reana/sif-cache && "
        f"flock .{stem}.lock "
        f"sh -c 'test -f {stem}.sif || "
        f"(rm -f .{stem}.part.sif && "
        f"singularity pull .{stem}.part.sif "
        "docker://docker.io/reanahub/reana-env-root6:6.18.04 && "
        f"mv .{stem}.part.sif {stem}.sif)'"
    )


def test_slurm_container_image_uses_shared_cache_path():
    """Test Slurm jobs execute images from the shared SIF cache."""
    job_manager = SlurmJobManagerCERN(
        docker_img="docker.io/reanahub/reana-env-root6:6.18.04",
        cmd="root --version",
    )
    job_manager.slurm_home_path = "/slurmhome/johndoe"

    assert job_manager._get_container() == (
        "/slurmhome/johndoe/.reana/sif-cache/"
        "reana-env-root6_6.18.04-"
        "e589c4b1fa0f663994116d5a25c69d1a1bacab92f1764dfd82a8c5cfe8a37ada.sif"
    )


@pytest.mark.parametrize(
    "job_request, expected_time",
    [
        ({"slurm_time": "2:00:00"}, "2:00:00"),
        ({"slurm_time": "0"}, "0"),
        ({"slurm_time": ""}, "45"),
        ({}, "45"),
    ],
)
def test_slurm_job_uses_requested_time(job_request, expected_time, monkeypatch):
    """Test Slurm jobs use the requested time, or the default of the site."""
    monkeypatch.setattr(
        "reana_job_controller.slurmcern_job_manager.SLURM_JOB_TIMELIMIT", "45"
    )
    job_manager = SlurmJobManagerCERN(
        docker_img="docker.io/reanahub/reana-env-root6:6.18.04",
        cmd="root --version",
        **job_request,
    )
    job_manager.slurm_home_path = "/slurmhome/johndoe"

    assert f"#SBATCH --time {expected_time} \n" in job_manager._get_job_script()


@pytest.fixture
def submit_slurm_job(monkeypatch):
    """Submit Slurm jobs, returning the shell commands run on the head node."""
    connection = mock.MagicMock()
    connection.exec_command.return_value = "42\n"
    module = "reana_job_controller.slurmcern_job_manager."
    monkeypatch.setattr(module + "_get_slurm_connection", lambda: connection)
    monkeypatch.setattr(module + "initialize_krb5_token", mock.Mock())
    monkeypatch.setattr(SlurmJobManagerCERN, "_transfer_inputs", mock.Mock())
    monkeypatch.setattr(SlurmJobManagerCERN, "SLURM_WORKSAPCE_PATH", "/slurm/ws")
    monkeypatch.setattr(SlurmJobManagerCERN, "REANA_WORKSPACE_PATH", "/reana/ws")
    monkeypatch.setattr(SlurmJobManagerCERN, "create_job_in_db", mock.Mock())
    monkeypatch.setattr(SlurmJobManagerCERN, "cache_job", mock.Mock())

    def submit(cmd="true", job_name="fit", **kwargs):
        connection.exec_command.reset_mock()
        manager = SlurmJobManagerCERN(
            docker_img="/cvmfs/image.sif", cmd=cmd, job_name=job_name, **kwargs
        )
        assert manager.execute() == "42"
        return connection.exec_command.call_args_list

    return submit


def test_slurm_job_sets_environment_variables(submit_slurm_job):
    """Set REANA_WORKSPACE and other job variables inside the container."""
    calls = submit_slurm_job(
        cmd='printf "%s|%s|%s" "$REANA_WORKSPACE" "$REANA_WORKFLOW_UUID" "$LABEL"',
        env_vars={"LABEL": "it's $HOME `id`"},
        workflow_uuid="uuid",
        workflow_workspace="/reana/ws",
    )

    job_script = calls[-1].kwargs["stdin_data"]
    srun_line = next(
        line for line in job_script.splitlines() if line.startswith("srun ")
    )
    container_command = shlex.split(srun_line)[-1]
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in ("REANA_WORKSPACE", "REANA_WORKFLOW_UUID", "LABEL")
    }
    result = subprocess.run(
        ["bash", "-c", container_command],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "/reana/ws|uuid|it's $HOME `id`"


@pytest.mark.parametrize(
    "job_name",
    ["fit", "process (sample=A, fileno=22)", 'it\'s $HOME `id` "x" #1', "", None],
)
def test_slurm_job_name_is_one_option(submit_slurm_job, job_name):
    """Test Slurm accepts job names with spaces, as of Snakemake wildcards."""
    calls = submit_slurm_job(job_name=job_name)

    sbatch_arguments = shlex.split(calls[-1].args[0].split(" && ")[1])
    assert sbatch_arguments[:2] == ["sbatch", "--parsable"]
    assert sbatch_arguments[2] == "--job-name=" + (job_name or "")
    assert not any("#SBATCH --job-name" in str(call) for call in calls)


def test_slurm_jobs_do_not_share_their_commands(submit_slurm_job, tmp_path):
    """Test queued Slurm jobs run their own commands, not those of later jobs."""
    for name, script in (("srun", 'exec "$@"'), ("singularity", 'shift 4; exec "$@"')):
        program = tmp_path / name
        program.write_text(f"#!/bin/bash\n{script}\n")
        program.chmod(0o755)
    submissions = [
        submit_slurm_job(cmd=f'echo "it\'s job" $((40 + {number})); exit {number}')
        for number in (1, 2)
    ]

    for number, calls in enumerate(submissions, start=1):
        # The script is only sent to Slurm, and not stored in the workspace.
        (call,) = calls
        assert call.args[0] == "cd /slurm/ws && sbatch --parsable --job-name=fit"
        job = subprocess.run(
            ["bash"],
            input=call.kwargs["stdin_data"],
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
        )
        assert (job.stdout, job.returncode) == (f"it's job {40 + number}\n", number)


def test_slurm_image_cache_names_do_not_clash():
    """Test that ambiguous image references map to distinct cache entries."""
    stems = set()
    for docker_img in ("docker.io/foo/bar_baz:1", "docker.io/foo_bar/baz:1"):
        job_manager = SlurmJobManagerCERN(docker_img=docker_img, cmd="true")
        stems.add(job_manager._get_image_file_stem())

    assert len(stems) == 2


def test_execute_kubernetes_job_with_voms_proxy_init_container(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Test that the VOMS init container is PSA-restricted."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    voms_user_secrets = {
        "VOMSPROXY_FILE": _build_user_secret("proxy.pem", "env"),
        "proxy.pem": _build_user_secret("proxy data", "file"),
    }
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
        voms_proxy=True,
    )

    with mock.patch(
        "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
    ) as kubernetes_client:
        with mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(voms_user_secrets),
        ):
            job_manager.execute()
            body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
            init_container = body["spec"]["template"]["spec"]["initContainers"][0]

            assert init_container["name"] == app.config["VOMSPROXY_CONTAINER_NAME"]
            assert init_container["securityContext"] == {
                "runAsUser": int(WORKFLOW_RUNTIME_USER_UID),
                "runAsGroup": int(WORKFLOW_RUNTIME_USER_GID),
                "runAsNonRoot": True,
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
                "seccompProfile": {"type": "RuntimeDefault"},
            }


def test_execute_kubernetes_job_with_rucio_init_container(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Test that the Rucio init container is PSA-restricted."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    rucio_user_secrets = {
        "VONAME": _build_user_secret("atlas", "env"),
        "RUCIO_USERNAME": _build_user_secret("johndoe", "env"),
    }
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
        rucio=True,
    )

    with mock.patch(
        "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
    ) as kubernetes_client:
        with mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(rucio_user_secrets),
        ):
            job_manager.execute()
            body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
            init_container = body["spec"]["template"]["spec"]["initContainers"][0]

            assert init_container["name"] == app.config["RUCIO_CONTAINER_NAME"]
            assert init_container["securityContext"] == {
                "runAsUser": int(WORKFLOW_RUNTIME_USER_UID),
                "runAsGroup": int(WORKFLOW_RUNTIME_USER_GID),
                "runAsNonRoot": True,
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
                "seccompProfile": {"type": "RuntimeDefault"},
            }


def test_execute_kubernetes_job_keeps_minimal_container_security_context_when_disabled(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    empty_user_secrets,
    user0,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Test that disabled security contexts still keep no-new-privileges on jobs."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.K8S_USE_SECURITY_CONTEXT",
        False,
    )
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
    )

    with mock.patch(
        "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
    ) as kubernetes_client:
        with mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(empty_user_secrets),
        ):
            job_manager.execute()
            body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
            job_spec = body["spec"]["template"]["spec"]

            assert "securityContext" not in job_spec
            assert job_spec["containers"][0]["securityContext"] == {
                "allowPrivilegeEscalation": False
            }


def test_get_compatible_kerberos_k8s_config_supports_old_commons_api(monkeypatch):
    """Retry Kerberos config calls without the new optional kwarg when needed."""
    calls = []

    def old_get_kerberos_k8s_config(secrets, kubernetes_uid):
        calls.append((secrets, kubernetes_uid))
        return "kerberos-config"

    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.get_kerberos_k8s_config",
        old_get_kerberos_k8s_config,
    )

    kerberos_config = _get_compatible_kerberos_k8s_config("secrets", 1000)

    assert kerberos_config == "kerberos-config"
    assert calls == [("secrets", 1000)]


def test_get_compatible_kerberos_k8s_config_backfills_partial_security_context(
    monkeypatch,
):
    """Backfill missing PSA fields from released commons Kerberos specs."""

    def partially_hardened_get_kerberos_k8s_config(
        secrets, kubernetes_uid, use_security_context=True
    ):
        return SimpleNamespace(
            init_container={
                "securityContext": {
                    "runAsUser": int(kubernetes_uid),
                    "runAsNonRoot": True,
                }
            },
            renew_container={
                "securityContext": {
                    "runAsUser": int(kubernetes_uid),
                    "runAsNonRoot": True,
                }
            },
        )

    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.get_kerberos_k8s_config",
        partially_hardened_get_kerberos_k8s_config,
    )

    kerberos_config = _get_compatible_kerberos_k8s_config("secrets", 1000)

    expected_security_context = {
        "runAsGroup": int(WORKFLOW_RUNTIME_USER_GID),
        "runAsUser": int(WORKFLOW_RUNTIME_USER_UID),
        "runAsNonRoot": True,
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert (
        kerberos_config.init_container["securityContext"] == expected_security_context
    )
    assert (
        kerberos_config.renew_container["securityContext"] == expected_security_context
    )


def test_stop_kubernetes_job(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    empty_user_secrets,
    user0,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Test stop of Kubernetes job."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    expected_env_var_name = "env_var"
    expected_env_var_value = "value"
    expected_image = "docker.io/library/busybox"
    expected_command = ["ls"]
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img=expected_image,
        cmd=expected_command,
        env_vars={expected_env_var_name: expected_env_var_value},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
    )
    with mock.patch(
        "reana_job_controller.kubernetes_job_manager." "current_k8s_batchv1_api_client"
    ) as kubernetes_client:
        with mock.patch(
            "reana_commons.k8s.secrets." "current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(empty_user_secrets),
        ):
            kubernetes_job_id = job_manager.execute()
            kubernetes_client.create_namespaced_job.assert_called_once()
            job_manager.stop(kubernetes_job_id)
            kubernetes_client.delete_namespaced_job.assert_called_once()


@mock.patch("reana_job_controller.job_manager.CACHE_ENABLED", True)
def test_execution_hooks():
    """Test hook execution order."""

    class TestJobManger(JobManager):
        @JobManager.execution_hook
        def execute(self):
            self.order_list.append(2)
            job_id = str(uuid.uuid4())
            return job_id

        def before_execution(self):
            self.order_list = []
            self.order_list.append(1)

        def create_job_in_db(self, job_id):
            self.order_list.append(3)

        def cache_job(self):
            self.order_list.append(4)

    job_manager = TestJobManger("docker.io/library/busybox", "ls", {})
    job_manager.execute()
    assert job_manager.order_list == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "k8s_phase,k8s_container_state,k8s_logs,pod_logs",
    [
        ("Pending", "ErrImagePull", "pull access denied", None),
        ("Pending", "InvalidImageName", "couldn't parse image", None),
        ("Succeeded", "Completed", None, "job finished"),
        ("Failed", "Error", None, "job failed"),
    ],
)
def test_kubernetes_get_job_logs(
    k8s_phase, k8s_container_state, k8s_logs, pod_logs, app, kubernetes_job_pod
):
    """Test retrieval of job logs."""
    k8s_corev1_api_client = mock.MagicMock()
    k8s_corev1_api_client.read_namespaced_pod_log = lambda **kwargs: (
        mock.MagicMock(data=pod_logs.encode("utf-8")) if pod_logs else None
    )
    with mock.patch(
        "reana_job_controller.kubernetes_job_manager.current_k8s_corev1_api_client",
        k8s_corev1_api_client,
    ):
        job_pod = kubernetes_job_pod(k8s_phase, k8s_container_state)
        assert (k8s_logs or pod_logs) in KubernetesJobManager.get_logs(
            job_pod.metadata.labels["job-name"], job_pod=job_pod
        )


def test_kubernetes_get_job_logs_preserves_newlines(app, kubernetes_job_pod):
    """Raw pod log bytes are decoded to str with real newlines preserved.

    Guards against kubernetes 36.x's str-deserialiser regression that
    turns ``bytes`` payloads into ``"b'...'"`` repr strings with literal
    backslash-n inside.
    """
    pod_logs_bytes = b"variables\n---------\n(a0,a1,mean)\n"
    k8s_corev1_api_client = mock.MagicMock()
    k8s_corev1_api_client.read_namespaced_pod_log = mock.MagicMock(
        return_value=mock.MagicMock(data=pod_logs_bytes)
    )
    with mock.patch(
        "reana_job_controller.kubernetes_job_manager.current_k8s_corev1_api_client",
        k8s_corev1_api_client,
    ):
        job_pod = kubernetes_job_pod("Succeeded", "Completed")
        logs = KubernetesJobManager.get_logs(
            job_pod.metadata.labels["job-name"], job_pod=job_pod
        )
        assert isinstance(logs, str)
        assert pod_logs_bytes.decode("utf-8") in logs
        assert "b'" not in logs
        assert "\\n" not in logs
        # Lock in the kubernetes 36.x workaround: the call MUST pass
        # ``_preload_content=False`` so we get raw bytes from urllib3
        # instead of the broken str-deserialiser output.
        assert k8s_corev1_api_client.read_namespaced_pod_log.called
        for call in k8s_corev1_api_client.read_namespaced_pod_log.call_args_list:
            assert call.kwargs.get("_preload_content") is False


@pytest.mark.parametrize(
    "cpu_request,max_cpu_request,should_raise,expected_value",
    [
        ("100m", "200m", False, "100m"),  # Valid request
        ("0.1", "0.2", False, "0.1"),  # Valid decimal format
        ("invalid", None, True, None),  # Invalid format
        ("300m", "200m", True, None),  # Exceeds limit
        (None, None, False, None),  # No request specified
    ],
)
def test_set_cpu_request(
    app, monkeypatch, cpu_request, max_cpu_request, should_raise, expected_value
):
    """Test CPU request validation and setting."""
    if max_cpu_request:

        monkeypatch.setattr(
            "reana_job_controller.kubernetes_job_manager.REANA_KUBERNETES_JOBS_MAX_USER_CPU_REQUEST",
            max_cpu_request,
        )

    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
    )

    if should_raise:
        with pytest.raises(
            (REANAKubernetesWrongCPUFormat, REANAKubernetesCPULimitExceeded)
        ):
            job_manager.set_cpu_request(cpu_request)
    else:
        job_manager.set_cpu_request(cpu_request)
        assert job_manager.kubernetes_cpu_request == expected_value


@pytest.mark.parametrize(
    "cpu_limit,max_cpu_limit,should_raise,expected_value",
    [
        ("100m", "200m", False, "100m"),  # Valid limit
        ("0.1", "0.2", False, "0.1"),  # Valid decimal format
        ("invalid", None, True, None),  # Invalid format
        ("300m", "200m", True, None),  # Exceeds limit
        (None, None, False, None),  # No limit specified
    ],
)
def test_set_cpu_limit(
    app, monkeypatch, cpu_limit, max_cpu_limit, should_raise, expected_value
):
    """Test CPU limit validation and setting."""
    if max_cpu_limit:

        monkeypatch.setattr(
            "reana_job_controller.kubernetes_job_manager.REANA_KUBERNETES_JOBS_MAX_USER_CPU_LIMIT",
            max_cpu_limit,
        )
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
    )

    if should_raise:
        with pytest.raises(
            (REANAKubernetesWrongCPUFormat, REANAKubernetesCPULimitExceeded)
        ):
            job_manager.set_cpu_limit(cpu_limit)
    else:
        job_manager.set_cpu_limit(cpu_limit)
        assert job_manager.kubernetes_cpu_limit == expected_value


@pytest.mark.parametrize(
    "memory_request,max_memory_request,should_raise,expected_value",
    [
        ("100Mi", "200Mi", False, "100Mi"),  # Valid request
        ("1Gi", "2Gi", False, "1Gi"),  # Valid gigabyte format
        ("invalid", None, True, None),  # Invalid format
        ("300Mi", "200Mi", True, None),  # Exceeds limit
        (None, None, False, None),  # No request specified
    ],
)
def test_set_memory_request(
    app, monkeypatch, memory_request, max_memory_request, should_raise, expected_value
):
    """Test memory request validation and setting."""
    if max_memory_request:

        monkeypatch.setattr(
            "reana_job_controller.kubernetes_job_manager.REANA_KUBERNETES_JOBS_MAX_USER_MEMORY_REQUEST",
            max_memory_request,
        )

    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
    )

    if should_raise:
        with pytest.raises(
            (REANAKubernetesWrongMemoryFormat, REANAKubernetesMemoryLimitExceeded)
        ):
            job_manager.set_memory_request(memory_request)
    else:
        job_manager.set_memory_request(memory_request)
        assert job_manager.kubernetes_memory_request == expected_value


@pytest.mark.parametrize(
    "memory_limit,max_memory_limit,should_raise,expected_value",
    [
        ("100Mi", "200Mi", False, "100Mi"),  # Valid limit
        ("1Gi", "2Gi", False, "1Gi"),  # Valid gigabyte format
        ("invalid", None, True, None),  # Invalid format
        ("300Mi", "200Mi", True, None),  # Exceeds limit
        (None, None, False, None),  # No limit specified
    ],
)
def test_set_memory_limit(
    app, monkeypatch, memory_limit, max_memory_limit, should_raise, expected_value
):
    """Test memory limit validation and setting."""
    if max_memory_limit:

        monkeypatch.setattr(
            "reana_job_controller.kubernetes_job_manager.REANA_KUBERNETES_JOBS_MAX_USER_MEMORY_LIMIT",
            max_memory_limit,
        )

    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
    )

    if should_raise:
        with pytest.raises(
            (REANAKubernetesWrongMemoryFormat, REANAKubernetesMemoryLimitExceeded)
        ):
            job_manager.set_memory_limit(memory_limit)
    else:
        job_manager.set_memory_limit(memory_limit)
        assert job_manager.kubernetes_memory_limit == expected_value


@pytest.mark.parametrize(
    "kubernetes_uid,min_user_uid,should_raise,expected_value",
    [
        (1500, 100, False, 1500),  # UID well above minimum accepted as-is.
        (100, 100, False, 100),  # UID equal to minimum accepted.
        (1000, 1000, False, 1000),  # Accepted under admin-raised minimum.
        (None, 100, False, int(WORKFLOW_RUNTIME_USER_UID)),  # No UID: default.
        (50, 100, True, None),  # Below default minimum: refused.
        (500, 1000, True, None),  # Below admin-raised minimum: refused.
        (1100, 1200, True, None),  # Below admin-raised minimum: refused.
        (0, 100, True, None),  # Root refused.
    ],
)
def test_set_user_id(
    app, monkeypatch, kubernetes_uid, min_user_uid, should_raise, expected_value
):
    """Test that the configurable UID minimum is honoured."""
    monkeypatch.setattr(
        "reana_job_controller.kubernetes_job_manager.REANA_KUBERNETES_JOBS_MIN_USER_UID",
        min_user_uid,
    )
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
    )
    if should_raise:
        with pytest.raises(REANAKubernetesUIDBelowMinimum):
            job_manager.set_user_id(kubernetes_uid)
    else:
        job_manager.set_user_id(kubernetes_uid)
        assert job_manager.kubernetes_uid == expected_value


@pytest.mark.parametrize("read_only", [False, True])
def test_execute_kubernetes_job_read_only_root_filesystem(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    empty_user_secrets,
    corev1_api_client_with_user_secrets,
    monkeypatch,
    read_only,
):
    """Test that the read-only root filesystem option shapes the job spec."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    expected_command = "ls"
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd=expected_command,
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
    )
    hostpath_mounts = [
        {"name": "data", "hostPath": "/data"},
        {"name": "scratch", "hostPath": "/scratch", "readOnly": False},
    ]

    with (
        mock.patch(
            "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
        ) as kubernetes_client,
        mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(empty_user_secrets),
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "REANA_KUBERNETES_JOBS_READ_ONLY_ROOT_FILESYSTEM",
            read_only,
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager.REANA_JOB_HOSTPATH_MOUNTS",
            hostpath_mounts,
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "REANA_KUBERNETES_JOBS_SCRATCH_VOLUME_SIZE_LIMIT",
            "2Gi",
        ),
    ):
        backend_job_id = job_manager.execute()

    body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
    pod_spec = body["spec"]["template"]["spec"]
    container = pod_spec["containers"][0]
    security_context = container["securityContext"]
    volume_mounts = {vm["name"]: vm for vm in container["volumeMounts"]}
    volumes = {v["name"]: v for v in pod_spec["volumes"]}

    # the pod spec only adds the workspace umask to the user's command; no
    # scratch-directory wrapper is injected, and the job database keeps the
    # original command
    assert container["args"] == [f"umask 0002; {expected_command}"]
    created_job = session.query(Job).filter_by(backend_job_id=backend_job_id).one()
    assert created_job.cmd == json.dumps(expected_command)

    # host-path mounts default to read-only only when the option is on,
    # and per-mount overrides are respected
    assert volume_mounts["data"]["readOnly"] is read_only
    assert volume_mounts["scratch"]["readOnly"] is False

    if read_only:
        assert security_context["readOnlyRootFilesystem"] is True
        # the read-only flag must not replace the restricted security context
        assert security_context["capabilities"] == {"drop": ["ALL"]}
        # ephemeral scratch is provided as size-limited emptyDir mounts at
        # the standard scratch and cache locations
        assert volume_mounts["reana-tmp"]["mountPath"] == "/tmp"
        assert volume_mounts["reana-cache"]["mountPath"] == "/.cache"
        assert volumes["reana-tmp"]["emptyDir"] == {"sizeLimit": "2Gi"}
        assert volumes["reana-cache"]["emptyDir"] == {"sizeLimit": "2Gi"}
    else:
        assert "readOnlyRootFilesystem" not in security_context
        assert "reana-tmp" not in volume_mounts
        assert "reana-cache" not in volume_mounts


def test_execute_kubernetes_job_read_only_with_kerberos(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    kerberos_user_secrets,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Test that the read-only scratch and Kerberos trap coexist on the job."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    expected_command = "ls"
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd=expected_command,
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
        kerberos=True,
    )

    with (
        mock.patch(
            "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
        ) as kubernetes_client,
        mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(kerberos_user_secrets),
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "REANA_KUBERNETES_JOBS_READ_ONLY_ROOT_FILESYSTEM",
            True,
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "REANA_KUBERNETES_JOBS_SCRATCH_VOLUME_SIZE_LIMIT",
            "",
        ),
    ):
        job_manager.execute()

    body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
    pod_spec = body["spec"]["template"]["spec"]
    volume_mounts = {vm["name"]: vm for vm in pod_spec["containers"][0]["volumeMounts"]}
    volumes = {v["name"]: v for v in pod_spec["volumes"]}
    command = pod_spec["containers"][0]["args"][0]

    # the Kerberos trap still wraps the unmodified user command, with no
    # scratch-directory mkdir injected
    assert command.startswith("trap")
    assert "mkdir -p" not in command
    assert command.endswith(expected_command)
    # the ephemeral scratch mounts are still present alongside Kerberos
    assert volume_mounts["reana-tmp"]["mountPath"] == "/tmp"
    assert volume_mounts["reana-cache"]["mountPath"] == "/.cache"
    # an empty size limit leaves the scratch volumes unlimited
    assert volumes["reana-tmp"]["emptyDir"] == {}
    assert volumes["reana-cache"]["emptyDir"] == {}


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize(
    "auth_option, auth_secrets, cache_volume_name",
    [
        (
            "kerberos",
            {
                "CERN_USER": ("johndoe", "env"),
                "CERN_KEYTAB": (".keytab", "env"),
                ".keytab": ("keytab data", "file"),
            },
            "krb5-cache",
        ),
        (
            "voms_proxy",
            {
                "VOMSPROXY_FILE": ("proxy.pem", "env"),
                "proxy.pem": ("proxy data", "file"),
            },
            "voms-proxy-cache",
        ),
        (
            "rucio",
            {
                "VONAME": ("atlas", "env"),
                "RUCIO_USERNAME": ("johndoe", "env"),
            },
            "rucio-cache",
        ),
    ],
)
def test_execute_kubernetes_job_read_only_credential_cache_limit(
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    corev1_api_client_with_user_secrets,
    monkeypatch,
    read_only,
    auth_option,
    auth_secrets,
    cache_volume_name,
):
    """Test that credential cache volumes are size-limited in read-only jobs."""
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    user_secrets = {
        name: _build_user_secret(value, type_)
        for name, (value, type_) in auth_secrets.items()
    }
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
        **{auth_option: True},
    )

    with (
        mock.patch(
            "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
        ) as kubernetes_client,
        mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(user_secrets),
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "REANA_KUBERNETES_JOBS_READ_ONLY_ROOT_FILESYSTEM",
            read_only,
        ),
    ):
        job_manager.execute()

    body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
    pod_spec = body["spec"]["template"]["spec"]
    volumes = {v["name"]: v for v in pod_spec["volumes"]}
    user_mounts = {vm["name"] for vm in pod_spec["containers"][0]["volumeMounts"]}

    # the user container can write to the credential cache, so it must not
    # bypass the scratch size limit
    assert cache_volume_name in user_mounts
    if read_only:
        assert volumes[cache_volume_name]["emptyDir"] == {"sizeLimit": "10Mi"}
    else:
        assert volumes[cache_volume_name]["emptyDir"] == {}


@pytest.mark.parametrize(
    "read_only_setting, expected_read_only",
    [({}, True), ({"readOnly": False}, False)],
)
def test_execute_kubernetes_job_read_only_hostpath_replaces_scratch(
    read_only_setting,
    expected_read_only,
    app,
    session,
    sample_serial_workflow_in_db,
    sample_workflow_workspace,
    user0,
    empty_user_secrets,
    corev1_api_client_with_user_secrets,
    monkeypatch,
):
    """Test that a host-path mount at /tmp replaces the /tmp scratch volume.

    The replacing mount is read-only unless it sets ``readOnly`` to false.
    """
    workflow_uuid = sample_serial_workflow_in_db.id_
    workflow_workspace = next(sample_workflow_workspace(str(workflow_uuid)))
    monkeypatch.setenv("REANA_USER_ID", str(user0.id_))
    job_manager = KubernetesJobManager(
        docker_img="docker.io/library/busybox",
        cmd="ls",
        env_vars={},
        workflow_uuid=workflow_uuid,
        workflow_workspace=workflow_workspace,
    )
    hostpath_mounts = [
        {
            "name": "site-tmp",
            "hostPath": "/mnt/job-tmp",
            "mountPath": "/tmp",
            **read_only_setting,
        },
    ]

    with (
        mock.patch(
            "reana_job_controller.kubernetes_job_manager.current_k8s_batchv1_api_client"
        ) as kubernetes_client,
        mock.patch(
            "reana_commons.k8s.secrets.current_k8s_corev1_api_client",
            corev1_api_client_with_user_secrets(empty_user_secrets),
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager."
            "REANA_KUBERNETES_JOBS_READ_ONLY_ROOT_FILESYSTEM",
            True,
        ),
        mock.patch(
            "reana_job_controller.kubernetes_job_manager.REANA_JOB_HOSTPATH_MOUNTS",
            hostpath_mounts,
        ),
    ):
        job_manager.execute()

    body = kubernetes_client.create_namespaced_job.call_args[1]["body"]
    pod_spec = body["spec"]["template"]["spec"]
    volume_mounts = pod_spec["containers"][0]["volumeMounts"]
    volume_names = {v["name"] for v in pod_spec["volumes"]}

    # Kubernetes refuses a pod with two mounts at the same path
    tmp_mounts = [vm for vm in volume_mounts if vm["mountPath"] == "/tmp"]
    assert tmp_mounts == [
        {"name": "site-tmp", "mountPath": "/tmp", "readOnly": expected_read_only}
    ]
    assert "reana-tmp" not in volume_names
    assert "reana-cache" in volume_names


@pytest.mark.parametrize(
    "eviction_message, expects_scratch_hint",
    [
        ('Usage of EmptyDir volume "reana-tmp" exceeds the limit "5Gi". ', True),
        ("The node was low on resource: ephemeral-storage. ", False),
    ],
)
def test_kubernetes_get_job_logs_evicted(
    app, kubernetes_job_pod, eviction_message, expects_scratch_hint
):
    """Test that the logs of an evicted job explain the eviction to the user."""
    k8s_corev1_api_client = mock.MagicMock()
    k8s_corev1_api_client.read_namespaced_pod_log = lambda **kwargs: mock.MagicMock(
        data=b"partial output"
    )
    with mock.patch(
        "reana_job_controller.kubernetes_job_manager.current_k8s_corev1_api_client",
        k8s_corev1_api_client,
    ):
        job_pod = kubernetes_job_pod("Failed", "Error")
        job_pod.status.reason = "Evicted"
        job_pod.status.message = eviction_message
        logs = KubernetesJobManager.get_logs(
            job_pod.metadata.labels["job-name"], job_pod=job_pod
        )

    assert "partial output" in logs
    assert "Evicted: The job was evicted by Kubernetes." in logs
    assert eviction_message.strip() in logs
    assert ("local scratch space (/tmp or /.cache)" in logs) is expects_scratch_hint


def _mock_workflow_type(monkeypatch, workflow_type):
    """Let the database return a workflow of the given type."""
    db_engine = mock.MagicMock()
    connection = db_engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one.return_value = workflow_type
    monkeypatch.setattr(
        "reana_job_controller.slurmcern_job_manager.db_engine", db_engine
    )
    monkeypatch.setattr(SlurmJobManagerCERN, "_workflow_type", None)
    return db_engine


def _slurm_manager_for(workspace, monkeypatch):
    """Return a Slurm job manager for a workspace, with a mocked connection."""
    manager = object.__new__(SlurmJobManagerCERN)
    manager.workflow_workspace = workspace
    manager.workflow_uuid = "workflow-uuid"
    manager.slurm_connection = mock.MagicMock()
    manager.slurm_connection.exec_command.return_value = "/home/johndoe\n"
    manager.workflow_logs = mock.Mock()
    monkeypatch.setattr(
        "reana_job_controller.slurmcern_job_manager.update_workflow_logs",
        manager.workflow_logs,
    )
    monkeypatch.setattr(SlurmJobManagerCERN, "SLURM_HOME_PATH", "")
    monkeypatch.setattr(SlurmJobManagerCERN, "_transferred_files", {})
    monkeypatch.setattr(SlurmJobManagerCERN, "_engine_state_directory", None)
    _mock_workflow_type(monkeypatch, "serial")
    sftp = manager.slurm_connection.ssh_client.open_sftp.return_value
    sftp.lstat.return_value = mock.Mock(st_mode=0)
    # Uploading changes into the workspace; restore the directory afterwards.
    monkeypatch.chdir(workspace)
    return manager


def test_slurm_upload_does_not_follow_links(workspace_with_links, monkeypatch):
    """Upload workspace files and inner links, never files outside of it."""
    workspace, _ = workspace_with_links
    manager = _slurm_manager_for(workspace, monkeypatch)
    sftp = manager.slurm_connection.ssh_client.open_sftp.return_value
    written, uploaded = {}, {}
    sftp.open.side_effect = lambda path, mode: _FakeRemoteFile(path, mode, written)
    sftp.posix_rename.side_effect = lambda old, new: uploaded.update(
        {new: written.pop(old)}
    )
    monkeypatch.setattr(SlurmJobManagerCERN, "SLURM_HOME_PATH", "")

    manager._transfer_inputs()

    remote_root = "/home/johndoe" + workspace
    assert uploaded == {
        remote_root + "/data.txt": b"data\n",
        remote_root + "/code/analysis.py": b"print('analysis')\n",
    }
    links = {call.args[1]: call.args[0] for call in sftp.symlink.call_args_list}
    assert links == {
        remote_root + "/inside-link": "code/analysis.py",
        remote_root + "/absolute-inside-link": "data.txt",
    }
    manager.workflow_logs.assert_called_once()
    workflow_uuid, message = manager.workflow_logs.call_args.args
    assert workflow_uuid == "workflow-uuid"
    for skipped_link in ("code/up-link", "outside-dir", "outside-link"):
        assert skipped_link in message


def test_slurm_upload_failure_is_reported(workspace_with_links, monkeypatch):
    """Stop the submission when an input upload fails."""
    workspace, _ = workspace_with_links
    manager = _slurm_manager_for(workspace, monkeypatch)
    sftp = manager.slurm_connection.ssh_client.open_sftp.return_value
    sftp.open.side_effect = lambda path, mode: _FakeRemoteFile(
        path, mode, {}, fail_after=2
    )
    monkeypatch.setattr(SlurmJobManagerCERN, "SLURM_HOME_PATH", "")

    with pytest.raises(IOError, match="connection lost"):
        manager._transfer_inputs()
    sftp.close.assert_called_once_with()
    (temporary_path,) = sftp.remove.call_args.args
    assert os.path.basename(temporary_path).startswith(UPLOAD_PREFIX)
    sftp.posix_rename.assert_not_called()


class _FakeRemoteFile:
    """Remote file opened by SFTP, written to a dictionary or a local path."""

    def __init__(
        self,
        path,
        mode,
        files=None,
        fail_after=None,
        written_modes=None,
        rejected=False,
    ):
        assert mode == "wx"
        self.path, self.files, self.fail_after = path, files, fail_after
        self.written_modes, self.written = written_modes, False
        self.rejected, self.pipelined = rejected, False
        if files is None:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            # Created with the usual default permissions of SFTP servers.
            os.fchmod(fd, 0o644)
            self.file = os.fdopen(fd, "wb")
        else:
            assert path not in files
            files[path] = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        if self.files is None:
            self.file.close()

    def chmod(self, mode):
        os.chmod(self.path, mode)

    def set_pipelined(self, pipelined=True):
        self.pipelined = pipelined

    def write(self, data):
        if self.rejected:
            # Like Paramiko, which does not report rejected pipelined writes.
            if self.pipelined:
                return
            raise IOError("write rejected")
        if self.written_modes is not None and not self.written:
            # Note who could read the file when the content arrives.
            self.written_modes.append(stat.S_IMODE(os.stat(self.path).st_mode))
        self.written = True
        if self.fail_after is not None:
            data = data[: self.fail_after]
        if self.files is None:
            self.file.write(data)
            self.file.flush()
        else:
            self.files[self.path] += data
        if self.fail_after is not None:
            raise IOError("connection lost")


@pytest.fixture
def slurm_transfers(tmp_path, monkeypatch):
    """Transfer files between a workspace and a directory used as the remote one."""
    workspace, remote = tmp_path / "workspace", tmp_path / "remote"
    workspace.mkdir()
    (workspace / "input.txt").write_text("input")
    manager = _slurm_manager_for(str(workspace), monkeypatch)
    manager.slurm_connection.exec_command.return_value = f"{remote}\n"
    remote_workspace = remote / str(workspace)[1:]
    remote_workspace.mkdir(parents=True)
    uploads = []

    written_modes = []

    def open_remote(path, mode):
        return _FakeRemoteFile(path, mode, written_modes=written_modes)

    def posix_rename(old_path, new_path):
        uploads.append(os.path.relpath(new_path, remote_workspace))
        os.replace(old_path, new_path)

    def getfo(path, local_file):
        with open(path, "rb") as remote_file:
            local_file.write(remote_file.read())

    def listdir_attr(path):
        return [
            mock.Mock(filename=entry.name, st_mode=entry.stat().st_mode)
            for entry in os.scandir(path)
        ]

    sftp = manager.slurm_connection.ssh_client.open_sftp.return_value
    sftp.open.side_effect = open_remote
    sftp.posix_rename.side_effect = posix_rename
    sftp.chmod.side_effect = os.chmod
    sftp.remove.side_effect = os.remove
    sftp.getfo.side_effect = getfo
    sftp.listdir_attr.side_effect = listdir_attr
    sftp.lstat.side_effect = os.lstat

    def upload():
        uploads.clear()
        manager._transfer_inputs()
        return sorted(uploads)

    def download():
        SlurmJobManagerCERN._download_dir(sftp, str(remote_workspace), str(workspace))

    return mock.Mock(
        connection=manager.slurm_connection,
        workspace=workspace,
        remote=remote_workspace,
        sftp=sftp,
        upload=upload,
        download=download,
        written_modes=written_modes,
    )


def test_slurm_upload_skips_unchanged_files(slurm_transfers):
    """Test files that running Slurm jobs may use are not uploaded again."""
    workspace = slurm_transfers.workspace
    assert slurm_transfers.upload() == ["input.txt"]
    assert slurm_transfers.upload() == []

    (workspace / "input.txt").write_text("changed input")
    (workspace / "new.txt").write_text("new")
    assert slurm_transfers.upload() == ["input.txt", "new.txt"]
    assert (slurm_transfers.remote / "input.txt").read_text() == "changed input"

    (slurm_transfers.remote / "new.txt").unlink()
    assert slurm_transfers.upload() == ["new.txt"]


@pytest.mark.parametrize(
    "workflow_type, excluded",
    [
        ("snakemake", [".snakemake/incomplete"]),
        ("yadage", ["_yadage"]),
        ("serial", []),
    ],
)
def test_slurm_transfers_skip_workflow_engine_state(
    slurm_transfers, monkeypatch, workflow_type, excluded
):
    """Test only the state of the running workflow engine is not transferred."""
    _mock_workflow_type(monkeypatch, workflow_type)
    workspace, remote = slurm_transfers.workspace, slurm_transfers.remote
    directories = [
        "_yadage",
        ".snakemake/incomplete",
        ".snakemake/storage/xrootd",
        "data/.snakemake",
    ]
    for root, name in ((workspace, "local"), (remote, "remote")):
        for directory in directories:
            (root / directory).mkdir(parents=True, exist_ok=True)
            (root / directory / f"{name}.txt").write_text(name)

    uploaded = slurm_transfers.upload()
    slurm_transfers.download()

    for directory in directories:
        assert (f"{directory}/local.txt" in uploaded) is (directory not in excluded)
        assert (workspace / directory / "remote.txt").exists() is (
            directory not in excluded
        )


def test_slurm_workflow_type_is_looked_up_once(slurm_transfers, monkeypatch):
    """Test the workflow type is read once, on a connection closed afterwards."""
    db_engine = _mock_workflow_type(monkeypatch, "snakemake")

    slurm_transfers.upload()
    slurm_transfers.upload()

    db_engine.connect.assert_called_once_with()
    db_engine.connect.return_value.__exit__.assert_called_once()
    assert SlurmJobManagerCERN._engine_state_directory == ".snakemake"


def test_slurm_workflow_type_is_read_from_database(
    session, sample_yadage_workflow_in_db, monkeypatch
):
    """Test the workflow type is read without using the session of the request."""
    from reana_db.database import Session

    monkeypatch.setattr(SlurmJobManagerCERN, "_workflow_type", None)
    monkeypatch.setattr(SlurmJobManagerCERN, "_engine_state_directory", None)
    manager = object.__new__(SlurmJobManagerCERN)
    manager.workflow_uuid = sample_yadage_workflow_in_db.id_

    # The session would keep its connection until the job has been submitted.
    with mock.patch.object(Session, "query", side_effect=AssertionError):
        manager._set_engine_state_directory()

    assert SlurmJobManagerCERN._engine_state_directory == "_yadage"


def test_slurm_upload_detects_restored_files(slurm_transfers):
    """Test changes are found if a file gets an earlier time or content back."""
    path = slurm_transfers.workspace / "input.txt"
    slurm_transfers.upload()

    status = path.stat()
    path.write_text("other")
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))
    assert slurm_transfers.upload() == ["input.txt"]

    path.rename(path.with_name("earlier.txt"))
    path.write_text("later")
    slurm_transfers.upload()
    path.with_name("earlier.txt").rename(path)
    slurm_transfers.upload()
    assert (slurm_transfers.remote / "input.txt").read_text() == "other"


def test_slurm_upload_ignores_permission_changes(slurm_transfers):
    """Test files are not uploaded again if only their permissions change."""
    slurm_transfers.upload()
    result = slurm_transfers.remote / "result.txt"
    result.write_text("first line\n")
    slurm_transfers.download()
    result.write_text("first line\nsecond line\n")

    for mode in (0o600, 0o644):
        for name in ("input.txt", "result.txt"):
            (slurm_transfers.workspace / name).chmod(mode)
        assert slurm_transfers.upload() == []

    assert result.read_text() == "first line\nsecond line\n"


def test_slurm_upload_skips_touched_files(slurm_transfers):
    """Test outputs touched by Snakemake after a job are not uploaded again."""
    slurm_transfers.upload()
    (slurm_transfers.remote / "result.txt").write_text("result")
    slurm_transfers.download()

    for name in ("input.txt", "result.txt"):
        path = slurm_transfers.workspace / name
        status = path.stat()
        os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns + 10**9))
    assert slurm_transfers.upload() == []

    (slurm_transfers.workspace / "result.txt").write_text("RESULT")
    assert slurm_transfers.upload() == ["result.txt"]
    assert (slurm_transfers.remote / "result.txt").read_text() == "RESULT"


def test_slurm_upload_replaces_remote_links(slurm_transfers, tmp_path):
    """Test an upload does not write to the target of a remote link."""
    target = tmp_path / "target.txt"
    target.write_text("target")
    (slurm_transfers.remote / "input.txt").symlink_to(target)
    slurm_transfers.sftp.remove.side_effect = os.remove

    assert slurm_transfers.upload() == ["input.txt"]
    assert target.read_text() == "target"
    assert not (slurm_transfers.remote / "input.txt").is_symlink()


def test_slurm_transfers_do_not_overlap(slurm_transfers, monkeypatch):
    """Test uploads and downloads wait for each other, before connecting."""
    connection = slurm_transfers.connection
    monkeypatch.setattr(
        "reana_job_controller.slurmcern_job_manager._get_slurm_connection",
        lambda: connection,
    )
    locked = []

    def note_lock(function):
        def wrapper(*args):
            locked.append(SlurmJobManagerCERN._transfer_lock.locked())
            return function(*args)

        return wrapper

    sftp = slurm_transfers.sftp
    connection.ssh_client.open_sftp.side_effect = note_lock(lambda: sftp)
    sftp.open.side_effect = note_lock(sftp.open.side_effect)
    sftp.getfo.side_effect = note_lock(sftp.getfo.side_effect)

    slurm_transfers.upload()
    SlurmJobManagerCERN.get_outputs()

    assert locked == [True] * 4
    assert not SlurmJobManagerCERN._transfer_lock.locked()


def test_slurm_upload_keeps_files_being_written_by_jobs(slurm_transfers):
    """Test the partial output of a running Slurm job is not uploaded back."""
    slurm_transfers.upload()
    result = slurm_transfers.remote / "result.txt"
    result.write_text("first line\n")
    slurm_transfers.download()
    assert (slurm_transfers.workspace / "result.txt").read_text() == "first line\n"

    result.write_text("first line\nsecond line\n")
    assert slurm_transfers.upload() == []
    slurm_transfers.download()

    assert (slurm_transfers.workspace / "result.txt").read_text() == (
        "first line\nsecond line\n"
    )


def test_slurm_upload_repeats_interrupted_files(slurm_transfers):
    """Test the next Slurm job does not use a file uploaded only in part."""
    remote_file = slurm_transfers.remote / "input.txt"
    slurm_transfers.upload()
    (slurm_transfers.workspace / "input.txt").write_text("changed input")
    open_remote = slurm_transfers.sftp.open.side_effect
    slurm_transfers.sftp.open.side_effect = lambda path, mode: _FakeRemoteFile(
        path, mode, fail_after=2
    )
    with pytest.raises(IOError, match="connection lost"):
        slurm_transfers.upload()
    slurm_transfers.sftp.open.side_effect = open_remote

    assert os.listdir(slurm_transfers.remote) == ["input.txt"]
    assert remote_file.read_text() == "input"
    assert slurm_transfers.upload() == ["input.txt"]
    assert remote_file.read_text() == "changed input"


def test_slurm_upload_keeps_files_if_writes_are_rejected(slurm_transfers):
    """Test a file is not replaced if the server does not accept its content."""
    remote_file = slurm_transfers.remote / "input.txt"
    slurm_transfers.upload()
    (slurm_transfers.workspace / "input.txt").write_text("changed input")
    open_remote = slurm_transfers.sftp.open.side_effect
    slurm_transfers.sftp.open.side_effect = lambda path, mode: _FakeRemoteFile(
        path, mode, rejected=True
    )
    with pytest.raises(IOError, match="write rejected"):
        slurm_transfers.upload()
    slurm_transfers.sftp.open.side_effect = open_remote

    assert os.listdir(slurm_transfers.remote) == ["input.txt"]
    assert remote_file.read_text() == "input"
    assert slurm_transfers.upload() == ["input.txt"]
    assert remote_file.read_text() == "changed input"


def test_slurm_upload_replaces_files_at_once(slurm_transfers):
    """Test jobs never see a file being uploaded again, and keep reading theirs."""
    remote_file = slurm_transfers.remote / "input.txt"
    slurm_transfers.upload()
    remote_file.chmod(0o6750)
    (slurm_transfers.workspace / "input.txt").write_text("changed input")
    open_remote = slurm_transfers.sftp.open.side_effect

    class CheckedRemoteFile(_FakeRemoteFile):
        def write(self, data):
            assert remote_file.read_text() == "input"
            super().write(data)
            assert remote_file.read_text() == "input"

    slurm_transfers.sftp.open.side_effect = lambda path, mode: CheckedRemoteFile(
        path, mode
    )
    with open(remote_file) as file_of_running_job:
        assert slurm_transfers.upload() == ["input.txt"]
        assert file_of_running_job.read() == "input"
    slurm_transfers.sftp.open.side_effect = open_remote

    assert remote_file.read_text() == "changed input"
    # Set-ID bits are not kept.
    assert stat.S_IMODE(remote_file.stat().st_mode) == 0o750
    assert os.listdir(slurm_transfers.remote) == ["input.txt"]


def test_slurm_upload_keeps_replaced_private_files_private(slurm_transfers):
    """Test a private file stays private while it is uploaded again."""
    remote_file = slurm_transfers.remote / "input.txt"
    slurm_transfers.upload()
    remote_file.chmod(0o600)
    (slurm_transfers.workspace / "input.txt").write_text("changed input")
    (slurm_transfers.workspace / "new.txt").write_text("new")

    slurm_transfers.written_modes.clear()

    assert slurm_transfers.upload() == ["input.txt", "new.txt"]

    assert sorted(slurm_transfers.written_modes) == [0o600, 0o644]
    assert stat.S_IMODE(remote_file.stat().st_mode) == 0o600


def test_slurm_download_skips_upload_leftovers(slurm_transfers):
    """Test a file left over from an interrupted upload is not downloaded."""
    leftover = UPLOAD_PREFIX + "0123456789abcdef"
    (slurm_transfers.remote / leftover).write_text("in")
    (slurm_transfers.remote / (UPLOAD_PREFIX + "summary")).write_text("summary")
    (slurm_transfers.remote / (UPLOAD_PREFIX + "0123456789abcdef.txt")).write_text("x")
    results = slurm_transfers.remote / (UPLOAD_PREFIX + "fedcba9876543210")
    results.mkdir()
    (results / "result.txt").write_text("result")

    slurm_transfers.download()

    assert not (slurm_transfers.workspace / leftover).exists()
    for name in ("summary", "0123456789abcdef.txt", "fedcba9876543210/result.txt"):
        assert (slurm_transfers.workspace / (UPLOAD_PREFIX + name)).exists()


def test_slurm_failed_download_does_not_undo_results(slurm_transfers):
    """Test an old file is not uploaded over a result that was not downloaded."""
    slurm_transfers.upload()
    remote_file = slurm_transfers.remote / "input.txt"
    remote_file.write_text("result")
    getfo = slurm_transfers.sftp.getfo.side_effect
    slurm_transfers.sftp.getfo.side_effect = IOError("connection lost")
    with pytest.raises(IOError, match="connection lost"):
        slurm_transfers.download()
    slurm_transfers.sftp.getfo.side_effect = getfo

    assert slurm_transfers.upload() == []
    slurm_transfers.download()
    assert (slurm_transfers.workspace / "input.txt").read_text() == "result"
    assert len(SlurmJobManagerCERN._transferred_files) == 1


def test_slurm_download_does_not_write_through_links(tmp_path):
    """Replace links in the workspace by downloaded files, not their targets."""
    from stat import S_IFDIR, S_IFREG

    workspace = tmp_path / "workspace"
    (workspace / "results").mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("unchanged\n")
    (workspace / "results" / "plot.png").symlink_to(victim)

    def listdir_attr(remote_dir):
        if remote_dir.endswith("/results"):
            return [mock.Mock(filename="plot.png", st_mode=S_IFREG)]
        return [
            mock.Mock(filename="results", st_mode=S_IFDIR),
            mock.Mock(filename="new.txt", st_mode=S_IFREG),
        ]

    sftp = mock.Mock()
    sftp.listdir_attr.side_effect = listdir_attr
    sftp.getfo.side_effect = lambda remote, f: f.write(b"downloaded")

    SlurmJobManagerCERN._download_dir(sftp, "/remote", str(workspace))

    assert victim.read_text() == "unchanged\n"
    assert not (workspace / "results" / "plot.png").is_symlink()
    assert (workspace / "results" / "plot.png").read_text() == "downloaded"
    assert (workspace / "new.txt").read_text() == "downloaded"


def test_slurm_download_does_not_create_directories_through_links(tmp_path):
    """Refuse to download into a directory that is a link in the workspace."""
    from stat import S_IFDIR, S_IFREG

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "results").symlink_to(outside)

    def listdir_attr(remote_dir):
        if remote_dir.endswith("/results"):
            return [mock.Mock(filename="plot.png", st_mode=S_IFREG)]
        return [mock.Mock(filename="results", st_mode=S_IFDIR)]

    sftp = mock.Mock()
    sftp.listdir_attr.side_effect = listdir_attr
    sftp.getfo.side_effect = lambda remote, f: f.write(b"downloaded")

    with pytest.raises(REANAWorkspaceError):
        SlurmJobManagerCERN._download_dir(sftp, "/remote", str(workspace))

    assert os.listdir(str(outside)) == []


def test_slurm_download_failure_keeps_previous_result(tmp_path):
    """Keep the previous result and report a failed download."""
    from stat import S_IFDIR, S_IFREG

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "result.txt").write_text("previous result\n")

    def listdir_attr(remote_dir):
        if remote_dir.endswith("/empty"):
            return []
        return [
            mock.Mock(filename="empty", st_mode=S_IFDIR),
            mock.Mock(filename="result.txt", st_mode=S_IFREG),
        ]

    def interrupted(remote, f):
        f.write(b"partial")
        raise IOError("connection lost")

    sftp = mock.Mock()
    sftp.listdir_attr.side_effect = listdir_attr
    sftp.getfo.side_effect = interrupted

    with pytest.raises(IOError, match="connection lost"):
        SlurmJobManagerCERN._download_dir(sftp, "/remote", str(workspace))

    assert (workspace / "result.txt").read_text() == "previous result\n"
    assert (workspace / "empty").is_dir()
    assert sorted(os.listdir(str(workspace))) == ["empty", "result.txt"]


@pytest.mark.parametrize(
    "mode, expected_mode", [(0o600, 0o600), (0o755, 0o755), (0o6755, 0o755)]
)
def test_slurm_download_keeps_file_permissions(tmp_path, mode, expected_mode):
    """Keep the ordinary permission bits of a replaced file."""
    from stat import S_IFREG, S_IMODE

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    result = workspace / "result.sh"
    result.write_text("previous\n")
    result.chmod(mode)
    sftp = mock.Mock()
    sftp.listdir_attr.return_value = [mock.Mock(filename="result.sh", st_mode=S_IFREG)]
    sftp.getfo.side_effect = lambda remote, f: f.write(b"new\n")

    SlurmJobManagerCERN._download_dir(sftp, "/remote", str(workspace))

    assert result.read_text() == "new\n"
    assert S_IMODE(result.stat().st_mode) == expected_mode


def test_slurm_logs_do_not_follow_links(workspace_with_links):
    """Read Slurm job logs without following links."""
    workspace, outside = workspace_with_links
    names = ["reana_job.42.err", "reana_job.42.out"]
    for name in names:
        os.symlink(os.path.join(outside, "secret"), os.path.join(workspace, name))
    assert "OUTSIDE-WORKSPACE" not in SlurmJobManagerCERN.get_logs(
        "42", workspace=workspace
    )
    for name in names:
        os.remove(os.path.join(workspace, name))
        with open(os.path.join(workspace, name), "w") as f:
            f.write(name + "\n")
    assert SlurmJobManagerCERN.get_logs("42", workspace=workspace) == "".join(
        name + "\n" for name in names
    )


def test_slurm_links_survive_upload_and_download(tmp_path):
    """Keep workspace links as links when downloading the job outputs."""
    from stat import S_IFDIR, S_IFLNK, S_IFREG

    workspace = tmp_path / "workspace"
    (workspace / "code").mkdir(parents=True)
    (workspace / "code" / "analysis.py").write_text("print('analysis')\n")
    (workspace / "file-link").symlink_to("code/analysis.py")
    (workspace / "directory-link").symlink_to("code")
    remote_links = {
        "/remote/file-link": "code/analysis.py",
        "/remote/directory-link": "code",
        "/remote/new-link": "code/analysis.py",
        "/remote/escaping-link": "../../outside",
        "/remote/absolute-link": "/home/johndoe/file",
    }

    def listdir_attr(remote_dir):
        if remote_dir == "/remote/code":
            return [mock.Mock(filename="analysis.py", st_mode=S_IFREG)]
        return [mock.Mock(filename="code", st_mode=S_IFDIR)] + [
            mock.Mock(filename=os.path.basename(path), st_mode=S_IFLNK)
            for path in remote_links
        ]

    sftp = mock.Mock()
    sftp.listdir_attr.side_effect = listdir_attr
    sftp.readlink.side_effect = remote_links.get
    sftp.getfo.side_effect = lambda remote, f: f.write(b"print('analysis')\n")

    SlurmJobManagerCERN._download_dir(sftp, "/remote", str(workspace))

    assert [call.args[0] for call in sftp.getfo.call_args_list] == [
        "/remote/code/analysis.py"
    ]
    assert os.readlink(workspace / "file-link") == "code/analysis.py"
    assert os.readlink(workspace / "directory-link") == "code"
    assert os.readlink(workspace / "new-link") == "code/analysis.py"
    assert not os.path.lexists(workspace / "escaping-link")
    assert not os.path.lexists(workspace / "absolute-link")


def test_slurm_upload_reports_directory_errors(workspace_with_links, monkeypatch):
    """Stop the submission when a workspace directory cannot be read."""
    workspace, _ = workspace_with_links
    manager = _slurm_manager_for(workspace, monkeypatch)
    original_open = os.open

    def unreadable_code_directory(path, flags, *args, **kwargs):
        if path == "code" and kwargs.get("dir_fd") is not None:
            raise PermissionError(13, "Permission denied")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", unreadable_code_directory)

    with pytest.raises(PermissionError):
        manager._transfer_inputs()


@pytest.mark.parametrize("remote_mode, accepted", [(0o040755, True), (0o100644, False)])
def test_slurm_upload_accepts_only_existing_remote_directories(
    tmp_path, monkeypatch, remote_mode, accepted
):
    """Accept a failed remote directory creation only for a directory."""
    workspace = tmp_path / "workspace"
    (workspace / "code").mkdir(parents=True)
    manager = _slurm_manager_for(str(workspace), monkeypatch)
    sftp = manager.slurm_connection.ssh_client.open_sftp.return_value
    sftp.mkdir.side_effect = IOError("exists")
    sftp.lstat.return_value = mock.Mock(st_mode=remote_mode)

    if accepted:
        manager._transfer_inputs()
    else:
        with pytest.raises(IOError, match="exists"):
            manager._transfer_inputs()
    sftp.close.assert_called_once_with()


def test_slurm_upload_replaces_changed_remote_links(tmp_path, monkeypatch):
    """Replace a remote link whose target changed since an earlier upload."""
    from stat import S_IFLNK

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "data.txt").write_text("data\n")
    (workspace / "link").symlink_to("data.txt")
    manager = _slurm_manager_for(str(workspace), monkeypatch)
    sftp = manager.slurm_connection.ssh_client.open_sftp.return_value
    sftp.symlink.side_effect = [IOError("exists"), None]
    sftp.lstat.side_effect = lambda path: mock.Mock(
        st_mode=S_IFLNK if path.endswith("/link") else 0
    )
    sftp.readlink.return_value = "old-target"

    manager._transfer_inputs()

    remote_link = "/home/johndoe" + str(workspace) + "/link"
    sftp.remove.assert_called_once_with(remote_link)
    assert sftp.symlink.call_args.args == ("data.txt", remote_link)


def test_slurm_download_closes_connection_on_failure(monkeypatch, tmp_path):
    """Close the SFTP session when downloading the outputs fails."""
    connection = mock.MagicMock()
    sftp = connection.ssh_client.open_sftp.return_value
    sftp.listdir_attr.side_effect = IOError("connection lost")
    monkeypatch.setattr(
        "reana_job_controller.slurmcern_job_manager.SSHClient",
        lambda **kwargs: connection,
    )
    monkeypatch.setattr(SlurmJobManagerCERN, "REANA_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(SlurmJobManagerCERN, "SLURM_WORKSAPCE_PATH", "/remote")

    with pytest.raises(IOError, match="connection lost"):
        SlurmJobManagerCERN.get_outputs()
    sftp.close.assert_called_once_with()
