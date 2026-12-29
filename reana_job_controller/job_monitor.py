# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2019, 2020, 2021, 2022, 2023, 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Job monitoring wrapper."""

import json
import logging
import re
import threading
import time
import traceback
from typing import Optional, Dict

from kubernetes import client, watch
from reana_commons.config import (
    REANA_COMPONENT_PREFIX,
    REANA_RUNTIME_KUBERNETES_NAMESPACE,
)
from reana_commons.k8s.api_client import current_k8s_corev1_api_client
from reana_db.database import Session
from reana_db.models import Job, JobStatus

from reana_job_controller.config import (
    INSTANCE_LABEL,
    RUNTIME_LABEL,
    WORKFLOW_UUID_LABEL,
    COMPUTE_BACKENDS,
    HTCONDOR_MAX_MISSING_CHECKS,
    HTCONDOR_POLL_INTERVAL,
    SLURM_HEADNODE_GSS_DELEGATE_CREDENTIALS,
    SLURM_HEADNODE_GSS_HOSTNAME,
    SLURM_HEADNODE_HOST_KEYS,
    SLURM_HEADNODE_HOSTNAME,
    SLURM_HEADNODE_PORT,
    SLURM_MAX_MISSING_CHECKS,
    SLURM_POLL_INTERVAL,
    SLURM_SSH_TIMEOUT,
    SLURM_SSH_BANNER_TIMEOUT,
    SLURM_SSH_AUTH_TIMEOUT,
    C4P_LOGIN_NODE_HOST_KEYS,
    C4P_LOGIN_NODE_HOSTNAME,
    C4P_LOGIN_NODE_PORT,
    C4P_SSH_TIMEOUT,
    C4P_SSH_BANNER_TIMEOUT,
    C4P_SSH_AUTH_TIMEOUT,
)

from reana_job_controller.job_db import JOB_DB, store_job_logs, update_job_status
from reana_job_controller.kubernetes_job_manager import KubernetesJobManager
from reana_job_controller.utils import (
    SSHClient,
    singleton,
    motley_cue_auth_strategy_factory,
)


class JobMonitor:
    """Job monitor interface."""

    def __init__(self, thread_name: str, app=None):
        """Initialize REANA job monitors."""
        self.job_event_reader_thread = threading.Thread(
            name=thread_name, target=self.watch_jobs, args=(JOB_DB, app)
        )
        self.job_event_reader_thread.daemon = True
        self.job_event_reader_thread.start()
        self.job_db = JOB_DB

    def watch_jobs(self, job_db, app):
        """Monitor running jobs."""
        raise NotImplementedError


@singleton
class JobMonitorKubernetes(JobMonitor):
    """Kubernetes job monitor."""

    def __init__(self, workflow_uuid: Optional[str] = None, **kwargs):
        """Initialize Kubernetes job monitor thread."""
        self.job_manager_cls = COMPUTE_BACKENDS["kubernetes"]()
        self.workflow_uuid = workflow_uuid
        super(__class__, self).__init__(thread_name="kubernetes_job_monitor")

    def _get_remaining_jobs(
        self, compute_backend="kubernetes", statuses_to_skip=None
    ) -> Dict[str, str]:
        """Get remaining jobs according to a set of conditions.

        :param compute_backend: For which compute backend to search remaining
            jobs.
        :param statuses_to_skip: List of statuses to skip when searching for
            remaining jobs.
        :type compute_backend: str
        :type statuses_to_skip: list

        :return: Dictionary composed of backend IDs as keys and REANA job IDs
            as value.
        :rtype: dict
        """
        remaining_jobs = dict()
        statuses_to_skip = statuses_to_skip or []
        # Jobs can be added at the same time, so go through a copy.
        for job_id, job_dict in self.job_db.copy().items():
            is_remaining = (
                not self.job_db[job_id]["deleted"]
                and self.job_db[job_id]["compute_backend"] == compute_backend
                and not self.job_db[job_id]["status"] in statuses_to_skip
            )
            if is_remaining:
                remaining_jobs[job_dict["backend_job_id"]] = job_id
        return remaining_jobs

    def get_reana_job_id(self, backend_job_id: str) -> str:
        """Get REANA job ID."""
        remaining_jobs = self._get_remaining_jobs()
        return remaining_jobs[backend_job_id]

    def get_backend_job_id(self, job_pod):
        """Get the backend job id for the backend object.

        :param job_pod: Compute backend job object (Kubernetes V1Pod
            https://github.com/kubernetes-client/python/blob/master/kubernetes/docs/V1Pod.md)

        :return: Backend job ID.
        :rtype: str
        """
        return job_pod.metadata.labels["job-name"]

    def should_process_job(self, job_pod) -> bool:
        """Decide whether the job should be processed or not.

        Each job is processed only once, when it reaches a final state (either `failed` or `finished`).

        :param job_pod: Compute backend job object (Kubernetes V1Pod
            https://github.com/kubernetes-client/python/blob/master/kubernetes/docs/V1Pod.md)
        """
        remaining_jobs = self._get_remaining_jobs(
            statuses_to_skip=[
                JobStatus.finished.name,
                JobStatus.failed.name,
                JobStatus.stopped.name,
            ]
        )
        backend_job_id = self.get_backend_job_id(job_pod)
        is_job_in_remaining_jobs = backend_job_id in remaining_jobs

        job_status = self.get_job_status(job_pod)
        is_job_completed = job_status in [
            JobStatus.finished.name,
            JobStatus.failed.name,
        ]

        return is_job_in_remaining_jobs and is_job_completed

    @staticmethod
    def _get_job_container_statuses(job_pod):
        return (job_pod.status.container_statuses or []) + (
            job_pod.status.init_container_statuses or []
        )

    def clean_job(self, job_id):
        """Clean up the created Kubernetes Job.

        :param job_id: Kubernetes job ID.
        """
        try:
            logging.info("Cleaning Kubernetes job {} ...".format(job_id))
            self.job_manager_cls.stop(job_id)
            self.job_db[self.get_reana_job_id(job_id)]["deleted"] = True
        except client.rest.ApiException as e:
            logging.error(f"Error from Kubernetes API while cleaning up job: {e}")
        except Exception as e:
            logging.error(traceback.format_exc())
            logging.error("Unexpected error: {}".format(e))

    def get_job_status(self, job_pod) -> Optional[str]:
        """Get Kubernetes based REANA job status."""
        status = None
        backend_job_id = self.get_backend_job_id(job_pod)
        container_statuses = self._get_job_container_statuses(job_pod)

        if job_pod.status.phase == "Succeeded":
            # checking that all the containers are `Completed`, as sometimes there
            # can be `OOMKilled` containers that are considered as successful
            for container in container_statuses:
                try:
                    reason = container.state.terminated.reason
                except AttributeError:
                    reason = None
                if not reason:
                    logging.info(
                        f"No termination reason for container {container.name} in "
                        f"Kubernetes job {backend_job_id}, assuming successful."
                    )
                elif reason != "Completed":
                    logging.warn(
                        f"Kubernetes job id: {backend_job_id} failed, phase 'Succeeded' but "
                        f"container '{container.name}' was terminated because of '{reason}'."
                    )
                    status = JobStatus.failed.name

            if not status:
                logging.info("Kubernetes job id: {} succeeded.".format(backend_job_id))
                status = JobStatus.finished.name

        elif job_pod.status.phase == "Failed":
            logging.info("Kubernetes job id: {} failed.".format(backend_job_id))
            status = JobStatus.failed.name

        elif job_pod.status.phase == "Pending":
            for container in container_statuses:
                reason = None
                message = None
                try:
                    reason = container.state.waiting.reason
                    message = container.state.waiting.message
                except AttributeError:
                    pass

                if not reason:
                    continue

                if "ErrImagePull" in reason:
                    logging.warn(
                        f"Container {container.name} in Kubernetes job {backend_job_id} "
                        "failed to fetch image."
                    )
                    status = JobStatus.failed.name
                elif "InvalidImageName" in reason:
                    logging.warn(
                        f"Container {container.name} in Kubernetes job {backend_job_id} "
                        "failed due to invalid image name."
                    )
                    status = JobStatus.failed.name
                elif "CreateContainerConfigError" in reason:
                    logging.warn(
                        f"Container {container.name} in Kubernetes job {backend_job_id} "
                        f"failed due to container configuration error: {message}"
                    )
                    status = JobStatus.failed.name

        return status

    def watch_jobs(self, job_db, app=None):
        """Open stream connection to k8s apiserver to watch all jobs status.

        :param job_db: Dictionary which contains all current jobs.
        """
        while True:
            logging.info("Starting a new stream request to watch Jobs")
            try:
                w = watch.Watch()
                for event in w.stream(
                    current_k8s_corev1_api_client.list_namespaced_pod,
                    namespace=REANA_RUNTIME_KUBERNETES_NAMESPACE,
                    label_selector=(
                        f"{WORKFLOW_UUID_LABEL}={self.workflow_uuid},"
                        f"{RUNTIME_LABEL}=job,"
                        f"{INSTANCE_LABEL}={REANA_COMPONENT_PREFIX}"
                    ),
                ):
                    logging.info("New Pod event received: {0}".format(event["type"]))
                    job_pod = event["object"]

                    # Each job is processed once, when reaching a final state
                    # (either successfully or not)
                    if self.should_process_job(job_pod):
                        job_status = self.get_job_status(job_pod)
                        backend_job_id = self.get_backend_job_id(job_pod)
                        reana_job_id = self.get_reana_job_id(backend_job_id)

                        if job_status == JobStatus.failed.name:
                            self.log_disruption(
                                event["object"].status.conditions, backend_job_id
                            )

                        # Do not keep the logs in a variable of this endless loop.
                        store_job_logs(
                            reana_job_id,
                            self.job_manager_cls.get_logs(
                                backend_job_id, job_pod=job_pod
                            ),
                        )
                        update_job_status(reana_job_id, job_status)

                        if JobStatus.should_cleanup_job(job_status):
                            self.clean_job(backend_job_id)
            except client.rest.ApiException as e:
                logging.exception(
                    f"Error from Kubernetes API while watching jobs pods: {e}"
                )
            except Exception as e:
                logging.error(traceback.format_exc())
                logging.error("Unexpected error: {}".format(e))

    def log_disruption(self, conditions, backend_job_id):
        """Log disruption message from Kubernetes event conditions.

        Usually it is pod eviction but can be any of https://kubernetes.io/docs/concepts/workloads/pods/disruptions/#pod-disruption-conditions.

        :param conditions: List of Kubernetes event conditions.
        :param backend_job_id: Backend job ID.
        """
        disruption_target = next(
            (item for item in conditions if item.type == "DisruptionTarget"),
            None,
        )
        if disruption_target:
            logging.warn(
                f"{disruption_target.reason}: Job {backend_job_id} was disrupted: {disruption_target.message}"
            )


condorJobStatus = {
    "Unexpanded": 0,
    "Idle": 1,
    "Running": 2,
    "Removed": 3,
    "Completed": 4,
    "Held": 5,
    "Submission_Error": 6,
}


@singleton
class JobMonitorHTCondorCERN(JobMonitor):
    """HTCondor jobs monitor CERN."""

    def __init__(self, app=None, **kwargs):
        """Initialize HTCondor job monitor thread."""
        self.job_manager_cls = COMPUTE_BACKENDS["htcondorcern"]()
        super(__class__, self).__init__(thread_name="htcondor_job_monitor", app=app)

    def format_condor_job_que_query(self, backend_job_ids):
        """Format HTCondor job que query."""
        base_query = "ClusterId == {} ||"
        query = ""
        for job_id in backend_job_ids:
            query += base_query.format(job_id)
        return query[:-2]

    def _finalise_completed_job(self, job_id, job_dict, condor_job, app):
        """Retrieve a completed HTCondor job and publish its final status."""
        backend_job_id = job_dict["backend_job_id"]
        job_manager = job_dict["obj"]
        exit_code = condor_job.get("ExitCode", condor_job.get("ExitStatus"))
        final_status = "finished" if exit_code == 0 else "failed"
        logs = ""

        if final_status == "failed":
            logging.info(
                "Job job_id: {0}, condor_job_id: {1} failed".format(
                    job_id, backend_job_id
                )
            )

        try:
            app.htcondor_executor.submit(
                self.job_manager_cls.spool_output,
                backend_job_id,
            ).result()
        except Exception as error:
            final_status = "failed"
            logs = (
                "Failed to retrieve output for REANA job {0} from HTCondor "
                "job {1}: {2}".format(job_id, backend_job_id, error)
            )
            logging.error(logs, exc_info=True)
            job_manager.stop(backend_job_id)
            job_manager.cleanup_file_transfer()
        else:
            try:
                job_logs = app.htcondor_executor.submit(
                    self.job_manager_cls.get_logs,
                    backend_job_id,
                    workspace=job_manager.file_transfer_workspace,
                )
                logs = job_logs.result()
            except Exception as error:
                final_status = "failed"
                logs = (
                    "Failed to capture output logs for REANA job {0} from "
                    "HTCondor job {1}: {2}".format(job_id, backend_job_id, error)
                )
                logging.error(logs, exc_info=True)
            try:
                job_manager.promote_output()
            except Exception as error:
                final_status = "failed"
                promotion_error = (
                    "Failed to promote output for REANA job {0} from HTCondor "
                    "job {1}: {2}".format(job_id, backend_job_id, error)
                )
                logs = "{0}\n{1}".format(logs, promotion_error)
                logging.error(promotion_error, exc_info=True)
                job_manager.cleanup_file_transfer()

        store_job_logs(job_id, logs)
        update_job_status(job_id, final_status)
        job_dict["deleted"] = True

    def _fail_job(self, job_id, job_dict, message, reason=None):
        """Publish the failure of a job, unless REANA itself is stopping it."""
        if job_dict.get("stopping"):
            return
        message = "{0}: {1}".format(message, reason) if reason else message + "."
        logging.error(message)
        store_job_logs(job_id, message)
        update_job_status(job_id, "failed")
        job_dict["obj"].cleanup_file_transfer()
        job_dict["deleted"] = True

    def _check_job(self, job_id, job_dict, condor_jobs, app):
        """Publish the final status of a job if it has ended, was held or is lost."""
        ignore_hold_codes = [35, 16]
        backend_job_id = job_dict["backend_job_id"]
        name = "HTCondor job {}".format(backend_job_id)
        condor_job = next(
            (job for job in condor_jobs if job["ClusterId"] == backend_job_id), None
        )
        is_in_queue = condor_job is not None
        if not is_in_queue:
            condor_job = app.htcondor_executor.submit(
                self.job_manager_cls.find_job_in_history, backend_job_id
            ).result()

        if condor_job is None:
            missing_checks = job_dict.get("missing_checks", 0) + 1
            job_dict["missing_checks"] = missing_checks
            logging.warning(
                "%s is neither in the queue nor in the history (check %s of %s).",
                name,
                missing_checks,
                HTCONDOR_MAX_MISSING_CHECKS,
            )
            if missing_checks >= HTCONDOR_MAX_MISSING_CHECKS:
                self._fail_job(
                    job_id,
                    job_dict,
                    name + " was lost, as HTCondor does not know it any more",
                )
            return

        job_dict["missing_checks"] = 0
        if condor_job["JobStatus"] == condorJobStatus["Removed"]:
            self._fail_job(
                job_id, job_dict, name + " was removed", condor_job.get("RemoveReason")
            )
        elif not is_in_queue:
            self._fail_job(
                job_id, job_dict, name + " was found in history", str(condor_job)
            )
        elif condor_job["JobStatus"] == condorJobStatus["Completed"]:
            self._finalise_completed_job(job_id, job_dict, condor_job, app)
        elif (
            condor_job["JobStatus"] == condorJobStatus["Held"]
            and int(condor_job["HoldReasonCode"]) not in ignore_hold_codes
        ):
            self.job_manager_cls.stop(backend_job_id)
            self._fail_job(
                job_id,
                job_dict,
                "{0} was held with reason code {1}".format(
                    name, condor_job["HoldReasonCode"]
                ),
                condor_job.get("HoldReason"),
            )

    def watch_jobs(self, job_db, app):
        """Watch currently running HTCondor jobs.

        :param job_db: Dictionary which contains all current jobs.
        """
        statuses_to_skip = ["finished", "failed", "stopped"]
        while True:
            try:
                logging.info("Starting a new stream request to watch Condor Jobs")
                # Jobs can be added at the same time, so go through a copy. Use the
                # same one below, as HTCondor is asked only about these jobs.
                current_jobs = job_db.copy().items()
                backend_job_ids = [
                    job_dict["backend_job_id"]
                    for id, job_dict in current_jobs
                    if not job_db[id]["deleted"]
                    and job_db[id]["compute_backend"] == "htcondorcern"
                ]
                future_condor_jobs = app.htcondor_executor.submit(
                    query_condor_jobs, app, backend_job_ids
                )
                condor_jobs = future_condor_jobs.result()
                for job_id, job_dict in current_jobs:
                    if (
                        job_db[job_id]["deleted"]
                        or job_db[job_id]["compute_backend"] != "htcondorcern"
                        or job_db[job_id]["status"] in statuses_to_skip
                    ):
                        continue
                    try:
                        self._check_job(job_id, job_dict, condor_jobs, app)
                    except Exception as error:
                        logging.error(
                            "Could not check HTCondor job {0}: {1}".format(
                                job_dict["backend_job_id"], error
                            ),
                            exc_info=True,
                        )
                time.sleep(HTCONDOR_POLL_INTERVAL)
            except Exception as e:
                logging.error("Unexpected error: {}".format(e), exc_info=True)
                time.sleep(HTCONDOR_POLL_INTERVAL)


slurmJobStatus = {
    "failed": [
        "BOOT_FAIL",
        "CANCELLED",
        "DEADLINE",
        "FAILED",
        "NODE_FAIL",
        "OUT_OF_MEMORY",
        "PREEMPTED",
        "TIMEOUT",
        "SUSPENDED",
        "STOPPED",
    ],
    "finished": ["COMPLETED"],
    "running": ["CONFIGURING", "COMPLETING", "RUNNING", "STAGE_OUT"],
    "idle": [
        "PENDING",
        "REQUEUE_FED",
        "REQUEUE_HOLD",
        "RESV_DEL_HOLD",
        "REQUEUED",
        "RESIZING",
    ],
    # 'REVOKED',
    # 'SIGNALING',
    # 'SPECIAL_EXIT',
}


@singleton
class JobMonitorSlurmCERN(JobMonitor):
    """Slurm jobs monitor CERN."""

    def __init__(self, **kwargs):
        """Initialize Slurm job monitor thread."""
        self.job_manager_cls = COMPUTE_BACKENDS["slurmcern"]()
        super(__class__, self).__init__(thread_name="slurm_job_monitor")

    @staticmethod
    def _get_job_state(slurm_connection, slurm_job_id):
        """Return the state of a job, or ``None`` if Slurm has lost it.

        Slurm forgets finished jobs after a while. Their final state is then
        available only in the accounting, which some clusters do not have.
        """
        try:
            job = slurm_connection.exec_command(f"scontrol show job {slurm_job_id}")
        except Exception as error:
            if "Invalid job id specified" not in str(error):
                raise
        else:
            state = re.search(r"^\s*JobState=(\w+)", job, re.MULTILINE)
            if not state:
                raise ValueError(f"unexpected answer from Slurm: {job!r}")
            return state.group(1)
        try:
            # The state can have details, such as "CANCELLED by 1000".
            states = slurm_connection.exec_command(
                f"sacct -j {slurm_job_id} -X -n -P -o State"
            ).split()
        except Exception as error:
            if "Slurm accounting storage is disabled" not in str(error):
                raise
            return None
        # A job that has not ended according to the accounting is lost too.
        final_states = set(slurmJobStatus["finished"] + slurmJobStatus["failed"])
        final_states -= {"SUSPENDED", "STOPPED"}
        return states[0] if states and states[0] in final_states else None

    def _check_job(self, job_db, job_id, slurm_job_id, slurm_connection):
        """Publish the final status of a job if it has ended or is lost."""
        state = self._get_job_state(slurm_connection, slurm_job_id)
        job_dict = job_db[job_id]
        if job_dict.get("stopping"):
            # REANA itself is stopping the job and takes care of its status.
            return
        if state is None:
            job_dict["missing_checks"] = job_dict.get("missing_checks", 0) + 1
            logging.warning(
                "Slurm job %s is unknown to Slurm (check %s of %s).",
                slurm_job_id,
                job_dict["missing_checks"],
                SLURM_MAX_MISSING_CHECKS,
            )
            if job_dict["missing_checks"] >= SLURM_MAX_MISSING_CHECKS:
                message = (
                    f"Slurm job {slurm_job_id} was lost, as Slurm does not know it "
                    "any more."
                )
                self._finish_job(job_dict, job_id, slurm_job_id, "failed", message)
            return

        job_dict["missing_checks"] = 0
        for status in ("finished", "failed"):
            if state in slurmJobStatus[status]:
                self._finish_job(job_dict, job_id, slurm_job_id, status)

    def _finish_job(self, job_dict, job_id, slurm_job_id, status, message=""):
        """Store the outputs, status and logs of a job that has ended."""
        self.job_manager_cls.get_outputs()
        if job_dict.get("stopping"):
            # The workflow was stopped during the download.
            return
        update_job_status(job_id, status)
        job_dict["deleted"] = True
        logs = self.job_manager_cls.get_logs(
            backend_job_id=slurm_job_id,
            workspace=job_dict["obj"].workflow_workspace,
        )
        if message:
            logs = f"{logs}\n{message}" if logs else message
        store_job_logs(job_id, logs)

    def watch_jobs(self, job_db, app=None):
        """Use SSH connection to slurm submitnode to monitor jobs.

        :param job_db: Dictionary which contains all running jobs.
        """
        slurm_connection = SSHClient(
            hostname=SLURM_HEADNODE_HOSTNAME,
            gss_host=SLURM_HEADNODE_GSS_HOSTNAME,
            host_keys=SLURM_HEADNODE_HOST_KEYS,
            gss_deleg_creds=SLURM_HEADNODE_GSS_DELEGATE_CREDENTIALS,
            port=SLURM_HEADNODE_PORT,
            timeout=SLURM_SSH_TIMEOUT,
            banner_timeout=SLURM_SSH_BANNER_TIMEOUT,
            auth_timeout=SLURM_SSH_AUTH_TIMEOUT,
        )
        statuses_to_skip = ["finished", "failed", "stopped"]
        while True:
            logging.debug("Starting a new stream request to watch Jobs")
            try:
                slurm_jobs = {}
                # Jobs can be added at the same time, so go through a copy.
                for id, job_dict in job_db.copy().items():
                    if (
                        not job_db[id]["deleted"]
                        and job_db[id]["compute_backend"] == "slurmcern"
                        and not job_db[id]["status"] in statuses_to_skip
                    ):
                        slurm_jobs[job_dict["backend_job_id"]] = id
                for slurm_job_id, job_id in slurm_jobs.items():
                    try:
                        self._check_job(job_db, job_id, slurm_job_id, slurm_connection)
                    except Exception as error:
                        logging.error(
                            f"Could not check Slurm job {slurm_job_id}: {error}",
                            exc_info=True,
                        )
            except Exception as e:
                logging.error("Unexpected error: {}".format(e), exc_info=True)
            time.sleep(SLURM_POLL_INTERVAL)


@singleton
class JobMonitorCompute4PUNCH(JobMonitor):
    """HTCondor jobs monitor Compute4PUNCH."""

    SPOOLING_INPUT_FILES = "16"

    def __init__(self, **kwargs):
        """Initialize Compute4PUNCH job monitor thread."""
        self.job_manager_cls = COMPUTE_BACKENDS["compute4punch"]()
        super(__class__, self).__init__(thread_name="compute4punch_job_monitor")

    def watch_jobs(self, job_db, app=None):
        """
        Use SSH connection to Compute4PUNCH login node to monitor jobs.

        :param job_db: Dictionary which contains all running jobs.
        """
        c4p_connection = SSHClient(
            hostname=C4P_LOGIN_NODE_HOSTNAME,
            port=C4P_LOGIN_NODE_PORT,
            host_keys=C4P_LOGIN_NODE_HOST_KEYS,
            timeout=C4P_SSH_TIMEOUT,
            banner_timeout=C4P_SSH_BANNER_TIMEOUT,
            auth_timeout=C4P_SSH_AUTH_TIMEOUT,
            auth_strategy=motley_cue_auth_strategy_factory(
                hostname=C4P_LOGIN_NODE_HOSTNAME
            ),
        )

        while True:
            logging.debug(
                "Starting a new stream request to watch Jobs on Compute4PUNCH"
            )
            try:
                # Jobs can be added at the same time, so go through a copy.
                c4p_job_mapping = {
                    job_dict["backend_job_id"]: reana_job_id
                    for reana_job_id, job_dict in job_db.copy().items()
                    if filter_jobs_to_watch(
                        reana_job_id, job_db, compute_backend="compute4punch"
                    )
                }
                c4p_job_statuses = query_c4p_jobs(
                    *c4p_job_mapping.keys(), ssh_client=c4p_connection
                )
                logging.info(
                    "Compute4PUNCH JobStatuses: %s",
                    {
                        jid: job.get("JobStatus")
                        for jid, job in c4p_job_statuses.items()
                    },
                )
                for c4p_job_id, reana_job_id in c4p_job_mapping.items():
                    if job_db[reana_job_id].get("stopping"):
                        # Shutdown owns the job's status and logs.
                        continue
                    job_status = None
                    try:
                        job = c4p_job_statuses[c4p_job_id]
                        c4p_job_status = job["JobStatus"]
                        logging.debug(f"JobStatus of {c4p_job_id} is {c4p_job_status}")
                    except KeyError:
                        msg = f"Job {c4p_job_id} was not found on "
                        msg += f"{C4P_LOGIN_NODE_HOSTNAME}. Assuming it has failed."
                        logging.warning(msg)
                        job_status = "failed"
                        update_job_status(reana_job_id, job_status)
                        job_db[reana_job_id]["deleted"] = True
                        store_job_logs(logs=msg, job_id=reana_job_id)
                    else:
                        if c4p_job_status == str(condorJobStatus["Completed"]):
                            if job["ExitCode"] == "0":
                                job_status = "finished"
                            else:
                                job_status = "failed"
                        elif c4p_job_status == str(condorJobStatus["Held"]):
                            code = job["HoldReasonCode"]
                            if code == self.SPOOLING_INPUT_FILES:
                                continue
                            job_status = "failed"
                        elif c4p_job_status == str(condorJobStatus["Removed"]):
                            # condor_rm may have succeeded before SSH disconnected.
                            job_status = "failed"
                        else:
                            continue
                        if job_status in ("failed", "finished"):
                            self._finish_job(
                                job_db,
                                reana_job_id,
                                c4p_job_id,
                                job_status,
                                c4p_connection,
                                job,
                            )
            except Exception as ex:
                logging.error("Unexpected error: {}".format(ex), exc_info=True)
            time.sleep(120)

    def _finish_job(
        self,
        job_db,
        reana_job_id,
        c4p_job_id,
        job_status,
        c4p_connection,
        job,
    ):
        """Store the outputs, status and logs of a completed job.

        If the connection fails, the job is left to the next iteration. A job
        whose outputs cannot all be stored has failed.
        """
        job_dict = job_db[reana_job_id]
        workflow_workspace = job_dict["obj"].workflow_workspace
        try:
            failed_outputs = self.job_manager_cls.get_outputs(
                c4p_connection=c4p_connection,
                src=self.job_manager_cls.C4P_WORKSPACE_PATH,
                dest=workflow_workspace,
            )
        except Exception:
            logging.exception(f"Could not download the outputs of job {c4p_job_id}.")
            return
        if job_dict.get("stopping"):
            return
        try:
            logs = self.job_manager_cls.get_logs(
                backend_job_id=c4p_job_id, workspace=workflow_workspace
            )
        except Exception as error:
            logging.exception(f"Could not read the logs of job {c4p_job_id}.")
            logs = f"The job logs could not be read: {error}"
        if job["JobStatus"] == str(condorJobStatus["Held"]):
            # Keep the hold visible until output retrieval succeeds.
            if job_dict.get("stopping"):
                return
            try:
                self.job_manager_cls.remove_job(c4p_connection, c4p_job_id)
            except Exception:
                logging.exception(f"Could not remove held job {c4p_job_id}.")
                return
        if job["JobStatus"] in (
            str(condorJobStatus["Held"]),
            str(condorJobStatus["Removed"]),
        ):
            code = job.get("HoldReasonCode")
            reason = job.get("HoldReason")
            if code == self.SPOOLING_INPUT_FILES:
                # Removed jobs can retain a transient hold from input spooling.
                code, reason = None, None
            if code or job["JobStatus"] == str(condorJobStatus["Held"]):
                logs += f"\nJob {c4p_job_id} was held"
                if code:
                    logs += f" with reason code {code}"
            else:
                logs += f"\nJob {c4p_job_id} was removed"
            if reason:
                logs += f": {reason}"
        if failed_outputs:
            job_status = "failed"
            logs += "\nThe following outputs could not be stored in the workspace: "
            logs += ", ".join(sorted(failed_outputs))
        if job_dict.get("stopping"):
            # Shutdown may have started while reading logs or removing the job.
            return
        update_job_status(reana_job_id, job_status)
        job_dict["deleted"] = True
        store_job_logs(logs=logs, job_id=reana_job_id)


def query_c4p_jobs(*backend_job_ids: str, ssh_client: SSHClient):
    """
    Query status information of backend jobs on Compute4PUNCH.

    :param backend_job_ids: List of job ids to query on Compute4PUNCH
    :type backend_job_ids: str
    :param ssh_client: SSH client used to communicate with Compute4PUNCH
    """
    if not backend_job_ids:
        return {}

    # HoldReason can contain tabs, quotes and newlines. Request JSON so a
    # reason cannot change the fields or consume another job.
    attributes = (
        "JobStatus",
        "ClusterId",
        "ProcId",
        "ExitCode",
        "HoldReasonCode",
        "HoldReason",
    )
    projection = attributes + ("LastJobStatus", "LastHoldReasonCode", "LastHoldReason")
    args = f"{' '.join(backend_job_ids)} -json -attributes {','.join(projection)}"
    output = ssh_client.exec_command(f"condor_q {args} && condor_history {args}")

    # Keep one SSH round trip. Each command writes its own array, but condor_q
    # can also write nothing if all the jobs have left the queue.
    decoder = json.JSONDecoder()
    output = output.lstrip()
    c4p_queue = {}
    while output:
        ads, end = decoder.raw_decode(output)
        output = output[end:].lstrip()
        for ad in ads:
            # condor_rm can move both hold fields to LastHoldReason*.
            # A released job can retain them even after it resumes running.
            if (
                ad.get("JobStatus") == condorJobStatus["Removed"]
                and ad.get("LastJobStatus") == condorJobStatus["Held"]
                and ad.get("HoldReasonCode") is None
                and not ad.get("HoldReason")
            ):
                ad["HoldReasonCode"] = ad.get("LastHoldReasonCode")
                ad["HoldReason"] = ad.get("LastHoldReason")
            # The monitor compares status and exit codes as strings.
            row = {
                key: str(ad[key]) if ad.get(key) is not None else None
                for key in attributes
            }
            row["JobId"] = f"{ad['ClusterId']}.{ad['ProcId']}"
            c4p_queue[row["JobId"]] = row

    return c4p_queue


def filter_jobs_to_watch(
    id, job_db, compute_backend, statuses_to_skip=("finished", "failed", "stopped")
):
    """
    Filter jobs to watch for job completion.

    :param id: REANA job id
    :type id: str
    :param job_db: REANA job database
    :type job_db: JOB_DB
    :param compute_backend: REANA compute backend used
    :type compute_backend: str
    :param statuses_to_skip: REANA job statuses to skip
    :type statuses_to_skip: tuple[str]
    """
    return job_db[id]["compute_backend"] == compute_backend and not (
        job_db[id]["deleted"] or job_db[id]["status"] in statuses_to_skip
    )


def format_condor_job_que_query(backend_job_ids):
    """Format HTCondor job que query."""
    base_query = "ClusterId == {} ||"
    query = ""
    for job_id in backend_job_ids:
        query += base_query.format(job_id)
    return query[:-2]


def query_condor_jobs(app, backend_job_ids):
    """Query condor jobs."""
    if not backend_job_ids:
        # HTCondor would return all jobs in the queue for an empty constraint.
        return []

    ads = [
        "ClusterId",
        "JobStatus",
        "ExitCode",
        "ExitStatus",
        "HoldReasonCode",
        "HoldReason",
        "RemoveReason",
    ]
    query = format_condor_job_que_query(backend_job_ids)
    htcondorcern_job_manager_cls = COMPUTE_BACKENDS["htcondorcern"]()
    schedd = htcondorcern_job_manager_cls._get_schedd()
    logging.info("Querying jobs {}".format(backend_job_ids))
    condor_jobs = schedd.query(constraint=query, projection=ads)
    return condor_jobs
