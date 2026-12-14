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
from atbu.tools.backup import creds_cmdline
from atbu.tools.backup.cloud_script import (
    credential_file_name,
    write_setup_script,
)
from atbu.tools.backup.cloud_setup_aws import user_policy_document
from atbu.tools.backup.cloud_setup_existing import read_credential_file
from atbu.tools.backup.command_line import create_argparse
from atbu.tools.backup.constants import (
    CLOUD_PROVIDER_AWS,
    CLOUD_PROVIDER_AZURE,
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
    script_path = _write_aws_script(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    with open(fake_bin / "aws", "w", encoding="utf-8", newline="\n") as file:
        file.write(_FAKE_AWS)
    python = sys.executable.replace("\\", "/")
    with open(fake_bin / "python3", "w", encoding="utf-8", newline="\n") as file:
        file.write(f'#!/bin/bash\nexec "{python}" "$@"\n')
    log = tmp_path / "aws-calls.txt"
    policy = tmp_path / "policy.json"
    command = (
        f'chmod +x fake-bin/aws fake-bin/python3 && export PATH="$PWD/fake-bin:$PATH" '
        f'&& cd work && bash "../{os.path.basename(script_path)}"'
    )
    env = dict(
        os.environ,
        FAKE_LOG=str(log),
        FAKE_POLICY_FILE=str(policy),
        FAKE_USER_EXISTS_EXIT="0" if user_exists else "1",
        FAKE_BUCKET_EXISTS_EXIT="0" if bucket_exists else "1",
        FAKE_VERSIONING=versioning,
        FAKE_LOCATION=location,
    )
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


def test_script_file_name_and_never_overwritten(tmp_path):
    path = _write_aws_script(tmp_path)
    assert os.path.basename(path) == f"20261213-0930-atbu-{_STORAGE_DEF_NAME}-aws-setup.sh"
    with open(path, "rb") as file:
        assert b"\r\n" not in file.read()
    with pytest.raises(FileExistsError):
        _write_aws_script(tmp_path)


def test_script_settings_filled_in(tmp_path):
    path = _write_aws_script(tmp_path)
    assert _script_setting(path, "BUCKET").startswith("atbu-")
    assert _script_setting(path, "REGION") == "us-west-2"
    assert _script_setting(path, "USER_NAME") == f"atbu-{_STORAGE_DEF_NAME}"
    assert _script_setting(path, "CREDENTIAL_FILE") == credential_file_name(_STORAGE_DEF_NAME)
    # The credential file is readable only by the user. (Not checked by
    # running: Windows bash does not apply umask to file permissions.)
    with open(path, encoding="utf-8") as file:
        lines = [line.rstrip("\n") for line in file]
    assert lines.index("umask 077") < next(
        i for i, line in enumerate(lines) if "create-access-key" in line
    )


def test_script_for_other_providers_not_available_yet(tmp_path):
    with pytest.raises(InvalidCommandLineArgument, match="not available yet"):
        write_setup_script(
            provider=CLOUD_PROVIDER_AZURE,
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
    from atbu.tools.backup.cloud_script import aws_setup_script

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
    assert len(written) == 1 and written[0].name.endswith(f"-atbu-{_STORAGE_DEF_NAME}-aws-setup.sh")
    output = capsys.readouterr().out
    assert f"Wrote the AWS setup script: {written[0]}" in output
    assert 'Or, go to https://console.aws.amazon.com and search for "CloudShell".' in output
    assert f"cloud add {_STORAGE_DEF_NAME} --file <the downloaded file>" in output
