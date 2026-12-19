# Copyright 2022 Ashley R. Thomas
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
r"""Tests of 'atbu cloud script'. The AWS script is run by bash against a
fake 'aws' command (test data only): no cloud account is used.
"""

# pylint: disable=missing-function-docstring

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

import pytest

from atbu.common.exception import InvalidCommandLineArgument
from oakchet_backup.backup import creds_cmdline
from oakchet_backup.backup.cloud_script import (
    GCS_SERVICE_ACCOUNT_EMAIL_DOMAIN,
    credential_file_name,
    write_setup_script,
)
from oakchet_backup.backup.cloud_setup_aws import user_policy_document
from oakchet_backup.backup.cloud_setup_existing import read_credential_file
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.constants import (
    CLOUD_PROVIDER_AWS,
    CLOUD_PROVIDER_AZURE,
    CLOUD_PROVIDER_GCS,
)

_STORAGE_DEF_NAME = "atbu-test-script"
_AWS_KEY_ID = "AKIATESTDATA00000002"
_AWS_SECRET = "test-data-secret-access-key-2"
_NOW = datetime(2026, 12, 13, 9, 30)
# UTC-8: the suggested region is us-west-2.
_UTC_OFFSET_SECONDS = -8 * 3600

# A fake 'aws' command. It logs each call's arguments, one line per call
# (the policy's newlines become spaces),
# and answers from environment variables set by the test.
_FAKE_AWS = r"""#!/bin/bash
echo "$*" | tr "\n" " " >> "$FAKE_LOG"; echo >> "$FAKE_LOG"
case "$1 $2" in
    "iam get-user") exit "$FAKE_USER_EXISTS_EXIT" ;;
    "s3api head-bucket") exit "$FAKE_BUCKET_EXISTS_EXIT" ;;
    "s3api get-bucket-versioning") echo "$FAKE_VERSIONING" ;;
    "s3api get-bucket-location") echo "$FAKE_LOCATION" ;;
    "iam put-user-policy")
        while [ $# -gt 0 ]; do
            if [ "$1" = "--policy-document" ]; then printf '%s' "$2" > "$FAKE_POLICY_FILE"; fi
            shift
        done ;;
    "iam create-access-key")
        echo '{"AccessKey": {"AccessKeyId": "AKIATESTDATA00000002", "SecretAccessKey": "test-data-secret-access-key-2"}}' ;;
esac
exit 0
"""


_AZURE_ACCOUNT_KEY = "test-data-account-key"
_AZURE_SAS = "si=oakchet-atbu-test-script&sv=2024-11-04&sr=c&sig=test-data-signature"

# A fake 'az' command, like the fake 'aws' command above.
_FAKE_AZ = r"""#!/bin/bash
echo "$*" >> "$FAKE_LOG"
case "$*" in
    "account show"*) echo "Test Subscription" ;;
    "provider show"*) echo "$FAKE_PROVIDER_STATE" ;;
    "group exists"*) echo "$FAKE_GROUP_EXISTS" ;;
    "group show"*) echo "westus3" ;;
    "storage account show"*"allowSharedKeyAccess"*) echo "$FAKE_SHARED_KEY" ;;
    "storage account show"*) exit "$FAKE_ACCOUNT_EXISTS_EXIT" ;;
    "storage account keys list"*) echo "test-data-account-key" ;;
    "storage container exists"*) echo "$FAKE_CONTAINER_EXISTS" ;;
    # Like az: the policy names, tab-separated.
    "storage container policy list"*) printf '%s\n' "$FAKE_POLICIES" ;;
    "storage container generate-sas"*)
        # The account key must come from the environment.
        if [ "$AZURE_STORAGE_KEY" != "test-data-account-key" ]; then exit 3; fi
        echo "si=oakchet-atbu-test-script&sv=2024-11-04&sr=c&sig=test-data-signature" ;;
esac
exit 0
"""


# The email the script builds for its service account, from Google's format.
_GCS_MEMBER_EMAIL = f"oakchet-atbu-test-script@test-project-01.{GCS_SERVICE_ACCOUNT_EMAIL_DOMAIN}"
# The email in the fake key file (test data, reserved domain): the credential
# must take it from the key file.
_GCS_EMAIL = "oakchet-atbu-test-script@test-project-01.iam.gserviceaccount.example"
_GCS_PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\ntest-data\n-----END PRIVATE KEY-----\n"

# A fake 'gcloud' command, like the fake 'aws' command above. gcloud has no
# --output option (az and aws do): the fake refuses it.
_FAKE_GCLOUD = r"""#!/bin/bash
echo "$*" >> "$FAKE_LOG"
case "$*" in
    *"--output"*) echo "test: unknown option --output" >&2; exit 2 ;;
esac
case "$*" in
    "config get-value project"*) echo "$FAKE_PROJECT" ;;
    "iam service-accounts describe"*) exit "$FAKE_SA_EXISTS_EXIT" ;;
    "storage buckets add-iam-policy-binding"*)
        # Like Google right after the service account is created: the first
        # call fails (FAKE_BINDING_ERROR).
        if [ -n "$FAKE_BINDING_ERROR" ] && [ ! -e "$FAKE_LOG.binding-failed" ]; then
            touch "$FAKE_LOG.binding-failed"
            echo "ERROR: (gcloud.storage.buckets.add-iam-policy-binding) $FAKE_BINDING_ERROR" >&2
            exit 1
        fi ;;
    "storage buckets describe"*) exit "$FAKE_BUCKET_EXISTS_EXIT" ;;
    "iam service-accounts keys create"*)
        # Like Google: a key file, its private key with newlines.
        printf '%s' '{"type": "service_account", "project_id": "test-project-01", "client_email": "oakchet-atbu-test-script@test-project-01.iam.gserviceaccount.example", "private_key": "-----BEGIN PRIVATE KEY-----\ntest-data\n-----END PRIVATE KEY-----\n"}' > "$5" ;;
esac
exit 0
"""


def _find_bash():
    # On Windows, System32's bash.exe is WSL's, which cannot see this
    # Python; use Git's bash.
    if sys.platform == "win32":
        for path in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ):
            if os.path.isfile(path):
                return path
        return None
    return shutil.which("bash")


_BASH = _find_bash()
needs_bash = pytest.mark.skipif(_BASH is None, reason="bash not found")


def _write_aws_script(tmp_path) -> str:
    return write_setup_script(
        provider=CLOUD_PROVIDER_AWS,
        storage_def_name=_STORAGE_DEF_NAME,
        out_folder=str(tmp_path),
        now=_NOW,
        utc_offset_seconds=_UTC_OFFSET_SECONDS,
    )


@pytest.mark.parametrize(
    "provider, provider_name",
    [(CLOUD_PROVIDER_AWS, "AWS"), (CLOUD_PROVIDER_AZURE, "Azure"), (CLOUD_PROVIDER_GCS, "Google Cloud")],
)
def test_script_names_the_product_and_command(tmp_path, provider, provider_name):
    path = write_setup_script(
        provider=provider,
        storage_def_name="test-script-01",
        out_folder=str(tmp_path),
        now=_NOW,
        utc_offset_seconds=_UTC_OFFSET_SECONDS,
    )
    with open(path, encoding="utf-8") as file:
        text = file.read()
    assert f"# OakChet Backup setup script for {provider_name}, written by OakChet Backup v" in text
    # Under pytest, the command is the default one.
    assert "On your computer: oakchet-backup cloud add test-script-01 --file" in text
    # Only the Azure script's note about earlier setups' resource group.
    assert "atbu" not in text.replace("rg-atbu-backups", "")


def _script_setting(script_path: str, name: str) -> str:
    with open(script_path, encoding="utf-8") as file:
        for line in file:
            if line.startswith(f'{name}="'):
                return line.split('"')[1]
    raise AssertionError(f"Setting {name} not found.")


def _run_aws_script(
    tmp_path,
    *,
    user_exists=False,
    bucket_exists=False,
    versioning="Enabled",
    location="None",
):
    return _run_script(
        tmp_path,
        script_path=_write_aws_script(tmp_path),
        fake_name="aws",
        fake_source=_FAKE_AWS,
        fake_env={
            "FAKE_USER_EXISTS_EXIT": "0" if user_exists else "1",
            "FAKE_BUCKET_EXISTS_EXIT": "0" if bucket_exists else "1",
            "FAKE_VERSIONING": versioning,
            "FAKE_LOCATION": location,
        },
    )


# A fake 'sleep': logs the call, and does not wait.
_FAKE_SLEEP = r"""#!/bin/bash
echo "sleep $*" >> "$FAKE_LOG"
"""


def _run_script(tmp_path, *, script_path, fake_name, fake_source, fake_env):
    work = tmp_path / "work"
    work.mkdir()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, source in ((fake_name, fake_source), ("sleep", _FAKE_SLEEP)):
        with open(fake_bin / name, "w", encoding="utf-8", newline="\n") as file:
            file.write(source)
    python = sys.executable.replace("\\", "/")
    with open(fake_bin / "python3", "w", encoding="utf-8", newline="\n") as file:
        file.write(f'#!/bin/bash\nexec "{python}" "$@"\n')
    log = tmp_path / "aws-calls.txt"
    policy = tmp_path / "policy.json"
    command = (
        f'chmod +x fake-bin/* && export PATH="$PWD/fake-bin:$PATH" '
        f'&& cd work && bash "../{os.path.basename(script_path)}"'
    )
    env = dict(os.environ, FAKE_LOG=str(log), FAKE_POLICY_FILE=str(policy), **fake_env)
    completed = subprocess.run(
        [_BASH, "-c", command],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return script_path, completed, calls, work, policy


def _assert_credential_file_uses_new_version_name(path) -> None:
    written = json.loads(path.read_text(encoding="utf-8"))
    assert "oakchet_backup_credential_version" in written
    assert "atbu_credential_version" not in written


def test_script_file_name_and_never_overwritten(tmp_path):
    path = _write_aws_script(tmp_path)
    assert os.path.basename(path) == f"20261213-0930-oakchet-backup-{_STORAGE_DEF_NAME}-aws-setup.sh"
    with open(path, "rb") as file:
        assert b"\r\n" not in file.read()
    with pytest.raises(FileExistsError):
        _write_aws_script(tmp_path)


def test_script_settings_filled_in(tmp_path):
    path = _write_aws_script(tmp_path)
    assert _script_setting(path, "BUCKET").startswith("oakchet-")
    assert _script_setting(path, "REGION") == "us-west-2"
    assert _script_setting(path, "USER_NAME") == f"oakchet-{_STORAGE_DEF_NAME}"
    assert _script_setting(path, "CREDENTIAL_FILE") == credential_file_name(_STORAGE_DEF_NAME)
    # The credential file is readable only by the user. (Not checked by
    # running: Windows bash does not apply umask to file permissions.)
    with open(path, encoding="utf-8") as file:
        lines = [line.rstrip("\n") for line in file]
    assert lines.index("umask 077") < next(
        i for i, line in enumerate(lines) if "create-access-key" in line
    )


@pytest.mark.parametrize("provider", [CLOUD_PROVIDER_AWS, CLOUD_PROVIDER_AZURE, CLOUD_PROVIDER_GCS])
def test_script_lines_readable(tmp_path, provider):
    # Long commands are continued on the next line (a lost "\\" joins them).
    path = write_setup_script(
        provider=provider, storage_def_name=_STORAGE_DEF_NAME, out_folder=str(tmp_path), now=_NOW
    )
    with open(path, encoding="utf-8") as file:
        long_lines = [line for line in file if len(line.rstrip("\n")) > 120]
    assert long_lines == []


def test_script_for_unknown_provider_refused(tmp_path):
    with pytest.raises(InvalidCommandLineArgument, match="Unknown cloud provider"):
        write_setup_script(
            provider="test-provider",
            storage_def_name=_STORAGE_DEF_NAME,
            out_folder=str(tmp_path),
        )
    assert list(tmp_path.iterdir()) == []


@needs_bash
def test_aws_script_new_bucket_and_user(tmp_path):
    script_path, completed, calls, work, policy = _run_aws_script(tmp_path)

    assert completed.returncode == 0, completed.stderr
    bucket = _script_setting(script_path, "BUCKET")
    commands = [" ".join(call.split()[:2]) for call in calls]
    assert commands == [
        "iam get-user",
        "s3api head-bucket",
        "s3api create-bucket",
        "s3api put-public-access-block",
        "s3api put-bucket-versioning",
        "iam create-user",
        "iam put-user-policy",
        "iam create-access-key",
    ]
    assert "LocationConstraint=us-west-2" in calls[2]
    assert "Status=Enabled" in calls[4]
    # The policy the user gets is the one 'cloud create' gives.
    assert json.loads(policy.read_text(encoding="utf-8")) == json.loads(
        user_policy_document(bucket)
    )
    # The secret is never on screen.
    assert _AWS_SECRET not in completed.stdout + completed.stderr
    # 'cloud add' reads the file the script wrote.
    credential = read_credential_file(str(work / credential_file_name(_STORAGE_DEF_NAME)))
    _assert_credential_file_uses_new_version_name(work / credential_file_name(_STORAGE_DEF_NAME))
    assert (credential.provider, credential.container, credential.region) == (
        "aws",
        bucket,
        "us-west-2",
    )
    assert (credential.key, credential.secret) == (_AWS_KEY_ID, _AWS_SECRET)


@needs_bash
def test_aws_script_existing_bucket_with_versioning_used_as_is(tmp_path):
    _, completed, calls, work, _ = _run_aws_script(tmp_path, bucket_exists=True, location="None")

    assert completed.returncode == 0, completed.stderr
    commands = [" ".join(call.split()[:2]) for call in calls]
    # Nothing about the bucket is changed.
    assert not any(
        c in commands
        for c in ("s3api create-bucket", "s3api put-public-access-block", "s3api put-bucket-versioning")
    )
    # S3 says None for us-east-1.
    credential = read_credential_file(str(work / credential_file_name(_STORAGE_DEF_NAME)))
    assert credential.region == "us-east-1"


@needs_bash
@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"bucket_exists": True, "versioning": "None"}, "exists without versioning on"),
        ({"user_exists": True}, "already exists, and is not changed"),
    ],
)
def test_aws_script_stops_before_changing_existing_resources(tmp_path, kwargs, message):
    _, completed, calls, work, _ = _run_aws_script(tmp_path, **kwargs)

    assert completed.returncode == 1
    assert message in completed.stderr
    commands = [" ".join(call.split()[:2]) for call in calls]
    assert not any(
        c.split()[1].startswith(("create-", "put-")) for c in commands
    ), commands
    assert not (work / credential_file_name(_STORAGE_DEF_NAME)).exists()


@needs_bash
def test_aws_script_stops_if_credential_file_exists(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / credential_file_name(_STORAGE_DEF_NAME)).write_text("test data")
    script_path = _write_aws_script(tmp_path)
    completed = subprocess.run(
        [_BASH, f"../{os.path.basename(script_path)}"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "already exists" in completed.stderr
    assert (work / credential_file_name(_STORAGE_DEF_NAME)).read_text() == "test data"


def test_aws_script_never_deletes():
    # Any 'aws ... delete-...' or 'rm' run by the script itself would be a bug;
    # the script only tells the user to delete the file after downloading it.
    from oakchet_backup.backup.cloud_script import aws_setup_script

    script = aws_setup_script(
        storage_def_name=_STORAGE_DEF_NAME,
        bucket="atbu-test-bucket-01",
        region="us-west-2",
        user_name="atbu-test-user",
        written_on=_NOW,
    )
    lines = [line.strip() for line in script.splitlines()]
    commands = [line for line in lines if line and not line.startswith(("#", "echo"))]
    assert not any("delete" in line or line.startswith("rm ") for line in commands)


def test_script_command(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )
    args = create_argparse().parse_args(
        ["cloud", "script", _STORAGE_DEF_NAME, "--provider", "aws", "--out", str(tmp_path)]
    )
    args.func(args)

    written = list(tmp_path.iterdir())
    assert len(written) == 1 and written[0].name.endswith(f"-oakchet-backup-{_STORAGE_DEF_NAME}-aws-setup.sh")
    output = capsys.readouterr().out
    assert f"Wrote the AWS setup script: {written[0]}" in output
    assert 'Or, go to https://console.aws.amazon.com and search for "CloudShell".' in output
    assert f"cloud add {_STORAGE_DEF_NAME} --file <the downloaded file>" in output


#
# Azure.
#


def _run_azure_script(
    tmp_path,
    *,
    provider_state="Registered",
    group_exists="false",
    account_exists=False,
    shared_key="True",
    container_exists="False",
    policies=(),
):
    script_path = write_setup_script(
        provider=CLOUD_PROVIDER_AZURE,
        storage_def_name=_STORAGE_DEF_NAME,
        out_folder=str(tmp_path),
        now=_NOW,
        utc_offset_seconds=_UTC_OFFSET_SECONDS,
    )
    return _run_script(
        tmp_path,
        script_path=script_path,
        fake_name="az",
        fake_source=_FAKE_AZ,
        fake_env={
            "FAKE_PROVIDER_STATE": provider_state,
            "FAKE_GROUP_EXISTS": group_exists,
            "FAKE_ACCOUNT_EXISTS_EXIT": "0" if account_exists else "1",
            "FAKE_SHARED_KEY": shared_key,
            "FAKE_CONTAINER_EXISTS": container_exists,
            "FAKE_POLICIES": "\t".join(policies),
        },
    )


def _az_commands(calls) -> list[str]:
    # The command words, up to the first option.
    return [call.split(" --")[0].strip() for call in calls]


@needs_bash
def test_azure_script_creates_everything(tmp_path):
    script_path, completed, calls, work, _ = _run_azure_script(tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert _az_commands(calls) == [
        "account show",
        "provider show",
        "group exists",
        "group create",
        "storage account show",
        "storage account create",
        "storage account keys list",
        "storage container exists",
        "storage container create",
        "storage container policy list",
        "storage container policy create",
        "storage container generate-sas",
    ]
    account = _script_setting(script_path, "STORAGE_ACCOUNT")
    assert "--location westus2" in calls[3]
    create_account = calls[5]
    for setting in (
        "--sku Standard_LRS",
        "--https-only true",
        "--min-tls-version TLS1_2",
        "--allow-blob-public-access false",
    ):
        assert setting in create_account
    assert "--public-access off" in calls[8]
    assert "--permissions rcl" in calls[10]
    # az's warning there is wrong (seen in Cloud Shell): only errors shown.
    assert "--only-show-errors" in calls[11]
    # The policy expires in 5 years (the year is enough here).
    assert f"--expiry {datetime.now().year + 5}-" in calls[10]
    # The account key is never on a command line, and the SAS never on screen.
    assert not any(_AZURE_ACCOUNT_KEY in call for call in calls)
    assert _AZURE_SAS not in completed.stdout + completed.stderr
    credential = read_credential_file(str(work / credential_file_name(_STORAGE_DEF_NAME)))
    _assert_credential_file_uses_new_version_name(work / credential_file_name(_STORAGE_DEF_NAME))
    assert (credential.provider, credential.container, credential.key, credential.secret) == (
        "azure",
        _STORAGE_DEF_NAME,
        account,
        _AZURE_SAS,
    )
    assert "delete access policy oakchet-atbu-test-script" in completed.stdout


@needs_bash
def test_azure_script_uses_existing_resources_as_they_are(tmp_path):
    _, completed, calls, work, _ = _run_azure_script(
        tmp_path,
        provider_state="NotRegistered",
        group_exists="true",
        account_exists=True,
        # az may print booleans capitalized.
        container_exists="True",
        policies=("test-policy-1", "test-policy-2"),
    )

    assert completed.returncode == 0, completed.stderr
    commands = _az_commands(calls)
    assert "provider register" in commands
    for command in ("group create", "storage account create", "storage container create"):
        assert command not in commands
    assert "Using existing resource group rg-oakchet-backups (westus3)." in completed.stdout
    assert (work / credential_file_name(_STORAGE_DEF_NAME)).exists()


@needs_bash
@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"account_exists": True, "shared_key": "false"}, "does not allow account keys"),
        ({"account_exists": True, "shared_key": "False"}, "does not allow account keys"),
        (
            {"container_exists": "true", "policies": ("test-policy-1", "oakchet-atbu-test-script")},
            "which is not changed",
        ),
        (
            {"container_exists": "true", "policies": tuple(f"test-policy-{i}" for i in range(5))},
            "the most Azure allows",
        ),
    ],
)
def test_azure_script_stops_before_changing_existing_resources(tmp_path, kwargs, message):
    _, completed, calls, work, _ = _run_azure_script(tmp_path, **kwargs)

    assert completed.returncode == 1
    assert message in completed.stderr
    assert not any(
        c.endswith((" policy create", " generate-sas")) for c in _az_commands(calls)
    )
    assert not (work / credential_file_name(_STORAGE_DEF_NAME)).exists()


def test_azure_script_never_deletes():
    from oakchet_backup.backup.cloud_script import azure_setup_script

    script = azure_setup_script(
        storage_def_name=_STORAGE_DEF_NAME,
        resource_group="rg-atbu-test",
        location="westus2",
        storage_account="atbutestaccount01",
        container="atbu-test-container-01",
        policy_id="atbu-test-policy",
        years=5,
        written_on=_NOW,
    )
    lines = [line.strip() for line in script.splitlines()]
    commands = [line for line in lines if line and not line.startswith(("#", "echo"))]
    assert not any("delete" in line or line.startswith("rm ") for line in commands)


def test_script_closing_says_to_delete_the_files():
    from oakchet_backup.backup.cloud_script import aws_setup_script

    script = aws_setup_script(
        storage_def_name=_STORAGE_DEF_NAME,
        bucket="atbu-test-bucket-01",
        region="us-west-2",
        user_name="atbu-test-user",
        written_on=_NOW,
    )
    assert 'rm $CREDENTIAL_FILE"' in script
    assert 'to delete it too: rm $(basename "$0")"' in script


def test_script_command_azure_steps(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )
    args = create_argparse().parse_args(
        ["cloud", "script", _STORAGE_DEF_NAME, "--provider", "azure", "--out", str(tmp_path)]
    )
    args.func(args)

    output = capsys.readouterr().out
    assert "Wrote the Azure setup script:" in output
    assert "https://shell.azure.com" in output
    assert 'Or, go to https://portal.azure.com and search for "Cloud Shell".' in output
    assert "Manage files > Upload" in output


#
# Google Cloud.
#


def _run_gcs_script(
    tmp_path,
    *,
    project="test-project-01",
    sa_exists=False,
    bucket_exists=False,
    binding_error="",
):
    script_path = write_setup_script(
        provider=CLOUD_PROVIDER_GCS,
        storage_def_name=_STORAGE_DEF_NAME,
        out_folder=str(tmp_path),
        now=_NOW,
        utc_offset_seconds=_UTC_OFFSET_SECONDS,
    )
    return _run_script(
        tmp_path,
        script_path=script_path,
        fake_name="gcloud",
        fake_source=_FAKE_GCLOUD,
        fake_env={
            "FAKE_PROJECT": project,
            "FAKE_SA_EXISTS_EXIT": "0" if sa_exists else "1",
            "FAKE_BUCKET_EXISTS_EXIT": "0" if bucket_exists else "1",
            "FAKE_BINDING_ERROR": binding_error,
        },
    )


@needs_bash
def test_gcs_script_waits_for_new_service_account(tmp_path):
    # Seen in Cloud Shell: HTTPError 400: Service account ... does not exist.
    _, completed, calls, work, _ = _run_gcs_script(
        tmp_path,
        binding_error=f"HTTPError 400: Service account {_GCS_MEMBER_EMAIL} does not exist.",
    )

    assert completed.returncode == 0, completed.stderr
    assert "Waiting for the new service account to be ready..." in completed.stdout
    bindings = [c for c in calls if c.startswith("storage buckets add-iam-policy-binding")]
    # The first role is tried again after waiting, then the second.
    assert len(bindings) == 3 and "sleep 5" in calls
    assert (work / credential_file_name(_STORAGE_DEF_NAME)).exists()
    _assert_credential_file_uses_new_version_name(work / credential_file_name(_STORAGE_DEF_NAME))


@needs_bash
def test_gcs_script_other_errors_stop_at_once(tmp_path):
    _, completed, calls, work, _ = _run_gcs_script(
        tmp_path, binding_error="HTTPError 403: test permission denied."
    )

    assert completed.returncode == 1
    assert "test permission denied" in completed.stderr
    assert "Waiting" not in completed.stdout and not any(c.startswith("sleep") for c in calls)
    assert not (work / credential_file_name(_STORAGE_DEF_NAME)).exists()


@needs_bash
def test_gcs_script_creates_everything(tmp_path):
    script_path, completed, calls, work, _ = _run_gcs_script(tmp_path)

    assert completed.returncode == 0, completed.stderr
    expected = [
        "config get-value project",
        "iam service-accounts describe",
        "storage buckets describe",
        "storage buckets create",
        "iam service-accounts create",
        "storage buckets add-iam-policy-binding",
        "storage buckets add-iam-policy-binding",
        "iam service-accounts keys create",
    ]
    assert len(calls) == len(expected)
    assert all(call.startswith(command) for call, command in zip(calls, expected)), calls
    bucket = _script_setting(script_path, "BUCKET")
    for setting in (
        "--location=us-west1",
        "--default-storage-class=STANDARD",
        "--uniform-bucket-level-access",
        "--public-access-prevention",
    ):
        assert setting in calls[3]
    # The roles, on the bucket only, for the new service account.
    for call, role in zip(calls[5:7], ("roles/storage.objectCreator", "roles/storage.objectViewer")):
        assert f"gs://{bucket}" in call and f"--role={role}" in call
        assert f"--member=serviceAccount:{_GCS_MEMBER_EMAIL}" in call
    assert "test-data" not in completed.stdout + completed.stderr
    # Only the credential file is left: the key file Google wrote is gone.
    assert sorted(p.name for p in work.iterdir()) == [credential_file_name(_STORAGE_DEF_NAME)]
    credential = read_credential_file(str(work / credential_file_name(_STORAGE_DEF_NAME)))
    assert (credential.provider, credential.container, credential.project) == (
        "gcs",
        bucket,
        "test-project-01",
    )
    assert (credential.key, credential.secret) == (_GCS_EMAIL, _GCS_PRIVATE_KEY)


@needs_bash
def test_gcs_script_existing_bucket_used_as_is(tmp_path):
    _, completed, calls, _, _ = _run_gcs_script(tmp_path, bucket_exists=True)

    assert completed.returncode == 0, completed.stderr
    assert not any(c.startswith("storage buckets create") for c in calls)
    assert "Using existing bucket" in completed.stdout


@needs_bash
@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"sa_exists": True}, "already exists, and is not changed"),
        ({"project": ""}, "gcloud config set project <PROJECT_ID>"),
    ],
)
def test_gcs_script_stops_before_creating_anything(tmp_path, kwargs, message):
    _, completed, calls, work, _ = _run_gcs_script(tmp_path, **kwargs)

    assert completed.returncode == 1
    assert message in completed.stderr
    assert not any(" create" in c.split(" --")[0] or "binding" in c for c in calls)
    assert list(work.iterdir()) == []


@needs_bash
def test_gcs_script_stops_if_key_file_left_from_earlier_run(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    # The service account is oakchet-<storage def name>.
    (work / "oakchet-backup-oakchet-atbu-test-script-key-in-progress.json").write_text("test data")
    script_path = write_setup_script(
        provider=CLOUD_PROVIDER_GCS,
        storage_def_name=_STORAGE_DEF_NAME,
        out_folder=str(tmp_path),
        now=_NOW,
    )
    completed = subprocess.run(
        [_BASH, f"../{os.path.basename(script_path)}"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "from an earlier run that stopped" in completed.stderr


def test_script_command_gcs_steps(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )
    args = create_argparse().parse_args(
        ["cloud", "script", _STORAGE_DEF_NAME, "--provider", "gcs", "--out", str(tmp_path)]
    )
    args.func(args)

    output = capsys.readouterr().out
    assert "Wrote the Google Cloud setup script:" in output
    assert 'Or, go to https://console.cloud.google.com and search for "Cloud Shell".' in output
