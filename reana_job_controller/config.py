# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Flask application configuration."""

from distutils.util import strtobool
import json
import os
import secrets

from reana_commons.config import REANA_COMPONENT_PREFIX

from werkzeug.utils import import_string


def _get_positive_integer(name, default):
    """Read an environment variable that must be a positive integer."""
    value = os.getenv(name, default)
    if not value.isdecimal() or int(value) < 1:
        raise ValueError(
            "{0} must be a positive integer, not {1!r}".format(name, value)
        )
    return int(value)


REANA_DB_CLOSE_POOL_CONNECTIONS = bool(
    strtobool(os.getenv("REANA_DB_CLOSE_POOL_CONNECTIONS", "false"))
)
"""Determine whether to close each database connection when it is returned to the pool."""

SECRET_KEY = os.getenv("REANA_SECRET_KEY", secrets.token_hex())
"""Secret key used for the application user sessions.

A new random key is generated on every start of job-controller, but this is not an
issues as job-controller is never restarted (and thus the secret never changes)
during the execution of a single workflow."""

CACHE_ENABLED = False
"""Determines if jobs caching is enabled."""

WORKFLOW_STATUS_SHUTDOWN_WAIT = float(
    os.getenv("REANA_JOB_CONTROLLER_SHUTDOWN_STATUS_WAIT", "60")
)
"""Seconds that the job controller waits at shutdown for the final workflow status.

A workflow engine terminated together with the job controller publishes its
final status through the job controller, which keeps serving meanwhile. The
default matches the time within which workflow engines send a status event.
A shorter termination grace period of the pod ends the wait earlier."""

DASK_SCHEDULER_URI = os.getenv("DASK_SCHEDULER_URI", "tcp://127.0.0.1:8080")
"""Address of the Dask Scheduler."""

SHARED_VOLUME_PATH_ROOT = os.getenv("SHARED_VOLUME_PATH_ROOT", "/var/reana")
"""Root path of the shared volume ."""

COMPUTE_BACKENDS = {
    "kubernetes": lambda: import_string(
        "reana_job_controller.kubernetes_job_manager.KubernetesJobManager"
    ),
    "htcondorcern": lambda: import_string(
        "reana_job_controller.htcondorcern_job_manager.HTCondorJobManagerCERN"
    ),
    "slurmcern": lambda: import_string(
        "reana_job_controller.slurmcern_job_manager.SlurmJobManagerCERN"
    ),
    "compute4punch": lambda: import_string(
        "reana_job_controller.compute4punch_job_manager.Compute4PUNCHJobManager"
    ),
}
"""Supported job compute backends and corresponding management class."""

JOB_MONITORS = {
    "kubernetes": lambda: import_string(
        "reana_job_controller.job_monitor.JobMonitorKubernetes"
    ),
    "htcondorcern": lambda: import_string(
        "reana_job_controller.job_monitor.JobMonitorHTCondorCERN"
    ),
    "slurmcern": lambda: import_string(
        "reana_job_controller.job_monitor.JobMonitorSlurmCERN"
    ),
    "compute4punch": lambda: import_string(
        "reana_job_controller.job_monitor.JobMonitorCompute4PUNCH"
    ),
}
"""Classes responsible for monitoring specific backend jobs"""


DEFAULT_COMPUTE_BACKEND = "kubernetes"
"""Default job compute backend."""

SUPPORTED_COMPUTE_BACKENDS = os.getenv(
    "COMPUTE_BACKENDS", DEFAULT_COMPUTE_BACKEND
).split(",")
"""List of supported compute backends provided as docker build arg."""

REANA_VETTED_CONTAINER_IMAGES = json.loads(
    os.getenv(
        "REANA_VETTED_CONTAINER_IMAGES",
        '{"enabled": false, "allowlist": []}',
    )
)
"""Container images that users are allowed to use in their workflows."""


VOMSPROXY_CONTAINER_IMAGE = os.getenv(
    "VOMSPROXY_CONTAINER_IMAGE", "docker.io/reanahub/reana-auth-vomsproxy:1.3.1"
)
"""Default docker image of VOMSPROXY sidecar container."""

VOMSPROXY_CONTAINER_NAME = "voms-proxy"
"""Name of VOMSPROXY sidecar container."""

VOMSPROXY_CERT_CACHE_LOCATION = "/vomsproxy_cache/"
"""Directory of voms-proxy certificate cache.

This directory is shared between job & VOMSPROXY container."""

VOMSPROXY_CERT_CACHE_FILENAME = "x509up_proxy"
"""Name of the voms-proxy certificate cache file."""

RUCIO_CONTAINER_IMAGE = os.getenv(
    "RUCIO_CONTAINER_IMAGE", "docker.io/reanahub/reana-auth-rucio:1.1.1"
)
"""Default docker image of RUCIO sidecar container."""

RUCIO_CONTAINER_NAME = "reana-auth-rucio"
"""Name of RUCIO sidecar container."""

RUCIO_CACHE_LOCATION = "/rucio_cache/"
"""Directory of Rucio cache.

This directory is shared between job & Rucio container."""

RUCIO_CFG_CACHE_FILENAME = "rucio.cfg"
"""Name of the RUCIO configuration cache file."""

RUCIO_CERN_BUNDLE_CACHE_FILENAME = "CERN-bundle.pem"
"""Name of the CERN Bundle cache file."""

IMAGE_PULL_SECRETS = os.getenv("IMAGE_PULL_SECRETS", "").split(",")
"""Docker image pull secrets which allow the usage of private images."""

REANA_KUBERNETES_JOBS_CPU_REQUEST = os.getenv("REANA_KUBERNETES_JOBS_CPU_REQUEST")
"""Default cpu request for user job containers.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-cpu.
"""

REANA_KUBERNETES_JOBS_CPU_LIMIT = os.getenv("REANA_KUBERNETES_JOBS_CPU_LIMIT")
"""Default cpu limit for user job containers. Exceeding this limit will terminate the container.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-cpu.
"""

REANA_KUBERNETES_JOBS_MEMORY_REQUEST = os.getenv("REANA_KUBERNETES_JOBS_MEMORY_REQUEST")
"""Default memory request for user job containers.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-memory.
"""

REANA_KUBERNETES_JOBS_MEMORY_LIMIT = os.getenv("REANA_KUBERNETES_JOBS_MEMORY_LIMIT")
"""Default memory limit for user job containers. Exceeding this limit will terminate the container.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-memory.
"""

REANA_KUBERNETES_JOBS_MAX_USER_CPU_REQUEST = os.getenv(
    "REANA_KUBERNETES_JOBS_MAX_USER_CPU_REQUEST"
)
"""Maximum custom CPU request that users can assign to their job containers via
``kubernetes_cpu_request`` in reana.yaml.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-cpu.
"""

REANA_KUBERNETES_JOBS_MAX_USER_CPU_LIMIT = os.getenv(
    "REANA_KUBERNETES_JOBS_MAX_USER_CPU_LIMIT"
)
"""Maximum custom CPU limit that users can assign to their job containers via
``kubernetes_cpu_limit`` in reana.yaml. Exceeding this limit will terminate the container.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-cpu.
"""

REANA_KUBERNETES_JOBS_MAX_USER_MEMORY_REQUEST = os.getenv(
    "REANA_KUBERNETES_JOBS_MAX_USER_MEMORY_REQUEST"
)
"""Maximum custom memory request that users can assign to their job containers via
``kubernetes_memory_request`` in reana.yaml.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-memory.
"""

REANA_KUBERNETES_JOBS_MAX_USER_MEMORY_LIMIT = os.getenv(
    "REANA_KUBERNETES_JOBS_MAX_USER_MEMORY_LIMIT"
)
"""Maximum custom memory limit that users can assign to their job containers via
``kubernetes_memory_limit`` in reana.yaml. Exceeding this limit will terminate the container.

Please see the following URL for possible values
https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#meaning-of-memory.
"""

REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT = os.getenv("REANA_KUBERNETES_JOBS_TIMEOUT_LIMIT")
"""Default timeout for user's job. Exceeding this time will terminate the job.

Please see the following URL for more details
https://kubernetes.io/docs/concepts/workloads/controllers/job/#job-termination-and-cleanup.
"""

REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT = os.getenv(
    "REANA_KUBERNETES_JOBS_MAX_USER_TIMEOUT_LIMIT"
)
"""Maximum custom timeout that users can assign to their job.

Please see the following URL for more details
https://kubernetes.io/docs/concepts/workloads/controllers/job/#job-termination-and-cleanup.
"""

REANA_KUBERNETES_JOBS_MIN_USER_UID = int(
    os.getenv("REANA_KUBERNETES_JOBS_MIN_USER_UID", 100)
)
"""Minimum accepted user runtime container UID that users can assign to their job
containers via ``kubernetes_uid`` in ``reana.yaml``. Jobs requesting a smaller
UID are refused at submission time with a clear error message.

The default value of 100 blocks the root user (UID 0) and the statically
reserved 1-99 system-user range. Cluster administrators can raise this minimum
to align with Pod Security Standards "restricted" expectations.
"""

REANA_KUBERNETES_JOBS_READ_ONLY_ROOT_FILESYSTEM = bool(
    strtobool(os.getenv("REANA_KUBERNETES_JOBS_READ_ONLY_ROOT_FILESYSTEM", "false"))
)
"""Whether to mount a read-only root filesystem in user job pods.

When enabled, writes to paths inside the container image are rejected while
mounted workspace volumes remain writable. Ephemeral ``emptyDir`` scratch
volumes are mounted at ``/tmp`` and ``/.cache`` so that software using these
paths keeps working; writes there are per-pod and discarded when the job
finishes. Host-path mounts default to read-only unless a mount sets
``readOnly: false``.
"""

REANA_KUBERNETES_JOBS_SCRATCH_VOLUME_SIZE_LIMIT = os.getenv(
    "REANA_KUBERNETES_JOBS_SCRATCH_VOLUME_SIZE_LIMIT", "5Gi"
)
"""Size limit of each scratch volume mounted in read-only root filesystem jobs.

The limit applies to each scratch volume separately. Kubernetes measures the
usage periodically and evicts a job pod that goes over the limit. This reduces
the risk that a job fills the local disk of its node, but it is not a hard
quota: a job can write more than the limit before the eviction. An empty
value disables the limit.
"""

HTCONDOR_POLL_INTERVAL = _get_positive_integer("HTCONDOR_POLL_INTERVAL", "120")
"""Seconds to wait between two checks of the HTCondor jobs."""

HTCONDOR_MAX_MISSING_CHECKS = _get_positive_integer("HTCONDOR_MAX_MISSING_CHECKS", "3")
"""Number of checks after which a job unknown to HTCondor is marked as failed.

Failed queries do not count.
"""

SLURM_HEADNODE_HOSTNAME = os.getenv("SLURM_HOSTNAME", "hpc-batch.cern.ch")
"""Hostname of SLURM head-node used for job management via SSH."""

SLURM_HEADNODE_GSS_HOSTNAME = os.getenv("SLURM_GSS_HOSTNAME")
"""Hostname of SLURM head-node Kerberos service principal used for SSH GSSAPI authentication."""

SLURM_HEADNODE_GSS_DELEGATE_CREDENTIALS = bool(
    strtobool(os.getenv("SLURM_GSS_DELEGATE_CREDENTIALS") or "true")
)
"""Whether to delegate the Kerberos credentials of users to the SLURM head node.

SLURM jobs may need them to access storage systems such as EOS. Delegation can
be turned off if the jobs do not access such systems."""

SLURM_HEADNODE_PORT = os.getenv("SLURM_CLUSTER_PORT", "22")
"""Port of SLURM head node."""

SLURM_HEADNODE_HOST_KEYS = os.getenv("SLURM_HOST_KEYS", "")
"""Accepted SSH host keys of the SLURM head node, one per line.

Each line is a public key, such as ``ecdsa-sha2-nistp256 AAAA...``, optionally
preceded by host names as in the output of ``ssh-keyscan``. If set, connections
to a head node presenting any other key are refused. The keys apply to all the
nodes behind ``SLURM_HOSTNAME``. If empty, any host key is accepted."""

SLURM_PARTITION = os.getenv("SLURM_PARTITION", "photon")
"""Default slurm partition."""

SLURM_JOB_TIMELIMIT = os.getenv("SLURM_JOB_TIMELIMIT", "60")
"""Default SLURM job timelimit.

Acceptable time formats include "minutes", "minutes:seconds", "hours:minutes:seconds", "days-hours",
"days-hours:minutes" and "days-hours:minutes:seconds". A time limit of zero means that no time limit
will be imposed. Please see the following URL for more details
https://slurm.schedmd.com/sbatch.html (-t, --time)
"""

SLURM_POLL_INTERVAL = _get_positive_integer("SLURM_POLL_INTERVAL", "30")
"""Seconds to wait between two checks of the Slurm jobs."""

SLURM_MAX_MISSING_CHECKS = _get_positive_integer("SLURM_MAX_MISSING_CHECKS", "3")
"""Number of checks after which a job unknown to Slurm is marked as failed.

Slurm forgets finished jobs after a while, but their final state may still be in
its accounting. Checks during which Slurm or its accounting cannot be reached do
not count.
"""

SLURM_SSH_TIMEOUT = float(os.getenv("SLURM_SSH_TIMEOUT", "60"))
"""Seconds to wait for SLURM SSH TCP connection."""

SLURM_SSH_BANNER_TIMEOUT = float(os.getenv("SLURM_SSH_BANNER_TIMEOUT", "60"))
"""Seconds to wait for SLURM SSH banner to be presented."""

SLURM_SSH_AUTH_TIMEOUT = float(os.getenv("SLURM_SSH_AUTH_TIMEOUT", "60"))
"""Seconds to wait for SLURM SSH authentication response."""

KUEUE_ENABLED = bool(strtobool(os.getenv("KUEUE_ENABLED", "False")))
"""Whether to use Kueue to manage job execution."""

KUEUE_LOCAL_QUEUE_NAME = "local-queue-job"
"""Name of the local queue to be used by Kueue."""

REANA_USER_ID = os.getenv("REANA_USER_ID")
"""User UUID of the owner of the workflow."""

WORKFLOW_UUID_LABEL = "reana.io/workflow-uuid"
"""Kubernetes label holding the UUID of the workflow of a runtime object."""

USER_UUID_LABEL = "reana.io/user-uuid"
"""Kubernetes label holding the UUID of the owner of a runtime object."""

JOB_UUID_LABEL = "reana.io/job-uuid"
"""Kubernetes label holding the REANA job UUID of a user job."""

RUNTIME_LABEL = "reana.io/runtime"
"""Kubernetes label holding the kind of a runtime object, here ``job``."""

INSTANCE_LABEL = "app.kubernetes.io/instance"
"""Kubernetes label holding the component prefix of the REANA installation."""

C4P_LOGIN_NODE_HOSTNAME = os.getenv("C4P_LOGIN_NODE", "c4p-login.gridka.de")
"""Hostname of C4P login node used for job management via SSH."""

C4P_LOGIN_NODE_PORT = os.getenv("C4P_LOGIN_NODE_PORT", "22")
"""Port of C4P login node."""

C4P_LOGIN_NODE_HOST_KEYS = os.getenv("C4P_HOST_KEYS", "")
"""Accepted SSH host keys of the C4P login node, one per line.

The format is the one of ``SLURM_HOST_KEYS``. If empty, any host key is
accepted."""

C4P_SSH_TIMEOUT = float(os.getenv("C4P_SSH_TIMEOUT", "60"))
"""Seconds to wait for C4P SSH TCP connection."""

C4P_SSH_BANNER_TIMEOUT = float(os.getenv("C4P_SSH_BANNER_TIMEOUT", "60"))
"""Seconds to wait for C4P SSH banner to be presented."""

C4P_SSH_AUTH_TIMEOUT = float(os.getenv("C4P_SSH_AUTH_TIMEOUT", "60"))
"""Seconds to wait for C4P SSH authentication response."""

C4P_CPU_CORES = os.getenv("C4P_CPU_CORES", "8")
"""Number of CPU cores used to run the REANA jobs."""

C4P_MEMORY_LIMIT = os.getenv("C4P_MEMORY_LIMIT", "20000")
"""Maximum amount memory used by the REANA jobs."""

C4P_ADDITIONAL_REQUIREMENTS = os.getenv("C4P_ADDITIONAL_REQUIREMENTS", "")
"""Additional requirements to run the REANA jobs on C4P nodes."""

C4P_REANA_REL_WORKFLOW_PATH = os.getenv(
    "C4P_REANA_REL_WORKFLOW_PATH", "reana/workflows"
)
"""Path relative to the uses home directory of the REANA workflow space on the C4P login node."""
