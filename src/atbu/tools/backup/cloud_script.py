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
r"""'atbu cloud script': write a short setup script the user reads, then runs
in their cloud provider's browser terminal (e.g., AWS CloudShell), signed in
there as themselves. atbu never runs it, and never has access to the cloud
account.

The script creates the bucket (or uses an existing one that already has what
atbu needs) and a credential limited to it, the same as 'atbu cloud create'
does, then saves an atbu credential file (see cloud_setup_existing.py) for
the user to download and give to 'atbu cloud add <name> --file <file>'.

Script rules: settings at the top, editable; no downloading or running other
code; never deletes or changes existing resources; the credential file is
readable only by the user, and the user is told to delete it once downloaded.
"""

import json
import os
import secrets
import time
from datetime import datetime
from typing import Optional

from atbu.common.exception import InvalidCommandLineArgument

from .constants import *
from .cloud_setup import CLOUD_PROVIDER_DISPLAY_NAMES, prompt_for_provider
from .cloud_setup_aws import (
    AWS_BUCKET_NAME_RANDOM_BYTES,
    AWS_NAME_PREFIX,
    suggest_region,
    user_name_from_storage_def_name,
    user_policy_document,
    user_policy_name,
)
from .cloud_setup_existing import ATBU_CREDENTIAL_FILE_VERSION

AWS_CLOUDSHELL_URL = "https://console.aws.amazon.com/cloudshell/home"
AWS_CONSOLE_URL = "https://console.aws.amazon.com"

# Stands for the bucket name in the policy document; the script puts its
# BUCKET setting there, so the policy follows an edited bucket name.
_BUCKET_PLACEHOLDER = "atbu-bucket-placeholder"


def credential_file_name(storage_def_name: str) -> str:
    return f"atbu-{storage_def_name}-credential.json"


def script_file_name(provider: str, storage_def_name: str, now: datetime) -> str:
    return f"{now:%Y%m%d-%H%M}-atbu-{storage_def_name}-{provider}-setup.sh"


def aws_setup_script(
    *,
    storage_def_name: str,
    bucket: str,
    region: str,
    user_name: str,
    written_on: datetime,
) -> str:
    # Indented, so the user can read it.
    policy = json.dumps(json.loads(user_policy_document(_BUCKET_PLACEHOLDER)), indent=4)
    policy = policy.replace(_BUCKET_PLACEHOLDER, "${BUCKET}")
    policy_name = user_policy_name("${BUCKET}")
    return f"""#!/bin/bash
# atbu setup script for AWS, written by atbu v{ATBU_VERSION_STRING} on {written_on:%Y-%m-%d}.
# Run it in AWS CloudShell, signed in to the AWS account you back up to:
#     bash <this file>
#
# It creates:
#   - S3 bucket BUCKET in REGION: versioning on (an overwritten file's old
#     version is kept), public access blocked. An existing bucket of yours is
#     used only if versioning is already on.
#   - IAM user USER_NAME, whose inline policy allows only list, upload and
#     read in that bucket (no delete, no old versions).
#   - An access key for that user, saved with the bucket and region to
#     CREDENTIAL_FILE, for: atbu cloud add {storage_def_name} --file <file>
# It never deletes or changes anything that already exists.

# Settings: change them here before running, if you like.
BUCKET="{bucket}"
REGION="{region}"
USER_NAME="{user_name}"
CREDENTIAL_FILE="{credential_file_name(storage_def_name)}"

set -euo pipefail
umask 077

if [ -e "$CREDENTIAL_FILE" ]; then
    echo "$CREDENTIAL_FILE already exists. Download it and delete it, or change CREDENTIAL_FILE." >&2
    exit 1
fi
if aws iam get-user --user-name "$USER_NAME" >/dev/null 2>&1; then
    echo "IAM user $USER_NAME already exists, and is not changed. Change USER_NAME." >&2
    exit 1
fi

if aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
    if [ "$(aws s3api get-bucket-versioning --bucket "$BUCKET" --query Status --output text)" != "Enabled" ]; then
        echo "Bucket $BUCKET exists without versioning on, and is not changed. Change BUCKET." >&2
        exit 1
    fi
    REGION="$(aws s3api get-bucket-location --bucket "$BUCKET" --query LocationConstraint --output text)"
    if [ "$REGION" = "None" ]; then REGION="us-east-1"; fi
    echo "Using existing bucket $BUCKET (region $REGION, versioning on)."
else
    echo "Creating bucket $BUCKET in $REGION..."
    if [ "$REGION" = "us-east-1" ]; then
        aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null
    else
        aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \\
            --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null
    fi
    aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \\
        "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
    aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
fi

echo "Creating IAM user $USER_NAME..."
aws iam create-user --user-name "$USER_NAME" \\
    --tags "Key=atbu,Value=atbu setup script for bucket $BUCKET" >/dev/null
POLICY=$(cat <<END_OF_POLICY
{policy}
END_OF_POLICY
)
aws iam put-user-policy --user-name "$USER_NAME" --policy-name "{policy_name}" \\
    --policy-document "$POLICY"

# The secret goes straight from AWS to the file: never on screen.
echo "Creating an access key, saved to $CREDENTIAL_FILE..."
aws iam create-access-key --user-name "$USER_NAME" --output json \\
    | BUCKET="$BUCKET" REGION="$REGION" CREDENTIAL_FILE="$CREDENTIAL_FILE" python3 -c '
import json, os, sys
key = json.load(sys.stdin)["AccessKey"]
with open(os.environ["CREDENTIAL_FILE"], "x") as file:
    json.dump({{"atbu_credential_version": {ATBU_CREDENTIAL_FILE_VERSION}, "provider": "{CLOUD_PROVIDER_AWS}",
               "container": os.environ["BUCKET"], "region": os.environ["REGION"],
               "key": key["AccessKeyId"], "secret": key["SecretAccessKey"]}}, file, indent=2)
'

echo
echo "Done. Next:"
echo "  1. Download $(pwd)/$CREDENTIAL_FILE (Actions > Download file)."
echo "  2. Delete it here (CloudShell keeps your files): rm $CREDENTIAL_FILE"
echo "  3. On your computer: atbu cloud add {storage_def_name} --file <the downloaded file>"
"""


def write_setup_script(
    *,
    provider: str,
    storage_def_name: str,
    out_folder: Optional[str] = None,
    now: Optional[datetime] = None,
    utc_offset_seconds: Optional[int] = None,
) -> str:
    """Write the provider's setup script; returns its path. Never overwrites."""
    if provider != CLOUD_PROVIDER_AWS:
        raise InvalidCommandLineArgument(
            f"A setup script for {CLOUD_PROVIDER_DISPLAY_NAMES[provider]} is not available yet. "
            f"Use '{ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_CREATE}', or set it up in the "
            f"provider's site and use '{ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD}'."
        )
    if now is None:
        now = datetime.now()
    if utc_offset_seconds is None:
        utc_offset_seconds = time.localtime().tm_gmtoff
    out_folder = out_folder or os.getcwd()
    if not os.path.isdir(out_folder):
        raise InvalidCommandLineArgument(f"The folder was not found: {out_folder}")
    script = aws_setup_script(
        storage_def_name=storage_def_name,
        bucket=f"{AWS_NAME_PREFIX}-{secrets.token_hex(AWS_BUCKET_NAME_RANDOM_BYTES)}",
        region=suggest_region(utc_offset_seconds),
        user_name=user_name_from_storage_def_name(storage_def_name),
        written_on=now,
    )
    path = os.path.join(out_folder, script_file_name(provider, storage_def_name, now))
    # Unix line endings: the script runs in a Linux terminal.
    with open(path, "x", encoding="utf-8", newline="\n") as file:
        file.write(script)
    return path


def print_aws_script_steps(path: str, storage_def_name: str):
    file_name = os.path.basename(path)
    print(f"Wrote the AWS setup script: {path}")
    print()
    print(f"Read it first: it shows everything it will do, and you can change the")
    print(f"settings at its top (bucket name, region, IAM user name). Then:")
    print()
    print(f"  1. Open AWS CloudShell, signed in to the AWS account you back up to:")
    print(f"         {AWS_CLOUDSHELL_URL}")
    print(f"     Or, go to {AWS_CONSOLE_URL} and search for \"CloudShell\".")
    print(f"  2. Upload the script: Actions > Upload file, choose {file_name}")
    print(f"  3. Run it: bash {file_name}")
    print(f"  4. Download the credential file it names, and delete it in CloudShell,")
    print(f"     as the script says when it is done.")
    print(f"  5. On this computer:")
    print(f"         {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} {storage_def_name} --file <the downloaded file>")


def handle_cloud_script(args, storage_def_name: str):
    provider = args.provider or prompt_for_provider()
    path = write_setup_script(
        provider=provider,
        storage_def_name=storage_def_name,
        out_folder=getattr(args, "out", None),
    )
    print_aws_script_steps(path, storage_def_name)
