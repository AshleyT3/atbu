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
r"""Azure part of 'atbu cloud setup'.

The user signs in once (the Windows account picker on Windows, else the
browser). Using that sign-in, setup picks or creates a resource group, a
storage account and a container, then adds a stored access policy to the
container and creates a container SAS (shared access signature) for it. The
SAS can read, create and list only: it cannot overwrite or delete. Only the
SAS is saved (in the OS keyring, by the storage definition); the sign-in and
the storage account key are not kept.

AzureApi holds the Azure SDK calls. AzureCloudSetupProvider holds the logic
and uses AzureApi only through its methods, so tests can use a fake.

No method here deletes or overwrites anything.
"""

import datetime
import logging
import re
import secrets
import string
import sys
import time
from dataclasses import dataclass
from typing import Optional

from atbu.common.exception import InvalidCommandLineArgument

from .constants import *
from .cloud_setup import (
    CloudSetupProvider,
    CloudSetupResult,
    SetupAnswer,
    SetupChoice,
    SetupChoiceItem,
)

AZURE_MANAGEMENT_SCOPE = "https://management.azure.com/.default"
AZURE_STORAGE_PROVIDER_NAMESPACE = "Microsoft.Storage"
AZURE_PROVIDER_REGISTRATION_TIMEOUT_SECONDS = 300

# Read, create, list. No write (overwrite) and no delete.
AZURE_SAS_POLICY_PERMISSIONS = "rcl"
AZURE_SAS_POLICY_PERMISSIONS_DESCRIPTION = (
    "read, create and list only (no overwrite, no delete)"
)
AZURE_SAS_POLICY_DEFAULT_YEARS = 5
# Azure allows at most 5 stored access policies per container.
AZURE_MAX_CONTAINER_POLICIES = 5
AZURE_MAX_POLICY_ID_LENGTH = 64

# New resource groups, storage accounts and access policies get the *_CURRENT
# names. Those made before the rename to OakChet Backup have the older names:
# an existing rg-atbu-backups stays the default resource group, and existing
# atbu storage accounts are still offered first.
AZURE_DEFAULT_RESOURCE_GROUP_NAME = "rg-atbu-backups"
AZURE_DEFAULT_RESOURCE_GROUP_NAME_CURRENT = "rg-oakchet-backups"
AZURE_STORAGE_ACCOUNT_NAME_PREFIX = "atbu"
AZURE_STORAGE_ACCOUNT_NAME_PREFIX_CURRENT = "oakchet"
AZURE_STORAGE_ACCOUNT_NAME_PREFIXES = (
    AZURE_STORAGE_ACCOUNT_NAME_PREFIX_CURRENT,
    AZURE_STORAGE_ACCOUNT_NAME_PREFIX,
)
AZURE_POLICY_ID_PREFIX_CURRENT = "oakchet"
AZURE_STORAGE_ACCOUNT_NAME_RANDOM_LENGTH = 12
AZURE_STORAGE_ACCOUNT_SETTINGS_DESCRIPTION = (
    "Standard LRS, Hot, HTTPS only, TLS 1.2 minimum, no public access"
)

# Suggested location by the PC's UTC offset (hours). Only a suggestion: the
# user confirms or picks another. Used only if the subscription offers it.
AZURE_LOCATION_BY_UTC_OFFSET = {
    -10: "westus2",
    -9: "westus2",
    -8: "westus2",
    -7: "westus3",
    -6: "centralus",
    -5: "eastus",
    -4: "eastus",
    -3: "brazilsouth",
    0: "uksouth",
    1: "westeurope",
    2: "northeurope",
    3: "uaenorth",
    5: "centralindia",
    6: "centralindia",
    7: "southeastasia",
    8: "southeastasia",
    9: "japaneast",
    10: "australiaeast",
    11: "australiaeast",
    12: "newzealandnorth",
}


def validate_resource_group_name(name: str) -> Optional[str]:
    if (
        not 1 <= len(name) <= 90
        or not re.fullmatch(r"[-\w.()]+", name)
        or name.endswith(".")
    ):
        return (
            f"Invalid resource group name: {name}\n"
            f"Use 1-90 letters, digits, '-', '_', '.', '(', ')'; it cannot end with '.'."
        )
    return None


def validate_storage_account_name(name: str) -> Optional[str]:
    if not re.fullmatch(r"[a-z0-9]{3,24}", name):
        return (
            f"Invalid storage account name: {name}\n"
            f"Use 3-24 lowercase letters and digits."
        )
    return None


def validate_container_name(name: str) -> Optional[str]:
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", name)
        or "--" in name
    ):
        return (
            f"Invalid container name: {name}\n"
            f"Use 3-63 lowercase letters, digits and single hyphens; "
            f"start and end with a letter or digit."
        )
    return None


def container_name_from_storage_def_name(storage_def_name: str) -> str:
    name = re.sub(r"[^a-z0-9-]", "-", storage_def_name.lower())
    name = re.sub(r"-{2,}", "-", name).strip("-")
    if len(name) < 3:
        name = f"backup-{name}".strip("-")
    return name[:63].strip("-")


def default_resource_group_name(existing_names: list[str]) -> str:
    """rg-atbu-backups if it exists (made before the rename), otherwise the
    current default name."""
    if AZURE_DEFAULT_RESOURCE_GROUP_NAME in existing_names:
        return AZURE_DEFAULT_RESOURCE_GROUP_NAME
    return AZURE_DEFAULT_RESOURCE_GROUP_NAME_CURRENT


def policy_id_from_storage_def_name(storage_def_name: str) -> str:
    return f"{AZURE_POLICY_ID_PREFIX_CURRENT}-{storage_def_name}"[:AZURE_MAX_POLICY_ID_LENGTH]


def suggest_location(location_names: list[str], utc_offset_seconds: int) -> Optional[str]:
    hours = round(utc_offset_seconds / 3600)
    suggested = AZURE_LOCATION_BY_UTC_OFFSET.get(hours)
    if suggested in location_names:
        return suggested
    return location_names[0] if location_names else None


@dataclass
class AzureSubscription:
    subscription_id: str
    display_name: str
    tenant_id: str
    tenant_name: str


@dataclass
class AzureResourceGroup:
    name: str
    location: str


@dataclass
class AzureLocation:
    name: str
    display_name: str


@dataclass
class AzureStorageAccount:
    name: str
    location: str
    allow_shared_key_access: Optional[bool]


class _TenantCredential:
    """Passes a fixed tenant_id to the wrapped credential's get_token, so
    clients that do not name a tenant get a token for this tenant. With
    additionally_allowed_tenants=["*"] on the wrapped credential, the token
    comes without another sign-in."""

    def __init__(self, credential, tenant_id: str):
        self.credential = credential
        self.tenant_id = tenant_id

    def get_token(self, *scopes, **kwargs):
        kwargs["tenant_id"] = self.tenant_id
        return self.credential.get_token(*scopes, **kwargs)


class AzureApi:
    """The Azure SDK calls used by setup. Create, read and list only."""

    def __init__(self):
        # The SDK logs each HTTP request and response at INFO, which would be
        # console output. Log them at DEBUG instead (i.e., to a --loglevel
        # DEBUG log file), as storage_interface/azure.py does.
        self._sdk_kwargs = {"http_logging_level": logging.DEBUG}
        self._credential = None
        self._tenant_credential = None
        self._subscription_id = None
        self._resource_client = None
        self._storage_client = None

    def sign_in(self) -> str:
        # azure-identity logs each token request and tenant switch at INFO,
        # which would be console output. Show only its warnings and errors.
        logging.getLogger("azure.identity").setLevel(logging.WARNING)
        # pylint: disable=import-outside-toplevel
        if sys.platform == "win32":
            import ctypes
            from azure.identity.broker import InteractiveBrowserBrokerCredential

            # The Windows account picker. use_default_broker_account=False:
            # never sign in silently with the Windows account; the user always
            # chooses. enable_msa_passthrough: needed for personal Microsoft
            # accounts with the default app ID.
            self._credential = InteractiveBrowserBrokerCredential(
                parent_window_handle=ctypes.windll.user32.GetForegroundWindow(),
                additionally_allowed_tenants=["*"],
                use_default_broker_account=False,
                enable_msa_passthrough=True,
                **self._sdk_kwargs,
            )
        else:
            from azure.identity import InteractiveBrowserCredential

            self._credential = InteractiveBrowserCredential(
                additionally_allowed_tenants=["*"],
                **self._sdk_kwargs,
            )
        record = self._credential.authenticate(scopes=[AZURE_MANAGEMENT_SCOPE])
        return record.username

    def list_subscriptions(self) -> list[AzureSubscription]:
        # pylint: disable=import-outside-toplevel
        from azure.mgmt.resource.subscriptions import SubscriptionClient

        tenants = list(SubscriptionClient(self._credential, **self._sdk_kwargs).tenants.list())
        result: list[AzureSubscription] = []
        for t in tenants:
            tenant_name = t.display_name or t.tenant_id
            try:
                client = SubscriptionClient(
                    _TenantCredential(self._credential, t.tenant_id), **self._sdk_kwargs
                )
                for s in client.subscriptions.list():
                    result.append(
                        AzureSubscription(
                            subscription_id=s.subscription_id,
                            display_name=s.display_name,
                            tenant_id=t.tenant_id,
                            tenant_name=tenant_name,
                        )
                    )
            except Exception as ex:  # pylint: disable=broad-except
                logging.warning(
                    f"Could not list the subscriptions of the directory '{tenant_name}', "
                    f"skipping it: {ex}"
                )
        return result

    def select_subscription(self, subscription: AzureSubscription):
        # pylint: disable=import-outside-toplevel
        from azure.mgmt.resource.resources import ResourceManagementClient
        from azure.mgmt.storage import StorageManagementClient

        self._tenant_credential = _TenantCredential(self._credential, subscription.tenant_id)
        self._subscription_id = subscription.subscription_id
        self._resource_client = ResourceManagementClient(
            self._tenant_credential, self._subscription_id, **self._sdk_kwargs
        )
        self._storage_client = StorageManagementClient(
            self._tenant_credential, self._subscription_id, **self._sdk_kwargs
        )

    def list_resource_groups(self) -> list[AzureResourceGroup]:
        return [
            AzureResourceGroup(name=rg.name, location=rg.location)
            for rg in self._resource_client.resource_groups.list()
        ]

    def list_locations(self) -> list[AzureLocation]:
        """Physical, recommended locations only."""
        # pylint: disable=import-outside-toplevel
        from azure.mgmt.resource.subscriptions import SubscriptionClient

        client = SubscriptionClient(self._tenant_credential, **self._sdk_kwargs)
        result: list[AzureLocation] = []
        for loc in client.subscriptions.list_locations(self._subscription_id):
            md = loc.metadata
            if md is None:
                continue
            if str(md.region_type).lower().endswith("physical") and str(
                md.region_category
            ).lower().endswith("recommended"):
                result.append(AzureLocation(name=loc.name, display_name=loc.display_name))
        return sorted(result, key=lambda l: l.display_name)

    def create_resource_group(self, name: str, location: str):
        if self._resource_client.resource_groups.check_existence(name):
            raise InvalidCommandLineArgument(f"The resource group already exists: {name}")
        self._resource_client.resource_groups.create_or_update(name, {"location": location})

    def is_storage_provider_registered(self) -> bool:
        provider = self._resource_client.providers.get(AZURE_STORAGE_PROVIDER_NAMESPACE)
        return provider.registration_state == "Registered"

    def register_storage_provider(self):
        self._resource_client.providers.register(AZURE_STORAGE_PROVIDER_NAMESPACE)
        deadline = time.monotonic() + AZURE_PROVIDER_REGISTRATION_TIMEOUT_SECONDS
        while not self.is_storage_provider_registered():
            if time.monotonic() > deadline:
                raise InvalidCommandLineArgument(
                    f"Timed out waiting for the subscription to be registered for "
                    f"{AZURE_STORAGE_PROVIDER_NAMESPACE}. Try again in a few minutes."
                )
            print(f"Waiting for the registration to complete...")
            time.sleep(5)

    def list_storage_accounts(self, resource_group: str) -> list[AzureStorageAccount]:
        return [
            AzureStorageAccount(
                name=a.name,
                location=a.location,
                allow_shared_key_access=getattr(a, "allow_shared_key_access", None),
            )
            for a in self._storage_client.storage_accounts.list_by_resource_group(
                resource_group
            )
        ]

    def check_storage_account_name(self, name: str) -> tuple[bool, str]:
        """Returns (available, reason). Names are unique across all of Azure."""
        # pylint: disable=import-outside-toplevel
        from azure.mgmt.storage.models import StorageAccountCheckNameAvailabilityParameters

        check = self._storage_client.storage_accounts.check_name_availability(
            StorageAccountCheckNameAvailabilityParameters(name=name)
        )
        return bool(check.name_available), str(check.reason or "")

    def create_storage_account(self, resource_group: str, name: str, location: str):
        # pylint: disable=import-outside-toplevel
        from azure.mgmt.storage.models import (
            Sku,
            StorageAccountCreateParameters,
            StorageAccountPropertiesCreateParameters,
        )

        params = StorageAccountCreateParameters(
            sku=Sku(name="Standard_LRS"),
            kind="StorageV2",
            location=location,
            properties=StorageAccountPropertiesCreateParameters(
                access_tier="Hot",
                enable_https_traffic_only=True,
                minimum_tls_version="TLS1_2",
                allow_blob_public_access=False,
                # The account key signs the SAS, so account keys must be allowed.
                allow_shared_key_access=True,
            ),
        )
        self._storage_client.storage_accounts.begin_create(resource_group, name, params).result()

    def list_containers(self, resource_group: str, account_name: str) -> list[str]:
        return [
            c.name
            for c in self._storage_client.blob_containers.list(resource_group, account_name)
        ]

    def create_container(self, resource_group: str, account_name: str, container_name: str):
        # pylint: disable=import-outside-toplevel
        from azure.core.exceptions import ResourceNotFoundError
        from azure.mgmt.storage.models import BlobContainer, ContainerProperties

        try:
            self._storage_client.blob_containers.get(resource_group, account_name, container_name)
            raise InvalidCommandLineArgument(f"The container already exists: {container_name}")
        except ResourceNotFoundError:
            pass
        self._storage_client.blob_containers.create(
            resource_group,
            account_name,
            container_name,
            BlobContainer(container_properties=ContainerProperties(public_access="None")),
        )

    def get_account_key(self, resource_group: str, account_name: str) -> str:
        """Read the storage account key, used only to sign the SAS. Not stored."""
        keys = self._storage_client.storage_accounts.list_keys(resource_group, account_name)
        return keys.keys_property[0].value

    def _get_container_client(self, account_name: str, container_name: str, account_key: str):
        # pylint: disable=import-outside-toplevel
        from azure.storage.blob import ContainerClient

        return ContainerClient(
            f"https://{account_name}.blob.core.windows.net",
            container_name,
            credential=account_key,
            **self._sdk_kwargs,
        )

    def get_container_policies(
        self, account_name: str, container_name: str, account_key: str
    ) -> tuple[dict, Optional[str]]:
        """Returns ({policy id: AccessPolicy}, public access level)."""
        acl = self._get_container_client(
            account_name, container_name, account_key
        ).get_container_access_policy()
        policies = {si.id: si.access_policy for si in acl["signed_identifiers"]}
        return policies, acl.get("public_access")

    def set_container_policies(
        self,
        account_name: str,
        container_name: str,
        account_key: str,
        policies: dict,
        public_access: Optional[str],
    ):
        """Set the container's stored access policies. Azure replaces the whole
        list, so policies must include the existing ones. public_access is
        passed back unchanged (Azure resets it if omitted)."""
        self._get_container_client(
            account_name, container_name, account_key
        ).set_container_access_policy(signed_identifiers=policies, public_access=public_access)

    def new_access_policy(self, permission: str, expiry: datetime.datetime):
        # pylint: disable=import-outside-toplevel
        from azure.storage.blob import AccessPolicy

        return AccessPolicy(permission=permission, expiry=expiry)

    def generate_container_sas(
        self, account_name: str, container_name: str, account_key: str, policy_id: str
    ) -> str:
        """A SAS whose permissions and expiry come from the stored policy."""
        # pylint: disable=import-outside-toplevel
        from azure.storage.blob import generate_container_sas

        return generate_container_sas(
            account_name, container_name, account_key=account_key, policy_id=policy_id
        )


class AzureCloudSetupProvider(CloudSetupProvider):
    def __init__(
        self,
        storage_def_name: str,
        credential_years: int = AZURE_SAS_POLICY_DEFAULT_YEARS,
        api: AzureApi = None,
        utc_offset_seconds: int = None,
    ):
        if credential_years is None:
            credential_years = AZURE_SAS_POLICY_DEFAULT_YEARS
        if credential_years < 1:
            raise InvalidCommandLineArgument(
                f"The credential lifetime must be at least 1 year: {credential_years}"
            )
        self.storage_def_name = storage_def_name
        self.credential_years = credential_years
        self.api = api if api is not None else AzureApi()
        if utc_offset_seconds is None:
            utc_offset_seconds = time.localtime().tm_gmtoff
        self.utc_offset_seconds = utc_offset_seconds
        self.policy_id = policy_id_from_storage_def_name(storage_def_name)

        self._subscriptions: list[AzureSubscription] = None
        self._resource_groups: list[AzureResourceGroup] = None
        self._locations: list[AzureLocation] = None
        self._storage_accounts: list[AzureStorageAccount] = None

        self.subscription: AzureSubscription = None
        self.resource_group: str = None
        self.is_new_resource_group = False
        self.location: str = None
        self.storage_account: str = None
        self.is_new_storage_account = False
        self.container: str = None
        self.is_new_container = False
        self.is_storage_provider_registered = True
        self.policy_expiry: datetime.datetime = None

    @property
    def display_name(self) -> str:
        return "Azure"

    def sign_in(self) -> str:
        return self.api.sign_in()

    def _location_display_name(self, name: str) -> str:
        for loc in self._locations or []:
            if loc.name == name:
                return loc.display_name
        return name

    def _generate_storage_account_name(self) -> str:
        alphabet = string.ascii_lowercase + string.digits
        for _ in range(20):
            name = AZURE_STORAGE_ACCOUNT_NAME_PREFIX_CURRENT + "".join(
                secrets.choice(alphabet) for _ in range(AZURE_STORAGE_ACCOUNT_NAME_RANDOM_LENGTH)
            )
            available, _ = self.api.check_storage_account_name(name)
            if available:
                return name
        raise InvalidCommandLineArgument("Could not find an available storage account name.")

    def _validate_new_storage_account_name(self, name: str) -> Optional[str]:
        error_message = validate_storage_account_name(name)
        if error_message is not None:
            return error_message
        available, reason = self.api.check_storage_account_name(name)
        if not available:
            return (
                f"The storage account name is not available ({reason}): {name}\n"
                f"Names are unique across all of Azure. Choose another."
            )
        return None

    def next_choice(self) -> Optional[SetupChoice]:
        if self.subscription is None:
            if self._subscriptions is None:
                self._subscriptions = self.api.list_subscriptions()
            return SetupChoice(
                key="subscription",
                title="Subscription",
                items=[
                    SetupChoiceItem(
                        value=s.subscription_id,
                        description=f"{s.display_name} (directory: {s.tenant_name})",
                    )
                    for s in self._subscriptions
                ],
                default_value=(
                    self._subscriptions[0].subscription_id if self._subscriptions else None
                ),
            )

        if self.resource_group is None:
            if self._resource_groups is None:
                self._resource_groups = self.api.list_resource_groups()
            return SetupChoice(
                key="resource_group",
                title="Resource group",
                items=[
                    SetupChoiceItem(value=rg.name, description=f"{rg.name} ({rg.location})")
                    for rg in self._resource_groups
                ],
                default_value=default_resource_group_name(
                    [rg.name for rg in self._resource_groups]
                ),
                allow_new=True,
                validate_new=validate_resource_group_name,
            )

        if self.location is None:
            if self._locations is None:
                self._locations = self.api.list_locations()
            location_names = [loc.name for loc in self._locations]
            return SetupChoice(
                key="location",
                title=f"Location for the new resource group '{self.resource_group}'",
                items=[
                    SetupChoiceItem(value=loc.name, description=f"{loc.display_name} ({loc.name})")
                    for loc in self._locations
                ],
                default_value=suggest_location(location_names, self.utc_offset_seconds),
            )

        if self.storage_account is None:
            if self._storage_accounts is None:
                self._storage_accounts = (
                    [] if self.is_new_resource_group
                    else self.api.list_storage_accounts(self.resource_group)
                )
            existing_names = [a.name for a in self._storage_accounts]
            default_value = next(
                (n for n in existing_names if n.startswith(AZURE_STORAGE_ACCOUNT_NAME_PREFIXES)),
                None,
            )
            if default_value is None:
                default_value = self._generate_storage_account_name()
            return SetupChoice(
                key="storage_account",
                title="Storage account",
                items=[
                    SetupChoiceItem(value=a.name, description=f"{a.name} ({a.location})")
                    for a in self._storage_accounts
                ],
                default_value=default_value,
                allow_new=True,
                new_name_hint="Names: 3-24 lowercase letters and digits, unique across Azure.",
                validate_new=self._validate_new_storage_account_name,
            )

        if self.container is None:
            existing_names = (
                [] if self.is_new_storage_account
                else self.api.list_containers(self.resource_group, self.storage_account)
            )
            return SetupChoice(
                key="container",
                title="Container",
                items=[SetupChoiceItem(value=n, description=n) for n in existing_names],
                default_value=container_name_from_storage_def_name(self.storage_def_name),
                allow_new=True,
                new_name_hint="Names: 3-63 lowercase letters, digits and hyphens.",
                validate_new=validate_container_name,
            )

        return None

    def set_answer(self, choice: SetupChoice, answer: SetupAnswer):
        if choice.key == "subscription":
            self.subscription = next(
                s for s in self._subscriptions if s.subscription_id == answer.value
            )
            self.api.select_subscription(self.subscription)
        elif choice.key == "resource_group":
            self.resource_group = answer.value
            self.is_new_resource_group = answer.is_new
            if not answer.is_new:
                # An existing group keeps its own location.
                self.location = next(
                    rg.location for rg in self._resource_groups if rg.name == answer.value
                )
        elif choice.key == "location":
            self.location = answer.value
        elif choice.key == "storage_account":
            self.storage_account = answer.value
            self.is_new_storage_account = answer.is_new
        elif choice.key == "container":
            self.container = answer.value
            self.is_new_container = answer.is_new
        else:
            raise ValueError(f"Unexpected setup choice: {choice.key}")

    def check_plan(self):
        if not self.is_new_storage_account:
            account = next(a for a in self._storage_accounts if a.name == self.storage_account)
            if account.allow_shared_key_access is False:
                raise InvalidCommandLineArgument(
                    f"The storage account does not allow account keys (shared key access), "
                    f"which setup needs to sign the backup credential (SAS): {self.storage_account}\n"
                    f"Allow shared key access on the account, or choose another account."
                )
        if not self.is_new_container:
            account_key = self.api.get_account_key(self.resource_group, self.storage_account)
            policies, _ = self.api.get_container_policies(
                self.storage_account, self.container, account_key
            )
            if self.policy_id in policies:
                raise InvalidCommandLineArgument(
                    f"The container already has an access policy named '{self.policy_id}'. "
                    f"Setup does not change existing policies. Choose another storage "
                    f"definition name, or another container."
                )
            if len(policies) >= AZURE_MAX_CONTAINER_POLICIES:
                raise InvalidCommandLineArgument(
                    f"The container already has {len(policies)} access policies, the most "
                    f"Azure allows: {self.container}\nChoose another container."
                )
        self.is_storage_provider_registered = (
            not self.is_new_storage_account or self.api.is_storage_provider_registered()
        )
        self.policy_expiry = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
            days=365 * self.credential_years
        )

    def describe_plan(self) -> list[str]:
        lines = [
            f"Use subscription '{self.subscription.display_name}' "
            f"({self.subscription.subscription_id})."
        ]
        location_display = self._location_display_name(self.location)
        if self.is_new_resource_group:
            lines.append(f"Create resource group '{self.resource_group}' in {location_display}.")
        else:
            lines.append(f"Use existing resource group '{self.resource_group}' ({self.location}).")
        if not self.is_storage_provider_registered:
            lines.append(
                f"Register the subscription for Azure Storage "
                f"({AZURE_STORAGE_PROVIDER_NAMESPACE}), a one-time step."
            )
        if self.is_new_storage_account:
            lines.append(
                f"Create storage account '{self.storage_account}' in {location_display}:\n"
                f"{AZURE_STORAGE_ACCOUNT_SETTINGS_DESCRIPTION}."
            )
        else:
            lines.append(f"Use existing storage account '{self.storage_account}'.")
        if self.is_new_container:
            lines.append(f"Create container '{self.container}' (private).")
        else:
            lines.append(f"Use existing container '{self.container}'.")
        lines.append(
            f"Read the storage account key once, to sign the backup credential.\n"
            f"The key is not stored."
        )
        lines.append(
            f"Add access policy '{self.policy_id}' to the container:\n"
            f"{AZURE_SAS_POLICY_PERMISSIONS_DESCRIPTION},\n"
            f"expires {self.policy_expiry.date().isoformat()}. Existing policies are kept."
        )
        lines.append(
            f"Create a SAS (shared access signature) for that policy:\n"
            f"the credential backups will use."
        )
        return lines

    def apply(self) -> CloudSetupResult:
        if not self.is_storage_provider_registered:
            print(f"Registering the subscription for Azure Storage...")
            self.api.register_storage_provider()
        if self.is_new_resource_group:
            print(f"Creating resource group '{self.resource_group}'...")
            self.api.create_resource_group(self.resource_group, self.location)
        if self.is_new_storage_account:
            print(f"Creating storage account '{self.storage_account}' (takes a little while)...")
            self.api.create_storage_account(
                self.resource_group, self.storage_account, self.location
            )
        if self.is_new_container:
            print(f"Creating container '{self.container}'...")
            self.api.create_container(self.resource_group, self.storage_account, self.container)

        print(f"Adding access policy '{self.policy_id}' to the container...")
        account_key = self.api.get_account_key(self.resource_group, self.storage_account)
        policies, public_access = self.api.get_container_policies(
            self.storage_account, self.container, account_key
        )
        if self.policy_id in policies:
            raise InvalidCommandLineArgument(
                f"The container already has an access policy named '{self.policy_id}'. "
                f"Setup does not change existing policies."
            )
        if len(policies) >= AZURE_MAX_CONTAINER_POLICIES:
            raise InvalidCommandLineArgument(
                f"The container already has {len(policies)} access policies, the most "
                f"Azure allows: {self.container}"
            )
        policies[self.policy_id] = self.api.new_access_policy(
            permission=AZURE_SAS_POLICY_PERMISSIONS,
            expiry=self.policy_expiry,
        )
        self.api.set_container_policies(
            self.storage_account, self.container, account_key, policies, public_access
        )
        sas = self.api.generate_container_sas(
            self.storage_account, self.container, account_key, self.policy_id
        )
        print(f"Backup credential created: {AZURE_SAS_POLICY_PERMISSIONS_DESCRIPTION},")
        print(f"expires {self.policy_expiry.date().isoformat()}.")
        print(f"To revoke it, delete the access policy '{self.policy_id}'")
        print(f"of container '{self.container}' in storage account '{self.storage_account}'.")
        return CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_AZURE,
            provider="azure_blobs",
            container=self.container,
            storage_key=self.storage_account,
            storage_secret=sas,
        )
