# This file is part of REANA.
# Copyright (C) 2019, 2020, 2021, 2022, 2023, 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Compute4PUNCH Job Manager."""

import base64
import logging
import os
import re

from paramiko.sftp_client import SFTPClient
from shlex import quote
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import Iterable, List, Tuple

from reana_commons.errors import REANAWorkspaceError
from reana_commons.workspace import lstat, makedirs, open_fd, walk
from reana_db.database import Session
from reana_db.models import Workflow
from reana_job_controller.job_manager import JobManager
from reana_job_controller.utils import (
    SSHClient,
    motley_cue_auth_strategy_factory,
    open_regular_file,
    read_workspace_text,
    replace_workspace_file,
    resolve_workspace_entry,
    update_workflow_logs,
)
from reana_job_controller.config import (
    C4P_LOGIN_NODE_HOST_KEYS,
    C4P_LOGIN_NODE_HOSTNAME,
    C4P_LOGIN_NODE_PORT,
    C4P_SSH_TIMEOUT,
    C4P_SSH_BANNER_TIMEOUT,
    C4P_SSH_AUTH_TIMEOUT,
    C4P_CPU_CORES,
    C4P_MEMORY_LIMIT,
    C4P_ADDITIONAL_REQUIREMENTS,
    C4P_REANA_REL_WORKFLOW_PATH,
)


class Compute4PUNCHJobManager(JobManager):
    """Compute4PUNCH Job Manager."""

    C4P_WORKSPACE_PATH = ""
    """Absolute path on the Compute4PUNCH head node used for submission"""
    C4P_HOME_PATH = ""
    """Default Compute4PUNCH home directory"""
    SUBMIT_ID_PATTERN = re.compile(r"Proc\s(\d+\.\d+)")
    """ regex to search the Job ID in a submit Proc line """

    def __init__(
        self,
        docker_img=None,
        cmd=None,
        prettified_cmd=None,
        env_vars=None,
        workflow_uuid=None,
        workflow_workspace=None,
        cvmfs_mounts="false",
        shared_file_system=False,
        job_name=None,
        c4p_cpu_cores=C4P_CPU_CORES,
        c4p_memory_limit=C4P_MEMORY_LIMIT,
        c4p_additional_requirements=C4P_ADDITIONAL_REQUIREMENTS,
        **kwargs,
    ):
        """
        Compute4PUNCH Job Manager.

        :param docker_img: Docker image.
        :type docker_img: str
        :param cmd: Command to execute.
        :type cmd: list
        :param prettified_cmd: prettified version of command to execute.
        :type prettified_cmd: str
        :param env_vars: Environment variables.
        :type env_vars: dict
        :param workflow_uuid: Unique workflow id.
        :type workflow_uuid: str
        :param workflow_workspace: Path to REANA workspace
        :type workflow_workspace: str
        :param cvmfs_mounts: list of CVMFS mounts as a string.
        :type cvmfs_mounts: str
        :param shared_file_system: if shared file system is available.
        :type shared_file_system: bool
        :param job_name: Name of the job
        :type job_name: str
        :param c4p_cpu_cores: number of CPU cores to use on C4P
        :type c4p_cpu_cores: str
        :param c4p_memory_limit: maximum memory to be used on C4P
        :type c4p_memory_limit: str
        :param c4p_additional_requirements: additional HTCondor requirements for the job
        :type c4p_additional_requirements: str
        """
        super(Compute4PUNCHJobManager, self).__init__(
            docker_img=docker_img,
            cmd=cmd,
            prettified_cmd=prettified_cmd,
            env_vars=env_vars,
            workflow_uuid=workflow_uuid,
            workflow_workspace=workflow_workspace,
            job_name=job_name,
        )
        self.c4p_connection = SSHClient(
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
        self.compute_backend = "compute4punch"
        self.cvmfs_mounts = cvmfs_mounts
        self.shared_file_system = shared_file_system
        self.job_execution_script_path = os.path.join(
            self.c4p_abs_workspace_path, "run.sh"
        )
        self.job_description_path = os.path.join(
            self.c4p_abs_workspace_path, "submit.jdl"
        )

        self.c4p_cpu_cores = c4p_cpu_cores
        self.c4p_memory_limit = c4p_memory_limit
        self.c4p_additional_requirements = c4p_additional_requirements

    @JobManager.execution_hook
    def execute(self) -> str:
        """
        Execute/submit a job on Compute4PUNCH.

        :return: Backend Job ID
        """
        self._create_c4p_workspace_environment()
        self._create_c4p_job_execution_script()
        job_inputs = self._get_job_inputs()
        self._create_c4p_job_description(job_inputs=job_inputs)
        self._upload_job_inputs(job_inputs=job_inputs)
        self._upload_mytoken()

        submit_cmd_list = [
            f"cd {self.c4p_abs_workspace_path}",
            f"condor_submit --verbose {os.path.basename(self.job_description_path)}",
        ]

        response = self.c4p_connection.exec_command("&&".join(submit_cmd_list))

        return next(
            self.SUBMIT_ID_PATTERN.search(line).group(1)
            for line in response.splitlines()
            if line.startswith("** Proc")
        )

    @classmethod
    def get_logs(cls, backend_job_id: str, **kwargs) -> str:
        """
        Return job logs if log files are present.

        :param backend_job_id: ID of the job in the backend.
        :param kwargs: Additional parameters needed to fetch logs.
            In the case of Slurm, the ``workspace`` parameter is needed.
        :return: String containing the job logs.
        """
        if "workspace" not in kwargs:
            raise ValueError("Missing 'workspace' parameter")
        workspace = kwargs["workspace"]

        job_log = ""

        try:
            for log in ("out", "err"):
                filepath = f"logs/{backend_job_id}.{log}"
                job_log += read_workspace_text(workspace, filepath)
            return job_log
        except (OSError, REANAWorkspaceError) as e:
            msg = f"Job logs of {backend_job_id} could not be read. {e}"
            logging.error(msg, exc_info=True)
            return msg

    @classmethod
    def get_outputs(cls, c4p_connection, src, dest) -> List[str]:
        """
        Transfer job outputs from Compute4PUNCH to local REANA workspace.

        :param c4p_connection: SSH connection to Compute4PUNCH
        :type c4p_connection: SSHClient
        :param src: Source directory
        :type src: str
        :param dest: Destination directory
        :type dest: str
        :return: Outputs that cannot be stored in the workspace. Errors of the
            connection are raised instead, as the transfer may be tried again.
        """
        sftp_client = c4p_connection.ssh_client.open_sftp()
        try:
            os.makedirs(dest, exist_ok=True)
            try:
                return cls._download_output_directory(sftp_client, src, dest)
            except OSError as error:
                return cls._failed_output(sftp_client, src, error)
        finally:
            sftp_client.close()

    @staticmethod
    def remove_job(c4p_connection, backend_job_id: str) -> None:
        """Remove a job, propagating errors so the monitor can retry."""
        c4p_connection.exec_command(f"condor_rm {backend_job_id}")

    def stop(self, backend_job_id: str) -> None:
        """
        Stop job execution.

        :param backend_job_id: The backend job id
        :type backend_job_id: str
        """
        try:
            self.remove_job(self.c4p_connection, backend_job_id)
        except Exception as ex:
            logging.error(ex, exc_info=True)

    @property
    def c4p_home_path(self) -> str:
        """Determine and return the Compute4PUNCH home directory on Compute4PUNCH."""
        if not self.C4P_HOME_PATH:
            # Since the JobMonitor entirely rely on class variables to get corresponding
            # paths on Compute4PUNCH, the class variable C4P_HOME_PATH needs to be
            # modified here.
            Compute4PUNCHJobManager.C4P_HOME_PATH = self.c4p_connection.exec_command(
                "pwd"
            ).strip()
        return self.C4P_HOME_PATH

    @property
    def c4p_abs_workspace_path(self) -> str:
        """Determine and return the absolute Compute4PUNCH workspace path."""
        if not self.C4P_WORKSPACE_PATH:
            # Since the JobMonitor entirely rely on class variables to get corresponding
            # paths on Compute4PUNCH, the class variable C4P_WORKSPACE_PATH needs to be
            # modified here.
            Compute4PUNCHJobManager.C4P_WORKSPACE_PATH = os.path.join(
                self.c4p_home_path, self.c4p_rel_workspace_path
            )
        return self.C4P_WORKSPACE_PATH

    @property
    def c4p_rel_workspace_path(self) -> str:
        """Determine and return the relative Compute4PUNCH workspace path."""
        return os.path.join(C4P_REANA_REL_WORKFLOW_PATH, self.workflow_uuid)

    def _create_c4p_job_description(self, job_inputs: Iterable) -> None:
        """Create job description for Compute4PUNCH."""
        job_inputs = ",".join(job_inputs)
        job_outputs = "."  # download everything from remote job
        job_environment = (f"{key}={value}" for key, value in self.env_vars.items())
        job_description_template = [
            f"executable = {os.path.basename(self.job_execution_script_path)}",
            "use_oauth_services = helmholtz",
            "output = logs/$(cluster).$(process).out",
            "error = logs/$(cluster).$(process).err",
            "log = cluster.log",
            f"environment = \"{' '.join(job_environment)}\"",
            "ShouldTransferFiles = YES",
            "WhenToTransferOutput = ON_SUCCESS",
            "preserve_relative_paths = TRUE",
            f"transfer_input_files = {job_inputs}" if job_inputs else "",
            f"transfer_output_files = {job_outputs}",
            f"request_cpus = {self.c4p_cpu_cores}",
            f"request_memory = {self.c4p_memory_limit}",
            f'+SINGULARITY_JOB_CONTAINER = "{self.docker_img}"',
            (
                f"requirements = {self.c4p_additional_requirements}"
                if self.c4p_additional_requirements
                else ""
            ),
            f'description = "{self.workflow.get_full_workflow_name() + "_" + self.job_name}"',
            "queue 1",
        ]
        # Avoid potentially security issue, by removing all strings after a potential
        # injected newline.
        job_description_template = map(
            lambda x: x.split("\n")[0] if x else x, job_description_template
        )
        job_description = "\n".join(filter(None, job_description_template))

        self.c4p_connection.exec_command(
            f"cat <<< {quote(job_description)} > {self.job_description_path}"
        )

    def _create_c4p_job_execution_script(self) -> None:
        """Create job execution script for Compute4PUNCH."""
        # The workflow workspace does not exist on Compute4PUNCH,
        # therefore replace it with CONDOR_JOB_IWD
        cmd = self.cmd.replace(self.workflow_workspace, "$_CONDOR_JOB_IWD")
        logging.info(f"CMD is {cmd}")
        cmd = self._encode_cmd(cmd)
        job_execution_script_template = ["#!/bin/bash", cmd]
        job_execution_script = "\n".join(job_execution_script_template)

        self.c4p_connection.exec_command(
            f"cat <<< '{job_execution_script}' > {self.job_execution_script_path} && "
            f"chmod +x {self.job_execution_script_path}"
        )

    def _create_c4p_workspace_environment(self) -> None:
        """Create workspace environment for REANA @ Compute4PUNCH."""
        self.c4p_connection.exec_command(f"mkdir -p {self.c4p_abs_workspace_path}")
        self.c4p_connection.exec_command(
            f"mkdir -p {os.path.join(self.c4p_abs_workspace_path, 'logs')}"
        )

    @staticmethod
    def _failed_output(sftp_client: SFTPClient, path: str, error: Exception):
        """Report an output that cannot be stored, or raise connection errors."""
        if sftp_client.get_channel().closed:
            raise error
        logging.warning("Could not download %s: %s", path, error)
        return [path]

    @classmethod
    def _download_output_directory(
        cls,
        sftp_client: SFTPClient,
        remote_dir: str,
        workspace: str,
        relative_dir: str = "",
    ) -> List[str]:
        """
        Download output directory and content into a workspace directory.

        Nothing is written through symbolic links of the workspace: files replace
        links of the same name, and directories in their place are not stored.

        :param sftp_client: SFTP client to use for downloading
        :type sftp_client: SFTPClient
        :param remote_dir: Remote directory to download
        :type remote_dir: str
        :param workspace: Workflow workspace
        :type workspace: str
        :param relative_dir: Destination directory in the workspace
        :type relative_dir: str
        :return: Outputs that cannot be stored in the workspace
        """
        skipped_output_files = (
            "cluster.log",
            "_condor_creds",
            "_condor_stdout",
            "_condor_stderr",
            "run.sh",
            "submit.jdl",
            "tmp",
            "var_tmp",
        )  # skip intermediate and temporary htcondor files
        failed_outputs = []
        for item in filter(
            lambda x: x.filename not in skipped_output_files,
            sftp_client.listdir_attr(remote_dir),
        ):
            if item.filename in (os.curdir, os.pardir) or os.sep in item.filename:
                continue
            remote_path = os.path.join(remote_dir, item.filename)
            relative_path = os.path.join(relative_dir, item.filename)
            try:
                if S_ISDIR(item.st_mode or 0):
                    makedirs(workspace, relative_path)
                    failed_outputs += cls._download_output_directory(
                        sftp_client, remote_path, workspace, relative_path
                    )
                else:
                    replace_workspace_file(
                        workspace,
                        relative_path,
                        lambda local_file, remote_path=remote_path: sftp_client.getfo(
                            remote_path, local_file
                        ),
                    )
            except (OSError, REANAWorkspaceError) as error:
                failed_outputs += cls._failed_output(sftp_client, relative_path, error)
        return failed_outputs

    @staticmethod
    def _encode_cmd(cmd: str) -> str:
        """
        Encode base64 cmd.

        :param cmd: Command to encode
        :type cmd: str
        """
        encoded_cmd = base64.b64encode(cmd.encode("utf-8")).decode("utf-8")
        return f"echo {encoded_cmd} | base64 -d | bash"

    def _get_job_inputs(self) -> Iterable:
        """Collect all input files in the local REANA workspace.

        Symbolic links to files of the workspace are uploaded as these files. Other
        symbolic links are not uploaded, and are reported in the workflow logs.
        """
        skipped_input_files = (".job.ad", ".machine.ad", ".chirp.config")
        job_inputs, skipped_links = [], []
        for job_input in walk(workspace=self.workflow_workspace):
            if job_input in skipped_input_files:
                continue
            mode, target_mode = self._get_input_modes(job_input)
            if S_ISLNK(mode):
                (job_inputs if S_ISREG(target_mode) else skipped_links).append(
                    job_input
                )
            elif S_ISREG(mode) or S_ISDIR(mode):
                job_inputs.append(job_input)
            else:
                logging.warning("Not uploading %s, not a regular file.", job_input)
        if skipped_links:
            message = (
                "The Compute4PUNCH backend uploads symbolic links only if they point "
                "to files in the workspace, and did not upload: {}".format(
                    ", ".join(sorted(skipped_links))
                )
            )
            logging.warning(message)
            update_workflow_logs(self.workflow_uuid, message + "\n")
        return job_inputs

    def _get_input_modes(self, job_input: str) -> Tuple[int, int]:
        """Return the modes of an input and of what it leads to, 0 if missing."""
        modes = []
        for path in (
            job_input,
            resolve_workspace_entry(self.workflow_workspace, job_input),
        ):
            try:
                modes.append(
                    lstat(self.workflow_workspace, path).st_mode if path else 0
                )
            except (FileNotFoundError, NotADirectoryError, REANAWorkspaceError):
                modes.append(0)
        return tuple(modes)

    def _upload_mytoken(self) -> None:
        """Upload the mytoken of the user, read by the command from its input."""
        mytoken = os.environ.get("HELMHOLTZ_TOP")
        self.c4p_connection.exec_command(
            "/usr/local/bin/reana_upload_mytoken", stdin_data=f"{mytoken}\n"
        )

    def _upload_job_inputs(self, job_inputs: Iterable) -> None:
        """Upload job inputs to Compute4PUNCH."""
        sftp_client = self.c4p_connection.ssh_client.open_sftp()
        try:
            sftp_client.chdir(self.c4p_rel_workspace_path)
            for job_input in job_inputs:
                local_path = resolve_workspace_entry(self.workflow_workspace, job_input)
                if local_path is None:
                    raise ValueError(f"Input {job_input} leaves the workspace.")
                if S_ISDIR(lstat(self.workflow_workspace, local_path).st_mode):
                    try:  # check if directory already exists
                        sftp_client.stat(job_input)
                    except FileNotFoundError:
                        sftp_client.mkdir(job_input)
                else:
                    remote_path = os.path.join(self.c4p_abs_workspace_path, job_input)
                    with open_regular_file(
                        open_fd(self.workflow_workspace, local_path), "rb"
                    ) as local_file:
                        sftp_client.putfo(local_file, remote_path)
        finally:
            sftp_client.close()

    @property
    def workflow(self):
        """Get workflow from db."""
        workflow = (
            Session.query(Workflow).filter_by(id_=self.workflow_uuid).one_or_none()
        )
        if workflow:
            return workflow
