# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""Tests for the CERN HTCondor job manager."""

import base64
import logging
import os
import shlex
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import pytest

classad = pytest.importorskip("classad2")
htcondor = pytest.importorskip("htcondor2")

# ``htcondor2.Submit.jobs()`` is not implemented in HTCondor 24.12. Expand
# ClassAds through the v1 bindings, which wrap the same C++ ``SubmitHash``.
import htcondor as legacy_htcondor  # noqa: E402

from reana_job_controller import htcondorcern_job_manager  # noqa: E402
from reana_job_controller import job_monitor  # noqa: E402
from reana_job_controller.errors import (  # noqa: E402
    ComputingBackendSubmissionValueError,
)


@pytest.fixture
def manager_dependencies():
    """Patch the heavy dependencies of the HTCondor manager constructor."""
    mock_workflow = mock.MagicMock()
    mock_workflow.get_full_workflow_name.return_value = "wf"
    with mock.patch.object(
        htcondorcern_job_manager.HTCondorJobManagerCERN,
        "_get_workflow",
        return_value=mock_workflow,
    ), mock.patch.object(htcondorcern_job_manager, "initialize_krb5_token"):
        yield


@pytest.fixture
def manager(manager_dependencies):
    """Construct an HTCondor manager with its external dependencies patched."""
    return htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace="/data",
        job_name="job",
        htcondor_max_runtime="3600",
    )


@pytest.fixture
def installed_docker_wrapper(monkeypatch):
    """Make the shipped Docker wrapper available as if it were installed."""
    wrapper_source = Path(__file__).resolve().parent.parent / "etc" / "job_wrapper.sh"
    monkeypatch.setattr(
        htcondorcern_job_manager.HTCondorJobManagerCERN,
        "DOCKER_WRAPPER_PATH",
        str(wrapper_source),
    )
    return wrapper_source


@pytest.fixture
def captured_submit(manager_dependencies):
    """Patch ``execute()``'s side effects and capture the submit description.

    Returns a builder ``submit(**kwargs)`` that constructs the manager,
    exposes it as ``submit.manager``, calls ``execute()``, and returns the
    ``htcondor2.Submit`` object that the manager would send to the schedd.
    """
    captured = {}

    def fake_executor_submit(_fn, submit):
        captured["submit"] = submit
        future = mock.MagicMock()
        future.result.return_value = "cluster123"
        return future

    fake_app = mock.MagicMock()
    fake_app.htcondor_executor.submit.side_effect = fake_executor_submit

    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    with mock.patch.object(
        htcondorcern_job_manager, "current_app", fake_app
    ), mock.patch.object(htcondorcern_job_manager.os, "chdir"), mock.patch.object(
        Manager, "_prepare_file_transfer", return_value=""
    ), mock.patch.object(
        Manager, "before_execution"
    ), mock.patch.object(
        Manager, "create_job_in_db"
    ):

        def build_and_execute(**kwargs):
            captured.clear()
            formatted_arguments = kwargs.pop(
                "formatted_arguments", "echo payload|base64 -d"
            )
            base = dict(
                docker_img="img",
                cmd="ls",
                env_vars={},
                workflow_uuid="uuid",
                workflow_workspace="/data",
                job_name="job",
                htcondor_max_runtime="3600",
            )
            base.update(kwargs)
            manager = Manager(**base)
            build_and_execute.manager = manager
            with mock.patch.object(
                Manager, "_format_arguments", return_value=formatted_arguments
            ):
                manager.execute()
            return captured["submit"]

        yield build_and_execute


# --- constructor wiring -------------------------------------------------------


def test_constructor_stores_kerberos_and_isolates_cache_names_per_user(
    manager_dependencies, monkeypatch
):
    """Credential cache filtering must follow each manager's CERN identity."""
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    monkeypatch.setenv("CERN_USER", "alice")
    alice_manager = Manager(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace="/data",
        job_name="job",
        kerberos=True,
    )
    monkeypatch.setenv("CERN_USER", "bob")
    bob_manager = Manager(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace="/data",
        job_name="job",
    )

    assert alice_manager.kerberos is True
    assert alice_manager.kerberos_cache_files == {"alice.cc", "alice.cc.tmp"}
    assert {"alice.cc", "alice.cc.tmp"} <= alice_manager.internal_output_files
    assert bob_manager.kerberos is False
    assert bob_manager.kerberos_cache_files == set()
    assert "bob.cc" not in bob_manager.internal_output_files
    assert "alice.cc" not in bob_manager.internal_output_files
    assert "alice.cc" not in Manager.INTERNAL_OUTPUT_FILES


def test_constructor_requires_cern_user_for_kerberos(manager_dependencies, monkeypatch):
    """Credential forwarding must have a deterministic cache filename."""
    monkeypatch.delenv("CERN_USER", raising=False)

    with pytest.raises(RuntimeError, match="CERN_USER"):
        htcondorcern_job_manager.HTCondorJobManagerCERN(
            docker_img="img",
            cmd="ls",
            env_vars={},
            workflow_uuid="uuid",
            workflow_workspace="/data",
            job_name="job",
            kerberos=True,
        )


def test_constructor_stores_htcondor_request_attributes(manager_dependencies):
    """Constructor must store the four new HTCondor request attributes."""
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace="/data",
        job_name="job",
        htcondor_request_cpus="4",
        htcondor_request_memory="4000",
        htcondor_request_disk="100000",
        htcondor_requirements='(Arch =?= "aarch64")',
    )
    assert manager.htcondor_request_cpus == "4"
    assert manager.htcondor_request_memory == "4000"
    assert manager.htcondor_request_disk == "100000"
    assert manager.htcondor_requirements == '(Arch =?= "aarch64")'


def test_constructor_defaults_htcondor_request_attributes_to_empty(
    manager_dependencies,
):
    """When unset, the four new HTCondor request attributes default to empty."""
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace="/data",
        job_name="job",
    )
    assert manager.htcondor_request_cpus == ""
    assert manager.htcondor_request_memory == ""
    assert manager.htcondor_request_disk == ""
    assert manager.htcondor_requirements == ""


# --- submit-description mapping in execute() ----------------------------------


def test_execute_builds_v2_submit_description(captured_submit):
    """The manager must use the v2 Submit API with string values."""
    submit = captured_submit()

    assert isinstance(submit, htcondor.Submit)
    assert submit["description"] == "wf_job"
    wrapper_filename = captured_submit.manager.wrapper_filename
    expected_shell = (
        'cd "${_CONDOR_JOB_IWD:?_CONDOR_JOB_IWD is not set}" && '
        'exec /bin/bash "$_CONDOR_JOB_IWD/'
        + wrapper_filename
        + "\" echo 'payload|base64' -d"
    )
    assert submit["shell"] == expected_shell
    assert "executable" not in submit.keys()
    assert "arguments" not in submit.keys()
    assert submit["docker_override_entrypoint"] == "False"
    assert submit["initialdir"].startswith("/data/reana_job.")
    assert submit["initialdir"].endswith(".filetransfer")
    assert submit["MY.JobMaxRetries"] == "3"
    assert submit["MY.DockerImage"] == classad.quote("img")
    assert submit["MY.WantDocker"] == "True"
    assert submit["MY.DockerNetworkType"] == classad.quote("host")
    assert submit["MY.MaxRunTime"] == "3600"
    assert submit["MY.Requirements"] == "True"
    assert "log" not in submit.keys()
    assert all(isinstance(value, str) for value in submit.values())


def test_execute_docker_shell_materializes_expected_classad(captured_submit):
    """HTCondor must turn ``shell`` into an untransferred ``/bin/sh``."""
    submit = captured_submit()
    expanded_submit = legacy_htcondor.Submit(
        {
            "shell": submit["shell"],
            "docker_override_entrypoint": submit["docker_override_entrypoint"],
        }
    )

    job_ad = next(iter(expanded_submit.jobs(count=1)))

    assert job_ad["Cmd"] == "/bin/sh"
    assert job_ad["TransferExecutable"] is False
    assert job_ad["DockerOverrideEntrypoint"] is False


def test_execute_docker_shell_restores_scratch_directory(captured_submit, tmp_path):
    """A changed directory and non-executable wrapper must not break a job."""
    submit = captured_submit()
    scratch_directory = tmp_path / "scratch"
    entrypoint_directory = tmp_path / "entrypoint-workdir"
    scratch_directory.mkdir()
    entrypoint_directory.mkdir()

    wrapper_filename = captured_submit.manager.wrapper_filename
    wrapper = scratch_directory / wrapper_filename
    wrapper.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$PWD" "$#" "$1" "$2" "$3" '
        '>"$_CONDOR_JOB_IWD/execution.txt"\n'
    )
    wrapper.chmod(0o644)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text("#!/bin/sh\n" 'cd "$ENTRYPOINT_WORKDIR"\n' 'exec "$@"\n')
    entrypoint.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            "ENTRYPOINT_WORKDIR": str(entrypoint_directory),
            "_CONDOR_JOB_IWD": str(scratch_directory),
        }
    )

    subprocess.run(
        [str(entrypoint), "/bin/sh", "-c", submit["shell"]],
        check=True,
        env=environment,
    )

    assert (scratch_directory / "execution.txt").read_text().splitlines() == [
        str(scratch_directory),
        "3",
        "echo",
        "payload|base64",
        "-d",
    ]


def test_execute_docker_shell_runs_real_wrapper(captured_submit, tmp_path):
    """The trampoline must execute the shipped wrapper without an execute bit."""
    payload = "printf 'hello-from-job\\n' > result.txt"
    encoded_payload = base64.b64encode(payload.encode()).decode()
    submit = captured_submit(
        formatted_arguments="echo {}|base64 -d".format(encoded_payload)
    )
    scratch_directory = tmp_path / "scratch"
    entrypoint_directory = tmp_path / "entrypoint-workdir"
    scratch_directory.mkdir()
    entrypoint_directory.mkdir()
    wrapper_filename = captured_submit.manager.wrapper_filename
    wrapper = scratch_directory / wrapper_filename
    wrapper_source = Path(__file__).resolve().parent.parent / "etc" / "job_wrapper.sh"
    wrapper.write_text(wrapper_source.read_text())
    wrapper.chmod(0o644)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text("#!/bin/sh\n" 'cd "$ENTRYPOINT_WORKDIR"\n' 'exec "$@"\n')
    entrypoint.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            "ENTRYPOINT_WORKDIR": str(entrypoint_directory),
            "_CONDOR_JOB_IWD": str(scratch_directory),
        }
    )

    subprocess.run(
        [str(entrypoint), "/bin/sh", "-c", submit["shell"]],
        check=True,
        env=environment,
    )

    assert (scratch_directory / "result.txt").read_text() == "hello-from-job\n"


def test_non_kerberos_docker_wrapper_is_copied_verbatim(
    manager_dependencies, installed_docker_wrapper, tmp_path
):
    """Docker jobs without Kerberos must keep the shipped wrapper unchanged."""
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(tmp_path),
        job_name="job",
    )
    Path(manager.file_transfer_workspace).mkdir()
    manager._copy_wrapper_file()

    wrapper = Path(manager.wrapper_path)
    assert wrapper.read_bytes() == installed_docker_wrapper.read_bytes()


@pytest.mark.parametrize("exit_code", [0, 23])
def test_kerberos_docker_wrapper_removes_cache_and_preserves_payload_status(
    manager_dependencies, installed_docker_wrapper, tmp_path, monkeypatch, exit_code
):
    """A Kerberos Docker wrapper must clean both caches without masking failure."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "scratch directory"
    workspace.mkdir()
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    manager._copy_wrapper_file()

    cache = workspace / "johndoe.cc"
    cache.write_text("credential")
    cache_tmp = workspace / "johndoe.cc.tmp"
    cache_tmp.write_text("temporary credential")
    payload = base64.b64encode(f"exit {exit_code}".encode()).decode()
    environment = os.environ.copy()
    environment.update(
        {
            "_CONDOR_JOB_IWD": str(workspace) + "/",
            "_CONDOR_SCRATCH_DIR": str(tmp_path / "unused-scratch-path"),
            "KRB5CCNAME": "FILE:{}".format(cache),
        }
    )

    result = subprocess.run(
        [
            "bash",
            manager.wrapper_path,
            "echo",
            "{}|base64".format(payload),
            "-d",
        ],
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == exit_code
    assert not cache.exists()
    assert not cache_tmp.exists()


def test_kerberos_docker_wrapper_rejects_cache_outside_scratch(
    manager_dependencies, installed_docker_wrapper, tmp_path, monkeypatch
):
    """Reject an external cache before executing the payload or deleting it."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside_cache = tmp_path / "johndoe.cc"
    outside_cache.write_text("credential")
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    manager._copy_wrapper_file()

    payload = base64.b64encode(b"touch payload-ran").decode()
    environment = os.environ.copy()
    environment.update(
        {
            "_CONDOR_JOB_IWD": str(workspace),
            "KRB5CCNAME": "FILE:{}".format(outside_cache),
        }
    )
    result = subprocess.run(
        [
            "bash",
            manager.wrapper_path,
            "echo",
            "{}|base64".format(payload),
            "-d",
        ],
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "outside the job scratch directory" in result.stderr
    assert outside_cache.exists()
    assert not (workspace / "payload-ran").exists()


@pytest.mark.parametrize(
    ("krb5ccname", "warning"),
    [
        (None, "did not provide KRB5CCNAME"),
        ("", "is not a FILE cache"),
        ("DIR:/tmp/krb5cc", "is not a FILE cache"),
        ("FILE:{workspace}/missing.cc", "is not a readable file"),
    ],
)
def test_kerberos_docker_wrapper_rejects_unusable_cache_configuration(
    manager_dependencies,
    installed_docker_wrapper,
    tmp_path,
    monkeypatch,
    krb5ccname,
    warning,
):
    """Reject missing or unsupported caches before executing the payload."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    manager._copy_wrapper_file()

    payload = base64.b64encode(b"touch payload-ran").decode()
    environment = os.environ.copy()
    environment["_CONDOR_JOB_IWD"] = str(workspace)
    if krb5ccname is None:
        environment.pop("KRB5CCNAME", None)
    else:
        environment["KRB5CCNAME"] = krb5ccname.format(workspace=workspace)
    result = subprocess.run(
        [
            "bash",
            manager.wrapper_path,
            "echo",
            "{}|base64".format(payload),
            "-d",
        ],
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert warning in result.stderr
    assert not (workspace / "payload-ran").exists()


@pytest.mark.parametrize("working_directory", [None, ""])
def test_kerberos_docker_wrapper_requires_job_working_directory(
    tmp_path, working_directory
):
    """Reject a missing working directory before executing the payload."""
    wrapper = tmp_path / "wrapper.sh"
    wrapper.write_text(
        htcondorcern_job_manager.HTCondorJobManagerCERN._with_kerberos_cache_cleanup(
            "#!/bin/bash\ntouch payload-ran\n"
        )
    )
    cache = tmp_path / "johndoe.cc"
    cache.write_text("credential")
    environment = os.environ.copy()
    environment.update(
        {"_CONDOR_SCRATCH_DIR": str(tmp_path), "KRB5CCNAME": f"FILE:{cache}"}
    )
    if working_directory is None:
        environment.pop("_CONDOR_JOB_IWD", None)
    else:
        environment["_CONDOR_JOB_IWD"] = working_directory

    result = subprocess.run(
        ["bash", str(wrapper)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "_CONDOR_JOB_IWD is not set" in result.stderr
    assert cache.exists()
    assert not (tmp_path / "payload-ran").exists()


@pytest.mark.parametrize("exit_code", [0, 23])
def test_kerberos_docker_cleanup_names_do_not_collide_with_wrapper_globals(
    tmp_path, exit_code
):
    """Keep the validated cleanup target when the wrapper uses generic names."""
    cache = tmp_path / "credential.cc"
    cache.write_text("credential")
    cache_tmp = tmp_path / "credential.cc.tmp"
    cache_tmp.write_text("temporary credential")
    result_file = tmp_path / "result.txt"
    result_file.write_text("result")
    wrapper = tmp_path / "wrapper.sh"
    wrapper.write_text(
        htcondorcern_job_manager.HTCondorJobManagerCERN._with_kerberos_cache_cleanup(
            '#!/bin/bash\nscratch_directory="$PWD"\n'
            'kerberos_cache="$PWD/result.txt"\n'
            "cleanup_kerberos_cache() { exit 42; }\n"
            f"exit {exit_code}\n"
        )
    )
    environment = os.environ.copy()
    environment.update(
        {"_CONDOR_JOB_IWD": str(tmp_path), "KRB5CCNAME": f"FILE:{cache}"}
    )

    result = subprocess.run(
        ["bash", str(wrapper)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )

    assert result.returncode == exit_code
    assert not cache.exists()
    assert not cache_tmp.exists()
    assert result_file.read_text() == "result"


@pytest.mark.parametrize("exit_code", [0, 23])
def test_kerberos_docker_wrapper_preserves_status_when_cleanup_fails(
    manager_dependencies, installed_docker_wrapper, tmp_path, monkeypatch, exit_code
):
    """A cleanup warning must not replace the payload's exit status."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(tmp_path),
        job_name="job",
        kerberos=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    manager._copy_wrapper_file()
    cache = tmp_path / "johndoe.cc"
    cache.write_text("credential")
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    failing_rm = bin_directory / "rm"
    failing_rm.write_text(
        '#!/bin/sh\nif [ "$1" = "-f" ]; then exit 1; fi\nexec /bin/rm "$@"\n'
    )
    failing_rm.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            "_CONDOR_JOB_IWD": str(tmp_path),
            "KRB5CCNAME": f"FILE:{cache}",
            "PATH": str(bin_directory) + os.pathsep + environment["PATH"],
        }
    )
    payload = base64.b64encode(f"touch payload-ran; exit {exit_code}".encode()).decode()

    result = subprocess.run(
        ["bash", manager.wrapper_path, "echo", f"{payload}|base64", "-d"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )

    assert result.returncode == exit_code
    assert "Failed to remove HTCondor Kerberos cache" in result.stderr
    assert cache.exists()
    assert (tmp_path / "payload-ran").exists()


def test_prepare_file_transfer_isolates_concurrent_docker_wrappers(
    manager_dependencies, installed_docker_wrapper, tmp_path, monkeypatch
):
    """Concurrent jobs must prepare wrappers in independent staging paths."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    plain_manager = Manager(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="plain-job",
    )
    kerberos_manager = Manager(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="kerberos-job",
        kerberos=True,
    )

    barrier = threading.Barrier(2)
    original_copy_wrapper = Manager._copy_wrapper_file

    def copy_wrapper_concurrently(manager):
        barrier.wait()
        original_copy_wrapper(manager)

    with mock.patch.object(
        Manager, "_copy_wrapper_file", copy_wrapper_concurrently
    ), ThreadPoolExecutor(max_workers=2) as executor:
        plain_future = executor.submit(plain_manager._prepare_file_transfer)
        kerberos_future = executor.submit(kerberos_manager._prepare_file_transfer)
        plain_inputs = plain_future.result().split(",")
        kerberos_inputs = kerberos_future.result().split(",")

    assert plain_manager.wrapper_path != kerberos_manager.wrapper_path
    assert plain_manager.wrapper_filename != kerberos_manager.wrapper_filename
    assert plain_manager.job_id in plain_manager.wrapper_filename
    assert kerberos_manager.job_id in kerberos_manager.wrapper_filename
    assert plain_manager.wrapper_path in plain_inputs
    assert kerberos_manager.wrapper_path in kerberos_inputs
    assert Path(plain_manager.wrapper_path).read_bytes() == (
        installed_docker_wrapper.read_bytes()
    )
    assert (
        "trap reana_cleanup_kerberos_cache EXIT"
        in Path(kerberos_manager.wrapper_path).read_text()
    )
    assert not (workspace / "job_wrapper.sh").exists()


def test_execute_preserves_unpacked_image_submission(captured_submit):
    """Unpacked images must keep using the generated Singularity wrapper."""
    submit = captured_submit(unpacked_img=True)

    assert submit["executable"] == captured_submit.manager.wrapper_path
    assert "arguments" not in submit.keys()
    assert "MY.DockerImage" not in submit.keys()
    assert "MY.WantDocker" not in submit.keys()


def test_execute_submits_unpacked_image_wrapper_path_literally(
    captured_submit, submit_probe
):
    """The wrapper of unpacked images must run from the prepared directory."""
    submit = captured_submit(
        unpacked_img=True, workflow_workspace="/data/run-$(ClusterId)-" + submit_probe
    )
    wrapper_path = captured_submit.manager.wrapper_path

    expanded_submit = legacy_htcondor.Submit({"executable": submit["executable"]})
    job_ad = next(iter(expanded_submit.jobs(count=1, clusterid=42)))

    assert job_ad["Cmd"] == wrapper_path


@pytest.mark.parametrize("unpacked_img", [False, True])
def test_execute_requests_kerberos_credential(
    captured_submit, unpacked_img, monkeypatch
):
    """Every explicitly Kerberos-enabled HTCondor job must request its ticket."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    submit = captured_submit(kerberos=True, unpacked_img=unpacked_img)

    assert submit["MY.SendCredential"] == "True"


def test_execute_omits_kerberos_credential_by_default(captured_submit):
    """Jobs that did not opt in must not receive a Kerberos credential."""
    submit = captured_submit()

    assert "MY.SendCredential" not in submit.keys()


def test_execute_sets_request_cpus_as_string(captured_submit):
    submit = captured_submit(htcondor_request_cpus="4")
    assert submit["request_cpus"] == "4"


def test_execute_converts_request_memory_to_mib(captured_submit):
    submit = captured_submit(htcondor_request_memory="4 GB")
    assert submit["request_memory"] == "4096"


def test_execute_rounds_up_request_memory(captured_submit):
    """A ``1 KB`` request must not silently become ``0`` MiB."""
    submit = captured_submit(htcondor_request_memory="1 KB")
    assert submit["request_memory"] == "1"


def test_execute_converts_request_disk_to_kib(captured_submit):
    submit = captured_submit(htcondor_request_disk="10 GB")
    assert submit["request_disk"] == "10485760"


def test_execute_sets_requirements_as_complete_classad_expression(captured_submit):
    submit = captured_submit(htcondor_requirements='(Arch =?= "aarch64")')
    rendered = submit["MY.Requirements"]
    expr = classad.ExprTree(rendered)

    assert isinstance(expr, classad.ExprTree)
    # Asserting on stable fragments rather than exact normal form, since
    # classad2's str() can vary in spacing/case across library versions.
    assert "Arch" in rendered
    assert "=?=" in rendered
    assert "aarch64" in rendered


def test_execute_formats_multiple_environment_variables(captured_submit):
    """Environment variables must use HTCondor's portable new syntax."""
    submit = captured_submit(env_vars={"CACHE": "on", "LABEL": "two words"})
    environment = submit["environment"]

    assert environment.startswith("\"'CACHE=on' 'LABEL=two words' ")
    # The workspace path of the job controller does not exist on execute nodes.
    assert "REANA_WORKSPACE" not in environment
    assert "'REANA_WORKFLOW_UUID=uuid'" in environment
    assert environment.endswith('"')


@pytest.mark.parametrize(
    "cmd",
    ["echo hello", 'cat "$REANA_WORKSPACE/input" > "$REANA_WORKSPACE/output"'],
)
def test_format_arguments_accepts_yadage_commands_without_workspace_path(manager, cmd):
    """Run Yadage commands that do not mention the workspace path."""
    manager.workflow.type_ = "yadage"
    manager.cmd = cmd

    encoded_cmd = shlex.split(manager._format_arguments())[1].split("|")[0]
    assert base64.b64decode(encoded_cmd).decode().endswith("\n" + cmd)


def test_format_env_vars_escapes_quotes(manager):
    """Environment syntax must preserve literal single and double quotes."""
    manager.env_vars = {"QUOTED": "a'b\"c"}

    assert manager._format_env_vars() == "\"'QUOTED=a''b\"\"c'\""


@pytest.mark.parametrize("forbidden_character", ["\n", "\r", "\x00"])
def test_execute_rejects_submit_command_injection(captured_submit, forbidden_character):
    """Untrusted values must not create additional submit-file lines."""
    job_name = "job{}MY.MaxRunTime = 999999".format(forbidden_character)

    with pytest.raises(ValueError, match="description"):
        captured_submit(job_name=job_name)


def test_execute_rejects_environment_command_injection(captured_submit):
    """Environment values must not inject additional submit-file lines."""
    env_vars = {"CACHE": "on\nMY.MaxRunTime = 999999"}

    with pytest.raises(ValueError, match="environment"):
        captured_submit(env_vars=env_vars)


# --- literal workflow values ------------------------------------------------

SUBMIT_PROBE = "$ENV(REANA_TEST_SUBMIT_PROBE)"
"""A submit macro that would expand to the job controller's environment."""


@pytest.fixture
def submit_probe(monkeypatch):
    """Give the probed environment variable a recognisable value."""
    monkeypatch.setenv("REANA_TEST_SUBMIT_PROBE", "leaked")
    return SUBMIT_PROBE


@pytest.mark.parametrize(
    "kwargs, command",
    [
        ({"job_name": "job-" + SUBMIT_PROBE}, "description"),
        ({"docker_img": "img:" + SUBMIT_PROBE}, "MY.DockerImage"),
        ({"htcondor_accounting_group": SUBMIT_PROBE}, "MY.AccountingGroup"),
        (
            {"htcondor_requirements": '(Arch =?= "' + SUBMIT_PROBE + '")'},
            "MY.Requirements",
        ),
        ({"env_vars": {"PROBE": SUBMIT_PROBE}}, "environment"),
        ({"workflow_workspace": "/data/" + SUBMIT_PROBE}, "initialdir"),
    ],
)
def test_execute_submits_workflow_values_literally(
    captured_submit, submit_probe, kwargs, command
):
    """HTCondor must not expand submit macros in workflow values."""
    submit = captured_submit(**kwargs)

    submitted = submit.expand(command)
    assert submit_probe in submitted
    assert "leaked" not in submitted


def test_execute_submits_transferred_file_names_literally(
    captured_submit, submit_probe
):
    """Workspace file names in the transfer list must stay literal."""
    transfer_input_files = "/data/{}.txt,/data/plain.txt".format(submit_probe)
    with mock.patch.object(
        htcondorcern_job_manager.HTCondorJobManagerCERN,
        "_prepare_file_transfer",
        return_value=transfer_input_files,
    ):
        submit = captured_submit()

    assert submit.expand("transfer_input_files") == transfer_input_files


def test_execute_job_ad_carries_literal_job_name(captured_submit, submit_probe):
    """The job's own ClassAd must show the job name as given."""
    submit = captured_submit(job_name="job-" + submit_probe)

    expanded_submit = legacy_htcondor.Submit(
        {"executable": "/bin/true", "description": submit["description"]}
    )
    job_ad = next(iter(expanded_submit.jobs(count=1)))

    assert job_ad["JobDescription"] == "wf_job-" + submit_probe


def test_execute_keeps_reana_submit_macros(captured_submit, submit_probe):
    """REANA's own macros, such as ``$(ClusterId)``, must still expand."""
    submit = captured_submit(job_name="job-" + submit_probe)

    assert submit["output"] == "reana_job.$(ClusterId).$(ProcId).out"
    assert submit["error"] == "reana_job.$(ClusterId).$(ProcId).err"


@pytest.mark.parametrize("job_name", ["job-$$(Name)", "job-$(DOLLAR)"])
def test_execute_rejects_values_that_cannot_stay_literal(captured_submit, job_name):
    """Values that HTCondor cannot receive literally must be refused."""
    with pytest.raises(ValueError, match="description.*literally"):
        captured_submit(job_name=job_name)


def test_execute_omits_optional_request_attrs_when_absent(captured_submit):
    """Absent resource requests must not appear in the submit description."""
    submit = captured_submit()
    keys = submit.keys()

    assert "request_cpus" not in keys
    assert "request_memory" not in keys
    assert "request_disk" not in keys
    assert submit["MY.Requirements"] == "True"


# --- output staging ----------------------------------------------------------


@pytest.fixture
def workspace_manager(manager_dependencies, tmp_path):
    """Construct an HTCondor manager with a temporary workflow workspace."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
    )
    return manager


def test_prepare_file_transfer_uses_job_uuid_workspace(workspace_manager):
    """Stage returned files under the workflow workspace using the job UUID."""
    workspace = workspace_manager.workflow_workspace
    input_path = os.path.join(workspace, "input.txt")
    with open(input_path, "w") as input_file:
        input_file.write("input")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"), mock.patch.object(
        workspace_manager, "_hash_file"
    ) as hash_file:
        input_files = workspace_manager._prepare_file_transfer()

    assert input_files.split(",") == [input_path, workspace_manager.wrapper_path]
    assert workspace_manager.job_id in workspace_manager.file_transfer_workspace
    assert os.path.isdir(workspace_manager.file_transfer_workspace)
    assert workspace_manager.input_file_signatures["input.txt"]
    hash_file.assert_not_called()


def test_prepare_file_transfer_records_symlinks_without_following_them(
    workspace_manager,
):
    """Do not inspect symlink targets when snapshotting the workspace."""
    workspace = workspace_manager.workflow_workspace
    dangling_link = os.path.join(workspace, "dangling-link")
    os.symlink("missing-target", dangling_link)

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"), mock.patch.object(
        workspace_manager, "_hash_file"
    ) as hash_file:
        workspace_manager._prepare_file_transfer()

    assert "dangling-link" in workspace_manager.input_symlinks
    assert "dangling-link" not in workspace_manager.input_file_signatures
    hash_file.assert_not_called()


@pytest.mark.parametrize(
    "link_path, link_target",
    [
        ("copied-input", "{outside}/service-account-token"),
        ("data/up-link", "../../outside/service-account-token"),
        ("dangling-outside", "{outside}/missing"),
        ("root-link", "."),
        ("staging-link", "reana_job.another-job.filetransfer/result.txt"),
        ("data/reana_job.nested.filetransfer", "{outside}"),
        (
            "data/reana_job.nested.filetransfer/token",
            "{outside}/service-account-token",
        ),
    ],
)
def test_prepare_file_transfer_refuses_untransferable_symlinks(
    workspace_manager, tmp_path, link_path, link_target
):
    """Refuse links that would make HTCondor send files from elsewhere."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "service-account-token").write_text("secret")
    workspace = workspace_manager.workflow_workspace
    os.makedirs(os.path.join(workspace, "data"))
    os.makedirs(os.path.join(workspace, "reana_job.another-job.filetransfer"))
    os.makedirs(os.path.dirname(os.path.join(workspace, link_path)), exist_ok=True)
    os.symlink(link_target.format(outside=outside), os.path.join(workspace, link_path))

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        with pytest.raises(
            ComputingBackendSubmissionValueError,
            match="cannot transfer symbolic links",
        ) as error:
            workspace_manager._prepare_file_transfer()

    assert link_path in str(error.value)


def test_prepare_file_transfer_refuses_link_chains_leaving_workspace(
    workspace_manager, tmp_path
):
    """Refuse every link of a chain whose last link leaves the workspace."""
    workspace = workspace_manager.workflow_workspace
    os.makedirs(os.path.join(workspace, "data"))
    os.symlink("second-hop", os.path.join(workspace, "first-hop"))
    os.symlink("data/third-hop", os.path.join(workspace, "second-hop"))
    os.symlink(str(tmp_path / "outside"), os.path.join(workspace, "data/third-hop"))

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        with pytest.raises(ComputingBackendSubmissionValueError) as error:
            workspace_manager._prepare_file_transfer()

    assert str(error.value).endswith("data/third-hop, first-hop, second-hop")


@pytest.mark.parametrize(
    "workflow_type, state_directory",
    [("snakemake", ".snakemake"), ("yadage", "_yadage")],
)
def test_prepare_file_transfer_refuses_links_to_engine_state(
    workspace_manager, workflow_type, state_directory
):
    """Refuse links to the state directory that the transfer leaves out."""
    workspace_manager.workflow = mock.Mock(type_=workflow_type)
    workspace = workspace_manager.workflow_workspace
    os.makedirs(os.path.join(workspace, state_directory))
    os.symlink(
        os.path.join(state_directory, "log"), os.path.join(workspace, "state-link")
    )

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        with pytest.raises(ComputingBackendSubmissionValueError, match="state-link"):
            workspace_manager._prepare_file_transfer()


def test_prepare_file_transfer_accepts_symlinks_inside_workspace(workspace_manager):
    """Keep transferring links that point to other workspace files."""
    workspace = workspace_manager.workflow_workspace
    os.makedirs(os.path.join(workspace, "data"))
    with open(os.path.join(workspace, "data", "target.txt"), "w") as target_file:
        target_file.write("input")
    os.symlink("data/target.txt", os.path.join(workspace, "relative-link"))
    os.symlink(
        os.path.join(workspace, "data", "target.txt"),
        os.path.join(workspace, "absolute-link"),
    )
    os.symlink("data", os.path.join(workspace, "directory-link"))
    os.symlink("relative-link", os.path.join(workspace, "chain-link"))
    os.symlink("target.txt", os.path.join(workspace, "data", "nested-link"))

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._prepare_file_transfer().split(",")

    for name in ("relative-link", "absolute-link", "directory-link", "chain-link"):
        assert os.path.join(workspace, name) in input_files


def test_execute_removes_staging_directory_after_refusing_links(
    workspace_manager, tmp_path
):
    """Remove the staging directory of a job whose input links are refused."""
    os.symlink(
        str(tmp_path / "outside"),
        os.path.join(workspace_manager.workflow_workspace, "outside-link"),
    )

    with mock.patch.object(workspace_manager, "before_execution"), mock.patch.object(
        workspace_manager, "_copy_wrapper_file"
    ), mock.patch.object(htcondorcern_job_manager.os, "chdir"):
        with pytest.raises(
            ComputingBackendSubmissionValueError, match="to the workspace itself"
        ):
            workspace_manager.execute()

    assert not os.path.exists(workspace_manager.file_transfer_workspace)


def test_get_input_files_excludes_file_transfer_directories(workspace_manager):
    """Do not send another HTCondor job's staging directory as input."""
    transfer_directory = os.path.join(
        workspace_manager.workflow_workspace,
        "reana_job.another-job.filetransfer",
    )
    os.makedirs(transfer_directory)

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._get_input_files().split(",")

    assert "reana_job.another-job.filetransfer" not in input_files


@pytest.mark.parametrize("filename", ["job_wrapper.sh", "job_singularity_wrapper.sh"])
def test_wrapper_filenames_remain_available_to_workflows(workspace_manager, filename):
    """Per-job wrapper names must not reserve old workspace filenames."""
    workspace_path = Path(workspace_manager.workflow_workspace) / filename
    workspace_path.write_text("input")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._prepare_file_transfer().split(",")

    assert str(workspace_path) in input_files
    returned_path = Path(workspace_manager.file_transfer_workspace) / filename
    returned_path.write_text("output")

    workspace_manager.promote_output()

    assert workspace_path.read_text() == "output"


def test_prepare_file_transfer_excludes_yadage_engine_state(workspace_manager):
    """Do not transfer or snapshot Yadage's concurrently updated state."""
    workspace_manager.workflow.type_ = "yadage"
    workspace = workspace_manager.workflow_workspace
    code_directory = os.path.join(workspace, "code")
    os.makedirs(code_directory)
    with open(os.path.join(code_directory, "analysis.py"), "w") as analysis:
        analysis.write("print('hello')")
    yadage_state = os.path.join(workspace, "_yadage", "adage")
    os.makedirs(yadage_state)
    with open(os.path.join(yadage_state, "adagesnap.txt"), "w") as snapshot:
        snapshot.write("engine state")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._prepare_file_transfer().split(",")

    assert input_files == [code_directory, workspace_manager.wrapper_path]
    assert not any(
        path == "_yadage" or path.startswith("_yadage/")
        for path in workspace_manager.input_file_signatures
    )


def test_prepare_file_transfer_excludes_snakemake_engine_state(workspace_manager):
    """Do not transfer or snapshot Snakemake's concurrently updated state."""
    workspace_manager.workflow.type_ = "snakemake"
    workspace = workspace_manager.workflow_workspace
    code_directory = os.path.join(workspace, "code")
    os.makedirs(code_directory)
    with open(os.path.join(code_directory, "analysis.py"), "w") as analysis:
        analysis.write("print('hello')")
    snakemake_state = os.path.join(workspace, ".snakemake", "metadata")
    os.makedirs(snakemake_state)
    with open(os.path.join(snakemake_state, "result"), "w") as metadata:
        metadata.write("engine state")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._prepare_file_transfer().split(",")

    assert input_files == [code_directory, workspace_manager.wrapper_path]
    assert not any(
        path == ".snakemake" or path.startswith(".snakemake/")
        for path in workspace_manager.input_file_signatures
    )


def test_promote_output_ignores_returned_yadage_engine_state(workspace_manager):
    """Do not overwrite Yadage state defensively if HTCondor returns it."""
    workspace_manager.workflow.type_ = "yadage"
    workspace = workspace_manager.workflow_workspace
    yadage_state = os.path.join(workspace, "_yadage", "adage")
    os.makedirs(yadage_state)
    snapshot_path = os.path.join(yadage_state, "adagesnap.txt")
    with open(snapshot_path, "w") as snapshot:
        snapshot.write("current engine state")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    returned_yadage_state = os.path.join(
        workspace_manager.file_transfer_workspace, "_yadage", "adage"
    )
    os.makedirs(returned_yadage_state)
    with open(os.path.join(returned_yadage_state, "adagesnap.txt"), "w") as snapshot:
        snapshot.write("stale engine state")
    with open(
        os.path.join(workspace_manager.file_transfer_workspace, "result.txt"), "w"
    ) as result:
        result.write("result")

    workspace_manager.promote_output()

    with open(snapshot_path) as snapshot:
        assert snapshot.read() == "current engine state"
    with open(os.path.join(workspace, "result.txt")) as result:
        assert result.read() == "result"
    assert not os.path.exists(workspace_manager.file_transfer_workspace)


def test_promote_output_ignores_returned_snakemake_engine_state(workspace_manager):
    """Do not overwrite concurrently updated Snakemake state."""
    workspace_manager.workflow.type_ = "snakemake"
    workspace = workspace_manager.workflow_workspace
    snakemake_state = os.path.join(workspace, ".snakemake", "metadata")
    os.makedirs(snakemake_state)
    metadata_path = os.path.join(snakemake_state, "result")
    with open(metadata_path, "w") as metadata:
        metadata.write("initial engine state")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    with open(metadata_path, "w") as metadata:
        metadata.write("current engine state")
    returned_snakemake_state = os.path.join(
        workspace_manager.file_transfer_workspace, ".snakemake", "metadata"
    )
    os.makedirs(returned_snakemake_state)
    with open(os.path.join(returned_snakemake_state, "result"), "w") as metadata:
        metadata.write("stale engine state")
    with open(
        os.path.join(workspace_manager.file_transfer_workspace, "result.txt"), "w"
    ) as result:
        result.write("result")

    workspace_manager.promote_output()

    with open(metadata_path) as metadata:
        assert metadata.read() == "current engine state"
    with open(os.path.join(workspace, "result.txt")) as result:
        assert result.read() == "result"
    assert not os.path.exists(workspace_manager.file_transfer_workspace)


def _write(path, content):
    """Write a file, creating its parent directories."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as file_:
        file_.write(content)


def _read(path):
    """Read a file."""
    with open(path) as file_:
        return file_.read()


@pytest.fixture
def snakemake_storage_workspace(workspace_manager):
    """Return a Snakemake workspace with a local copy of a storage file."""
    workspace_manager.workflow.type_ = "snakemake"
    workspace = workspace_manager.workflow_workspace
    _write(os.path.join(workspace, ".snakemake", "storage", "xrootd", "in.root"), "in")
    _write(os.path.join(workspace, ".snakemake", "incomplete", "marker"), "state")
    _write(os.path.join(workspace, "storage", "user.txt"), "user")
    return workspace


def test_prepare_file_transfer_stages_snakemake_storage(
    workspace_manager, snakemake_storage_workspace
):
    """Transfer Snakemake's copies of storage files to their place in the job."""
    workspace = snakemake_storage_workspace
    staged_state = os.path.join(workspace_manager.file_transfer_workspace, ".snakemake")
    stored_file = os.path.join(workspace, ".snakemake", "storage", "xrootd", "in.root")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._prepare_file_transfer().split(",")

    assert sorted(input_files) == sorted(
        [
            os.path.join(workspace, "storage"),
            staged_state,
            workspace_manager.wrapper_path,
        ]
    )
    staged_file = os.path.join(staged_state, "storage", "xrootd", "in.root")
    assert _read(staged_file) == "in"
    assert not os.path.samefile(staged_file, stored_file)
    assert os.listdir(staged_state) == ["storage"]
    assert ".snakemake/storage/xrootd/in.root" in (
        workspace_manager.input_file_signatures
    )
    assert ".snakemake/incomplete/marker" not in (
        workspace_manager.input_file_signatures
    )

    workspace_manager._remove_staged_paths()

    assert not os.path.exists(staged_state)
    assert _read(stored_file) == "in"


def test_prepare_file_transfer_removes_read_only_staged_storage(
    workspace_manager, snakemake_storage_workspace
):
    """Remove staged storage directories whatever their permissions."""
    storage = os.path.join(snakemake_storage_workspace, ".snakemake", "storage")
    os.chmod(os.path.join(storage, "xrootd"), 0o555)
    try:
        with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
            workspace_manager._prepare_file_transfer()
        workspace_manager._remove_staged_paths()
    finally:
        os.chmod(os.path.join(storage, "xrootd"), 0o755)

    assert not os.path.exists(
        os.path.join(workspace_manager.file_transfer_workspace, ".snakemake")
    )


def test_prepare_file_transfer_removes_partly_staged_storage(
    workspace_manager, snakemake_storage_workspace
):
    """Remove read-only staged storage directories after a failed copy."""
    storage = os.path.join(snakemake_storage_workspace, ".snakemake", "storage")
    os.symlink("missing", os.path.join(storage, "xrootd", "dangling"))
    os.chmod(os.path.join(storage, "xrootd"), 0o555)
    try:
        with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
            with pytest.raises(shutil.Error):
                workspace_manager._prepare_file_transfer()
        workspace_manager.cleanup_file_transfer()
    finally:
        os.chmod(os.path.join(storage, "xrootd"), 0o755)

    assert not os.path.exists(workspace_manager.file_transfer_workspace)


def test_remove_staged_paths_keeps_submitted_job(workspace_manager, caplog):
    """Log a failed removal of staged files, as the job is already submitted."""
    workspace_manager.staged_paths.add(".snakemake")
    with mock.patch.object(
        htcondorcern_job_manager.shutil, "rmtree", side_effect=PermissionError
    ):
        workspace_manager._remove_staged_paths()

    assert "Failed to remove staged HTCondor input: .snakemake" in caplog.text


def test_prepare_file_transfer_ignores_linked_snakemake_directory(workspace_manager):
    """Transfer no storage files reached through a linked directory."""
    workspace_manager.workflow.type_ = "snakemake"
    workspace = workspace_manager.workflow_workspace
    _write(os.path.join(workspace, "elsewhere", "storage", "in.root"), "in")
    os.symlink("elsewhere", os.path.join(workspace, ".snakemake"))

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        input_files = workspace_manager._prepare_file_transfer().split(",")

    assert input_files == [
        os.path.join(workspace, "elsewhere"),
        workspace_manager.wrapper_path,
    ]


def test_prepare_file_transfer_accepts_links_to_snakemake_storage(
    workspace_manager, snakemake_storage_workspace
):
    """Accept links to storage files, which the jobs receive."""
    os.symlink(
        ".snakemake/storage/xrootd/in.root",
        os.path.join(snakemake_storage_workspace, "in.root"),
    )

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()


def test_promote_output_returns_snakemake_storage(
    workspace_manager, snakemake_storage_workspace
):
    """Return new and updated storage files, but no other Snakemake state."""
    workspace = snakemake_storage_workspace
    returned = workspace_manager.file_transfer_workspace
    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()
    workspace_manager._remove_staged_paths()

    _write(os.path.join(returned, ".snakemake", "storage", "xrootd", "in.root"), "new")
    _write(os.path.join(returned, ".snakemake", "storage", "xrootd", "out.root"), "out")
    _write(os.path.join(returned, ".snakemake", "incomplete", "marker"), "stale")
    _write(os.path.join(returned, ".snakemake", "log"), "stale")

    workspace_manager.promote_output()

    storage = os.path.join(workspace, ".snakemake", "storage", "xrootd")
    assert _read(os.path.join(storage, "in.root")) == "new"
    assert _read(os.path.join(storage, "out.root")) == "out"
    assert _read(os.path.join(workspace, ".snakemake", "incomplete", "marker")) == (
        "state"
    )
    assert not os.path.exists(os.path.join(workspace, ".snakemake", "log"))
    assert os.listdir(os.path.join(workspace, "storage")) == ["user.txt"]


def test_promote_output_detects_conflicting_storage_files(
    workspace_manager, snakemake_storage_workspace
):
    """Refuse a returned storage file that has changed in the workspace."""
    workspace = snakemake_storage_workspace
    stored_file = os.path.join(workspace, ".snakemake", "storage", "xrootd", "in.root")
    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()
    workspace_manager._remove_staged_paths()
    _write(stored_file, "changed meanwhile")
    _write(
        os.path.join(
            workspace_manager.file_transfer_workspace,
            ".snakemake",
            "storage",
            "xrootd",
            "in.root",
        ),
        "new",
    )

    with pytest.raises(RuntimeError, match="concurrently modified"):
        workspace_manager.promote_output()


@pytest.mark.parametrize(
    "returned, unchanged", [("in", True), ("job", False)], ids=["unchanged", "new"]
)
def test_promote_output_detects_storage_changes_keeping_modification_time(
    workspace_manager, snakemake_storage_workspace, returned, unchanged
):
    """Keep a storage file changed meanwhile, even with its old modification time."""
    stored_file = os.path.join(
        snakemake_storage_workspace, ".snakemake", "storage", "xrootd", "in.root"
    )
    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()
    workspace_manager._remove_staged_paths()
    status = os.stat(stored_file)
    # File times change in ticks of the kernel clock, of up to 10 ms.
    time.sleep(0.02)
    _write(stored_file, "ne")
    os.utime(stored_file, ns=(status.st_atime_ns, status.st_mtime_ns))
    returned_path = os.path.join(".snakemake", "storage", "xrootd", "in.root")
    _write(
        os.path.join(workspace_manager.file_transfer_workspace, returned_path), returned
    )

    with mock.patch.object(
        workspace_manager,
        "_get_unchanged_files",
        return_value={returned_path} if unchanged else set(),
    ):
        if unchanged:
            workspace_manager.promote_output()
        else:
            with pytest.raises(RuntimeError, match="concurrently modified"):
                workspace_manager.promote_output()

    assert _read(stored_file) == "ne"


def test_promote_output_accepts_files_linked_to_storage(
    workspace_manager, snakemake_storage_workspace
):
    """Accept outputs of files that share their data with storage files."""
    workspace = snakemake_storage_workspace
    os.link(
        os.path.join(workspace, ".snakemake", "storage", "xrootd", "in.root"),
        os.path.join(workspace, "in.root"),
    )
    os.makedirs(os.path.join(workspace, "data"))
    _write(os.path.join(workspace, "data", "input.txt"), "data")
    os.symlink(
        os.path.join("..", "..", "..", "data", "input.txt"),
        os.path.join(workspace, ".snakemake", "storage", "xrootd", "data.txt"),
    )
    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()
    workspace_manager._remove_staged_paths()
    returned = workspace_manager.file_transfer_workspace
    _write(os.path.join(returned, "in.root"), "updated")
    _write(os.path.join(returned, "data", "input.txt"), "updated")

    workspace_manager.promote_output()

    assert _read(os.path.join(workspace, "in.root")) == "updated"
    assert _read(os.path.join(workspace, "data", "input.txt")) == "updated"


def test_promote_output_ignores_returned_file_named_like_engine_state(
    workspace_manager, snakemake_storage_workspace
):
    """Do not replace Snakemake's state directory with a returned file."""
    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()
    workspace_manager._remove_staged_paths()
    _write(os.path.join(workspace_manager.file_transfer_workspace, ".snakemake"), "x")

    workspace_manager.promote_output()

    assert os.path.isdir(os.path.join(snakemake_storage_workspace, ".snakemake"))


def test_execute_removes_staged_files_after_submission(captured_submit):
    """Remove the staged files once HTCondor has spooled the job inputs."""
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    with mock.patch.object(Manager, "_remove_staged_paths") as remove_staged_paths:
        captured_submit()

    remove_staged_paths.assert_called_once_with()


def test_promote_output_deletes_returned_kerberos_cache_before_other_output(
    manager_dependencies, tmp_path, monkeypatch
):
    """Worker caches must be removed before any user output is promoted."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
    )
    transfer_workspace = Path(manager.file_transfer_workspace)
    transfer_workspace.mkdir()
    for filename in manager.kerberos_cache_files:
        (transfer_workspace / filename).write_text("credential")
    (transfer_workspace / "result.txt").write_text("result")

    manager.promote_output()

    assert (workspace / "result.txt").read_text() == "result"
    assert not (workspace / "johndoe.cc").exists()
    assert not (workspace / "johndoe.cc.tmp").exists()
    assert not transfer_workspace.exists()


def test_promote_output_detects_cache_named_after_execute_identity(
    manager_dependencies, tmp_path, monkeypatch
):
    """Ccache magic must catch worker caches not named after ``CERN_USER``."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
    )
    transfer_workspace = Path(manager.file_transfer_workspace)
    transfer_workspace.mkdir()
    (transfer_workspace / "execute-user.cc").write_bytes(b"\x05\x04credential")
    (transfer_workspace / "execute-user.cc.tmp").write_bytes(
        b"\x05\x03temporary credential"
    )
    (transfer_workspace / "generated.cc").write_text("int main() { return 0; }")

    manager.promote_output()

    assert not (workspace / "execute-user.cc").exists()
    assert not (workspace / "execute-user.cc.tmp").exists()
    assert (workspace / "generated.cc").read_text() == "int main() { return 0; }"
    assert not transfer_workspace.exists()


def test_promote_output_fails_before_promotion_when_cache_cannot_be_deleted(
    manager_dependencies, tmp_path, monkeypatch
):
    """Do not continue promotion when a returned credential cannot be removed."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
    )
    transfer_workspace = Path(manager.file_transfer_workspace)
    transfer_workspace.mkdir()
    (transfer_workspace / "johndoe.cc").mkdir()
    (transfer_workspace / "result.txt").write_text("result")

    with pytest.raises(RuntimeError, match="Kerberos credential cache"):
        manager.promote_output()

    assert not (workspace / "result.txt").exists()


def test_promote_output_moves_only_new_and_modified_files(workspace_manager):
    """Merge returned output without replacing unchanged input files."""
    workspace = workspace_manager.workflow_workspace
    input_path = os.path.join(workspace, "input.txt")
    modified_path = os.path.join(workspace, "modified.txt")
    with open(input_path, "w") as input_file:
        input_file.write("unchanged")
    input_inode = os.stat(input_path).st_ino
    with open(modified_path, "w") as modified_file:
        modified_file.write("before")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    transfer_workspace = workspace_manager.file_transfer_workspace
    with open(os.path.join(transfer_workspace, "input.txt"), "w") as input_file:
        input_file.write("unchanged")
    with open(os.path.join(transfer_workspace, "modified.txt"), "w") as modified_file:
        modified_file.write("after")
    results = os.path.join(transfer_workspace, "results")
    os.makedirs(results)
    with open(os.path.join(results, "output.txt"), "w") as output_file:
        output_file.write("result")
    with open(os.path.join(transfer_workspace, "_condor_stdout"), "w") as stdout:
        stdout.write("duplicate standard output")
    with open(os.path.join(transfer_workspace, "_condor_stderr"), "w") as stderr:
        stderr.write("duplicate standard error")
    for filename in [
        ".chirp.config",
        ".job.ad",
        ".machine.ad",
        "condor_exec.exe",
        workspace_manager.wrapper_filename,
    ]:
        with open(os.path.join(transfer_workspace, filename), "w") as internal_file:
            internal_file.write("HTCondor internal file")
    with open(os.path.join(transfer_workspace, "reana_job.123.0.out"), "w") as job_log:
        job_log.write("canonical job output")

    workspace_manager.promote_output()

    with open(input_path) as input_file:
        assert input_file.read() == "unchanged"
    assert os.stat(input_path).st_ino == input_inode
    with open(modified_path) as modified_file:
        assert modified_file.read() == "after"
    with open(os.path.join(workspace, "results", "output.txt")) as output_file:
        assert output_file.read() == "result"
    with open(os.path.join(workspace, "reana_job.123.0.out")) as job_log:
        assert job_log.read() == "canonical job output"
    assert not os.path.exists(os.path.join(workspace, "_condor_stdout"))
    assert not os.path.exists(os.path.join(workspace, "_condor_stderr"))
    for filename in workspace_manager.internal_output_files:
        assert not os.path.exists(os.path.join(workspace, filename))
    assert not os.path.exists(transfer_workspace)


def test_promote_output_detects_same_size_change_with_preserved_mtime(
    workspace_manager,
):
    """Compare returned files lazily when transfer metadata is unchanged."""
    workspace = workspace_manager.workflow_workspace
    destination = os.path.join(workspace, "result.txt")
    with open(destination, "w") as result_file:
        result_file.write("before")
    original_mtime = os.stat(destination).st_mtime_ns

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    returned_file = os.path.join(
        workspace_manager.file_transfer_workspace, "result.txt"
    )
    with open(returned_file, "w") as result_file:
        result_file.write("after!")
    os.utime(returned_file, ns=(original_mtime, original_mtime))

    workspace_manager.promote_output()

    with open(destination) as result_file:
        assert result_file.read() == "after!"


def test_promote_output_preserves_input_symlink(workspace_manager):
    """Do not replace an input symlink with HTCondor's dereferenced copy."""
    workspace = workspace_manager.workflow_workspace
    target = os.path.join(workspace, "target.txt")
    input_link = os.path.join(workspace, "input-link")
    with open(target, "w") as target_file:
        target_file.write("input")
    os.symlink("target.txt", input_link)

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    with open(
        os.path.join(workspace_manager.file_transfer_workspace, "input-link"),
        "w",
    ) as returned_file:
        returned_file.write("input")

    workspace_manager.promote_output()

    assert os.path.islink(input_link)
    assert os.readlink(input_link) == "target.txt"
    with open(target) as target_file:
        assert target_file.read() == "input"


def test_promote_output_rejects_same_size_modified_input_symlink(workspace_manager):
    """Content-check same-size modifications through an input symlink."""
    workspace = workspace_manager.workflow_workspace
    target = os.path.join(workspace, "target.txt")
    input_link = os.path.join(workspace, "input-link")
    with open(target, "w") as target_file:
        target_file.write("input")
    os.symlink("target.txt", input_link)

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    returned_path = os.path.join(
        workspace_manager.file_transfer_workspace, "input-link"
    )
    with open(returned_path, "w") as returned_file:
        returned_file.write("other")

    assert os.path.getsize(returned_path) == os.path.getsize(target)
    with pytest.raises(RuntimeError, match="concurrently modified"):
        workspace_manager.promote_output()

    assert os.path.islink(input_link)
    with open(target) as target_file:
        assert target_file.read() == "input"
    assert os.path.isdir(workspace_manager.file_transfer_workspace)


def test_promote_output_rejects_input_symlink_with_missing_target(
    workspace_manager,
):
    """Fail clearly when an input symlink target disappears."""
    workspace = workspace_manager.workflow_workspace
    target = os.path.join(workspace, "target.txt")
    input_link = os.path.join(workspace, "input-link")
    with open(target, "w") as target_file:
        target_file.write("input")
    os.symlink("target.txt", input_link)

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    os.unlink(target)
    with open(
        os.path.join(workspace_manager.file_transfer_workspace, "input-link"),
        "w",
    ) as returned_file:
        returned_file.write("input")

    with pytest.raises(RuntimeError, match="concurrently modified"):
        workspace_manager.promote_output()

    assert os.path.islink(input_link)
    assert os.path.isdir(workspace_manager.file_transfer_workspace)


def test_promote_output_warns_when_skipping_input_directory_symlink(
    workspace_manager, caplog
):
    """Warn when discarding returned content beneath a directory symlink."""
    workspace = workspace_manager.workflow_workspace
    target = os.path.join(workspace, "target")
    input_link = os.path.join(workspace, "input-link")
    os.makedirs(target)
    with open(os.path.join(target, "input.txt"), "w") as input_file:
        input_file.write("input")
    os.symlink("target", input_link)

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    returned_directory = os.path.join(
        workspace_manager.file_transfer_workspace, "input-link"
    )
    os.makedirs(returned_directory)
    with open(os.path.join(returned_directory, "input.txt"), "w") as input_file:
        input_file.write("modified by job")

    with caplog.at_level(logging.WARNING):
        workspace_manager.promote_output()

    assert (
        "Skipping returned HTCondor content rooted at input directory symlink"
        in caplog.text
    )
    assert os.path.islink(input_link)
    with open(os.path.join(target, "input.txt")) as input_file:
        assert input_file.read() == "input"
    assert not os.path.exists(workspace_manager.file_transfer_workspace)


def test_promote_output_rejects_concurrent_modification(workspace_manager):
    """Do not overwrite a workspace file changed while the job was running."""
    workspace = workspace_manager.workflow_workspace
    destination = os.path.join(workspace, "result.txt")
    with open(destination, "w") as result_file:
        result_file.write("before")

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    with open(destination, "w") as result_file:
        result_file.write("local change")
    with open(
        os.path.join(workspace_manager.file_transfer_workspace, "result.txt"), "w"
    ) as result_file:
        result_file.write("remote change")

    with pytest.raises(RuntimeError, match="concurrently modified"):
        workspace_manager.promote_output()

    with open(destination) as result_file:
        assert result_file.read() == "local change"
    assert os.path.isdir(workspace_manager.file_transfer_workspace)


@pytest.fixture
def run_htcondor_job(
    manager_dependencies, installed_docker_wrapper, tmp_path, monkeypatch
):
    """Run a command in the real job wrapper and return its sandbox like HTCondor."""

    def run(command, files, unpacked_img=False, kerberos=False, tools=None):
        monkeypatch.setenv("CERN_USER", "johndoe")
        workspace = tmp_path / "workspace"
        for filename, content in files.items():
            (workspace / filename).parent.mkdir(parents=True, exist_ok=True)
            (workspace / filename).write_text(content)
        manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
            docker_img="img",
            cmd="cd {} ; {}".format(workspace, command),
            env_vars={},
            workflow_uuid="uuid",
            workflow_workspace=str(workspace),
            job_name="job",
            unpacked_img=unpacked_img,
            kerberos=kerberos,
        )
        manager.workflow.type_ = "serial"
        manager._prepare_file_transfer()

        sandbox = tmp_path / "sandbox"
        shutil.copytree(
            workspace, sandbox, ignore=shutil.ignore_patterns("*.filetransfer")
        )
        shutil.copy(manager.wrapper_path, sandbox)
        (sandbox / "johndoe.cc").write_text("credential")
        (sandbox / ".job.ad").write_text("internal")

        # The "container" is the sandbox itself.
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        for name, script in {
            "singularity": 'exec bash -c "${@: -1}"',
            **(tools or {}),
        }.items():
            (fake_bin / name).write_text("#!/bin/bash\n{}\n".format(script))
            (fake_bin / name).chmod(0o755)
        arguments = [] if unpacked_img else shlex.split(manager._format_arguments())
        # Only files older than the start of the wrapper can be skipped.
        time.sleep(0.05)
        result = subprocess.run(
            ["bash", manager.wrapper_filename, *arguments],
            cwd=sandbox,
            env={
                **os.environ,
                "PATH": "{}{}{}".format(fake_bin, os.pathsep, os.environ["PATH"]),
                "KRB5CCNAME": "FILE:{}".format(sandbox / "johndoe.cc"),
                "_CONDOR_JOB_IWD": str(sandbox),
                "_CONDOR_SCRATCH_DIR": str(sandbox),
            },
            capture_output=True,
            text=True,
        )
        # HTCondor returns the files of the job on top of its copy of the inputs.
        for source in (workspace, sandbox):
            shutil.copytree(
                source,
                manager.file_transfer_workspace,
                ignore=shutil.ignore_patterns("*.filetransfer"),
                dirs_exist_ok=True,
            )
        return manager, workspace, sandbox, result

    return run


@pytest.mark.parametrize("kerberos", [False, True])
@pytest.mark.parametrize("unpacked_img", [False, True])
def test_job_finds_workspace_files_through_reana_workspace(
    run_htcondor_job, unpacked_img, kerberos
):
    """Set REANA_WORKSPACE to the sandbox of the job, as on Kubernetes."""
    _, _, sandbox, result = run_htcondor_job(
        'cat "$REANA_WORKSPACE/input" > "$REANA_WORKSPACE/output"',
        {"input": "data\n"},
        unpacked_img=unpacked_img,
        kerberos=kerberos,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (sandbox / "output").read_text() == "data\n"


@pytest.mark.parametrize("kerberos", [False, True])
@pytest.mark.parametrize("unpacked_img", [False, True])
def test_job_returns_only_new_and_modified_files(
    run_htcondor_job, unpacked_img, kerberos
):
    """Skip unchanged input files, even if they change while the job runs."""
    unchanged_files = ["unchanged", "deleted", "-sub/it's\n$(unchanged) \\0.txt"]
    manager, workspace, sandbox, result = run_htcondor_job(
        "echo 2 > modified; echo 2 > -sub/modified; echo new > -sub/new; exit 3",
        {
            **{filename: "1\n" for filename in unchanged_files},
            "modified": "1\n",
            "-sub/modified": "1\n",
        },
        unpacked_img=unpacked_img,
        kerberos=kerberos,
    )

    assert result.returncode == 3
    assert result.stderr == ""
    assert not any((sandbox / filename).exists() for filename in unchanged_files)
    assert (sandbox / "modified").read_text() == "2\n"
    assert (sandbox / ".job.ad").exists()
    assert (sandbox / "johndoe.cc").exists() is not kerberos

    (workspace / "unchanged").write_text("changed by another job")
    (workspace / unchanged_files[2]).write_text("changed by another job")
    (workspace / "deleted").unlink()
    (Path(manager.file_transfer_workspace) / "johndoe.cc").unlink(missing_ok=True)
    manager.promote_output()

    assert {
        str(path.relative_to(workspace)): path.read_text()
        for path in workspace.rglob("*")
        if path.is_file()
    } == {
        "unchanged": "changed by another job",
        unchanged_files[2]: "changed by another job",
        "modified": "2\n",
        "-sub/modified": "2\n",
        "-sub/new": "new\n",
    }


def test_job_modifying_concurrently_modified_file_conflicts(run_htcondor_job):
    """Detect a file modified by the job, even with the same size and time."""
    manager, workspace, sandbox, _ = run_htcondor_job(
        "touch -r file time; echo 2 > file; touch -r time file", {"file": "1\n"}
    )
    (workspace / "file").write_text("changed by another job")

    assert (sandbox / "file").read_text() == "2\n"
    with pytest.raises(RuntimeError, match="concurrently modified.*: file"):
        manager.promote_output()


def test_job_returns_files_modified_within_the_same_clock_tick(run_htcondor_job):
    """Return a modified file even if its size and times are the same."""
    find = 'exec {} "${{@//[%][CT]@/0}}"'.format(shutil.which("find"))
    manager, workspace, _, _ = run_htcondor_job(
        "echo 2 > file", {"file": "1\n"}, tools={"find": find}
    )

    assert manager._get_unchanged_files() == set()
    manager.promote_output()
    assert (workspace / "file").read_text() == "2\n"


@pytest.mark.parametrize(
    "command",
    [
        "ln -s result $list",
        "ln result $list",
        "mkdir $list",
        "printf './modified\\0' > $list",
        "printf './modified\\0' > $list; echo 2 > unchanged",
    ],
)
def test_job_cannot_affect_list_of_unchanged_files(run_htcondor_job, command):
    """Write a new list, without following or trusting what the job has created."""
    manager, workspace, _, _ = run_htcondor_job(
        "id=$(ls job_wrapper.*.sh | cut -d. -f2); list=unchanged_files.$id.list; "
        "echo result > result; echo 2 > modified; " + command,
        {"modified": "1\n", "unchanged": "1\n"},
    )

    assert manager._get_unchanged_files() == (
        set() if "> unchanged" in command else {"unchanged"}
    )
    manager.promote_output()
    assert (workspace / "result").read_text() == "result\n"
    assert (workspace / "modified").read_text() == "2\n"


def test_job_does_not_see_list_of_unchanged_files(run_htcondor_job):
    """Do not add files that the job could take for its inputs."""
    _, _, sandbox, _ = run_htcondor_job("ls *.list > found", {"samples.list": "1\n"})

    assert (sandbox / "found").read_text() == "samples.list\n"


def test_job_with_other_locale_skips_unchanged_files(run_htcondor_job, monkeypatch):
    """Compare the times independently of the locale of the image."""
    find = '[ "$LC_ALL" = C ] || exit 1; exec {} "$@"'.format(shutil.which("find"))
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    manager, _, _, _ = run_htcondor_job(
        "true", {"unchanged": "1\n"}, tools={"find": find}
    )

    assert manager._get_unchanged_files() == {"unchanged"}


def test_job_keeps_unchanged_files_for_symlinks(run_htcondor_job):
    """Keep the input files that symbolic links created by the job can point to."""
    manager, workspace, sandbox, _ = run_htcondor_job(
        "ln -s data/input latest", {"data/input": "1\n"}
    )

    assert (sandbox / "latest").read_text() == "1\n"
    assert manager._get_unchanged_files() == {"data/input"}


@pytest.mark.parametrize(
    "tools",
    [
        {"find": "echo 'find: unrecognized: -printf' >&2; exit 1"},
        {"find": "exit 127"},
        {"xargs": "exit 127"},
    ],
)
def test_job_returns_all_files_without_tools(run_htcondor_job, tools):
    """Return all files if the image lacks the tools to compare them."""
    manager, workspace, sandbox, result = run_htcondor_job(
        "echo new > new", {"unchanged": "1\n"}, tools=tools
    )

    assert (result.returncode, result.stderr) == (0, "")
    assert (sandbox / "unchanged").exists()
    manager.promote_output()
    assert (workspace / "new").read_text() == "new\n"


def test_get_unchanged_files_ignores_incomplete_or_linked_list(workspace_manager):
    """Ignore a truncated last name, and a list that is a symbolic link."""
    transfer_directory = Path(workspace_manager.file_transfer_workspace)
    transfer_directory.mkdir()
    unchanged_files = transfer_directory / workspace_manager.unchanged_files_filename
    assert workspace_manager._get_unchanged_files() == set()

    unchanged_files.write_bytes(b"./first\0./sub/second\0./thi")
    assert workspace_manager._get_unchanged_files() == {"first", "sub/second"}

    unchanged_files.rename(transfer_directory / "other")
    unchanged_files.symlink_to("other")
    assert workspace_manager._get_unchanged_files() == set()


def test_promote_output_detects_replaced_file_with_preserved_metadata(
    workspace_manager,
):
    """Use inode metadata to notice same-size local file replacement."""
    workspace = workspace_manager.workflow_workspace
    destination = os.path.join(workspace, "result.txt")
    with open(destination, "w") as result_file:
        result_file.write("before")
    original_mtime = os.stat(destination).st_mtime_ns

    with mock.patch.object(workspace_manager, "_copy_wrapper_file"):
        workspace_manager._prepare_file_transfer()

    replacement = os.path.join(workspace, "replacement.txt")
    with open(replacement, "w") as result_file:
        result_file.write("local!")
    os.utime(replacement, ns=(original_mtime, original_mtime))
    os.replace(replacement, destination)

    returned_file = os.path.join(
        workspace_manager.file_transfer_workspace, "result.txt"
    )
    with open(returned_file, "w") as result_file:
        result_file.write("remote")
    os.utime(returned_file, ns=(original_mtime, original_mtime))

    with pytest.raises(RuntimeError, match="concurrently modified"):
        workspace_manager.promote_output()

    with open(destination) as result_file:
        assert result_file.read() == "local!"


# --- Singularity wrapper -----------------------------------------------------


def test_kerberos_singularity_wrapper_maps_and_removes_worker_cache(
    manager_dependencies, tmp_path, monkeypatch
):
    """The wrapper must expose the live cache in ``/srv`` and clean it up."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "scratch directory"
    workspace.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    arguments_file = tmp_path / "singularity-arguments"
    fake_singularity = fake_bin / "singularity"
    fake_singularity.write_text(
        "#!/bin/bash\n" 'printf \'%s\\0\' "$@" > "$SINGULARITY_ARGUMENTS_FILE"\n'
    )
    fake_singularity.chmod(0o755)

    image = "registry.example/image name; touch wrapper-injection"
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img=image,
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
        unpacked_img=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    with mock.patch.object(manager, "_format_arguments", return_value="printf payload"):
        manager._copy_wrapper_file()

    cache = workspace / "johndoe.cc"
    cache.write_text("credential")
    cache_tmp = workspace / "johndoe.cc.tmp"
    cache_tmp.write_text("temporary credential")
    wrapper = Path(manager.wrapper_path)
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": "{}{}{}".format(fake_bin, os.pathsep, environment["PATH"]),
            "_CONDOR_SCRATCH_DIR": str(workspace),
            "KRB5CCNAME": "FILE:{}".format(cache),
            "SINGULARITY_ARGUMENTS_FILE": str(arguments_file),
        }
    )

    result = subprocess.run(
        ["bash", str(wrapper)],
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    arguments = arguments_file.read_bytes().decode().split("\0")[:-1]
    assert arguments[arguments.index("--home") + 1] == "{}:/srv".format(workspace)
    assert arguments[arguments.index("--env") + 1] == (
        "KRB5CCNAME=FILE:/srv/johndoe.cc"
    )
    assert image in arguments
    assert arguments[-3:] == ["bash", "-c", "printf payload | bash"]
    assert not (workspace / "wrapper-injection").exists()
    assert not cache.exists()
    assert not cache_tmp.exists()


def test_kerberos_singularity_wrapper_rejects_cache_outside_scratch(
    manager_dependencies, tmp_path, monkeypatch
):
    """A cache outside HTCondor's scratch directory must not be mounted."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside_cache = tmp_path / "johndoe.cc"
    outside_cache.write_text("credential")
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(workspace),
        job_name="job",
        kerberos=True,
        unpacked_img=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    with mock.patch.object(manager, "_format_arguments", return_value="true"):
        manager._copy_wrapper_file()

    environment = os.environ.copy()
    environment.update(
        {
            "_CONDOR_SCRATCH_DIR": str(workspace),
            "KRB5CCNAME": "FILE:{}".format(outside_cache),
        }
    )
    result = subprocess.run(
        ["bash", manager.wrapper_path],
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "outside the job scratch directory" in result.stderr
    assert outside_cache.exists()


def test_kerberos_singularity_wrapper_cleans_temporary_cache_on_rejection(
    manager_dependencies, tmp_path, monkeypatch
):
    """Clean a temporary cache before exiting on a missing primary cache."""
    monkeypatch.setenv("CERN_USER", "johndoe")
    manager = htcondorcern_job_manager.HTCondorJobManagerCERN(
        docker_img="img",
        cmd="ls",
        env_vars={},
        workflow_uuid="uuid",
        workflow_workspace=str(tmp_path),
        job_name="job",
        kerberos=True,
        unpacked_img=True,
    )
    Path(manager.file_transfer_workspace).mkdir()
    with mock.patch.object(manager, "_format_arguments", return_value="true"):
        manager._copy_wrapper_file()

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_singularity = fake_bin / "singularity"
    fake_singularity.write_text("#!/bin/sh\ntouch payload-ran\n")
    fake_singularity.chmod(0o755)
    cache_tmp = tmp_path / "johndoe.cc.tmp"
    cache_tmp.write_text("temporary credential")
    environment = os.environ.copy()
    environment.update(
        {
            "_CONDOR_SCRATCH_DIR": str(tmp_path),
            "KRB5CCNAME": f"FILE:{tmp_path / 'johndoe.cc'}",
            "PATH": str(fake_bin) + os.pathsep + environment["PATH"],
        }
    )

    result = subprocess.run(
        ["bash", manager.wrapper_path],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "cache is not readable" in result.stderr
    assert not cache_tmp.exists()
    assert not (tmp_path / "payload-ran").exists()


# --- schedd interactions ------------------------------------------------------


def test_get_schedd_locates_configured_remote_schedd():
    """The v2 API must receive the remote schedd advertisement explicitly."""
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    schedd_host = "bigbird23.cern.ch"
    schedd_location = mock.sentinel.schedd_location
    schedd = mock.sentinel.schedd
    collector = mock.MagicMock()
    collector.locate.return_value = schedd_location
    mock_htcondor = mock.MagicMock()
    mock_htcondor.param = {"SCHEDD_HOST": schedd_host}
    mock_htcondor.Collector.return_value = collector
    mock_htcondor.Schedd.return_value = schedd

    with mock.patch.object(
        htcondorcern_job_manager, "htcondor", mock_htcondor
    ), mock.patch.object(
        htcondorcern_job_manager.thread_local,
        "MONITOR_THREAD_SCHEDD",
        None,
        create=True,
    ):
        assert Manager._get_schedd() is schedd
        assert Manager._get_schedd() is schedd

    collector.locate.assert_called_once_with(
        mock_htcondor.DaemonType.Schedd, schedd_host
    )
    mock_htcondor.Schedd.assert_called_once_with(schedd_location)


def test_get_schedd_does_not_fall_back_to_local_daemon():
    """A missing remote advertisement must not trigger local daemon lookup."""
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    collector = mock.MagicMock()
    collector.locate.return_value = None
    mock_htcondor = mock.MagicMock()
    mock_htcondor.param = {"SCHEDD_HOST": "missing.cern.ch"}
    mock_htcondor.Collector.return_value = collector

    with mock.patch.object(
        htcondorcern_job_manager, "htcondor", mock_htcondor
    ), mock.patch.object(
        htcondorcern_job_manager.thread_local,
        "MONITOR_THREAD_SCHEDD",
        None,
        create=True,
    ), pytest.raises(
        RuntimeError, match="missing.cern.ch"
    ):
        Manager._get_schedd.__wrapped__()

    mock_htcondor.Schedd.assert_not_called()


def test_get_credd_locates_daemon_for_configured_remote_schedd():
    """Credential upload must target the Credd paired with ``SCHEDD_HOST``."""
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    schedd_host = "bigbird23.cern.ch"
    credd_location = mock.sentinel.credd_location
    credd = mock.sentinel.credd
    collector = mock.MagicMock()
    collector.locate.return_value = credd_location
    mock_htcondor = mock.MagicMock()
    mock_htcondor.param = {"SCHEDD_HOST": schedd_host}
    mock_htcondor.Collector.return_value = collector
    mock_htcondor.Credd.return_value = credd

    with mock.patch.object(
        htcondorcern_job_manager, "htcondor", mock_htcondor
    ), mock.patch.object(
        htcondorcern_job_manager.thread_local,
        "MONITOR_THREAD_CREDD",
        None,
        create=True,
    ):
        assert Manager._get_credd() is credd
        assert Manager._get_credd() is credd

    collector.locate.assert_called_once_with(
        mock_htcondor.DaemonType.Credd, schedd_host
    )
    mock_htcondor.Credd.assert_called_once_with(credd_location)


def test_get_credd_does_not_fall_back_to_local_daemon():
    """A missing remote Credd must fail instead of using the local default."""
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN
    collector = mock.MagicMock()
    collector.locate.return_value = None
    mock_htcondor = mock.MagicMock()
    mock_htcondor.param = {"SCHEDD_HOST": "missing.cern.ch"}
    mock_htcondor.Collector.return_value = collector

    with mock.patch.object(
        htcondorcern_job_manager, "htcondor", mock_htcondor
    ), mock.patch.object(
        htcondorcern_job_manager.thread_local,
        "MONITOR_THREAD_CREDD",
        None,
        create=True,
    ), pytest.raises(
        RuntimeError, match="missing.cern.ch"
    ):
        Manager._get_credd.__wrapped__()

    mock_htcondor.Credd.assert_not_called()


def test_submit_spools_submit_result_and_returns_cluster(manager):
    """A spooled v2 submission returns the cluster from SubmitResult."""
    submit = htcondor.Submit({"executable": "/bin/true"})
    result = mock.MagicMock()
    result.cluster.return_value = 123
    schedd = mock.MagicMock()
    schedd.submit.return_value = result
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN

    with mock.patch.object(
        Manager, "_get_schedd", return_value=schedd
    ), mock.patch.object(Manager, "_get_credd") as get_credd, mock.patch.object(
        Manager, "_spool_input"
    ) as spool_input:
        assert manager._submit(submit) == 123

    get_credd.assert_not_called()
    schedd.submit.assert_called_once_with(submit, count=1, spool=True)
    spool_input.assert_called_once_with(result)


def test_submit_uploads_kerberos_credential_before_submission(manager):
    """Kerberos jobs must refresh the authenticated user's credential first."""
    manager.kerberos = True
    submit = htcondor.Submit({"executable": "/bin/true"})
    result = mock.MagicMock()
    result.cluster.return_value = 123
    credd = mock.MagicMock()
    schedd = mock.MagicMock()
    schedd.submit.return_value = result
    interactions = mock.Mock()
    interactions.attach_mock(credd.add_user_cred, "add_user_cred")
    interactions.attach_mock(schedd.submit, "submit")
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN

    with mock.patch.object(
        Manager, "_get_credd", return_value=credd
    ), mock.patch.object(
        Manager, "_get_schedd", return_value=schedd
    ), mock.patch.object(
        Manager, "_spool_input"
    ):
        assert manager._submit(submit) == 123

    credd.add_user_cred.assert_called_once_with(htcondor.CredType.Kerberos, None)
    assert interactions.method_calls[:2] == [
        mock.call.add_user_cred(htcondor.CredType.Kerberos, None),
        mock.call.submit(submit, count=1, spool=True),
    ]


def test_submit_stops_before_schedd_when_credential_upload_fails(manager):
    """Do not create a job that requested a credential we could not upload."""
    manager.kerberos = True
    submit = htcondor.Submit({"executable": "/bin/true"})
    credd = mock.MagicMock()
    credd.add_user_cred.side_effect = RuntimeError("credential upload failed")
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN

    with mock.patch.object(
        Manager, "_get_credd", return_value=credd
    ), mock.patch.object(Manager, "_get_schedd") as get_schedd, pytest.raises(
        RuntimeError, match="credential upload failed"
    ):
        Manager._submit.__wrapped__(manager, submit)

    get_schedd.assert_not_called()


def test_spool_input_passes_submit_result_to_schedd():
    """The v2 spool API must receive the original SubmitResult."""
    result = mock.sentinel.submit_result
    schedd = mock.MagicMock()
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN

    with mock.patch.object(Manager, "_get_schedd", return_value=schedd):
        Manager._spool_input(result)

    schedd.spool.assert_called_once_with(result)


def test_stop_removes_job_and_its_spooled_files(manager):
    """Removing an HTCondor job must also release its remote spool data."""
    schedd = mock.MagicMock()
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN

    with mock.patch.object(Manager, "_get_schedd", return_value=schedd):
        manager.stop(123)

    schedd.act.assert_called_once_with(htcondor.JobAction.Remove, "ClusterId==123")


@pytest.mark.parametrize(
    "history, expected", [([], None), ([{"ClusterId": 123}], {"ClusterId": 123})]
)
def test_find_job_in_history_handles_v2_list_result(history, expected):
    """The v2 history API returns a list rather than an iterator."""
    schedd = mock.MagicMock()
    schedd.history.return_value = history
    Manager = htcondorcern_job_manager.HTCondorJobManagerCERN

    with mock.patch.object(Manager, "_get_schedd", return_value=schedd):
        assert Manager.find_job_in_history(123) == expected


def test_query_condor_jobs_uses_v2_query():
    """Job monitoring must use query(), because v2 removed xquery()."""
    expected_jobs = [{"ClusterId": 1}]
    schedd = mock.MagicMock()
    schedd.query.return_value = expected_jobs
    manager = mock.MagicMock()
    manager._get_schedd.return_value = schedd
    manager_factory = mock.MagicMock(return_value=manager)
    backend_job_ids = [1, 2]

    with mock.patch.dict(
        job_monitor.COMPUTE_BACKENDS, {"htcondorcern": manager_factory}
    ):
        assert job_monitor.query_condor_jobs(None, backend_job_ids) == expected_jobs

    schedd.query.assert_called_once_with(
        constraint=job_monitor.format_condor_job_que_query(backend_job_ids),
        projection=[
            "ClusterId",
            "JobStatus",
            "ExitCode",
            "ExitStatus",
            "HoldReasonCode",
            "HoldReason",
            "RemoveReason",
        ],
    )


def test_query_condor_jobs_without_jobs():
    """Do not ask HTCondor about anything when there are no jobs to check."""
    manager_factory = mock.MagicMock()

    with mock.patch.dict(
        job_monitor.COMPUTE_BACKENDS, {"htcondorcern": manager_factory}
    ):
        assert job_monitor.query_condor_jobs(None, []) == []

    manager_factory.assert_not_called()


def test_htcondor_logs_do_not_follow_links(workspace_with_links):
    """Read HTCondor job logs without following links."""
    workspace, outside = workspace_with_links
    names = ["reana_job.42.0.err", "reana_job.42.0.out"]
    manager_cls = htcondorcern_job_manager.HTCondorJobManagerCERN
    for name in names:
        os.symlink(os.path.join(outside, "secret"), os.path.join(workspace, name))
    assert "OUTSIDE-WORKSPACE" not in manager_cls.get_logs("42", workspace=workspace)
    for name in names:
        os.remove(os.path.join(workspace, name))
        with open(os.path.join(workspace, name), "w") as f:
            f.write(name + "\n")
    assert manager_cls.get_logs("42", workspace=workspace) == "".join(
        name + "\n" for name in names
    )


def test_copy_wrapper_file_does_not_write_through_links(workspace_manager, tmp_path):
    """Refuse to write the job wrapper through a link in its directory."""
    docker_wrapper = tmp_path / "job_wrapper.sh"
    docker_wrapper.write_text("#!/bin/bash\n")
    victim = tmp_path / "victim.txt"
    victim.write_text("unchanged\n")
    os.makedirs(workspace_manager.file_transfer_workspace)
    os.symlink(str(victim), workspace_manager.wrapper_path)

    with mock.patch.object(
        workspace_manager, "DOCKER_WRAPPER_PATH", str(docker_wrapper)
    ):
        with pytest.raises(OSError):
            workspace_manager._copy_wrapper_file()

    assert victim.read_text() == "unchanged\n"


def test_copy_wrapper_file_refuses_linked_staging_directory(
    workspace_manager, tmp_path
):
    """Refuse to write the job wrapper when its directory is a link."""
    docker_wrapper = tmp_path / "job_wrapper.sh"
    docker_wrapper.write_text("#!/bin/bash\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(str(elsewhere), workspace_manager.file_transfer_workspace)

    with mock.patch.object(
        workspace_manager, "DOCKER_WRAPPER_PATH", str(docker_wrapper)
    ):
        with pytest.raises(OSError):
            workspace_manager._copy_wrapper_file()

    assert os.listdir(str(elsewhere)) == []


@pytest.mark.parametrize("target_inside", [True, False])
def test_verify_unchanged_input_symlink_stays_in_workspace(
    workspace_manager, tmp_path, target_inside
):
    """Compare returned link copies only with targets inside the workspace."""
    workspace = workspace_manager.workflow_workspace
    outside = tmp_path / "outside.txt"
    outside.write_text("content\n")
    with open(os.path.join(workspace, "inside.txt"), "w") as inside_file:
        inside_file.write("content\n")
    os.symlink(
        "inside.txt" if target_inside else str(outside),
        os.path.join(workspace, "input-link"),
    )
    returned = tmp_path / "returned.txt"
    returned.write_text("content\n")

    if target_inside:
        workspace_manager._verify_unchanged_input_symlink("input-link", str(returned))
    else:
        with pytest.raises(RuntimeError, match="concurrently modified"):
            workspace_manager._verify_unchanged_input_symlink(
                "input-link", str(returned)
            )


def test_files_equal_does_not_follow_links(tmp_path):
    """Compare and hash files without following links."""
    manager_cls = htcondorcern_job_manager.HTCondorJobManagerCERN
    (tmp_path / "file.txt").write_text("content\n")
    (tmp_path / "link").symlink_to(tmp_path / "file.txt")

    assert manager_cls._files_equal(
        str(tmp_path / "file.txt"), str(tmp_path / "file.txt")
    )
    assert not manager_cls._files_equal(
        str(tmp_path / "file.txt"), str(tmp_path / "link")
    )
    with pytest.raises(OSError):
        manager_cls._hash_file(str(tmp_path / "link"))
    # A link whose target string is as long as the compared file.
    (tmp_path / "one-byte").write_text("a")
    (tmp_path / "short-link").symlink_to("a")
    assert not manager_cls._files_equal(
        str(tmp_path / "one-byte"), str(tmp_path / "short-link")
    )


def test_kerberos_cache_magic_ignores_links(tmp_path):
    """Read the Kerberos cache marker only from regular files."""
    manager_cls = htcondorcern_job_manager.HTCondorJobManagerCERN
    (tmp_path / "user.cc").write_bytes(b"\x05\x04rest")
    (tmp_path / "link.cc").symlink_to(tmp_path / "user.cc")
    os.mkfifo(str(tmp_path / "fifo.cc"))

    assert manager_cls._has_kerberos_file_cache_magic(str(tmp_path / "user.cc"))
    assert not manager_cls._has_kerberos_file_cache_magic(str(tmp_path / "link.cc"))
    assert not manager_cls._has_kerberos_file_cache_magic(str(tmp_path / "fifo.cc"))
