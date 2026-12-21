# This file is part of REANA.
# Copyright (C) 2019, 2020, 2021, 2022, 2023, 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""CERN Slurm Job Manager."""

import base64
import hashlib
import logging
import os
import shlex
from stat import S_ISDIR, S_ISLNK, S_ISREG

from reana_job_controller.errors import ComputingBackendSubmissionError
from reana_job_controller.job_manager import JobManager
from reana_commons import workspace as workspace_utils

from reana_job_controller.utils import (
    SSHClient,
    initialize_krb5_token,
    is_refused_symlink,
    open_regular_file,
    read_workspace_text,
    replace_workspace_file,
    replace_workspace_symlink,
    symlink_target_in_workspace,
    update_workflow_logs,
    walk_workspace,
)
from reana_job_controller.config import (
    SLURM_HEADNODE_GSS_DELEGATE_CREDENTIALS,
    SLURM_HEADNODE_GSS_HOSTNAME,
    SLURM_HEADNODE_HOST_KEYS,
    SLURM_HEADNODE_HOSTNAME,
    SLURM_HEADNODE_PORT,
    SLURM_PARTITION,
    SLURM_JOB_TIMELIMIT,
    SLURM_SSH_TIMEOUT,
    SLURM_SSH_BANNER_TIMEOUT,
    SLURM_SSH_AUTH_TIMEOUT,
)


def _get_slurm_connection():
    """Return the connection to the Slurm head node, connecting if needed."""
    return SSHClient(
        hostname=SLURM_HEADNODE_HOSTNAME,
        gss_host=SLURM_HEADNODE_GSS_HOSTNAME,
        host_keys=SLURM_HEADNODE_HOST_KEYS,
        gss_deleg_creds=SLURM_HEADNODE_GSS_DELEGATE_CREDENTIALS,
        port=SLURM_HEADNODE_PORT,
        timeout=SLURM_SSH_TIMEOUT,
        banner_timeout=SLURM_SSH_BANNER_TIMEOUT,
        auth_timeout=SLURM_SSH_AUTH_TIMEOUT,
    )


class SlurmJobManagerCERN(JobManager):
    """Slurm job management."""

    SLURM_WORKSAPCE_PATH = ""
    """Absolute path inside slurm head node used for submission."""
    REANA_WORKSPACE_PATH = ""
    """Absolute REANA workspace path."""
    SLURM_HOME_PATH = os.getenv("SLURM_HOME_PATH", "")
    """Default SLURM home path."""
    SLURM_SIF_CACHE_RELATIVE_PATH = ".reana/sif-cache"
    """SIF image cache directory, relative to the SLURM home path.

    The cache lives outside job workspaces so that converted images are
    shared between workflows and are never transferred back to REANA."""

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
        slurm_partition=SLURM_PARTITION,
        slurm_time=None,
        **kwargs,
    ):
        """Instanciate Slurm job manager.

        :param docker_img: Docker image.
        :type docker_img: str
        :param cmd: Command to execute.
        :type cmd: list
        :param prettified_cmd: pretified version of command to execute.
        :type prettified_cmd: str
        :param env_vars: Environment variables.
        :type env_vars: dict
        :param workflow_uuid: Unique workflow id.
        :type workflow_uuid: str
        :param workflow_workspace: Workflow workspace path.
        :type workflow_workspace: str
        :param cvmfs_mounts: list of CVMFS mounts as a string.
        :type cvmfs_mounts: str
        :param shared_file_system: if shared file system is available.
        :type shared_file_system: bool
        :param job_name: Name of the job
        :type job_name: str
        :param slurm_partition: Partition of a Slurm job.
        :type slurm_partition: str
        :param slurm_time: Maximum run time of a Slurm job. If not set, the
            default of the site is used.
        :type slurm_time: str
        """
        super(SlurmJobManagerCERN, self).__init__(
            docker_img=docker_img,
            cmd=cmd,
            prettified_cmd=prettified_cmd,
            env_vars=env_vars,
            workflow_uuid=workflow_uuid,
            job_name=job_name,
        )
        self.compute_backend = "Slurm"
        self.workflow_workspace = workflow_workspace
        self.cvmfs_mounts = cvmfs_mounts
        self.shared_file_system = shared_file_system
        self.job_file = "job.sh"
        self.job_description_file = "job_description.sh"
        self.partition = slurm_partition
        self.timelimit = slurm_time or SLURM_JOB_TIMELIMIT
        self.img_type_docker = self._is_img_type_docker()

    def _transfer_inputs(self):
        """Transfer inputs to SLURM submit node."""
        stdout = self.slurm_connection.exec_command("pwd")
        self.slurm_home_path = SlurmJobManagerCERN.SLURM_HOME_PATH or stdout.rstrip()
        SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH = os.path.join(
            self.slurm_home_path, self.workflow_workspace[1:]
        )
        SlurmJobManagerCERN.REANA_WORKSPACE_PATH = self.workflow_workspace
        self.slurm_connection.exec_command(
            "mkdir -p {}".format(SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH)
        )
        sftp = self.slurm_connection.ssh_client.open_sftp()
        try:
            self._upload_workspace(sftp)
        finally:
            sftp.close()

    @staticmethod
    def _make_remote_directory(sftp, remote_path):
        """Create a remote directory, accepting only an existing directory."""
        try:
            sftp.mkdir(remote_path)
        except Exception:
            remote_stat = sftp.lstat(remote_path)
            if S_ISDIR(remote_stat.st_mode):
                return
            if not S_ISLNK(remote_stat.st_mode):
                raise
            # A link from an earlier upload, where there is a directory now.
            sftp.remove(remote_path)
            sftp.mkdir(remote_path)

    @staticmethod
    def _make_remote_symlink(sftp, link_target, remote_path):
        """Create a remote symbolic link, replacing an outdated link or file."""
        try:
            sftp.symlink(link_target, remote_path)
        except Exception:
            remote_stat = sftp.lstat(remote_path)
            if S_ISLNK(remote_stat.st_mode):
                if sftp.readlink(remote_path) == link_target:
                    return
            elif not S_ISREG(remote_stat.st_mode):
                raise
            sftp.remove(remote_path)
            sftp.symlink(link_target, remote_path)

    def _upload_workspace(self, sftp):
        """Upload the workspace to the Slurm head node."""
        os.chdir(self.workflow_workspace)
        workspace = self.workflow_workspace
        remote_root = SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH
        skipped_links = []

        def upload(dir_fd, relative_path, entry, is_dir):
            """Upload one workspace entry without following symbolic links."""
            remote_path = os.path.join(remote_root, relative_path)
            if is_dir:
                self._make_remote_directory(sftp, remote_path)
                return
            if entry.is_symlink():
                # Recreate links within the workspace as relative links, and
                # skip links leaving it.
                relative_dir = os.path.dirname(relative_path)
                target = symlink_target_in_workspace(
                    workspace, relative_dir, os.readlink(entry.name, dir_fd=dir_fd)
                )
                if target is None:
                    skipped_links.append(relative_path)
                    return
                link_target = os.path.relpath(target, relative_dir or os.curdir)
                self._make_remote_symlink(sftp, link_target, remote_path)
                return
            if not entry.is_file(follow_symlinks=False):
                return
            # Skip only files replaced meanwhile by links or by special files;
            # transfer errors are propagated.
            try:
                fd = os.open(
                    entry.name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=dir_fd,
                )
                local_file = open_regular_file(fd, "rb")
            except (OSError, ValueError) as error:
                if isinstance(error, OSError) and not is_refused_symlink(error):
                    raise
                logging.warning("Not uploading %s: %s", relative_path, error)
                return
            with local_file:
                sftp.putfo(local_file, remote_path)

        self._make_remote_directory(sftp, remote_root)
        walk_workspace(workspace, upload)
        if skipped_links:
            message = (
                "The Slurm backend does not upload symbolic links that point "
                "outside of the workspace: {}".format(", ".join(sorted(skipped_links)))
            )
            logging.warning(message)
            update_workflow_logs(self.workflow_uuid, message + "\n")

    @JobManager.execution_hook
    def execute(self):
        """Execute / submit a job with Slurm."""
        self.cmd = self._encode_cmd(self.cmd)
        initialize_krb5_token(workflow_uuid=self.workflow_uuid)
        self.slurm_connection = _get_slurm_connection()
        self._transfer_inputs()
        self._pull_image()
        self._dump_job_file()
        self._dump_job_submission_file()
        stdout = self.slurm_connection.exec_command(
            "cd {} && sbatch --parsable {}".format(
                SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH, self.job_description_file
            )
        )
        backend_job_id = stdout.rstrip()
        return backend_job_id

    def _is_img_type_docker(self):
        return not any(img_type in self.docker_img for img_type in [".sif", "cvmfs"])

    def _pull_image(self):
        """Pull a Docker image into the shared per-user SIF cache.

        Reuses previously converted images across workflows and serialises
        concurrent pulls of the same image with flock. The image is pulled
        into a hidden temporary file and moved into place, so an interrupted
        pull is never mistaken for a complete image.
        """
        if self.img_type_docker:
            cache_dir = self._get_image_cache_dir()
            image_stem = self._get_image_file_stem()
            image_file = f"{image_stem}.sif"
            temp_file = f".{image_stem}.part.sif"
            pull_command = (
                "test -f {image_file} || "
                "(rm -f {temp_file} && "
                "singularity pull {temp_file} {docker_image} && "
                "mv {temp_file} {image_file})"
            ).format(
                image_file=shlex.quote(image_file),
                temp_file=shlex.quote(temp_file),
                docker_image=shlex.quote(f"docker://{self.docker_img}"),
            )
            self.slurm_connection.exec_command(
                "mkdir -p {cache_dir} && cd {cache_dir} && "
                "flock {lock_file} sh -c {pull_command}".format(
                    cache_dir=shlex.quote(cache_dir),
                    lock_file=shlex.quote(f".{image_stem}.lock"),
                    pull_command=shlex.quote(pull_command),
                )
            )

    def _get_image_cache_dir(self):
        """Get the shared per-user SIF image cache directory on the Slurm side."""
        return os.path.join(
            self.slurm_home_path, SlurmJobManagerCERN.SLURM_SIF_CACHE_RELATIVE_PATH
        )

    def _get_image_file_stem(self):
        """Get the cache file name stem for the job's Docker image.

        The stem combines a human-readable image name with the SHA-256 digest
        of the fully-qualified image reference including the registry, the
        namespace and the tag, so that distinct references never clash in the
        shared cache. Note that mutable tags such as ``latest`` are converted
        on first use and are not refreshed afterwards.
        """
        readable_name = self.docker_img.split("/")[-1].replace(":", "_")
        reference_digest = hashlib.sha256(self.docker_img.encode("utf-8")).hexdigest()
        return f"{readable_name}-{reference_digest}"

    def _get_container(self):
        """Get container image path for job execution."""
        if self.img_type_docker:
            return os.path.join(
                self._get_image_cache_dir(), f"{self._get_image_file_stem()}.sif"
            )
        return self.docker_img

    def _dump_job_submission_file(self):
        """Dump job submission file to the Slurm submit node."""
        job_template = (
            "#!/bin/bash \n"
            "#SBATCH --job-name={job_name} \n"
            "#SBATCH --output=reana_job.%j.out \n"
            "#SBATCH --error=reana_job.%j.err \n"
            "#SBATCH --partition {partition} \n"
            "#SBATCH --time {time} \n"
            "export PATH=$PATH:/usr/sbin \n"
            "srun {command}"
        ).format(
            partition=self.partition,
            time=self.timelimit,
            job_name=self.job_name,
            command=self._wrap_singularity_cmd(),
        )
        self.slurm_connection.exec_command(
            'cd {} && job="{}" && echo "$job"> {}'.format(
                SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH,
                job_template,
                self.job_description_file,
            )
        )

    def _dump_job_file(self):
        """Dump job file."""
        job_template = "#!/bin/bash \n{}".format(self.cmd)
        self.slurm_connection.exec_command(
            'cd {} && job="{}" && echo "$job" > {} && chmod +x {}'.format(
                SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH,
                job_template,
                self.job_file,
                self.job_file,
            )
        )

    def _encode_cmd(self, cmd):
        """Encode base64 cmd."""
        encoded_cmd = base64.b64encode(cmd.encode("utf-8")).decode("utf-8")
        return "echo {}|base64 -d|bash".format(encoded_cmd)

    def _wrap_singularity_cmd(self):
        """Wrap command in singulrity."""
        base_singularity_cmd = (
            "singularity exec -B {SLURM_WORKSAPCE}:{REANA_WORKSPACE}"
            " {IMAGE} {CMD}".format(
                SLURM_WORKSAPCE=SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH,
                REANA_WORKSPACE=SlurmJobManagerCERN.REANA_WORKSPACE_PATH,
                IMAGE=self._get_container(),
                CMD="./" + self.job_file,
            )
        )
        return base_singularity_cmd

    def get_outputs():
        """Transfer job outputs to REANA."""
        os.chdir(SlurmJobManagerCERN.REANA_WORKSPACE_PATH)
        slurm_connection = _get_slurm_connection()
        sftp = slurm_connection.ssh_client.open_sftp()
        try:
            SlurmJobManagerCERN._download_dir(
                sftp,
                SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH,
                SlurmJobManagerCERN.REANA_WORKSPACE_PATH,
            )
        finally:
            sftp.close()

    def _download_dir(sftp, remote_dir, local_dir, relative_dir=""):
        """Download remote directory content into the workspace ``local_dir``.

        Files are written without following symbolic links in the workspace,
        and replace the previous ones only once completely downloaded.
        """
        os.path.exists(local_dir) or os.makedirs(local_dir)
        dir_items = sftp.listdir_attr(remote_dir)
        for item in dir_items:
            if item.filename in (os.curdir, os.pardir) or os.sep in item.filename:
                continue
            remote_path = os.path.join(remote_dir, item.filename)
            relative_path = os.path.join(relative_dir, item.filename)
            if S_ISLNK(item.st_mode):
                SlurmJobManagerCERN._download_link(
                    sftp, remote_path, local_dir, relative_path
                )
            elif S_ISDIR(item.st_mode):
                workspace_utils.makedirs(local_dir, relative_path)
                SlurmJobManagerCERN._download_dir(
                    sftp, remote_path, local_dir, relative_path
                )
            else:
                replace_workspace_file(
                    local_dir,
                    relative_path,
                    lambda local_file, remote_path=remote_path: sftp.getfo(
                        remote_path, local_file
                    ),
                )

    def _download_link(sftp, remote_path, local_dir, relative_path):
        """Keep or recreate a symbolic link of the remote workspace locally.

        Only relative links within the workspace are recreated, as uploaded;
        other links are skipped. Links are never downloaded as their content.
        """
        target = sftp.readlink(remote_path)
        relative_dir = os.path.dirname(relative_path)
        if (
            os.path.isabs(target)
            or symlink_target_in_workspace(local_dir, relative_dir, target) is None
        ):
            logging.warning(
                "Not downloading %s, a link outside the workspace.", relative_path
            )
            return
        try:
            replace_workspace_symlink(local_dir, relative_path, target)
        except IsADirectoryError:
            logging.warning(
                "Not downloading %s, a link where the workspace has a directory.",
                relative_path,
            )

    @staticmethod
    def stop(backend_job_id):
        """Stop Slurm job execution.

        Jobs that have already ended are not an error for ``scancel``.

        :param backend_job_id: ID of the job in the backend.
        """
        try:
            _get_slurm_connection().exec_command(
                f"scancel {shlex.quote(str(backend_job_id))}"
            )
        except Exception as error:
            raise ComputingBackendSubmissionError(str(error).strip()) from error

    @classmethod
    def get_logs(cls, backend_job_id, **kwargs):
        """Return job logs if log files are present.

        :param backend_job_id: ID of the job in the backend.
        :param kwargs: Additional parameters needed to fetch logs.
            In the case of Slurm, the ``workspace`` parameter is needed.
        :return: String containing the job logs.
        """
        if "workspace" not in kwargs:
            raise ValueError("Missing 'workspace' parameter")
        workspace = kwargs["workspace"]

        log_files = [
            "reana_job." + str(backend_job_id) + ".err",
            "reana_job." + str(backend_job_id) + ".out",
        ]
        job_log = ""
        try:
            for file in log_files:
                job_log += read_workspace_text(workspace, file)
            return job_log
        except Exception as e:
            msg = "Job logs of {} were not found. {}".format(backend_job_id, e)
            logging.error(msg, exc_info=True)
            return msg
