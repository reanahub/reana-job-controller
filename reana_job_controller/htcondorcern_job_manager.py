# This file is part of REANA.
# Copyright (C) 2019, 2020, 2021, 2022, 2023, 2024, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""CERN HTCondor Job Manager."""

import base64
import contextlib
import hashlib
import logging
import os
import shlex
import shutil
import stat
import threading

import classad2 as classad
from flask import current_app
from reana_db.database import Session
from reana_db.models import Workflow
from retrying import retry
from reana_commons.config import HTCONDOR_JOB_FLAVOURS

from reana_job_controller.errors import ComputingBackendSubmissionValueError
from reana_job_controller.job_manager import JobManager
from reana_job_controller.schemas import htcondor_quantity_to_unit
from reana_commons import workspace as workspace_utils
from reana_commons.errors import REANAWorkspaceError

from reana_job_controller.utils import (
    initialize_krb5_token,
    is_refused_symlink,
    open_regular_file,
    read_workspace_text,
)

thread_local = threading.local()


SKIP_UNCHANGED_FILES = r"""# Return only the files that the job creates or modifies. If in doubt, for
# example without GNU find in the image, return all files.
reana_job_directory="$PWD"
reana_unchanged_files={unchanged_files}
reana_input_files=({input_files})

reana_list_input_files() {{
    LC_ALL=C find "${{reana_input_files[@]}}" -type f \
        -printf '%C@ %T@ %s %D %i %p\0' 2>/dev/null
}}

reana_skip_unchanged_files() {{
    cd "$reana_job_directory" || return
    LC_ALL=C
    local file links unchanged_files=()
    while IFS= read -r -d '' file; do
        if [ -n "${{reana_initial_files["$file"]:-}}" ]; then
            unchanged_files+=("${{file#* * * * * }}")
        fi
    done < <(reana_list_input_files)
    # Write a new list, whatever the job has created under its name.
    rm -rf -- "$reana_unchanged_files"
    set -o noclobber
    : >"$reana_unchanged_files" || return
    [ "${{#unchanged_files[@]}}" -gt 0 ] || return
    printf '%s\0' "${{unchanged_files[@]}}" >>"$reana_unchanged_files" || return
    # HTCondor returns the files that symbolic links point to, so keep them.
    links=$(find . -type l -print -quit) && [ -z "$links" ] || return
    printf '%s\0' "${{unchanged_files[@]}}" | xargs -0 rm -f --
}}

if declare -A reana_initial_files 2>/dev/null; then
    # Changes made within one tick of the file system clock get the same time.
    # Skip only the files that are older than a file created now, as any later
    # change gives them another change time.
    rm -rf -- "$reana_unchanged_files"
    : >"$reana_unchanged_files"
    reana_start_time=$(
        LC_ALL=C find "./$reana_unchanged_files" -printf '%C@' 2>/dev/null
    )
    rm -f -- "$reana_unchanged_files"
    while IFS= read -r -d '' reana_file; do
        if [[ "${{reana_file%% *}}" < "$reana_start_time" ]]; then
            reana_initial_files["$reana_file"]=1
        fi
    done < <(reana_list_input_files)
    trap '{cleanup}reana_skip_unchanged_files 2>/dev/null' EXIT
fi
"""
"""Part of the job wrappers that skips the input files left unchanged by a job.

The files are compared by their size and times. The change time is updated by
any modification, and cannot be set back by the job.
"""


class HTCondorJobManagerCERN(JobManager):
    """CERN HTCondor job management."""

    FILE_TRANSFER_DIRECTORY_PREFIX = "reana_job."
    FILE_TRANSFER_DIRECTORY_SUFFIX = ".filetransfer"
    DOCKER_WRAPPER_PATH = "/etc/job_wrapper.sh"
    INTERNAL_OUTPUT_FILES = {
        ".chirp.config",
        ".job.ad",
        ".machine.ad",
        "_condor_stderr",
        "_condor_stdout",
        "condor_exec.exe",
    }
    INTERNAL_WORKFLOW_PATHS = {
        "snakemake": {".snakemake"},
        "yadage": {"_yadage"},
    }
    SHARED_WORKFLOW_PATHS = {
        "snakemake": {os.path.join(".snakemake", "storage")},
    }
    """Paths within the workflow-engine state that jobs need.

    Snakemake keeps its local copies of storage files, such as XRootD files,
    below ``.snakemake/storage``, and passes these paths to the jobs.
    """
    KRB5_FILE_CACHE_SUFFIXES = (".cc", ".cc.tmp")
    LITERAL_SUBMIT_COMMANDS = (
        "description",
        "environment",
        "executable",
        "initialdir",
        "transfer_input_files",
        "MY.DockerImage",
        "MY.AccountingGroup",
        "MY.Requirements",
    )
    """Submit commands whose values carry workflow data, such as workflow and
    step names, environment variables, workspace paths (including the wrapper
    of unpacked images), images, accounting groups and requirements. HTCondor
    must receive these values literally.
    """

    MAX_NUM_RETRIES = 3
    """Maximum number of tries used for getting schedd, job submission and
    spooling output.
    """
    RETRY_WAIT_TIME = 10000
    """Wait time between retries in miliseconds."""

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
        kerberos=False,
        kubernetes_uid=None,
        unpacked_img=False,
        htcondor_max_runtime="",
        htcondor_accounting_group=None,
        htcondor_request_cpus="",
        htcondor_request_memory="",
        htcondor_request_disk="",
        htcondor_requirements="",
        **kwargs,
    ):
        """Instantiate HTCondor job manager.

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
        :param kerberos: whether to forward Kerberos credentials to the job.
        :type kerberos: bool
        :param unpacked_img: if unpacked_img should be used
        :type unpacked_img: bool
        :param htcondor_max_runtime: Maximum runtime of a HTCondor job.
        :type htcondor_max_runtime: str
        :param htcondor_accounting_group: Accounting group of a HTCondor job.
        :type htcondor_accounting_group: str
        :param htcondor_request_cpus: Number of CPU cores requested for the
            HTCondor job (positive integer as string).
        :type htcondor_request_cpus: str
        :param htcondor_request_memory: Memory requested for the HTCondor
            job. Accepts a positive integer with an optional
            ``K|KB|M|MB|G|GB|T|TB`` suffix (case-insensitive, binary
            multipliers). When no suffix is given, the value is interpreted
            in megabytes, the native unit of ``RequestMemory``. Examples:
            ``"4096"``, ``"4 GB"``, ``"4gb"``.
        :type htcondor_request_memory: str
        :param htcondor_request_disk: Disk requested for the HTCondor job.
            Same quantity syntax as ``htcondor_request_memory``; when no
            suffix is given, the value is interpreted in kilobytes, the
            native unit of ``RequestDisk``. Examples: ``"10000"``,
            ``"10 GB"``, ``"10tb"``.
        :type htcondor_request_disk: str
        :param htcondor_requirements: HTCondor ``Requirements`` ClassAd
            expression to select the machine(s) the job can run on. REANA
            does not compose this with any backend-provided default; the
            value is the full expression.
        :type htcondor_requirements: str
        """
        super(HTCondorJobManagerCERN, self).__init__(
            docker_img=docker_img,
            cmd=cmd,
            prettified_cmd=prettified_cmd,
            env_vars=env_vars,
            workflow_uuid=workflow_uuid,
            workflow_workspace=workflow_workspace,
            job_name=job_name,
        )
        self.compute_backend = "HTCondor"
        self.cvmfs_mounts = cvmfs_mounts
        self.shared_file_system = shared_file_system
        self.workflow = self._get_workflow()
        self.kerberos = kerberos
        self.unpacked_img = unpacked_img
        self.htcondor_max_runtime = htcondor_max_runtime
        self.htcondor_accounting_group = htcondor_accounting_group
        self.htcondor_request_cpus = htcondor_request_cpus
        self.htcondor_request_memory = htcondor_request_memory
        self.htcondor_request_disk = htcondor_request_disk
        self.htcondor_requirements = htcondor_requirements
        self.file_transfer_workspace = os.path.join(
            self.workflow_workspace,
            "{0}{1}{2}".format(
                self.FILE_TRANSFER_DIRECTORY_PREFIX,
                self.job_id,
                self.FILE_TRANSFER_DIRECTORY_SUFFIX,
            ),
        )
        wrapper_prefix = (
            "job_singularity_wrapper" if self.unpacked_img else "job_wrapper"
        )
        self.wrapper_filename = "{}.{}.sh".format(wrapper_prefix, self.job_id)
        self.wrapper_path = os.path.join(
            self.file_transfer_workspace, self.wrapper_filename
        )
        self.unchanged_files_filename = "unchanged_files.{}.list".format(self.job_id)
        self.input_files = []
        self.input_file_signatures = {}
        self.input_symlinks = set()
        self.staged_paths = set()
        self.internal_output_files = set(self.INTERNAL_OUTPUT_FILES)
        self.internal_output_files.add(self.wrapper_filename)
        self.internal_output_files.add(self.unchanged_files_filename)
        cern_user = os.environ.get("CERN_USER")
        self.kerberos_cache_files = set()
        if self.kerberos and not cern_user:
            raise RuntimeError(
                "CERN_USER must be configured to forward Kerberos credentials"
            )
        if self.kerberos:
            self.kerberos_cache_files = {
                "{}.cc".format(cern_user),
                "{}.cc.tmp".format(cern_user),
            }
            self.internal_output_files.update(self.kerberos_cache_files)

        # Import HTCondor only after initialising Kerberos. Importing the module
        # evaluates the ``myschedd.sh`` configuration, which requires a valid
        # ticket.
        initialize_krb5_token(workflow_uuid=self.workflow_uuid)
        globals()["htcondor"] = __import__("htcondor2")

    @JobManager.execution_hook
    def execute(self):
        """Execute / submit a job with HTCondor."""
        os.chdir(self.workflow_workspace)
        try:
            transfer_input_files = self._prepare_file_transfer()
            submit_description = {
                "description": (
                    self.workflow.get_full_workflow_name() + "_" + self.job_name
                ),
                "MY.JobMaxRetries": "3",
                "leave_in_queue": (
                    "(JobStatus == 4) && ((StageOutFinish =?= UNDEFINED) || "
                    "(StageOutFinish == 0))"
                ),
                "initialdir": self.file_transfer_workspace,
                "environment": self._format_env_vars(),
                "output": "reana_job.$(ClusterId).$(ProcId).out",
                "error": "reana_job.$(ClusterId).$(ProcId).err",
                "should_transfer_files": "YES",
                "when_to_transfer_output": "ON_EXIT",
                "transfer_input_files": transfer_input_files,
                "transfer_output_files": ".",
                "periodic_release": "(HoldReasonCode == 35)",
            }
            if not self.unpacked_img:
                arguments = shlex.join(shlex.split(self._format_arguments()))
                submit_description["shell"] = (
                    'cd "${{_CONDOR_JOB_IWD:?_CONDOR_JOB_IWD is not set}}" && '
                    'exec /bin/bash "$_CONDOR_JOB_IWD/{0}" {1}'.format(
                        self.wrapper_filename, arguments
                    )
                )
                # Keep image initialisation enabled explicitly. False is the
                # HTCondor default, but it is part of REANA's intended contract.
                submit_description["docker_override_entrypoint"] = "False"
                # Keep CERN's existing legacy Docker job attributes. Using the
                # ``docker_image`` submit command would implicitly migrate these
                # jobs to HTCondor's Container Universe.
                submit_description["MY.DockerImage"] = classad.quote(self.docker_img)
                submit_description["MY.WantDocker"] = "True"
                submit_description["MY.DockerNetworkType"] = classad.quote("host")
            else:
                submit_description["executable"] = self.wrapper_path
            if self.htcondor_max_runtime in HTCONDOR_JOB_FLAVOURS.keys():
                submit_description["MY.JobFlavour"] = classad.quote(
                    self.htcondor_max_runtime
                )
            elif str.isdigit(self.htcondor_max_runtime):
                submit_description["MY.MaxRunTime"] = self.htcondor_max_runtime
            else:
                submit_description["MY.MaxRunTime"] = "3600"
            if self.htcondor_accounting_group:
                submit_description["MY.AccountingGroup"] = classad.quote(
                    self.htcondor_accounting_group
                )
            if self.htcondor_request_cpus:
                submit_description["request_cpus"] = self.htcondor_request_cpus
            if self.htcondor_request_memory:
                submit_description["request_memory"] = str(
                    htcondor_quantity_to_unit(self.htcondor_request_memory, "M")
                )
            if self.htcondor_request_disk:
                submit_description["request_disk"] = str(
                    htcondor_quantity_to_unit(self.htcondor_request_disk, "K")
                )
            if self.htcondor_requirements:
                # ``MY.Requirements`` preserves the existing behaviour where the
                # supplied expression is the complete Requirements expression.
                submit_description["MY.Requirements"] = self.htcondor_requirements
            else:
                # Prevent the submit engine from generating constraints for the
                # submit host's architecture and operating system. The legacy
                # raw-ClassAd submission did not add a Requirements expression.
                submit_description["MY.Requirements"] = "True"
            if self.kerberos:
                submit_description["MY.SendCredential"] = "True"
            self._validate_submit_description(submit_description)
            self._keep_submit_values_literal(submit_description)
            submit = htcondor.Submit(submit_description)  # noqa: F821
            future = current_app.htcondor_executor.submit(self._submit, submit)
            backend_job_id = future.result()
            self._remove_staged_paths()
            return backend_job_id
        except Exception:
            self.cleanup_file_transfer()
            raise

    def _replace_absolute_paths_with_relative(self, cmd):
        """Replace absolute with relative path."""
        relative_paths_command = None
        if self.workflow_workspace in cmd:
            relative_paths_command = cmd.replace(self.workflow_workspace + "/", "")
        return relative_paths_command

    def _format_arguments(self):
        """Format HTCondor job execution arguments."""
        if self.workflow.type_ in ["serial", "snakemake"]:
            # Take only the user's command, removes the change directory to workflow workspace
            # added by RWE-Serial/Snakemake since HTCondor implementation does not need it.
            # E.g. "cd /path/to/workspace ; user-command" -> "user-command"
            base_cmd = self.cmd.split(maxsplit=3)[3]
            if self.workflow.type_ == "snakemake":
                # For Snakemake workflows, also remove the workspace path from
                # `jobfinished` and `jobfailed` touch commands.
                base_cmd = base_cmd.replace(
                    os.path.join(self.workflow_workspace, ""), ""
                )
        elif self.workflow.type_ == "cwl":
            base_cmd = self.cmd.replace(self.workflow_workspace, "$_CONDOR_JOB_IWD")
        elif self.workflow.type_ == "yadage":
            if "base64" in self.cmd:
                # E.g. echo ZWNobyAxCg==|base64 -d|bash
                base_64_encoded_cmd = self.cmd.split("|")[0].split()[1]
                decoded_cmd = base64.b64decode(base_64_encoded_cmd).decode("utf-8")
                base_cmd = (
                    self._replace_absolute_paths_with_relative(decoded_cmd)
                    or decoded_cmd
                )
            else:
                if self.workflow_workspace in self.cmd:
                    base_cmd = (
                        self._replace_absolute_paths_with_relative(self.cmd) or self.cmd
                    )
        # Jobs start in their sandbox, which holds the workspace files. Its path
        # is known only on the execute node, so the job sets REANA_WORKSPACE.
        base_cmd = 'export REANA_WORKSPACE="$PWD"\n' + base_cmd
        return "echo {}|base64 -d".format(
            base64.b64encode(base_cmd.encode("utf-8")).decode("utf-8")
        )

    def _format_env_vars(self):
        """Return job env vars in HTCondor's new environment syntax."""
        entries = []
        for key, value in self.env_vars.items():
            if key == "REANA_WORKSPACE":
                # The job sets it to its sandbox, see _format_arguments().
                continue
            entry = "{0}={1}".format(key, value)
            entry = entry.replace('"', '""').replace("'", "''")
            entries.append("'{0}'".format(entry))
        return '"{0}"'.format(" ".join(entries))

    @staticmethod
    def _validate_submit_description(submit_description):
        """Reject values that could inject additional submit commands."""
        forbidden_characters = ("\n", "\r", "\x00")
        for command, value in submit_description.items():
            if any(character in value for character in forbidden_characters):
                raise ComputingBackendSubmissionValueError(
                    "HTCondor submit command {!r} contains a line break or "
                    "null byte".format(command)
                )

    @classmethod
    def _keep_submit_values_literal(cls, submit_description):
        """Write workflow values so that HTCondor submits them literally.

        HTCondor expands submit macros, such as ``$ENV(NAME)`` or ``$(NAME)``,
        in submit command values, using the job controller's environment and
        configuration. Write each ``$`` in workflow values as ``$(DOLLAR)``,
        which HTCondor turns back into ``$`` after expanding macros, and refuse
        the rare values, such as ones containing ``$$``, that cannot be
        written literally this way.
        """
        for command in cls.LITERAL_SUBMIT_COMMANDS:
            value = submit_description.get(command)
            if not value or "$" not in value:
                continue
            literal_value = value.replace("$", "$(DOLLAR)")
            submitted_value = htcondor.Submit(  # noqa: F821
                {"value": literal_value}
            ).expand("value")
            if submitted_value != value:
                raise ComputingBackendSubmissionValueError(
                    "HTCondor submit command {!r} contains a value that cannot "
                    "be submitted literally, such as '$$'".format(command)
                )
            submit_description[command] = literal_value

    def _get_workflow(self):
        """Get workflow from db."""
        workflow = (
            Session.query(Workflow).filter_by(id_=self.workflow_uuid).one_or_none()
        )
        if workflow:
            return workflow
        else:
            pass

    @classmethod
    def _is_file_transfer_directory(cls, name):
        """Return whether a workspace entry is an HTCondor transfer directory."""
        return name.startswith(cls.FILE_TRANSFER_DIRECTORY_PREFIX) and name.endswith(
            cls.FILE_TRANSFER_DIRECTORY_SUFFIX
        )

    def _get_shared_workflow_paths(self):
        """Return the paths within the workflow-engine state that jobs need."""
        workflow_type = getattr(self.workflow, "type_", None)
        return self.SHARED_WORKFLOW_PATHS.get(workflow_type, set())

    def _is_shared_workflow_path(self, relative_path):
        """Return whether a path lies within the engine state that jobs need."""
        return any(
            relative_path == path or relative_path.startswith(path + os.sep)
            for path in self._get_shared_workflow_paths()
        )

    def _is_internal_workflow_path(self, relative_path):
        """Return whether a path contains workflow-engine runtime state."""
        workflow_type = getattr(self.workflow, "type_", None)
        internal_paths = self.INTERNAL_WORKFLOW_PATHS.get(workflow_type, set())
        top_level_path = relative_path.split(os.sep, 1)[0]
        return top_level_path in internal_paths and not self._is_shared_workflow_path(
            relative_path
        )

    def _exclude_internal_workflow_paths(
        self, root, entries, base_path, directories=False
    ):
        """Return entries excluding workflow-engine runtime state paths.

        :param directories: Whether the entries are directories. Directories
            that lead to the engine state that jobs need are kept.
        """
        kept_entries = []
        for entry in entries:
            relative_path = os.path.relpath(os.path.join(root, entry), base_path)
            if not self._is_internal_workflow_path(relative_path) or (
                directories
                and any(
                    path.startswith(relative_path + os.sep)
                    for path in self._get_shared_workflow_paths()
                )
            ):
                kept_entries.append(entry)
        return kept_entries

    @staticmethod
    def _hash_file_object(file_object):
        """Return the SHA-256 digest of an open file."""
        digest = hashlib.sha256()
        for chunk in iter(lambda: file_object.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _hash_file(cls, path):
        """Return the SHA-256 digest of a regular file, without following links."""
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with open_regular_file(fd, "rb") as file_object:
            return cls._hash_file_object(file_object)

    @staticmethod
    def _file_signature(path):
        """Return metadata that identifies a local workspace file."""
        file_stat = os.stat(path, follow_symlinks=False)
        return (
            file_stat.st_dev,
            file_stat.st_ino,
            stat.S_IFMT(file_stat.st_mode),
            file_stat.st_size,
            file_stat.st_mtime_ns,
            file_stat.st_ctime_ns,
        )

    @classmethod
    def _files_equal(cls, first_path, second_path):
        """Return whether two regular files have identical contents."""
        first_stat = os.stat(first_path, follow_symlinks=False)
        second_stat = os.stat(second_path, follow_symlinks=False)
        if (
            not stat.S_ISREG(first_stat.st_mode)
            or not stat.S_ISREG(second_stat.st_mode)
            or first_stat.st_size != second_stat.st_size
        ):
            return False
        return cls._hash_file(first_path) == cls._hash_file(second_path)

    def _snapshot_workspace(self):
        """Record workspace metadata before the HTCondor job runs."""
        file_signatures = {}
        symlinks = set()
        for root, directories, files in os.walk(self.workflow_workspace):
            directories[:] = self._exclude_internal_workflow_paths(
                root, directories, self.workflow_workspace, directories=True
            )
            files = self._exclude_internal_workflow_paths(
                root, files, self.workflow_workspace
            )
            regular_directories = []
            for directory in directories:
                path = os.path.join(root, directory)
                relative_path = os.path.relpath(path, self.workflow_workspace)
                # Only top-level staging directories stay out of the transfer.
                if os.sep not in relative_path and self._is_file_transfer_directory(
                    directory
                ):
                    continue
                if os.path.islink(path):
                    symlinks.add(relative_path)
                else:
                    regular_directories.append(directory)
            directories[:] = regular_directories

            for filename in files:
                path = os.path.join(root, filename)
                relative_path = os.path.relpath(path, self.workflow_workspace)
                if os.path.islink(path):
                    symlinks.add(relative_path)
                    continue
                try:
                    file_signatures[relative_path] = self._file_signature(path)
                except FileNotFoundError:
                    # A concurrently removed file cannot be an input to this job.
                    continue
        return file_signatures, symlinks

    def _find_untransferable_symlinks(self, symlinks):
        """Return the workspace symbolic links that HTCondor must not transfer.

        HTCondor transfers the files that symbolic links point to. Links must
        therefore point into the workspace, and neither to the workspace itself
        nor into the directories that the transfer leaves out.
        """
        workspace = os.path.realpath(self.workflow_workspace)
        untransferable_symlinks = []
        for relative_path in symlinks:
            target = os.path.relpath(
                os.path.realpath(os.path.join(self.workflow_workspace, relative_path)),
                workspace,
            )
            top_level_target = target.split(os.sep, 1)[0]
            if (
                top_level_target in (os.curdir, os.pardir)
                or self._is_file_transfer_directory(top_level_target)
                or self._is_internal_workflow_path(target)
            ):
                untransferable_symlinks.append(relative_path)
        return sorted(untransferable_symlinks)

    def _prepare_file_transfer(self):
        """Prepare job inputs and a local destination for the returned sandbox."""
        os.makedirs(self.file_transfer_workspace)
        input_files = self._get_input_files().split(",")
        input_files = [filename for filename in input_files if filename]
        self.input_files = input_files
        self._copy_wrapper_file()
        self.input_file_signatures, self.input_symlinks = self._snapshot_workspace()
        untransferable_symlinks = self._find_untransferable_symlinks(
            self.input_symlinks
        )
        if untransferable_symlinks:
            raise ComputingBackendSubmissionValueError(
                "The HTCondor backend cannot transfer symbolic links that point "
                "outside of the workspace, to the workspace itself, or to internal "
                "REANA files: {}".format(", ".join(untransferable_symlinks[:10]))
            )
        transfer_input_files = []
        for filename in input_files:
            if self._is_shared_workflow_path(filename):
                path = self._stage_shared_workflow_path(filename)
            else:
                path = os.path.join(self.workflow_workspace, filename)
            if path not in transfer_input_files:
                transfer_input_files.append(path)
        transfer_input_files.append(self.wrapper_path)
        return ",".join(transfer_input_files)

    def _stage_shared_workflow_path(self, relative_path):
        """Stage engine state that jobs need, and return the path to transfer.

        HTCondor places each transferred path at the top of the job directory.
        Copy the path with its parent directories into the file-transfer
        directory, and transfer its top-level directory. Copies leave the
        workspace files as they are, which the returned outputs are compared
        with.
        """
        top_level_path = relative_path.split(os.sep, 1)[0]
        self.staged_paths.add(top_level_path)
        staged_path = os.path.join(self.file_transfer_workspace, relative_path)
        try:
            shutil.copytree(
                os.path.join(self.workflow_workspace, relative_path), staged_path
            )
        finally:
            # Keep the copied directories removable, whatever their permissions,
            # also after a failed copy.
            for root, _, _ in os.walk(staged_path):
                with contextlib.suppress(OSError):
                    os.chmod(root, stat.S_IMODE(os.stat(root).st_mode) | stat.S_IRWXU)
        return os.path.join(self.file_transfer_workspace, top_level_path)

    def _remove_staged_paths(self):
        """Remove the staged engine state once HTCondor has spooled it.

        HTCondor returns the job outputs to the same place later on.
        """
        for path in self.staged_paths:
            try:
                shutil.rmtree(os.path.join(self.file_transfer_workspace, path))
            except OSError:
                # The job is submitted. The outputs are still compared with
                # the workspace files.
                logging.error(
                    "Failed to remove staged HTCondor input: %s", path, exc_info=True
                )
        self.staged_paths.clear()

    def cleanup_file_transfer(self):
        """Remove the local HTCondor file-transfer workspace."""
        try:
            shutil.rmtree(self.file_transfer_workspace)
        except FileNotFoundError:
            pass
        except OSError:
            logging.error(
                "Failed to remove HTCondor file-transfer directory %s",
                self.file_transfer_workspace,
                exc_info=True,
            )

    def _validate_promotion_path(self, path):
        """Ensure that an output destination remains inside the workspace."""
        workspace = os.path.realpath(self.workflow_workspace)
        parent = os.path.realpath(os.path.dirname(path))
        if os.path.commonpath([workspace, parent]) != workspace:
            raise RuntimeError(
                "HTCondor output path escapes the workflow workspace: {}".format(path)
            )

    def _was_input_symlink(self, relative_path):
        """Return whether a path is or descends from an input symlink."""
        path_parts = relative_path.split(os.sep)
        return any(
            os.path.join(*path_parts[:part_count]) in self.input_symlinks
            for part_count in range(1, len(path_parts) + 1)
        )

    def _verify_unchanged_input_symlink(self, relative_path, returned_path):
        """Reject changed content returned for an input file symlink."""
        destination = os.path.join(self.workflow_workspace, relative_path)
        if not os.path.islink(destination):
            self._raise_concurrent_modification(relative_path)
        # Compare with the link's target only while it is in the workspace, and
        # read it without following any further links.
        workspace = os.path.realpath(self.workflow_workspace)
        target = os.path.relpath(os.path.realpath(destination), workspace)
        if target.split(os.sep, 1)[0] in (os.curdir, os.pardir):
            self._raise_concurrent_modification(relative_path)
        try:
            with workspace_utils.open_file(
                self.workflow_workspace, target, "rb"
            ) as target_file:
                files_equal = self._hash_file(returned_path) == self._hash_file_object(
                    target_file
                )
        except (OSError, ValueError, REANAWorkspaceError):
            files_equal = False
        if not files_equal:
            self._raise_concurrent_modification(relative_path)

    @staticmethod
    def _raise_concurrent_modification(relative_path):
        """Raise an output conflict for a locally changed workspace path."""
        raise RuntimeError(
            "HTCondor output conflicts with a concurrently modified "
            "workspace file: {}".format(relative_path)
        )

    def _get_unchanged_files(self):
        """Return the input files that the job has listed as unchanged.

        HTCondor returns these files too, from its own copy of the inputs.
        """
        path = os.path.join(self.file_transfer_workspace, self.unchanged_files_filename)
        try:
            fd = os.open(
                path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            )
            with open_regular_file(fd, "rb") as unchanged_files:
                filenames = unchanged_files.read().split(b"\0")[:-1]
        except (OSError, ValueError):
            return set()
        return {os.path.normpath(os.fsdecode(filename)) for filename in filenames}

    def promote_output(self):
        """Move new and modified HTCondor output files into the workspace."""
        if not os.path.isdir(self.file_transfer_workspace):
            raise RuntimeError(
                "HTCondor file-transfer directory does not exist: {}".format(
                    self.file_transfer_workspace
                )
            )
        self._remove_returned_kerberos_credentials()
        unchanged_files = self._get_unchanged_files()

        for root, directories, files in os.walk(self.file_transfer_workspace):
            directories[:] = self._exclude_internal_workflow_paths(
                root, directories, self.file_transfer_workspace, directories=True
            )
            files = self._exclude_internal_workflow_paths(
                root, files, self.file_transfer_workspace
            )
            for directory in list(directories):
                source = os.path.join(root, directory)
                relative_path = os.path.relpath(source, self.file_transfer_workspace)
                if self._was_input_symlink(relative_path):
                    logging.warning(
                        "Skipping returned HTCondor content rooted at input "
                        "directory symlink: %s",
                        relative_path,
                    )
                    directories.remove(directory)
                    continue
                if os.path.islink(source):
                    raise RuntimeError(
                        "Refusing to promote HTCondor output symlink: {}".format(source)
                    )

                destination = os.path.join(self.workflow_workspace, relative_path)
                self._validate_promotion_path(destination)
                if os.path.islink(destination):
                    self._raise_concurrent_modification(relative_path)
                os.makedirs(destination, exist_ok=True)

            for filename in files:
                source = os.path.join(root, filename)
                if os.path.islink(source):
                    raise RuntimeError(
                        "Refusing to promote HTCondor output symlink: {}".format(source)
                    )

                relative_path = os.path.relpath(source, self.file_transfer_workspace)
                if relative_path in self.internal_output_files:
                    continue
                if self._was_input_symlink(relative_path):
                    if relative_path not in unchanged_files:
                        self._verify_unchanged_input_symlink(relative_path, source)
                    continue

                destination = os.path.join(self.workflow_workspace, relative_path)
                self._validate_promotion_path(destination)
                input_signature = self.input_file_signatures.get(relative_path)
                destination_exists = os.path.lexists(destination)

                if input_signature is not None:
                    if (
                        not destination_exists
                        or os.path.islink(destination)
                        or self._file_signature(destination) != input_signature
                    ):
                        # The workspace file has changed while the job was running.
                        if relative_path in unchanged_files or (
                            os.path.isfile(destination)
                            and self._files_equal(source, destination)
                        ):
                            continue
                        self._raise_concurrent_modification(relative_path)
                    if self._files_equal(source, destination):
                        continue
                elif destination_exists:
                    if (
                        not os.path.islink(destination)
                        and os.path.isfile(destination)
                        and self._files_equal(source, destination)
                    ):
                        continue
                    self._raise_concurrent_modification(relative_path)

                os.makedirs(os.path.dirname(destination), exist_ok=True)
                os.replace(source, destination)

        self.cleanup_file_transfer()

    def _remove_returned_kerberos_credentials(self):
        """Delete any worker credential cache before promoting job output."""
        cache_filenames = set(self.kerberos_cache_files)
        if self.kerberos:
            try:
                with os.scandir(self.file_transfer_workspace) as entries:
                    for entry in entries:
                        if (
                            entry.name not in self.input_file_signatures
                            and entry.name.endswith(self.KRB5_FILE_CACHE_SUFFIXES)
                            and entry.is_file(follow_symlinks=False)
                            and self._has_kerberos_file_cache_magic(entry.path)
                        ):
                            if entry.name not in cache_filenames:
                                logging.warning(
                                    "Removing returned HTCondor Kerberos credential "
                                    "cache with unexpected filename: %s",
                                    entry.name,
                                )
                            cache_filenames.add(entry.name)
            except OSError as exc:
                raise RuntimeError(
                    "Failed to inspect returned HTCondor Kerberos credential caches"
                ) from exc

        for filename in cache_filenames:
            cache_path = os.path.join(self.file_transfer_workspace, filename)
            try:
                os.unlink(cache_path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RuntimeError(
                    "Failed to remove returned HTCondor Kerberos credential cache"
                ) from exc

    @staticmethod
    def _has_kerberos_file_cache_magic(path):
        """Return whether a regular file starts with the Kerberos ccache marker."""
        try:
            fd = os.open(
                path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            )
        except OSError as error:
            if is_refused_symlink(error):
                return False
            raise
        try:
            cache_file = open_regular_file(fd, "rb")
        except ValueError:
            return False
        with cache_file:
            magic = cache_file.read(2)
        return len(magic) == 2 and magic[0] == 0x05 and 1 <= magic[1] <= 4

    def _get_input_files(self):
        """Get files and dirs from workflow space."""
        input_files = []
        forbidden_files = {".job.ad", ".machine.ad", ".chirp.config"}
        skip_extensions = (".err", ".log", ".out")
        for item in os.listdir(self.workflow_workspace):
            if (
                item not in forbidden_files
                and not item.endswith(skip_extensions)
                and not self._is_file_transfer_directory(item)
                and not self._is_internal_workflow_path(item)
            ):
                input_files.append(item)
        workspace = os.path.realpath(self.workflow_workspace)
        for path in sorted(self._get_shared_workflow_paths()):
            full_path = os.path.join(workspace, path)
            # Transfer only directories reached without symbolic links.
            if os.path.isdir(full_path) and os.path.realpath(full_path) == full_path:
                input_files.append(path)

        return ",".join(input_files)

    def _create_wrapper_file(self, mode):
        """Create the job wrapper file, refusing any existing file or link."""
        directory_fd = os.open(
            self.file_transfer_workspace,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
        try:
            fd = os.open(
                self.wrapper_filename,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o666,
                dir_fd=directory_fd,
            )
        finally:
            os.close(directory_fd)
        return os.fdopen(fd, mode)

    def _format_unchanged_files_setup(self, cleanup=None):
        """Return the part of the job wrapper that skips unchanged input files.

        :param cleanup: Command that the wrapper already runs on exit, if any.
        """
        input_files = [
            shlex.quote(os.path.join(os.curdir, filename))
            for filename in self.input_files
            if filename not in self.internal_output_files
        ]
        if not input_files:
            return ""
        return SKIP_UNCHANGED_FILES.format(
            unchanged_files=self.unchanged_files_filename,
            input_files=" ".join(input_files),
            cleanup="{}; ".format(cleanup) if cleanup else "",
        )

    def _copy_wrapper_file(self):
        """Write the job wrapper into its per-job transfer directory.

        The unpacked-image wrapper runs outside the container and binds the
        execute scratch directory into /srv. Keep its existing scratch lookup;
        Docker instead validates the IWD restored by its submit shell.
        """
        try:
            if not self.unpacked_img:
                with open(self.DOCKER_WRAPPER_PATH, "rb") as wrapper_file:
                    wrapper = wrapper_file.read()
                unchanged_files_setup = self._format_unchanged_files_setup(
                    cleanup="reana_cleanup_kerberos_cache" if self.kerberos else None
                )
                if unchanged_files_setup:
                    shebang, separator, body = wrapper.partition(b"\n")
                    setup = os.fsencode(unchanged_files_setup)
                    wrapper = shebang + separator + setup + body
                if self.kerberos:
                    wrapper = os.fsencode(
                        self._with_kerberos_cache_cleanup(os.fsdecode(wrapper))
                    )
                with self._create_wrapper_file("wb") as wrapper_file:
                    wrapper_file.write(wrapper)
            else:
                docker_img = shlex.quote(self.docker_img)
                command = shlex.quote(self._format_arguments() + " | bash")
                if self.kerberos:
                    template = """#!/bin/bash
scratch_directory="${{_CONDOR_SCRATCH_DIR:-$PWD}}"
scratch_directory="${{scratch_directory%/}}"

case "${{KRB5CCNAME:-}}" in
    FILE:*) kerberos_cache="${{KRB5CCNAME#FILE:}}" ;;
    *)
        printf '%s\\n' "HTCondor did not provide a FILE Kerberos cache." >&2
        exit 1
        ;;
esac

case "$kerberos_cache" in
    "$scratch_directory"/*) ;;
    *)
        printf '%s\\n' "HTCondor Kerberos cache is outside the job scratch directory." >&2
        exit 1
        ;;
esac

cleanup_kerberos_cache() {{
    if ! rm -f -- "$kerberos_cache" "${{kerberos_cache}}.tmp"; then
        printf '%s\\n' "Failed to remove HTCondor Kerberos cache." >&2
    fi
}}
trap cleanup_kerberos_cache EXIT

if [ ! -r "$kerberos_cache" ]; then
    printf '%s\\n' "HTCondor Kerberos cache is not readable." >&2
    exit 1
fi

{unchanged_files_setup}container_cache="/srv/${{kerberos_cache#"$scratch_directory"/}}"
singularity exec \\
    --home "$scratch_directory:/srv" \\
    --bind "$scratch_directory:/srv" \\
    --bind /cvmfs \\
    --bind /eos \\
    --env "KRB5CCNAME=FILE:$container_cache" \\
    {docker_img} \\
    bash -c {command}
""".format(
                        docker_img=docker_img,
                        command=command,
                        unchanged_files_setup=self._format_unchanged_files_setup(
                            cleanup="cleanup_kerberos_cache"
                        ),
                    )
                else:
                    template = """#!/bin/bash
{unchanged_files_setup}singularity exec \\
    --home "$PWD:/srv" \\
    --bind "$PWD:/srv" \\
    --bind /cvmfs \\
    --bind /eos \\
    {docker_img} \\
    bash -c {command}
""".format(
                        docker_img=docker_img,
                        command=command,
                        unchanged_files_setup=self._format_unchanged_files_setup(),
                    )
                with self._create_wrapper_file("wb") as wrapper_file:
                    wrapper_file.write(os.fsencode(template))
        except Exception as e:
            logging.error(
                "Failed to copy job wrapper file: {0}".format(e), exc_info=True
            )
            raise e

    @staticmethod
    def _with_kerberos_cache_cleanup(wrapper):
        """Validate the Docker job's Kerberos cache and remove it on exit."""
        shebang, separator, body = wrapper.partition("\n")
        if shebang != "#!/bin/bash" or not separator:
            raise RuntimeError("The HTCondor Docker wrapper has an invalid shebang")

        # This prologue shares a shell with the separately maintained Docker
        # wrapper, so prefix its names to avoid changing the cleanup target.
        kerberos_setup = r"""reana_scratch_directory="${_CONDOR_JOB_IWD:?_CONDOR_JOB_IWD is not set}"
reana_scratch_directory="${reana_scratch_directory%/}"

if [ -z "${KRB5CCNAME+x}" ]; then
    printf '%s\n' "HTCondor did not provide KRB5CCNAME." >&2
    exit 1
fi

case "$KRB5CCNAME" in
    FILE:*) reana_kerberos_cache="${KRB5CCNAME#FILE:}" ;;
    *)
        printf '%s\n' \
            "HTCondor Kerberos cache is not a FILE cache." >&2
        exit 1
        ;;
esac

case "$reana_kerberos_cache" in
    "$reana_scratch_directory"/*) ;;
    *)
        printf '%s\n' \
            "HTCondor Kerberos cache is outside the job scratch directory." >&2
        exit 1
        ;;
esac

reana_cleanup_kerberos_cache() {
    if ! rm -f -- "$reana_kerberos_cache" "${reana_kerberos_cache}.tmp"; then
        printf '%s\n' "Failed to remove HTCondor Kerberos cache." >&2
    fi
    return 0
}
trap reana_cleanup_kerberos_cache EXIT

if [ ! -f "$reana_kerberos_cache" ] || [ ! -r "$reana_kerberos_cache" ]; then
    printf '%s\n' "HTCondor Kerberos cache is not a readable file." >&2
    exit 1
fi"""

        return "{}\n\n{}\n\n{}".format(shebang, kerberos_setup, body)

    @retry(stop_max_attempt_number=MAX_NUM_RETRIES, wait_fixed=RETRY_WAIT_TIME)
    def _submit(self, submit):
        """Execute submission transaction."""
        if self.kerberos:
            credd = HTCondorJobManagerCERN._get_credd()
            credd.add_user_cred(htcondor.CredType.Kerberos, None)  # noqa: F821
        schedd = HTCondorJobManagerCERN._get_schedd()
        logging.info("Submitting job - {}".format(submit))
        result = schedd.submit(submit, count=1, spool=True)
        HTCondorJobManagerCERN._spool_input(result)
        return result.cluster()

    @staticmethod
    @retry(stop_max_attempt_number=MAX_NUM_RETRIES, wait_fixed=RETRY_WAIT_TIME)
    def _spool_input(result):
        schedd = HTCondorJobManagerCERN._get_schedd()
        logging.info("Spooling job inputs - {}".format(result))
        schedd.spool(result)

    @staticmethod
    @retry(stop_max_attempt_number=MAX_NUM_RETRIES, wait_fixed=RETRY_WAIT_TIME)
    def _get_schedd():
        """Find and return the HTCondor schedd."""
        schedd = getattr(thread_local, "MONITOR_THREAD_SCHEDD", None)
        if schedd is None:
            schedd_host = htcondor.param.get("SCHEDD_HOST")  # noqa: F821
            if not schedd_host:
                raise RuntimeError("SCHEDD_HOST is not configured")

            schedd_location = htcondor.Collector().locate(  # noqa: F821
                htcondor.DaemonType.Schedd, schedd_host  # noqa: F821
            )
            if schedd_location is None:
                raise RuntimeError(
                    "Unable to locate HTCondor schedd {}".format(schedd_host)
                )

            schedd = htcondor.Schedd(schedd_location)  # noqa: F821
            setattr(thread_local, "MONITOR_THREAD_SCHEDD", schedd)
        logging.info("Getting schedd: {}".format(thread_local.MONITOR_THREAD_SCHEDD))
        return thread_local.MONITOR_THREAD_SCHEDD

    @staticmethod
    @retry(stop_max_attempt_number=MAX_NUM_RETRIES, wait_fixed=RETRY_WAIT_TIME)
    def _get_credd():
        """Find the HTCondor Credd associated with the configured schedd."""
        # Each RJC process serves one workflow and CERN identity, so this
        # thread-local client cannot be reused across workflow owners.
        credd = getattr(thread_local, "MONITOR_THREAD_CREDD", None)
        if credd is None:
            schedd_host = htcondor.param.get("SCHEDD_HOST")  # noqa: F821
            if not schedd_host:
                raise RuntimeError("SCHEDD_HOST is not configured")

            credd_location = htcondor.Collector().locate(  # noqa: F821
                htcondor.DaemonType.Credd, schedd_host  # noqa: F821
            )
            if credd_location is None:
                raise RuntimeError(
                    "Unable to locate HTCondor Credd for schedd {}".format(schedd_host)
                )

            credd = htcondor.Credd(credd_location)  # noqa: F821
            setattr(thread_local, "MONITOR_THREAD_CREDD", credd)
        logging.info("Getting credd: {}".format(thread_local.MONITOR_THREAD_CREDD))
        return thread_local.MONITOR_THREAD_CREDD

    @staticmethod
    def stop(backend_job_id):
        """Stop HTCondor job execution."""
        try:
            schedd = HTCondorJobManagerCERN._get_schedd()
            schedd.act(
                htcondor.JobAction.Remove,  # noqa: F821
                "ClusterId=={}".format(backend_job_id),
            )
        except Exception as e:
            logging.error(e, exc_info=True)

    @staticmethod
    @retry(stop_max_attempt_number=MAX_NUM_RETRIES, wait_fixed=RETRY_WAIT_TIME)
    def spool_output(backend_job_id):
        """Transfer job output."""
        schedd = HTCondorJobManagerCERN._get_schedd()
        logging.info("Spooling jobs {} output.".format(backend_job_id))
        schedd.retrieve("ClusterId == {}".format(backend_job_id))

    @classmethod
    def get_logs(cls, backend_job_id, **kwargs):
        """Return job logs if log files are present.

        :param backend_job_id: ID of the job in the backend.
        :param kwargs: Additional parameters needed to fetch logs.
            In the case of HTCondor, the ``workspace`` parameter is needed.
        :return: String containing the job logs.
        """
        if "workspace" not in kwargs:
            raise ValueError("Missing 'workspace' parameter")
        workspace = kwargs["workspace"]

        log_files = [
            "reana_job." + str(backend_job_id) + ".0.err",
            "reana_job." + str(backend_job_id) + ".0.out",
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

    @staticmethod
    def find_job_in_history(backend_job_id):
        """Return job if present in condor history."""
        schedd = HTCondorJobManagerCERN._get_schedd()
        ads = ["ClusterId", "JobStatus", "ExitCode", "RemoveReason"]
        condor_jobs = schedd.history(
            "ClusterId == {0}".format(backend_job_id), ads, match=1
        )
        return condor_jobs[0] if condor_jobs else None
