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
r"""'atbu cloud guide <provider>': general steps to set up a cloud backup
destination by hand in the provider's portal, ending with 'atbu cloud add'.

The steps are general, not click-by-click, so they stay true as portals
change. They make what 'atbu cloud create' makes.
"""

import json
from typing import Optional

from .constants import *
from .cloud_script import AWS_CONSOLE_URL, AZURE_PORTAL_URL, GCS_CONSOLE_URL
from .cloud_setup import CLOUD_PROVIDER_DISPLAY_NAMES
from .cloud_setup_aws import user_policy_document, user_policy_name

# The provider's browser terminal, where 'atbu cloud script' scripts run.
CLOUD_SHELL_NAMES = {
    CLOUD_PROVIDER_AWS: "AWS CloudShell",
    CLOUD_PROVIDER_AZURE: "Azure Cloud Shell",
    CLOUD_PROVIDER_GCS: "Google Cloud Shell",
}

# Shown in the AWS policy when no --bucket is given.
BUCKET_PLACEHOLDER = "<bucket>"


def _aws_guide(bucket: Optional[str]) -> list[str]:
    bucket_name = bucket or BUCKET_PLACEHOLDER
    lines = [
        f"In the AWS console ({AWS_CONSOLE_URL}):",
        f"",
        f"1. S3: create a bucket in the region you want. Keep \"Block all public access\"",
        f"   on, and turn on Bucket Versioning (an overwritten file's old version is",
        f"   kept).",
        f"   (Search the console for \"S3\".)",
        f"",
        f"2. IAM: create a user for backups. It needs no console access.",
        f"   (Search the console for \"IAM\", then choose Users.)",
        f"",
        f"3. On the user's Permissions tab: Add permissions > Create inline policy > JSON.",
        f"   Paste this policy: it allows listing, uploading and reading in this bucket",
        f"   only (no delete, no old versions). Name it {user_policy_name(bucket_name)}.",
    ]
    if bucket is None:
        lines.extend(
            [
                f"   Replace {BUCKET_PLACEHOLDER} (twice) with your bucket's name, or rerun with",
                f"   --bucket <bucket>.",
            ]
        )
    lines.append("")
    lines.extend(json.dumps(json.loads(user_policy_document(bucket_name)), indent=2).splitlines())
    lines.extend(
        [
            f"",
            f"4. On the user's Security credentials tab: Create access key (use case:",
            f"   \"Application running outside AWS\"), then \"Download .csv file\". The secret",
            f"   is shown only on that page.",
            f"",
            f"5. {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} <name> --file <the .csv file>",
            f"   {PRODUCT_NAME} asks for the bucket's name and finds its region.",
        ]
    )
    return lines


def _azure_guide() -> list[str]:
    return [
        f"In the Azure portal ({AZURE_PORTAL_URL}):",
        f"",
        f"1. Storage accounts: create a storage account (Standard performance;",
        f"   redundancy as you like, e.g., LRS). Keep anonymous (public) access to",
        f"   blobs off. (Search the portal for \"Storage accounts\".)",
        f"",
        f"2. In the storage account, Containers: add a container (private, the default).",
        f"",
        f"3. In the container, Access policy: add a stored access policy with Read,",
        f"   Create and List only (no overwrite, no delete), and an expiry date, e.g.,",
        f"   in 5 years. Deleting the policy later revokes the SAS without affecting",
        f"   anything else.",
        f"",
        f"4. In the container, Shared access tokens: choose the access policy, signing",
        f"   key \"Key 1\", then \"Generate SAS token and URL\". Copy the \"Blob SAS URL\".",
        f"",
        f"5. {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} <name> --provider {CLOUD_PROVIDER_AZURE}",
        f"   and paste the Blob SAS URL (hidden input). It names the storage account and",
        f"   container, so {PRODUCT_NAME} asks nothing else.",
    ]


def _gcs_guide() -> list[str]:
    return [
        f"In the Google Cloud console ({GCS_CONSOLE_URL}),",
        f"in the project you want:",
        f"",
        f"1. Cloud Storage: create a bucket in the location you want. Keep public access",
        f"   prevention on and access control \"Uniform\".",
        f"   (Search the console for \"Buckets\".)",
        f"",
        f"2. IAM & Admin > Service Accounts: create a service account for backups. Give it",
        f"   no roles on the project. (Search the console for \"Service accounts\".)",
        f"",
        f"3. In the bucket, Permissions tab: Grant access. Principal: the service",
        f"   account's email. Roles: \"Storage Object Creator\" and \"Storage Object",
        f"   Viewer\" (upload new, read and list only; no overwrite, no delete).",
        f"",
        f"4. In the service account, Keys tab: Add key > Create new key > JSON. Google",
        f"   downloads the key file. If key creation is refused, an organization policy",
        f"   blocks it (iam.disableServiceAccountKeyCreation).",
        f"",
        f"5. {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} <name> --file <the .json key file>",
        f"   {PRODUCT_NAME} asks for the bucket's name.",
    ]


def guide_lines(provider: str, bucket: Optional[str] = None) -> list[str]:
    """The steps to set up a destination by hand in the provider's portal."""
    if provider == CLOUD_PROVIDER_AWS:
        steps = _aws_guide(bucket)
    elif provider == CLOUD_PROVIDER_AZURE:
        steps = _azure_guide()
    elif provider == CLOUD_PROVIDER_GCS:
        steps = _gcs_guide()
    else:
        raise ValueError(f"Unexpected cloud provider: {provider}")
    provider_name = CLOUD_PROVIDER_DISPLAY_NAMES[provider]
    return [
        f"Fast path: {PRODUCT_NAME} sets it all up for you. You sign in, and it creates",
        f"the bucket (or container) and a credential limited to it ({PRODUCT_NAME} has",
        f"broad access to your account for a few minutes):",
        f"   {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_CREATE} <name> --provider {provider}",
        f"",
        f"For more control, with security benefits the fast path does not have",
        f"({PRODUCT_NAME} never has access to your account), set it up yourself, either:",
        f"   - with a short script you read, then run in {CLOUD_SHELL_NAMES[provider]}:",
        f"        {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_SCRIPT} <name> --provider {provider}",
        f"   - or by hand in the portal, as below.",
        f"",
        f"Setting up a backup destination in {provider_name} by hand. These are general",
        f"steps: the portal's pages change over time.",
        f"",
        *steps,
        f"",
        f"Later, to replace the credential (e.g., after rotating a key, or when a SAS",
        f"expires):",
        f"   {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_SET_CREDENTIAL} <name>",
    ]


def print_guide(provider: str, bucket: Optional[str] = None):
    for line in guide_lines(provider, bucket):
        print(line)
