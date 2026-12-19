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
in their cloud provider's browser terminal (AWS CloudShell, Azure Cloud Shell,
Google Cloud Shell), signed in there as themselves. atbu never runs it, and never has access to the
cloud account.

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
import string
import time
from datetime import datetime
from typing import Optional

from atbu.common.exception import InvalidCommandLineArgument

from .constants import *
from .cloud_setup import (
    CLOUD_PROPAGATION_TIMEOUT_SECONDS,
    CLOUD_PROVIDER_DISPLAY_NAMES,
    prompt_for_provider,
)
from .cloud_setup_aws import (
    AWS_BUCKET_NAME_RANDOM_BYTES,
    AWS_NAME_PREFIX_CURRENT,
    suggest_region,
    user_name_from_storage_def_name,
    user_policy_document,
    user_policy_name,
)
from .cloud_setup_azure import (
    AZURE_DEFAULT_RESOURCE_GROUP_NAME,
    AZURE_DEFAULT_RESOURCE_GROUP_NAME_CURRENT,
    AZURE_LOCATION_BY_UTC_OFFSET,
    AZURE_MAX_CONTAINER_POLICIES,
    AZURE_SAS_POLICY_DEFAULT_YEARS,
    AZURE_SAS_POLICY_PERMISSIONS,
    AZURE_STORAGE_ACCOUNT_NAME_PREFIX_CURRENT,
    AZURE_STORAGE_ACCOUNT_NAME_RANDOM_LENGTH,
    container_name_from_storage_def_name,
    policy_id_from_storage_def_name,
)
from .cloud_setup_existing import (
    ATBU_CREDENTIAL_FILE_VERSION,
    CREDENTIAL_VERSION_NAME_CURRENT,
)
from .cloud_setup_gcs import (
    GCS_BUCKET_NAME_RANDOM_BYTES,
    GCS_NAME_PREFIX_CURRENT,
    GCS_SERVICE_ACCOUNT_ROLES,
    service_account_id_from_storage_def_name,
    suggest_location as suggest_gcs_location,
)

AWS_CLOUDSHELL_URL = "https://console.aws.amazon.com/cloudshell/home"
AWS_CONSOLE_URL = "https://console.aws.amazon.com"
AZURE_CLOUD_SHELL_URL = "https://shell.azure.com"
AZURE_PORTAL_URL = "https://portal.azure.com"
GCS_CLOUD_SHELL_URL = "https://shell.cloud.google.com"
GCS_CONSOLE_URL = "https://console.cloud.google.com"
# How often the Google script retries while a new service account propagates.
GCS_SCRIPT_RETRY_SECONDS = 5
# A service account's email is <id>@<project>.<this>.
GCS_SERVICE_ACCOUNT_EMAIL_DOMAIN = "iam.gserviceaccount.com"
# Used when the PC's UTC offset suggests no location.
AZURE_SCRIPT_DEFAULT_LOCATION = "eastus"

# Stands for the bucket name in the policy document; the script puts its
# BUCKET setting there, so the policy follows an edited bucket name.
_BUCKET_PLACEHOLDER = "oakchet-bucket-placeholder"


def credential_file_name(storage_def_name: str) -> str:
    return f"oakchet-backup-{storage_def_name}-credential.json"


def script_file_name(provider: str, storage_def_name: str, now: datetime) -> str:
    return f"{now:%Y%m%d-%H%M}-oakchet-backup-{storage_def_name}-{provider}-setup.sh"


def _closing_lines(storage_def_name: str, download_how: str) -> str:
    """The script's last lines: what to do next. The script deletes nothing
    itself; the user deletes the credential file once it is downloaded."""
    return f"""echo
echo "Done. Next:"
echo "  1. Download $(pwd)/$CREDENTIAL_FILE ({download_how})."
echo "  2. Delete it here (the terminal keeps your files): rm $CREDENTIAL_FILE"
echo "     This script holds no secret; to delete it too: rm $(basename "$0")"
echo "  3. On your computer: {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} {storage_def_name} --file <the downloaded file>"
"""


def _check_credential_file_lines() -> str:
    return """if [ -e "$CREDENTIAL_FILE" ]; then
    echo "$CREDENTIAL_FILE already exists. Download it and delete it, or change CREDENTIAL_FILE." >&2
    exit 1
fi
"""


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
# {PRODUCT_NAME} setup script for AWS, written by {PRODUCT_NAME} v{ATBU_VERSION_STRING} on {written_on:%Y-%m-%d}.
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
#     CREDENTIAL_FILE, for: {ATBU_PROGRAM_NAME} cloud add {storage_def_name} --file <file>
# It never deletes or changes anything that already exists.

# Settings: change them here before running, if you like.
BUCKET="{bucket}"
REGION="{region}"
USER_NAME="{user_name}"
CREDENTIAL_FILE="{credential_file_name(storage_def_name)}"

set -euo pipefail
umask 077

{_check_credential_file_lines()}if aws iam get-user --user-name "$USER_NAME" >/dev/null 2>&1; then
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
    --tags "Key=created-by,Value={PRODUCT_NAME} setup script for bucket $BUCKET" >/dev/null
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
    json.dump({{"{CREDENTIAL_VERSION_NAME_CURRENT}": {ATBU_CREDENTIAL_FILE_VERSION}, "provider": "{CLOUD_PROVIDER_AWS}",
               "container": os.environ["BUCKET"], "region": os.environ["REGION"],
               "key": key["AccessKeyId"], "secret": key["SecretAccessKey"]}}, file, indent=2)
'

{_closing_lines(storage_def_name, "Actions > Download file")}"""


def suggest_azure_location(utc_offset_seconds: int) -> str:
    hours = round(utc_offset_seconds / 3600)
    return AZURE_LOCATION_BY_UTC_OFFSET.get(hours, AZURE_SCRIPT_DEFAULT_LOCATION)


def azure_setup_script(
    *,
    storage_def_name: str,
    resource_group: str,
    location: str,
    storage_account: str,
    container: str,
    policy_id: str,
    years: int,
    written_on: datetime,
) -> str:
    return f"""#!/bin/bash
# {PRODUCT_NAME} setup script for Azure, written by {PRODUCT_NAME} v{ATBU_VERSION_STRING} on {written_on:%Y-%m-%d}.
# Run it in Azure Cloud Shell (Bash), signed in to the Azure account you back
# up to. It uses Cloud Shell's current subscription (shown when it starts; to
# use another: az account set --subscription <name or ID>). Run it with:
#     bash <this file>
#
# It creates (or uses, if they exist):
#   - resource group RESOURCE_GROUP in LOCATION;
#   - storage account STORAGE_ACCOUNT: Standard LRS, Hot, HTTPS only, TLS 1.2
#     minimum, no public access;
#   - container CONTAINER, not public;
#   - access policy POLICY on the container: {AZURE_SAS_POLICY_PERMISSIONS} = read, create and
#     list only (no overwrite, no delete), for YEARS years. Deleting the
#     policy revokes the credential.
# Then it makes a SAS for that policy (signed with the storage account key,
# which is not saved), and saves it with the account and container to
# CREDENTIAL_FILE, for: {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} {storage_def_name} --file <file>
# It never deletes or changes anything that already exists. (If the
# subscription has never used Azure Storage, it registers it for that.)

# Settings: change them here before running, if you like. (Setups before the
# rename to OakChet Backup used the resource group {AZURE_DEFAULT_RESOURCE_GROUP_NAME}.)
RESOURCE_GROUP="{resource_group}"
LOCATION="{location}"
STORAGE_ACCOUNT="{storage_account}"
CONTAINER="{container}"
POLICY="{policy_id}"
YEARS={years}
CREDENTIAL_FILE="{credential_file_name(storage_def_name)}"

set -euo pipefail
umask 077

{_check_credential_file_lines()}echo "Subscription: $(az account show --query name --output tsv)"

if [ "$(az provider show --namespace Microsoft.Storage --query registrationState --output tsv)" != "Registered" ]; then
    echo "Registering the subscription for Azure Storage (takes a little while)..."
    az provider register --namespace Microsoft.Storage --wait
fi

# az may print true/false in either case: compared in lowercase (${{X,,}}).
GROUP_EXISTS="$(az group exists --name "$RESOURCE_GROUP")"
if [ "${{GROUP_EXISTS,,}}" = "true" ]; then
    LOCATION="$(az group show --name "$RESOURCE_GROUP" --query location --output tsv)"
    echo "Using existing resource group $RESOURCE_GROUP ($LOCATION)."
else
    echo "Creating resource group $RESOURCE_GROUP in $LOCATION..."
    az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --output none
fi

if az storage account show --name "$STORAGE_ACCOUNT" --resource-group "$RESOURCE_GROUP" --output none 2>/dev/null; then
    SHARED_KEY="$(az storage account show --name "$STORAGE_ACCOUNT" --resource-group "$RESOURCE_GROUP" \\
        --query allowSharedKeyAccess --output tsv)"
    if [ "${{SHARED_KEY,,}}" = "false" ]; then
        echo "Storage account $STORAGE_ACCOUNT does not allow account keys (needed to make the" >&2
        echo "SAS), and is not changed. Change STORAGE_ACCOUNT." >&2
        exit 1
    fi
    echo "Using existing storage account $STORAGE_ACCOUNT."
else
    echo "Creating storage account $STORAGE_ACCOUNT (takes a little while)..."
    az storage account create --name "$STORAGE_ACCOUNT" --resource-group "$RESOURCE_GROUP" \\
        --location "$LOCATION" --sku Standard_LRS --kind StorageV2 --access-tier Hot \\
        --https-only true --min-tls-version TLS1_2 --allow-blob-public-access false \\
        --allow-shared-key-access true --output none
fi

# The account key signs the SAS. It is passed in the environment, not on
# command lines, and is not saved.
export AZURE_STORAGE_ACCOUNT="$STORAGE_ACCOUNT"
AZURE_STORAGE_KEY="$(az storage account keys list --account-name "$STORAGE_ACCOUNT" \\
    --resource-group "$RESOURCE_GROUP" --query "[0].value" --output tsv --only-show-errors)"
export AZURE_STORAGE_KEY

CONTAINER_EXISTS="$(az storage container exists --name "$CONTAINER" --query exists --output tsv)"
if [ "${{CONTAINER_EXISTS,,}}" = "true" ]; then
    echo "Using existing container $CONTAINER."
else
    echo "Creating container $CONTAINER..."
    az storage container create --name "$CONTAINER" --public-access off --output none
fi

# The container's access policy names, one per line (none: an empty list).
POLICIES="$(az storage container policy list --container-name "$CONTAINER" --query 'keys(@ || `{{}}`)' \\
    --output tsv | tr '\\t' '\\n')"
if grep --quiet --line-regexp --fixed-strings "$POLICY" <<< "$POLICIES"; then
    echo "Container $CONTAINER already has access policy $POLICY, which is not changed. Change POLICY." >&2
    exit 1
fi
if [ "$(grep --count . <<< "$POLICIES")" -ge {AZURE_MAX_CONTAINER_POLICIES} ]; then
    echo "Container $CONTAINER already has {AZURE_MAX_CONTAINER_POLICIES} access policies, the most Azure allows." >&2
    exit 1
fi
EXPIRY="$(date -u -d "+$YEARS years" +%Y-%m-%dT%H:%MZ)"
echo "Adding access policy $POLICY ({AZURE_SAS_POLICY_PERMISSIONS}, expires $EXPIRY)..."
az storage container policy create --container-name "$CONTAINER" --name "$POLICY" \\
    --permissions {AZURE_SAS_POLICY_PERMISSIONS} --expiry "$EXPIRY" --output none

# The SAS goes straight to the file: never on screen.
echo "Creating the SAS, saved to $CREDENTIAL_FILE..."
az storage container generate-sas --name "$CONTAINER" --policy-name "$POLICY" --output tsv --only-show-errors \\
    | CONTAINER="$CONTAINER" CREDENTIAL_FILE="$CREDENTIAL_FILE" python3 -c '
import json, os, sys
with open(os.environ["CREDENTIAL_FILE"], "x") as file:
    json.dump({{"{CREDENTIAL_VERSION_NAME_CURRENT}": {ATBU_CREDENTIAL_FILE_VERSION}, "provider": "{CLOUD_PROVIDER_AZURE}",
               "container": os.environ["CONTAINER"], "key": os.environ["AZURE_STORAGE_ACCOUNT"],
               "secret": sys.stdin.read().strip()}}, file, indent=2)
'
echo "To revoke this credential later, delete access policy $POLICY of container"
echo "$CONTAINER (storage account $STORAGE_ACCOUNT)."
{_closing_lines(storage_def_name, "Manage files > Download")}"""


def gcs_setup_script(
    *,
    storage_def_name: str,
    bucket: str,
    location: str,
    service_account: str,
    written_on: datetime,
) -> str:
    role_lines = "".join(
        f'retry_while_new gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \\\n'
        f'    --member="serviceAccount:$EMAIL" --role="{role}" --format=none\n'
        for role in GCS_SERVICE_ACCOUNT_ROLES
    )
    return f"""#!/bin/bash
# {PRODUCT_NAME} setup script for Google Cloud, written by {PRODUCT_NAME} v{ATBU_VERSION_STRING} on {written_on:%Y-%m-%d}.
# Run it in Google Cloud Shell, signed in to the Google account you back up
# to. It uses PROJECT, or if that is empty, Cloud Shell's current project
# (shown when it starts). Run it with:
#     bash <this file>
#
# It creates:
#   - bucket BUCKET in LOCATION: Standard class, uniform bucket-level access,
#     public access prevented. An existing bucket of yours is used as it is.
#   - service account SERVICE_ACCOUNT, given these roles on that bucket only:
#     {", ".join(GCS_SERVICE_ACCOUNT_ROLES)}: upload new, read and list
#     (no overwrite, no delete).
#   - a key for that service account, saved with the bucket and project to
#     CREDENTIAL_FILE, for: {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} {storage_def_name} --file <file>
#     Deleting the key (IAM & Admin > Service Accounts > Keys) revokes it.
# It never deletes or changes anything that already exists, other than giving
# the new service account its roles on the bucket.

# Settings: change them here before running, if you like.
PROJECT=""
BUCKET="{bucket}"
LOCATION="{location}"
SERVICE_ACCOUNT="{service_account}"
CREDENTIAL_FILE="{credential_file_name(storage_def_name)}"

set -euo pipefail
umask 077

{_check_credential_file_lines()}# Google writes the key to this file first; it is removed once the
# credential file is written.
KEY_FILE="oakchet-backup-$SERVICE_ACCOUNT-key-in-progress.json"
if [ -e "$KEY_FILE" ]; then
    echo "$KEY_FILE exists (from an earlier run that stopped). It holds a key: delete it" >&2
    echo "and that key (IAM & Admin > Service Accounts > Keys), then run this again." >&2
    exit 1
fi

if [ -z "$PROJECT" ]; then PROJECT="$(gcloud config get-value project 2>/dev/null)"; fi
if [ -z "$PROJECT" ]; then
    echo "No project chosen. To see your projects: gcloud projects list" >&2
    echo "Then run: gcloud config set project <PROJECT_ID>" >&2
    echo "and run this script again (or set PROJECT at its top)." >&2
    exit 1
fi
echo "Project: $PROJECT"
EMAIL="$SERVICE_ACCOUNT@$PROJECT.{GCS_SERVICE_ACCOUNT_EMAIL_DOMAIN}"

if gcloud iam service-accounts describe "$EMAIL" --project="$PROJECT" >/dev/null 2>&1; then
    echo "Service account $SERVICE_ACCOUNT already exists, and is not changed. Change SERVICE_ACCOUNT." >&2
    exit 1
fi

if gcloud storage buckets describe "gs://$BUCKET" --project="$PROJECT" >/dev/null 2>&1; then
    echo "Using existing bucket $BUCKET."
else
    echo "Creating bucket $BUCKET in $LOCATION..."
    gcloud storage buckets create "gs://$BUCKET" --project="$PROJECT" --location="$LOCATION" \\
        --default-storage-class=STANDARD --uniform-bucket-level-access --public-access-prevention
fi

# A new service account takes a little while to be known everywhere in Google
# Cloud: retry a command while Google says the account does not exist (every
# {GCS_SCRIPT_RETRY_SECONDS} seconds, up to {CLOUD_PROPAGATION_TIMEOUT_SECONDS} seconds). Other errors stop the script.
retry_while_new() {{
    local tries=0 error
    until error="$("$@" 2>&1 >/dev/null)"; do
        tries=$((tries + 1))
        if ! grep --quiet --ignore-case --extended-regexp "does not exist|not found" <<< "$error" \\
                || [ "$tries" -ge {CLOUD_PROPAGATION_TIMEOUT_SECONDS // GCS_SCRIPT_RETRY_SECONDS} ]; then
            echo "$error" >&2
            return 1
        fi
        echo "Waiting for the new service account to be ready..."
        sleep {GCS_SCRIPT_RETRY_SECONDS}
    done
}}

echo "Creating service account $SERVICE_ACCOUNT..."
gcloud iam service-accounts create "$SERVICE_ACCOUNT" --project="$PROJECT" \\
    --display-name="{PRODUCT_NAME} credential for $BUCKET"

echo "Giving the service account access to bucket $BUCKET..."
{role_lines}
# The key goes from Google to the credential file: never on screen.
echo "Creating the service account key, saved to $CREDENTIAL_FILE..."
retry_while_new gcloud iam service-accounts keys create "$KEY_FILE" --iam-account="$EMAIL" \\
    --project="$PROJECT"
BUCKET="$BUCKET" KEY_FILE="$KEY_FILE" CREDENTIAL_FILE="$CREDENTIAL_FILE" python3 -c '
import json, os
with open(os.environ["KEY_FILE"]) as file:
    key = json.load(file)
with open(os.environ["CREDENTIAL_FILE"], "x") as file:
    json.dump({{"{CREDENTIAL_VERSION_NAME_CURRENT}": {ATBU_CREDENTIAL_FILE_VERSION}, "provider": "{CLOUD_PROVIDER_GCS}",
               "container": os.environ["BUCKET"], "project": key["project_id"],
               "key": key["client_email"], "secret": key["private_key"]}}, file, indent=2)
os.remove(os.environ["KEY_FILE"])
'
echo "To revoke this credential later, delete the key of service account $EMAIL"
echo "(IAM & Admin > Service Accounts > Keys)."
{_closing_lines(storage_def_name, "More (the three dots) > Download")}"""


def _generate_azure_storage_account_name() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return AZURE_STORAGE_ACCOUNT_NAME_PREFIX_CURRENT + "".join(
        secrets.choice(alphabet) for _ in range(AZURE_STORAGE_ACCOUNT_NAME_RANDOM_LENGTH)
    )


def write_setup_script(
    *,
    provider: str,
    storage_def_name: str,
    out_folder: Optional[str] = None,
    now: Optional[datetime] = None,
    utc_offset_seconds: Optional[int] = None,
) -> str:
    """Write the provider's setup script; returns its path. Never overwrites."""
    if provider not in CLOUD_PROVIDERS:
        raise InvalidCommandLineArgument(f"Unknown cloud provider: {provider}")
    if now is None:
        now = datetime.now()
    if utc_offset_seconds is None:
        utc_offset_seconds = time.localtime().tm_gmtoff
    out_folder = out_folder or os.getcwd()
    if not os.path.isdir(out_folder):
        raise InvalidCommandLineArgument(f"The folder was not found: {out_folder}")
    if provider == CLOUD_PROVIDER_AWS:
        script = aws_setup_script(
            storage_def_name=storage_def_name,
            bucket=f"{AWS_NAME_PREFIX_CURRENT}-{secrets.token_hex(AWS_BUCKET_NAME_RANDOM_BYTES)}",
            region=suggest_region(utc_offset_seconds),
            user_name=user_name_from_storage_def_name(storage_def_name),
            written_on=now,
        )
    elif provider == CLOUD_PROVIDER_GCS:
        script = gcs_setup_script(
            storage_def_name=storage_def_name,
            bucket=f"{GCS_NAME_PREFIX_CURRENT}-{secrets.token_hex(GCS_BUCKET_NAME_RANDOM_BYTES)}",
            location=suggest_gcs_location(utc_offset_seconds),
            service_account=service_account_id_from_storage_def_name(storage_def_name),
            written_on=now,
        )
    else:
        script = azure_setup_script(
            storage_def_name=storage_def_name,
            resource_group=AZURE_DEFAULT_RESOURCE_GROUP_NAME_CURRENT,
            location=suggest_azure_location(utc_offset_seconds),
            storage_account=_generate_azure_storage_account_name(),
            container=container_name_from_storage_def_name(storage_def_name),
            policy_id=policy_id_from_storage_def_name(storage_def_name),
            years=AZURE_SAS_POLICY_DEFAULT_YEARS,
            written_on=now,
        )
    path = os.path.join(out_folder, script_file_name(provider, storage_def_name, now))
    # Unix line endings: the script runs in a Linux terminal.
    with open(path, "x", encoding="utf-8", newline="\n") as file:
        file.write(script)
    return path


def print_script_steps(provider: str, path: str, storage_def_name: str, is_setup: bool = False):
    file_name = os.path.basename(path)
    if provider == CLOUD_PROVIDER_AWS:
        terminal = "AWS CloudShell"
        settings = "bucket name, region, IAM user name"
        open_lines = [
            f"Open AWS CloudShell, signed in to the AWS account you back up to:",
            f"    {AWS_CLOUDSHELL_URL}",
            f"Or, go to {AWS_CONSOLE_URL} and search for \"CloudShell\".",
        ]
        upload_how = "Actions > Upload file"
    elif provider == CLOUD_PROVIDER_GCS:
        terminal = "Google Cloud Shell"
        settings = "project, bucket name, location, service account"
        open_lines = [
            f"Open Google Cloud Shell, signed in to the Google account you back up to:",
            f"    {GCS_CLOUD_SHELL_URL}",
            f"Or, go to {GCS_CONSOLE_URL} and search for \"Cloud Shell\".",
        ]
        upload_how = "More (the three dots) > Upload"
    else:
        terminal = "Azure Cloud Shell"
        settings = "resource group, location, storage account, container"
        open_lines = [
            f"Open Azure Cloud Shell (choose Bash), signed in to the Azure account you",
            f"back up to:",
            f"    {AZURE_CLOUD_SHELL_URL}",
            f"Or, go to {AZURE_PORTAL_URL} and search for \"Cloud Shell\".",
        ]
        upload_how = "Manage files > Upload"
    print(f"Wrote the {CLOUD_PROVIDER_DISPLAY_NAMES[provider]} setup script: {path}")
    print()
    print(f"Read it first: it shows everything it will do, and you can change the")
    print(f"settings at its top ({settings}). Then:")
    print()
    print(f"  1. {open_lines[0]}")
    for line in open_lines[1:]:
        print(f"     {line}")
    print(f"  2. Upload the script: {upload_how}, choose {file_name}")
    print(f"  3. Run it: bash {file_name}")
    print(f"  4. Download the credential file it names, and delete it in {terminal},")
    print(f"     as the script says when it is done.")
    if is_setup:
        print(f"  5. Come back here, and enter the downloaded file's path.")
    else:
        print(f"  5. On this computer:")
        print(f"         {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} {storage_def_name} --file <the downloaded file>")


def prompt_for_credential_file(storage_def_name: str) -> Optional[str]:
    """The path of the credential file the script made, once the user has
    downloaded it; None if the user stops."""
    print()
    print(f"When the script is done and you have downloaded the credential file,")
    while True:
        # Windows' "Copy as path" puts quotes around the path.
        a = input("enter its path (or Enter to stop): ").strip().strip('"').strip()
        if not a:
            print(f"Nothing was saved. When you have the file:")
            print(f"    {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} {storage_def_name} --file <the downloaded file>")
            return None
        path = os.path.expanduser(a)
        if os.path.isfile(path):
            return path
        print(f"The file was not found: {path}")


def handle_cloud_script(args, storage_def_name: str, is_setup: bool = False) -> str:
    """Write the script and print the steps; returns the provider."""
    provider = args.provider or prompt_for_provider()
    path = write_setup_script(
        provider=provider,
        storage_def_name=storage_def_name,
        out_folder=getattr(args, "out", None),
    )
    print_script_steps(provider, path, storage_def_name, is_setup=is_setup)
    return provider
