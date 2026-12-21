# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2017, 2018, 2019, 2020, 2021, 2023, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Pytest configuration for REANA-Job-Controller."""

from __future__ import absolute_import, print_function

import os
import uuid

import mock
import pytest
from kubernetes.client.models.v1_container_state import V1ContainerState
from kubernetes.client.models.v1_container_state_running import V1ContainerStateRunning
from kubernetes.client.models.v1_container_state_terminated import (
    V1ContainerStateTerminated,
)
from kubernetes.client.models.v1_container_state_waiting import V1ContainerStateWaiting
from kubernetes.client.models.v1_container_status import V1ContainerStatus
from kubernetes.client.models.v1_pod_status import V1PodStatus
from mock import MagicMock

from reana_job_controller.factory import create_app
from reana_job_controller.job_db import JOB_DB


@pytest.fixture()
def mocked_job():
    """Mock existing job."""
    job_id = str(uuid.uuid4())
    JOB_DB[job_id] = MagicMock()
    return job_id


@pytest.fixture(autouse=True)
def current_workflow(monkeypatch):
    """Set the current workflow of the job controller, matching ``job_spec``."""
    monkeypatch.setenv("REANA_WORKFLOW_UUID", "workflow_uuid")
    monkeypatch.setenv("REANA_WORKFLOW_WORKSPACE", "workflow_workspace")


@pytest.fixture()
def growing_job_db():
    """Return a factory of job databases to which a job is added while reading."""

    class Job(dict):
        """Job that is followed by another one as soon as it is read."""

        def __getitem__(self, key):
            job_db.setdefault("added-job", dict(self, backend_job_id="2"))
            return super().__getitem__(key)

    job_db = {}

    def create_job_db(compute_backend, **job):
        job_db["first-job"] = Job(
            backend_job_id="1",
            compute_backend=compute_backend,
            deleted=False,
            obj=MagicMock(),
            status="running",
            **job,
        )
        return job_db

    return create_job_db


@pytest.fixture()
def job_spec():
    """Job spec dict."""
    job_spec = {
        "docker_img": "image",
        "cmd": "cmd",
        "prettified_cmd": "prettified_cmd",
        "env_vars": {},
        "workflow_workspace": "workflow_workspace",
        "job_name": "job_name",
        "cvmfs_mounts": "cvmfs_mounts",
        "workflow_uuid": "workflow_uuid",
    }
    return job_spec


@pytest.fixture(scope="module")
def base_app(tmp_shared_volume_path):
    """Flask application fixture."""
    config_mapping = {
        "SERVER_NAME": "localhost:5000",
        "SECRET_KEY": "SECRET_KEY",
        "TESTING": True,
        "SHARED_VOLUME_PATH": tmp_shared_volume_path,
        "SQLALCHEMY_DATABASE_URI": os.getenv("REANA_SQLALCHEMY_DATABASE_URI"),
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ORGANIZATIONS": ["default"],
    }
    app_ = create_app(config_mapping=config_mapping)
    return app_


@pytest.fixture
def kubernetes_job_pod():
    """Create a mocked Kubernetes job pod."""
    reason_to_container_state = {
        "InvalidImageName": V1ContainerState(
            waiting=V1ContainerStateWaiting(
                message=(
                    'Failed to apply default image tag "img@#": '
                    'couldn\'t parse image reference "img@#": '
                    "invalid reference format"
                ),
                reason="InvalidImageName",
            )
        ),
        "ErrImagePull": V1ContainerState(
            waiting=V1ContainerStateWaiting(
                message=(
                    "rpc error: code = Unknown desc = Error "
                    "response from daemon: pull access denied for "
                    "private/image, repository does not "
                    "exist or may require docker login: denied:"
                    "requested access to the resource is denied"
                ),
                reason="ErrImagePull",
            )
        ),
        "Completed": V1ContainerState(
            terminated=V1ContainerStateTerminated(exit_code=0, reason="Completed")
        ),
        "OOMKilled": V1ContainerState(
            terminated=V1ContainerStateTerminated(exit_code=0, reason="OOMKilled")
        ),
        "Error": V1ContainerState(
            terminated=V1ContainerStateTerminated(exit_code=127, reason="Error")
        ),
        "Running": V1ContainerState(running=V1ContainerStateRunning()),
    }

    def create_job_pod(phase, container_states, init_container_state=None, job_id=None):
        job_pod = MagicMock()
        job_pod.metadata.labels = {"job-name": job_id or str(uuid.uuid4())}

        valid_phases = ["Pending", "Running", "Succeeded", "Failed"]
        if phase not in valid_phases:
            raise ValueError(
                f"{phase} is not a valid pod phase, use one of {valid_phases}"
            )

        job_pod.status = V1PodStatus(phase=phase)
        job_pod.status.container_statuses = []

        if not isinstance(container_states, list):
            container_states = [container_states]

        for state in container_states:
            job_pod.status.container_statuses.append(
                V1ContainerStatus(
                    image="ubuntu:latest",
                    image_id=str(uuid.uuid4()),
                    ready=False,
                    state=reason_to_container_state[state],
                    restart_count=0,
                    name="job",
                )
            )

        if init_container_state:
            init_container_status = V1ContainerStatus(
                image="ubuntu:latest",
                image_id=str(uuid.uuid4()),
                ready=False,
                state=reason_to_container_state[init_container_state],
                restart_count=0,
                name="authz",
            )
            job_pod.status.init_container_statuses = [init_container_status]

        return job_pod

    return create_job_pod


@pytest.fixture
def mocked_job_managers():
    """Mock and return all Job managers."""
    kubernetes_job_manager = mock.MagicMock()
    htcondorcern_job_manager = mock.MagicMock()
    slurmcern_job_manager = mock.MagicMock()
    job_managers = {
        "kubernetes": lambda: kubernetes_job_manager,
        "htcondorcern": lambda: htcondorcern_job_manager,
        "slurmcern": lambda: slurmcern_job_manager,
    }
    with mock.patch(
        "reana_job_controller.job_monitor." "COMPUTE_BACKENDS", job_managers
    ):
        yield job_managers


@pytest.fixture
def workspace_with_links(tmp_path):
    """A workspace with files, links and a FIFO, next to an outside file."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("OUTSIDE-WORKSPACE\n")
    workspace = tmp_path / "workspace"
    (workspace / "code").mkdir(parents=True)
    (workspace / "code" / "analysis.py").write_text("print('analysis')\n")
    (workspace / "data.txt").write_text("data\n")
    (workspace / "inside-link").symlink_to("code/analysis.py")
    (workspace / "absolute-inside-link").symlink_to(workspace / "data.txt")
    (workspace / "outside-link").symlink_to(outside / "secret")
    (workspace / "outside-dir").symlink_to(outside)
    (workspace / "code" / "up-link").symlink_to("../../outside/secret")
    os.mkfifo(str(workspace / "fifo"))
    return str(workspace), str(outside)
