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
r"""'atbu cloud add': save a cloud backup destination from a credential the
user already has, made in the cloud provider's own site (by hand, or with a
script atbu gives), so atbu never needs broad access to the cloud account.

The credential comes from a file, or is entered in hidden prompts:
    - an atbu credential file (see ATBU_CREDENTIAL_FILE_VERSION), any provider;
    - AWS: an access key ID and secret, or the .csv AWS offers when the key is
      created;
    - Azure: a container SAS, or the container's SAS URL;
    - Google Cloud: a service account key .json file.

Before anything is saved, the credential is checked: it must be able to list
the bucket (or container), through the same storage interface backups use.
If it was read from a file, setup then offers to delete the file.
"""

import csv
import io
import json
import logging
import os
import secrets
import urllib.parse
from dataclasses import dataclass
from typing import Callable, Optional

from atbu.common.exception import InvalidCommandLineArgument, exc_to_string

from .constants import *
from .cloud_setup import (
    CLOUD_PROVIDER_DISPLAY_NAMES,
    CloudSetupResult,
    prompt_for_provider,
)

# The credential file's format version. The file is JSON (before the rename,
# the first name was "atbu_credential_version"):
#   {"oakchet_backup_credential_version": 1, "provider": "aws"|"azure"|"gcs",
#    "container": <bucket or container>, "key": <key>, "secret": <secret>,
#    "region": <AWS bucket region>, "project": <Google project>}
# key is the AWS access key ID, the Azure storage account name, or the Google
# service account's client_email; secret is the AWS secret access key, the
# Azure container SAS, or the Google private key.
ATBU_CREDENTIAL_FILE_VERSION = 1
ATBU_CREDENTIAL_VERSION_NAME = "atbu_credential_version"
# 'cloud script' writes CREDENTIAL_VERSION_NAME_CURRENT. A file it wrote before
# the rename has ATBU_CREDENTIAL_VERSION_NAME. Both are read.
CREDENTIAL_VERSION_NAME_CURRENT = "oakchet_backup_credential_version"
CREDENTIAL_VERSION_NAMES = [CREDENTIAL_VERSION_NAME_CURRENT, ATBU_CREDENTIAL_VERSION_NAME]

# A credential file is small: anything bigger is not one.
CREDENTIAL_FILE_MAX_BYTES = 64 * 1024

# Listing objects whose names start with this (followed by random text, so no
# object matches) checks the credential can list the bucket without listing
# the backup files themselves.
CREDENTIAL_CHECK_PREFIX = "oakchet-credential-check-"


@dataclass
class ExistingCredential:
    provider: str
    container: Optional[str] = None
    key: Optional[str] = None
    secret: Optional[str] = None
    # AWS: the bucket's region. Google: the project.
    region: Optional[str] = None
    project: Optional[str] = None
    # The file the credential was read from, if any.
    file_path: Optional[str] = None


def _check_provider(provider: str, where: str) -> str:
    if provider not in CLOUD_PROVIDERS:
        raise InvalidCommandLineArgument(
            f"Unknown cloud provider '{provider}' in {where}. Expected one of: "
            f"{', '.join(CLOUD_PROVIDERS)}."
        )
    return provider


def _read_atbu_credential(data: dict, path: str) -> ExistingCredential:
    version = next(
        (data[name] for name in CREDENTIAL_VERSION_NAMES if name in data), None
    )
    if version != ATBU_CREDENTIAL_FILE_VERSION:
        raise InvalidCommandLineArgument(
            f"The {PRODUCT_NAME} credential file has version {version}; this release reads "
            f"version {ATBU_CREDENTIAL_FILE_VERSION}: {path}"
        )
    provider = _check_provider(data.get("provider"), path)
    required = ["container", "key", "secret"]
    if provider == CLOUD_PROVIDER_AWS:
        required.append("region")
    missing = [name for name in required if not data.get(name)]
    if missing:
        raise InvalidCommandLineArgument(
            f"The {PRODUCT_NAME} credential file is missing {', '.join(missing)}: {path}"
        )
    return ExistingCredential(
        provider=provider,
        container=data["container"],
        key=data["key"],
        secret=data["secret"],
        region=data.get("region"),
        project=data.get("project"),
        file_path=path,
    )


def _read_google_key(data: dict, path: str) -> ExistingCredential:
    if not data.get("client_email") or not data.get("private_key"):
        raise InvalidCommandLineArgument(
            f"The Google service account key file has no client_email or private_key: {path}"
        )
    return ExistingCredential(
        provider=CLOUD_PROVIDER_GCS,
        key=data["client_email"],
        secret=data["private_key"],
        project=data.get("project_id"),
        file_path=path,
    )


def _read_aws_csv(text: str, path: str) -> Optional[ExistingCredential]:
    """The .csv AWS offers when an access key is created (columns "Access key
    ID" and "Secret access key"), or None if text is not one."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        return None
    columns = {name.strip().lower(): name for name in rows[0] if name}
    key_column = columns.get("access key id")
    secret_column = columns.get("secret access key")
    if key_column is None or secret_column is None:
        return None
    key = (rows[0][key_column] or "").strip()
    secret = (rows[0][secret_column] or "").strip()
    if not key or not secret:
        raise InvalidCommandLineArgument(
            f"The AWS access key .csv has no access key ID or secret: {path}"
        )
    return ExistingCredential(provider=CLOUD_PROVIDER_AWS, key=key, secret=secret, file_path=path)


def read_credential_file(path: str) -> ExistingCredential:
    """Read an atbu credential file, a Google service account key .json, or an
    AWS access key .csv."""
    if not os.path.isfile(path):
        raise InvalidCommandLineArgument(f"The credential file was not found: {path}")
    if os.path.getsize(path) > CREDENTIAL_FILE_MAX_BYTES:
        raise InvalidCommandLineArgument(f"This is not a credential file (too big): {path}")
    with open(path, "r", encoding="utf-8-sig") as file:
        text = file.read()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        if any(name in data for name in CREDENTIAL_VERSION_NAMES):
            return _read_atbu_credential(data, path)
        if data.get("type") == "service_account":
            return _read_google_key(data, path)
    elif data is None:
        credential = _read_aws_csv(text, path)
        if credential is not None:
            return credential
    raise InvalidCommandLineArgument(
        f"This is not a credential file {PRODUCT_NAME} knows (an {PRODUCT_NAME} credential "
        f"file, a Google service account key .json, or an AWS access key .csv): {path}"
    )


def parse_azure_sas(value: str) -> tuple[Optional[str], Optional[str], str]:
    """Returns (storage account, container, SAS) from a container SAS URL
    (e.g., https://<account>.blob.core.windows.net/<container>?sv=...), or
    (None, None, SAS) from a SAS alone."""
    value = value.strip()
    if not value.lower().startswith("https://"):
        return None, None, value.lstrip("?")
    parsed = urllib.parse.urlparse(value)
    account = parsed.hostname.split(".")[0] if parsed.hostname else None
    container = parsed.path.strip("/").split("/")[0] or None
    return account, container, parsed.query


def azure_sas_warning(sas: str) -> Optional[str]:
    """A warning if the secret is a storage account key, not a SAS (the Azure
    SDK takes anything that is not a SAS as an account key), or if the SAS
    allows overwriting or deleting backup files. A SAS that uses a stored
    access policy does not show its permissions."""
    fields = urllib.parse.parse_qs(sas)
    if "sig" not in fields:
        return (
            "WARNING: this looks like a storage account key, not a SAS. It gives full\n"
            "access to every container in the account, including deleting backups.\n"
            "A container SAS with read, create and list only is safer."
        )
    permissions = fields.get("sp", [None])[0]
    if permissions is None:
        return None
    risky = [
        name for letter, name in (("w", "overwritten"), ("d", "deleted")) if letter in permissions
    ]
    if not risky:
        return None
    return (
        f"WARNING: this SAS allows backup files to be {' and '.join(risky)} "
        f"(permissions '{permissions}'). {PRODUCT_NAME} needs only read, create and list "
        f"('rcl'), which protects backups from being overwritten or deleted."
    )


def credential_to_setup_result(credential: ExistingCredential) -> CloudSetupResult:
    if credential.provider == CLOUD_PROVIDER_AWS:
        return CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_LIBCLOUD,
            provider="s3",
            container=credential.container,
            storage_key=credential.key,
            storage_secret=credential.secret,
            other_driver_kv_pairs={CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: credential.region},
        )
    if credential.provider == CLOUD_PROVIDER_AZURE:
        return CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_AZURE,
            provider="azure_blobs",
            container=credential.container,
            storage_key=credential.key,
            storage_secret=credential.secret,
        )
    if credential.provider == CLOUD_PROVIDER_GCS:
        other_driver_kv_pairs = {}
        if credential.project:
            other_driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT] = credential.project
        return CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_GOOGLE,
            provider="google_storage",
            container=credential.container,
            storage_key=credential.key,
            storage_secret=credential.secret,
            other_driver_kv_pairs=other_driver_kv_pairs,
        )
    raise ValueError(f"Unexpected cloud provider: {credential.provider}")


def check_credential(result: CloudSetupResult):
    """Raise an exception if the credential cannot list the bucket, using the
    storage interface backups will use. Lists only objects under a random
    prefix: nothing is uploaded, and the backup files are not listed."""
    # pylint: disable=import-outside-toplevel
    from .storage_interface.base import StorageInterfaceFactory

    storage_def = {
        CONFIG_VALUE_NAME_INTERFACE_TYPE: result.interface,
        CONFIG_VALUE_NAME_PROVIDER: result.provider,
        CONFIG_VALUE_NAME_CONTAINER: result.container,
        CONFIG_SECTION_DRIVER: {
            **result.other_driver_kv_pairs,
            CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: result.storage_key,
            CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET: result.storage_secret,
            CONFIG_PASSWORD_TYPE: CONFIG_PASSWORD_KIND_ACTUAL,
        },
    }
    storage_interface = StorageInterfaceFactory(storage_def).create_storage_interface()
    container = storage_interface.get_container(result.container)
    container.list_objects(prefix=f"{CREDENTIAL_CHECK_PREFIX}{secrets.token_hex(8)}")


CHECK_WORKED = "worked"
CHECK_NOT_FOUND = "not-found"
CHECK_STOPPED = "stopped"
CHECK_SAS_REFUSED = "sas-refused"


def is_not_found_error(ex: Exception) -> bool:
    """True if ex says the bucket (or container) does not exist, as raised by
    the Azure, Google or libcloud (S3) library under the storage interface."""
    # pylint: disable=import-outside-toplevel
    import azure.core.exceptions
    import google.api_core.exceptions
    import libcloud.storage.types

    return isinstance(
        ex,
        (
            azure.core.exceptions.ResourceNotFoundError,
            google.api_core.exceptions.NotFound,
            libcloud.storage.types.ContainerDoesNotExistError,
        ),
    )


def is_azure_sas_refused_error(ex: Exception) -> bool:
    """True if Azure refused the SAS itself (AuthenticationFailed): e.g., a
    container SAS used for another container, an expired SAS, or a SAS signed
    by a storage account key since rotated."""
    # pylint: disable=import-outside-toplevel
    import azure.core.exceptions

    return isinstance(ex, azure.core.exceptions.ClientAuthenticationError)


def find_aws_bucket_region(key: str, secret: str, bucket: str) -> Optional[str]:
    """The bucket's region, asked of S3 with the credential (needs only list
    permission on the bucket), or None if S3 did not say."""
    # pylint: disable=import-outside-toplevel
    import boto3

    s3 = boto3.session.Session(
        aws_access_key_id=key, aws_secret_access_key=secret, region_name="us-east-1"
    ).client("s3")
    try:
        response = s3.head_bucket(Bucket=bucket)
    except Exception as ex:  # pylint: disable=broad-except
        # S3 names the region even when it refuses (e.g., 301 or 403).
        headers = getattr(ex, "response", {}).get("ResponseMetadata", {}).get("HTTPHeaders", {})
        logging.debug(f"Finding the region of bucket {bucket}: {exc_to_string(ex)}")
        return headers.get("x-amz-bucket-region")
    return response.get("BucketRegion") or (
        response.get("ResponseMetadata", {}).get("HTTPHeaders", {}).get("x-amz-bucket-region")
    )


def _prompt_secret(what: str) -> str:
    # pylint: disable=import-outside-toplevel
    from .creds_cmdline import password_prompt

    return password_prompt(what=what, hidden=True).decode("utf-8").strip()


def _prompt_text(prompt: str) -> str:
    while True:
        a = input(f"{prompt}: ").strip()
        if a:
            return a
        print("Please enter a value.")


def prompt_for_azure_sas() -> tuple[Optional[str], Optional[str], str]:
    """Returns (storage account, container, SAS), the first two None if the
    user pasted the SAS token alone."""
    print('Paste the container\'s "Blob SAS URL" (preferred: it includes the storage')
    print('account and container) or its "Blob SAS token", from the container\'s')
    print('"Shared access tokens" page in the Azure portal (the input is hidden).')
    return parse_azure_sas(_prompt_secret("the Blob SAS URL or token"))


def get_credential(
    *,
    provider: Optional[str],
    file_path: Optional[str],
    azure_account: Optional[str] = None,
) -> ExistingCredential:
    """The credential from file_path, or asked. provider, if given, is the
    provider it must be for (else it is asked when there is no file).
    azure_account, if given, is used when a pasted Azure SAS token alone
    does not name its storage account."""
    if file_path is not None:
        credential = read_credential_file(file_path)
        if provider is not None and credential.provider != provider:
            raise InvalidCommandLineArgument(
                f"The credential file is for {credential.provider}, not {provider}: "
                f"{file_path}"
            )
        print(
            f"Read the {CLOUD_PROVIDER_DISPLAY_NAMES[credential.provider]} credential "
            f"from {file_path}"
        )
        return credential
    provider = provider or prompt_for_provider()
    if provider == CLOUD_PROVIDER_GCS:
        # Google gives the credential as a file.
        path = _prompt_text("Path to the service account key .json file Google downloaded")
        return read_credential_file(path)
    if provider == CLOUD_PROVIDER_AWS:
        return ExistingCredential(
            provider=provider,
            key=_prompt_secret("the access key ID"),
            secret=_prompt_secret("the secret access key"),
        )
    account, container, sas = prompt_for_azure_sas()
    return ExistingCredential(
        provider=provider,
        container=container,
        key=account or azure_account or _prompt_text("Storage account name"),
        secret=sas,
    )


def check_until_works(
    result: CloudSetupResult, check_func: Callable[[CloudSetupResult], None]
) -> str:
    """CHECK_WORKED once the credential lists the bucket, CHECK_NOT_FOUND if
    the bucket does not exist, CHECK_SAS_REFUSED if Azure refused the SAS
    itself, or CHECK_STOPPED if the user gives up. New credentials can take a
    minute to work, so the user may retry other failures."""
    while True:
        print(f"Checking the credential can list '{result.container}'...")
        try:
            check_func(result)
            print("The credential works.")
            return CHECK_WORKED
        except Exception as ex:  # pylint: disable=broad-except
            logging.debug(f"Credential check failed: {exc_to_string(ex)}")
            if is_not_found_error(ex):
                return CHECK_NOT_FOUND
            if is_azure_sas_refused_error(ex):
                return CHECK_SAS_REFUSED
            print(f"The credential did not work: {_short_error_text(ex)}")
            print("A credential created a moment ago can take a minute to work.")
            a = input("Try again? [Y/n] ").strip().lower()
            if a not in ("", "y", "yes"):
                return CHECK_STOPPED


def offer_to_delete_file(file_path: Optional[str]):
    """Offer to delete the file a credential was read from, once atbu has
    saved the credential."""
    if file_path is None or not os.path.isfile(file_path):
        return
    print()
    print(f"The credential is now saved by {PRODUCT_NAME} (secret in your OS keyring). The")
    print(f"file still holds it in plain text: {file_path}")
    print(f"Deleting it is recommended, unless you need it elsewhere. (A deleted file may")
    print(f"still be recoverable from the disk, and a synced folder may keep a copy.)")
    a = input("Delete the file now? [y/N] ").strip().lower()
    if a not in ("y", "yes"):
        print("Kept.")
        return
    os.remove(file_path)
    print("Deleted.")


class ExistingCredentialSetup:
    """The steps of 'atbu cloud add'. check_func and find_region_func are
    replaced by tests."""

    def __init__(
        self,
        *,
        storage_def_name: str,
        save_storage_def_func: Callable[[str, CloudSetupResult], None],
        provider: Optional[str] = None,
        file_path: Optional[str] = None,
        check_func: Callable[[CloudSetupResult], None] = check_credential,
        find_region_func: Callable[[str, str, str], Optional[str]] = find_aws_bucket_region,
    ):
        self.storage_def_name = storage_def_name
        self.save_storage_def_func = save_storage_def_func
        self.provider = provider
        self.file_path = file_path
        self.check_func = check_func
        self.find_region_func = find_region_func

    def _get_credential(self) -> ExistingCredential:
        credential = get_credential(provider=self.provider, file_path=self.file_path)
        # Google's key is always a file, also when its path was asked.
        self.file_path = credential.file_path
        return credential

    def _complete(self, credential: ExistingCredential):
        """Ask for what the credential does not include."""
        title = "Bucket" if credential.provider != CLOUD_PROVIDER_AZURE else "Container"
        if not credential.container:
            credential.container = _prompt_text(f"{title} name")
        if credential.provider == CLOUD_PROVIDER_AWS and not credential.region:
            credential.region = self.find_region_func(
                credential.key, credential.secret, credential.container
            )
            if credential.region:
                print(f"Bucket {credential.container} is in region {credential.region}.")
            else:
                credential.region = _prompt_text(f"Region of bucket {credential.container}")
        if credential.provider == CLOUD_PROVIDER_AWS:
            # pylint: disable=import-outside-toplevel
            from .cloud_setup_aws import is_region_supported_by_backups

            if not is_region_supported_by_backups(credential.region):
                raise InvalidCommandLineArgument(
                    f"Region {credential.region} is not supported by {PRODUCT_NAME} S3 backups yet."
                )

    def _check(self, result: CloudSetupResult) -> str:
        return check_until_works(result, self.check_func)

    def _ask_name_again(self, credential: ExistingCredential, outcome: str) -> bool:
        """After the bucket was not found, or Azure refused the SAS for it:
        True if the user gave another name."""
        title = "Bucket" if credential.provider != CLOUD_PROVIDER_AZURE else "Container"
        if outcome == CHECK_SAS_REFUSED:
            print(f"The SAS did not work for container '{credential.container}'. A container SAS")
            print(f"works only for the container it was made for; also check it has not expired,")
            print(f"and that the storage account key that signed it was not rotated.")
        else:
            where = ""
            if credential.provider == CLOUD_PROVIDER_AZURE:
                where = f" in storage account '{credential.key}'"
            print(f"{title} '{credential.container}' was not found{where}.")
            print(f"Check the name, or create the {title.lower()} in the provider's site first.")
        name = input(f"{title} name (or Enter to stop): ").strip()
        if not name:
            return False
        credential.container = name
        if credential.provider == CLOUD_PROVIDER_AWS:
            # Another bucket can be in another region.
            credential.region = None
        return True

    def _offer_to_delete_file(self):
        offer_to_delete_file(self.file_path)

    def run(self) -> bool:
        """Returns True if the storage definition was saved."""
        credential = self._get_credential()
        self._complete(credential)
        if credential.provider == CLOUD_PROVIDER_AZURE:
            warning = azure_sas_warning(credential.secret)
            if warning:
                print(warning)
        while True:
            result = credential_to_setup_result(credential)
            outcome = self._check(result)
            if outcome == CHECK_WORKED:
                break
            if outcome == CHECK_STOPPED or not self._ask_name_again(credential, outcome):
                print("Nothing was saved.")
                return False
            self._complete(credential)
        self.save_storage_def_func(self.storage_def_name, result)
        self._offer_to_delete_file()
        return True


def _short_error_text(ex: Exception) -> str:
    """AWS's or Google's own error text when there is one, else the exception."""
    response = getattr(ex, "response", None)
    if isinstance(response, dict) and "Error" in response:
        error = response["Error"]
        return f"{error.get('Code')}: {error.get('Message')}"
    text = str(ex).strip() or type(ex).__name__
    return text.splitlines()[0][:300]
