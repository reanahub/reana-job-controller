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
import re
import shlex
import shutil
import threading
import time
from stat import S_IMODE, S_ISDIR, S_ISLNK, S_ISREG

from reana_job_controller.errors import ComputingBackendSubmissionError
from reana_job_controller.job_manager import JobManager
from reana_commons import workspace as workspace_utils
from reana_db.database import engine as db_engine
from reana_db.models import Workflow
from sqlalchemy import select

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


UPLOAD_PREFIX = ".reana-upload-"
"""Prefix of the temporary names under which files are uploaded."""

UPLOAD_NAME_PATTERN = re.compile(re.escape(UPLOAD_PREFIX) + "[0-9a-f]{16}")
"""Pattern of the temporary names under which files are uploaded."""


class _DigestedFile:
    """File that computes the digest of the content being read or written."""

    def __init__(self, file):
        self._file = file
        self._digest = hashlib.sha256()

    def read(self, size=-1):
        """Read from the file."""
        data = self._file.read(size)
        self._digest.update(data)
        return data

    def write(self, data):
        """Write to the file."""
        self._digest.update(data)
        return self._file.write(data)

    def digest(self):
        """Return the digest of the content read or written so far."""
        return self._digest.digest()


class SlurmJobManagerCERN(JobManager):
    """Slurm job management."""

    SLURM_WORKSAPCE_PATH = ""
    """Absolute path inside slurm head node used for submission."""
    REANA_WORKSPACE_PATH = ""
    """Absolute REANA workspace path."""
    SLURM_HOME_PATH = os.getenv("SLURM_HOME_PATH", "")
    """Default SLURM home path."""
    _transferred_files = {}
    """Version and digest of each workspace file when it was last transferred."""
    _transfer_lock = threading.Lock()
    """Lock for uploads and downloads, which use the same files."""
    ENGINE_STATE_DIRECTORIES = {"snakemake": ".snakemake", "yadage": "_yadage"}
    """Workspace directory where each workflow engine keeps its state.

    Jobs do not need the state, and copies returned by jobs would be outdated.
    Files of Snakemake storage plugins, such as XRootD, are used by jobs."""
    _workflow_type = None
    """Type of the workflow, which all the jobs of this job controller belong to."""
    _engine_state_directory = None
    """State directory of the engine running the workflow."""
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
            workflow_workspace=workflow_workspace,
            job_name=job_name,
        )
        self.compute_backend = "Slurm"
        self.cvmfs_mounts = cvmfs_mounts
        self.shared_file_system = shared_file_system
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
        self._set_engine_state_directory()
        with SlurmJobManagerCERN._transfer_lock:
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
    def _replace_remote_file(sftp, content, remote_path, remote_mode):
        """Upload a file under a temporary name, and then put it in its place.

        Jobs that have the previous file open keep reading it, and other jobs
        never see the file partly written. A replaced file keeps its permission
        bits, and a replaced link is replaced itself, and not its target.
        """
        remote_dir = os.path.dirname(remote_path)
        temporary_path = os.path.join(
            remote_dir, "{}{}".format(UPLOAD_PREFIX, os.urandom(8).hex())
        )
        replaced_mode = None
        if S_ISREG(remote_mode):
            # Keep the permission bits, without set-ID or sticky bits.
            replaced_mode = S_IMODE(remote_mode) & 0o777
        created = False
        try:
            with sftp.open(temporary_path, "wx") as remote_file:
                created = True
                if replaced_mode is not None:
                    # Keep the content private until the file gets the permission
                    # bits of the replaced file.
                    remote_file.chmod(0o600)
                # Without pipelining, every write waits for the server's answer,
                # so that a rejected write cannot leave a gap in the file.
                shutil.copyfileobj(content, remote_file, 32768)
            if replaced_mode is not None:
                sftp.chmod(temporary_path, replaced_mode)
            sftp.posix_rename(temporary_path, remote_path)
        except BaseException:
            if created:
                try:
                    sftp.remove(temporary_path)
                except Exception:
                    pass
            raise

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

    def _set_engine_state_directory(self):
        """Note the state directory of the engine running the workflow."""
        if SlurmJobManagerCERN._workflow_type is None:
            # Use a connection of its own, so that the job submission does not keep
            # one open.
            with db_engine.connect() as connection:
                SlurmJobManagerCERN._workflow_type = connection.execute(
                    select(Workflow.type_).where(Workflow.id_ == self.workflow_uuid)
                ).scalar_one()
        SlurmJobManagerCERN._engine_state_directory = self.ENGINE_STATE_DIRECTORIES.get(
            SlurmJobManagerCERN._workflow_type
        )

    @classmethod
    def _is_engine_state(cls, relative_path):
        """Return whether a workspace path holds state of the workflow engine."""
        parts = relative_path.split(os.sep)
        if parts[0] != cls._engine_state_directory:
            return False
        if parts[0] == ".snakemake":
            # Jobs use the local copies of storage files, such as XRootD files.
            return len(parts) > 1 and parts[1] != "storage"
        return True

    @staticmethod
    def _get_file_version(status):
        """Return what tells whether a workspace file has changed."""
        return (
            status.st_dev,
            status.st_ino,
            status.st_size,
            status.st_mtime_ns,
            status.st_ctime_ns,
        )

    @classmethod
    def _is_transferred(cls, local_file, relative_path, version):
        """Return whether a workspace file is unchanged since its last transfer."""
        last_version, digest = cls._transferred_files.get(relative_path, ((), b""))
        if last_version == version:
            return True
        if not last_version or last_version[2] != version[2]:
            return False
        # The file may have been touched or had its permissions changed, for
        # example by Snakemake after a job, so compare the content.
        content = _DigestedFile(local_file)
        while content.read(1024 * 1024):
            pass
        local_file.seek(0)
        if content.digest() != digest:
            return False
        cls._transferred_files[relative_path] = version, digest
        return True

    @staticmethod
    def _get_remote_mode(sftp, remote_path):
        """Return the mode of a remote file or link, or 0 if there is none."""
        try:
            return sftp.lstat(remote_path).st_mode
        except FileNotFoundError:
            return 0

    def _upload_workspace(self, sftp):
        """Upload new and changed workspace files to the Slurm head node.

        The remote workspace is shared by all the jobs of a workflow. Uploading
        a file again could disturb the running jobs that read or write it.
        """
        os.chdir(self.workflow_workspace)
        workspace = self.workflow_workspace
        remote_root = SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH
        skipped_links = []

        def upload(dir_fd, relative_path, entry, is_dir):
            """Upload one workspace entry without following symbolic links."""
            remote_path = os.path.join(remote_root, relative_path)
            if self._is_engine_state(relative_path):
                return False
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
                status = os.fstat(local_file.fileno())
                if abs(time.time_ns() - status.st_ctime_ns) < 20_000_000:
                    # File times advance in steps of a few milliseconds. Wait, so
                    # that any change made after reading the file can be noticed.
                    time.sleep(0.02)
                    status = os.fstat(local_file.fileno())
                version = self._get_file_version(status)
                remote_mode = self._get_remote_mode(sftp, remote_path)
                if S_ISREG(remote_mode) and self._is_transferred(
                    local_file, relative_path, version
                ):
                    return
                # An interrupted upload has to be repeated for the next job.
                self._transferred_files.pop(relative_path, None)
                content = _DigestedFile(local_file)
                self._replace_remote_file(sftp, content, remote_path, remote_mode)
                self._transferred_files[relative_path] = version, content.digest()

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
        # The workspace is shared by all the jobs of a workflow, so the job script
        # is passed directly to Slurm, which keeps its own copy for each job.
        stdout = self.slurm_connection.exec_command(
            "cd {} && sbatch --parsable --job-name={}".format(
                SlurmJobManagerCERN.SLURM_WORKSAPCE_PATH,
                shlex.quote(self.job_name or ""),
            ),
            stdin_data=self._get_job_script(),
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

    def _get_job_script(self):
        """Return the batch script of the job, including its command."""
        return (
            "#!/bin/bash \n"
            "#SBATCH --output=reana_job.%j.out \n"
            "#SBATCH --error=reana_job.%j.err \n"
            "#SBATCH --partition {partition} \n"
            "#SBATCH --time {time} \n"
            "export PATH=$PATH:/usr/sbin \n"
            "srun {command}\n"
        ).format(
            partition=self.partition,
            time=self.timelimit,
            command=self._wrap_singularity_cmd(),
        )

    def _encode_cmd(self, cmd):
        """Encode base64 cmd, setting the environment variables of the job first.

        The workspace is mounted at the same path in the container, so the
        variables keep their values, e.g. REANA_WORKSPACE.
        """
        exports = "".join(
            "export {}\n".format(shlex.quote("{}={}".format(key, value)))
            for key, value in self.env_vars.items()
        )
        cmd = exports + cmd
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
                CMD="/bin/bash -c {}".format(shlex.quote(self.cmd)),
            )
        )
        return base_singularity_cmd

    def get_outputs():
        """Transfer job outputs to REANA."""
        os.chdir(SlurmJobManagerCERN.REANA_WORKSPACE_PATH)
        slurm_connection = _get_slurm_connection()
        with SlurmJobManagerCERN._transfer_lock:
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
            if S_ISREG(item.st_mode) and UPLOAD_NAME_PATTERN.fullmatch(item.filename):
                # Left over from an upload that could not be completed.
                continue
            if SlurmJobManagerCERN._is_engine_state(
                os.path.join(relative_dir, item.filename)
            ):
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
                SlurmJobManagerCERN._download_file(
                    sftp, remote_path, local_dir, relative_path
                )

    def _download_file(sftp, remote_path, local_dir, relative_path):
        """Download a remote file, noting its version to not upload it again."""
        written = []

        def write(local_file):
            content = _DigestedFile(local_file)
            sftp.getfo(remote_path, content)
            local_file.flush()
            written.extend((os.fstat(local_file.fileno()), content.digest()))

        replace_workspace_file(local_dir, relative_path, write)
        relative_dir, name = os.path.split(relative_path)
        dir_fd = workspace_utils.open_fd(local_dir, relative_dir)
        try:
            status = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        finally:
            os.close(dir_fd)
        # The version is final only after the file has got its name and permissions.
        # Do not note it if the file has been changed again in the meantime.
        version = SlurmJobManagerCERN._get_file_version(status)
        if version[:-1] == SlurmJobManagerCERN._get_file_version(written[0])[:-1]:
            SlurmJobManagerCERN._transferred_files[relative_path] = version, written[1]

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
