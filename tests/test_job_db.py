# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Tests for the REANA-Job-Controller job database."""

import gc
import uuid
import weakref

import pytest
from flask import url_for
from mock import patch
from reana_db.models import Job, JobStatus
from sqlalchemy import text

from reana_job_controller.job_db import (
    JOB_DB,
    retrieve_all_jobs,
    store_job_logs,
    update_job_status,
)


@pytest.fixture
def running_job(session, sample_serial_workflow_in_db):
    """Create a running job, both in memory and in the database."""
    job_id = str(uuid.uuid4())
    session.add(
        Job(
            id_=job_id,
            workflow_uuid=sample_serial_workflow_in_db.id_,
            status=JobStatus.running,
        )
    )
    session.commit()
    with patch.dict(JOB_DB, {job_id: {"status": "running"}}, clear=True):
        yield job_id


def get_logs(app, job_id):
    """Return the job logs served by the REST API."""
    with app.test_request_context(), app.test_client() as client:
        response = client.get(url_for("jobs.get_logs", job_id=job_id))
        assert response.status_code == 200
        return response.text


def test_saved_job_logs_are_released_from_memory(app, session, running_job):
    """Serve saved logs from the database without keeping them in memory."""
    store_job_logs(running_job, "job output")

    assert "log" not in JOB_DB[running_job]
    assert session.get(Job, running_job).logs == "job output"
    assert get_logs(app, running_job) == "job output"


def test_saved_job_logs_are_not_cached_by_sqlalchemy(session, running_job):
    """Do not keep the first saved logs in the cache of compiled statements."""

    class Logs(str):
        """Job logs that support weak references."""

    session.get_bind().clear_compiled_cache()
    logs = Logs("job output")
    logs_reference = weakref.ref(logs)

    store_job_logs(running_job, logs)
    del logs
    gc.collect()

    assert "log" not in JOB_DB[running_job]
    assert logs_reference() is None


def test_job_logs_are_available_while_being_saved(session, running_job):
    """Keep logs in memory until the database has them."""
    available_logs = []
    commit = session.commit

    def commit_after_reading():
        available_logs.append(JOB_DB[running_job]["log"])
        commit()

    with patch(
        "reana_job_controller.job_db.Session.commit", side_effect=commit_after_reading
    ):
        store_job_logs(running_job, "job output")

    assert available_logs == ["job output"]
    assert "log" not in JOB_DB[running_job]


def test_unsaved_job_logs_stay_in_memory(app, running_job):
    """Keep logs in memory until they are saved successfully."""
    with patch("reana_job_controller.job_db.Session.commit", side_effect=RuntimeError):
        store_job_logs(running_job, "job output")

    assert JOB_DB[running_job]["log"] == "job output"
    assert get_logs(app, running_job) == "job output"

    store_job_logs(running_job, "newer job output")

    assert "log" not in JOB_DB[running_job]
    assert get_logs(app, running_job) == "newer job output"


def test_logs_of_job_missing_from_database_stay_in_memory(app, running_job, session):
    """Keep logs in memory when there is no database record to save them to."""
    session.query(Job).filter_by(id_=running_job).delete()
    session.commit()

    store_job_logs(running_job, "job output")

    assert JOB_DB[running_job]["log"] == "job output"
    assert get_logs(app, running_job) == "job output"


@pytest.mark.parametrize(
    "save",
    [
        lambda job: store_job_logs(job, "lost"),
        lambda job: update_job_status(job, "running"),
    ],
    ids=["logs", "status"],
)
def test_saving_recovers_from_lost_database_connection(session, running_job, save):
    """Save later logs and statuses after losing the database connection."""
    backend_pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
    with session.get_bind().connect() as other_connection:
        assert other_connection.execute(
            text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": backend_pid}
        ).scalar()

    save(running_job)
    store_job_logs(running_job, "job output")
    update_job_status(running_job, "finished")

    job = session.get(Job, running_job)
    assert (job.logs, job.status) == ("job output", JobStatus.finished)


def test_retrieving_all_jobs_while_adding_job(growing_job_db):
    """List all jobs while another one is being added."""
    job_db = growing_job_db(
        "kubernetes",
        docker_img="image",
        job_id="first-job",
        max_restart_count=0,
        restart_count=0,
    )
    with patch("reana_job_controller.job_db.JOB_DB", job_db):
        jobs = retrieve_all_jobs()

    assert [list(job) for job in jobs] == [["first-job"]]
    assert "added-job" in job_db
