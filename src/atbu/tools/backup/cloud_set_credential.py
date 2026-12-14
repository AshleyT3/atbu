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
r"""'atbu cloud set-credential': replace a cloud backup destination's
credential (e.g., after rotating a key, or when an Azure SAS expires).

The new credential is read as 'atbu cloud add' reads one (a file, or hidden
prompts), must be for the same bucket (or container), and is checked before
anything is saved. Only the credential changes: the key (e.g., an AWS access
key ID) and the secret. The backup encryption key and everything else stay.
"""

from typing import Callable, Optional

from atbu.common.exception import InvalidCommandLineArgument

from .constants import *
from .cloud_setup import CLOUD_PROVIDER_DISPLAY_NAMES, CloudSetupResult
from .cloud_setup_existing import (
    CHECK_NOT_FOUND,
    CHECK_SAS_REFUSED,
    CHECK_WORKED,
    ExistingCredential,
    _prompt_secret,
    azure_sas_warning,
    check_credential,
    check_until_works,
    get_credential,
    offer_to_delete_file,
)
from .credentials import CredentialByteArray

# Driver values kept from the storage definition when checking the new
# credential (the key and secret are the new ones).
_KEPT_DRIVER_VALUE_NAMES = (
    CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT,
)


def read_storage_def(storage_def_name: str) -> tuple[str, dict]:
    """The storage definition's name and its configuration (secrets are not
    read)."""
    # pylint: disable=import-outside-toplevel
    from .config import AtbuConfig, parse_storage_def_specifier

    parsed_name = parse_storage_def_specifier(storage_location=storage_def_name)
    if parsed_name is not None:
        storage_def_name = parsed_name
    storage_atbu_cfg, _, _ = AtbuConfig.access_cloud_storage_config(
        storage_def_name=storage_def_name,
        must_exist=False,
        create_if_not_exist=False,
    )
    if storage_atbu_cfg is None:
        raise InvalidCommandLineArgument(
            f"The storage definition '{storage_def_name}' was not found."
        )
    return storage_def_name, storage_atbu_cfg.get_storage_def_dict(
        storage_def_name=storage_def_name,
        must_exist=True,
    )


def provider_of_storage_def(storage_def_dict: dict) -> Optional[str]:
    """The cloud provider (CLOUD_PROVIDER_*) of a storage definition, or None
    for another cloud (e.g., a libcloud provider other than S3)."""
    interface = storage_def_dict.get(CONFIG_VALUE_NAME_INTERFACE_TYPE)
    if interface == CONFIG_INTERFACE_TYPE_AZURE:
        return CLOUD_PROVIDER_AZURE
    if interface == CONFIG_INTERFACE_TYPE_GOOGLE:
        return CLOUD_PROVIDER_GCS
    if (
        interface == CONFIG_INTERFACE_TYPE_LIBCLOUD
        and storage_def_dict.get(CONFIG_VALUE_NAME_PROVIDER) == "s3"
    ):
        return CLOUD_PROVIDER_AWS
    return None


def mask_key(key: str) -> str:
    """An access key ID shown with only its first and last 4 characters."""
    if len(key) <= 8:
        return "..."
    return f"{key[:4]}...{key[-4:]}"


def replace_credential(storage_def_name: str, key: Optional[str], secret: str):
    # pylint: disable=import-outside-toplevel
    from .creds_cmdline import replace_storage_credential

    replace_storage_credential(
        storage_def_name=storage_def_name,
        secret=CredentialByteArray.create_from_string(secret),
        key=key,
    )


class CredentialReplacement:
    """The steps of 'atbu cloud set-credential'. read_storage_def_func,
    check_func and replace_func are replaced by tests."""

    def __init__(
        self,
        *,
        storage_def_name: str,
        file_path: Optional[str] = None,
        read_storage_def_func: Callable[[str], tuple[str, dict]] = read_storage_def,
        check_func: Callable[[CloudSetupResult], None] = check_credential,
        replace_func: Callable[[str, Optional[str], str], None] = replace_credential,
    ):
        self.storage_def_name = storage_def_name
        self.file_path = file_path
        self.read_storage_def_func = read_storage_def_func
        self.check_func = check_func
        self.replace_func = replace_func

    def _get_other_credential(self, current_key: Optional[str]) -> ExistingCredential:
        """For a cloud other than AWS, Azure and Google: the key (Enter keeps
        the current one) and the secret, in hidden prompts."""
        if self.file_path is not None:
            raise InvalidCommandLineArgument(
                f"'{self.storage_def_name}' is not an AWS, Azure or Google Cloud destination: "
                f"--file cannot be used. Leave it out to enter the credential."
            )
        print("Enter the new access key, or press Enter to keep the current one.")
        key = _prompt_secret("the access key")
        return ExistingCredential(
            provider="",
            key=key or current_key,
            secret=_prompt_secret("the secret"),
        )

    def _refuse_other_destination(self, credential: ExistingCredential, storage_def: dict):
        """A credential naming another bucket, container, region or storage
        account is for another destination: refused."""
        container = storage_def.get(CONFIG_VALUE_NAME_CONTAINER)
        driver = storage_def.get(CONFIG_SECTION_DRIVER, {})
        if credential.container and credential.container != container:
            raise InvalidCommandLineArgument(
                f"This credential is for '{credential.container}', but "
                f"'{self.storage_def_name}' backs up to '{container}'. A credential for "
                f"another bucket or container is for another destination: use "
                f"'{ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD}' for that."
            )
        region = driver.get(CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION)
        if credential.region and region and credential.region != region:
            raise InvalidCommandLineArgument(
                f"This credential is for region {credential.region}, but "
                f"'{self.storage_def_name}' uses region {region}."
            )
        account = driver.get(CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY)
        if credential.provider == CLOUD_PROVIDER_AZURE and credential.key != account:
            raise InvalidCommandLineArgument(
                f"This SAS is for storage account '{credential.key}', but "
                f"'{self.storage_def_name}' uses storage account '{account}'."
            )

    def _print_revoke_hint(self, provider: Optional[str], old_key: Optional[str], new_key: str):
        print()
        if provider == CLOUD_PROVIDER_AWS:
            if old_key and old_key != new_key:
                print(f"The old access key {mask_key(old_key)} still works until you deactivate")
                print(f"and delete it: in the AWS console, IAM > Users > (its user) >")
                print(f"Security credentials.")
        elif provider == CLOUD_PROVIDER_GCS:
            if old_key:
                print(f"The old key of service account {old_key} still works until you delete")
                print(f"it: in the Google Cloud console, IAM & Admin > Service Accounts > Keys.")
        elif provider == CLOUD_PROVIDER_AZURE:
            print(f"The old SAS still works until it expires or is revoked. A SAS made from an")
            print(f"access policy is revoked by deleting the policy (which also revokes any new")
            print(f"SAS made from it); a SAS signed by a storage account key, by rotating that")
            print(f"key (which also revokes every other SAS it signed).")
        else:
            print(f"The old credential still works until you revoke it in your cloud")
            print(f"provider's site.")

    def run(self) -> bool:
        """Returns True if the credential was replaced."""
        storage_def_name, storage_def = self.read_storage_def_func(self.storage_def_name)
        self.storage_def_name = storage_def_name
        if CONFIG_SECTION_DRIVER not in storage_def:
            raise InvalidCommandLineArgument(
                f"'{storage_def_name}' is not a cloud destination. For a local destination, "
                f"use '{ATBU_PROGRAM_NAME} creds set-password'."
            )
        driver = storage_def[CONFIG_SECTION_DRIVER]
        old_key = driver.get(CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY)
        container = storage_def.get(CONFIG_VALUE_NAME_CONTAINER)
        provider = provider_of_storage_def(storage_def)
        name = CLOUD_PROVIDER_DISPLAY_NAMES.get(provider, "cloud")
        print(f"Replacing the credential of '{storage_def_name}' ({name}, '{container}').")

        if provider is None:
            credential = self._get_other_credential(old_key)
        else:
            credential = get_credential(
                provider=provider,
                file_path=self.file_path,
                azure_account=old_key if provider == CLOUD_PROVIDER_AZURE else None,
            )
        self._refuse_other_destination(credential, storage_def)
        if provider == CLOUD_PROVIDER_AZURE:
            warning = azure_sas_warning(credential.secret)
            if warning:
                print(warning)

        result = CloudSetupResult(
            interface=storage_def.get(CONFIG_VALUE_NAME_INTERFACE_TYPE),
            provider=storage_def.get(CONFIG_VALUE_NAME_PROVIDER),
            container=container,
            storage_key=credential.key,
            storage_secret=credential.secret,
            other_driver_kv_pairs={
                k: driver[k] for k in _KEPT_DRIVER_VALUE_NAMES if k in driver
            },
        )
        outcome = check_until_works(result, self.check_func)
        if outcome != CHECK_WORKED:
            if outcome == CHECK_NOT_FOUND:
                print(f"'{container}' was not found with this credential: it may be for")
                print(f"another account.")
            elif outcome == CHECK_SAS_REFUSED:
                print(f"Azure refused the SAS for container '{container}': check it was made")
                print(f"for that container, has not expired, and that the storage account key")
                print(f"that signed it was not rotated.")
            print("Nothing was changed.")
            return False

        self.replace_func(storage_def_name, credential.key, credential.secret)
        print(f"The credential of '{storage_def_name}' was replaced. Backups now use the new one.")
        self._print_revoke_hint(provider, old_key, credential.key)
        offer_to_delete_file(credential.file_path)
        return True
