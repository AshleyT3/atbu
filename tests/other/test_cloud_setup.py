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
r"""'atbu cloud setup' for Azure, with a fake Azure API: no sign-in, no cloud,
no keyring. Checks the questions, the plan, what is created, the access policy
(existing policies kept), and what is passed to save the storage definition.
"""

import datetime
import re

import pytest

from atbu.common.exception import InvalidCommandLineArgument
from oakchet_backup.backup.constants import CONFIG_INTERFACE_TYPE_AZURE
from oakchet_backup.backup.cloud_setup import CloudSetupResult, run_cloud_setup
from oakchet_backup.backup.cloud_setup_azure import (
    AZURE_SAS_POLICY_PERMISSIONS,
    AzureCloudSetupProvider,
    AzureLocation,
    AzureResourceGroup,
    AzureStorageAccount,
    AzureSubscription,
    container_name_from_storage_def_name,
    default_resource_group_name,
    suggest_location,
    validate_container_name,
    validate_storage_account_name,
)

# Test data only.
_STORAGE_DEF_NAME = "test_backup-01"
_SUBSCRIPTION = AzureSubscription(
    subscription_id="00000000-0000-0000-0000-000000000001",
    display_name="test-subscription",
    tenant_id="00000000-0000-0000-0000-0000000000aa",
    tenant_name="test-directory",
)
_LOCATIONS = [
    AzureLocation(name="testregion1", display_name="Test Region 1"),
    AzureLocation(name="westus2", display_name="West US 2"),
]
_PACIFIC_UTC_OFFSET_SECONDS = -8 * 3600
_FAKE_ACCOUNT_KEY = "test-account-key"
_FAKE_SAS = "test-sas-token"


class FakeAzureApi:
    """Records calls. Has no delete or overwrite methods, like AzureApi."""

    def __init__(
        self,
        resource_groups=None,
        storage_accounts=None,
        containers=None,
        container_policies=None,
        taken_account_names=None,
    ):
        self.calls = []
        self.resource_groups = resource_groups or []
        # {resource group: [AzureStorageAccount]}
        self.storage_accounts = storage_accounts or {}
        # {account: [container]}
        self.containers = containers or {}
        # {(account, container): {policy id: policy}}
        self.container_policies = container_policies or {}
        self.taken_account_names = set(taken_account_names or [])
        self.set_policies_args = None

    def sign_in(self):
        self.calls.append("sign_in")
        return "test-user@example.com"

    def list_subscriptions(self):
        return [_SUBSCRIPTION]

    def select_subscription(self, subscription):
        self.calls.append(("select_subscription", subscription.subscription_id))

    def list_resource_groups(self):
        return list(self.resource_groups)

    def list_locations(self):
        return list(_LOCATIONS)

    def create_resource_group(self, name, location):
        self.calls.append(("create_resource_group", name, location))

    def is_storage_provider_registered(self):
        return True

    def register_storage_provider(self):
        self.calls.append("register_storage_provider")

    def list_storage_accounts(self, resource_group):
        return list(self.storage_accounts.get(resource_group, []))

    def check_storage_account_name(self, name):
        if name in self.taken_account_names:
            return False, "AlreadyExists"
        return True, ""

    def create_storage_account(self, resource_group, name, location):
        self.calls.append(("create_storage_account", resource_group, name, location))

    def list_containers(self, resource_group, account_name):
        return list(self.containers.get(account_name, []))

    def create_container(self, resource_group, account_name, container_name):
        self.calls.append(("create_container", resource_group, account_name, container_name))

    def get_account_key(self, resource_group, account_name):
        return _FAKE_ACCOUNT_KEY

    def get_container_policies(self, account_name, container_name, account_key):
        assert account_key == _FAKE_ACCOUNT_KEY
        return dict(self.container_policies.get((account_name, container_name), {})), None

    def set_container_policies(
        self, account_name, container_name, account_key, policies, public_access
    ):
        self.calls.append(("set_container_policies", account_name, container_name))
        self.set_policies_args = (account_name, container_name, dict(policies), public_access)

    def new_access_policy(self, permission, expiry):
        return (permission, expiry)

    def generate_container_sas(self, account_name, container_name, account_key, policy_id):
        self.calls.append(("generate_container_sas", account_name, container_name, policy_id))
        return _FAKE_SAS


def _feed_input(monkeypatch, answers: list[str], sign_in_answer: str = "y"):
    # The first prompt asks to continue to the sign-in.
    answers_iter = iter([sign_in_answer] + answers)

    def _input(prompt=""):
        try:
            return next(answers_iter)
        except StopIteration:
            pytest.fail(f"Unexpected prompt: {prompt}")

    monkeypatch.setattr("builtins.input", _input)


def _run(api, credential_years=None):
    saved = []
    provider = AzureCloudSetupProvider(
        storage_def_name=_STORAGE_DEF_NAME,
        credential_years=credential_years,
        api=api,
        utc_offset_seconds=_PACIFIC_UTC_OFFSET_SECONDS,
    )
    completed = run_cloud_setup(
        provider=provider,
        storage_def_name=_STORAGE_DEF_NAME,
        save_storage_def_func=lambda name, result: saved.append((name, result)),
    )
    return completed, saved, provider


def _creating_calls(api):
    return [c for c in api.calls if isinstance(c, tuple) and c[0].startswith("create_")]


def test_new_resources_created_and_storage_def_saved(monkeypatch, capsys):
    api = FakeAzureApi()
    # Enter accepts each default: new resource group, suggested location, generated
    # account name, container named after the storage definition; then confirm.
    _feed_input(monkeypatch, ["", "", "", "", "y"])

    completed, saved, provider = _run(api)

    assert completed
    output = capsys.readouterr().out
    # The summary fits a terminal of reasonable width.
    assert max(len(line) for line in output.splitlines()) <= 100
    assert "*** SETUP SUCCESS ***" in output
    dest = f"storage-def:{_STORAGE_DEF_NAME}"
    assert f"oakchet-backup backup C:\\MyData {dest} --ih" in output
    assert f"oakchet-backup backup C:\\MyData {dest} --full" in output
    assert f"oakchet-backup restore {dest} C:\\MyData-restored" in output
    assert f"oakchet-backup verify {dest} backup:last files:*" in output
    account_name = provider.storage_account
    assert re.fullmatch(r"oakchet[a-z0-9]{12}", account_name)
    assert _creating_calls(api) == [
        ("create_resource_group", "rg-oakchet-backups", "westus2"),
        ("create_storage_account", "rg-oakchet-backups", account_name, "westus2"),
        ("create_container", "rg-oakchet-backups", account_name, "test-backup-01"),
    ]
    policy_account, policy_container, policies, public_access = api.set_policies_args
    assert (policy_account, policy_container) == (account_name, "test-backup-01")
    assert list(policies) == ["oakchet-test_backup-01"]
    permission, expiry = policies["oakchet-test_backup-01"]
    assert permission == AZURE_SAS_POLICY_PERMISSIONS == "rcl"
    assert expiry.year - datetime.datetime.now(datetime.timezone.utc).year == 5
    assert public_access is None

    assert saved == [
        (
            _STORAGE_DEF_NAME,
            CloudSetupResult(
                interface=CONFIG_INTERFACE_TYPE_AZURE,
                provider="azure_blobs",
                container="test-backup-01",
                storage_key=account_name,
                storage_secret=_FAKE_SAS,
            ),
        )
    ]


def test_existing_resources_used_and_existing_policies_kept(monkeypatch):
    api = FakeAzureApi(
        resource_groups=[AzureResourceGroup(name="rg-test-01", location="testregion1")],
        storage_accounts={
            "rg-test-01": [
                AzureStorageAccount(
                    name="sttest01", location="testregion1", allow_shared_key_access=None
                )
            ]
        },
        containers={"sttest01": ["test-container-01"]},
        container_policies={("sttest01", "test-container-01"): {"test-policy-a": "existing"}},
    )
    # Existing resource group (by name), account (by number), container (by name).
    _feed_input(monkeypatch, ["rg-test-01", "1", "test-container-01", "y"])

    completed, saved, _ = _run(api, credential_years=2)

    assert completed
    assert _creating_calls(api) == []
    _, _, policies, _ = api.set_policies_args
    assert policies["test-policy-a"] == "existing"
    assert set(policies) == {"test-policy-a", "oakchet-test_backup-01"}
    _, expiry = policies["oakchet-test_backup-01"]
    assert expiry.year - datetime.datetime.now(datetime.timezone.utc).year == 2
    assert saved[0][1].storage_key == "sttest01"
    assert saved[0][1].container == "test-container-01"


def test_resources_made_before_rename_are_the_defaults(monkeypatch):
    # Test data only: a resource group, storage account and container policy
    # named as setups before the rename to OakChet Backup named them.
    api = FakeAzureApi(
        resource_groups=[
            AzureResourceGroup(name="rg-test-01", location="testregion1"),
            AzureResourceGroup(name="rg-atbu-backups", location="testregion1"),
        ],
        storage_accounts={
            "rg-atbu-backups": [
                AzureStorageAccount(
                    name="sttest01", location="testregion1", allow_shared_key_access=None
                ),
                AzureStorageAccount(
                    name="atbutestaccount01", location="testregion1", allow_shared_key_access=None
                ),
            ]
        },
        containers={"atbutestaccount01": ["test-backup-01"]},
        container_policies={
            ("atbutestaccount01", "test-backup-01"): {"atbu-test_backup-01": "existing"}
        },
    )
    # Enter accepts each default: resource group, storage account, container.
    _feed_input(monkeypatch, ["", "", "", "y"])

    completed, _, provider = _run(api)

    assert completed
    assert _creating_calls(api) == []
    assert provider.resource_group == "rg-atbu-backups"
    assert provider.storage_account == "atbutestaccount01"
    _, _, policies, _ = api.set_policies_args
    assert policies["atbu-test_backup-01"] == "existing"
    assert set(policies) == {"atbu-test_backup-01", "oakchet-test_backup-01"}


def test_default_resource_group_name():
    assert default_resource_group_name([]) == "rg-oakchet-backups"
    assert default_resource_group_name(["rg-test-01"]) == "rg-oakchet-backups"
    assert default_resource_group_name(["rg-test-01", "rg-atbu-backups"]) == "rg-atbu-backups"


def test_declined_sign_in_does_nothing(monkeypatch):
    api = FakeAzureApi()
    # Anything but y/yes cancels, Enter included.
    _feed_input(monkeypatch, [], sign_in_answer="")

    completed, saved, _ = _run(api)

    assert not completed
    assert api.calls == []
    assert saved == []


def test_declined_creates_nothing(monkeypatch):
    api = FakeAzureApi()
    _feed_input(monkeypatch, ["", "", "", "", "n"])

    completed, saved, _ = _run(api)

    assert not completed
    assert _creating_calls(api) == []
    assert api.set_policies_args is None
    assert saved == []


def _existing_container_api(policies: dict, allow_shared_key_access=None):
    return FakeAzureApi(
        resource_groups=[AzureResourceGroup(name="rg-test-01", location="testregion1")],
        storage_accounts={
            "rg-test-01": [
                AzureStorageAccount(
                    name="sttest01",
                    location="testregion1",
                    allow_shared_key_access=allow_shared_key_access,
                )
            ]
        },
        containers={"sttest01": ["test-container-01"]},
        container_policies={("sttest01", "test-container-01"): policies},
    )


def test_existing_policy_with_same_name_refused(monkeypatch):
    api = _existing_container_api({"oakchet-test_backup-01": "existing"})
    _feed_input(monkeypatch, ["rg-test-01", "1", "test-container-01"])

    with pytest.raises(InvalidCommandLineArgument, match="already has an access policy"):
        _run(api)
    assert _creating_calls(api) == []
    assert api.set_policies_args is None


def test_container_with_most_policies_refused(monkeypatch):
    api = _existing_container_api({f"test-policy-{i}": "existing" for i in range(5)})
    _feed_input(monkeypatch, ["rg-test-01", "1", "test-container-01"])

    with pytest.raises(InvalidCommandLineArgument, match="5 access policies"):
        _run(api)
    assert api.set_policies_args is None


def test_account_without_shared_key_access_refused(monkeypatch):
    api = _existing_container_api({}, allow_shared_key_access=False)
    _feed_input(monkeypatch, ["rg-test-01", "1", "test-container-01"])

    with pytest.raises(InvalidCommandLineArgument, match="does not allow account keys"):
        _run(api)
    assert api.set_policies_args is None


def test_invalid_or_taken_account_name_asked_again(monkeypatch):
    api = FakeAzureApi(taken_account_names=["sttesttaken01"])
    _feed_input(
        monkeypatch,
        ["", "", "Invalid_Name", "sttesttaken01", "sttestfree01", "", "y"],
    )

    completed, _, provider = _run(api)

    assert completed
    assert provider.storage_account == "sttestfree01"
    assert ("create_storage_account", "rg-oakchet-backups", "sttestfree01", "westus2") in api.calls


def test_names_and_location_suggestion():
    assert container_name_from_storage_def_name("test_backup-01") == "test-backup-01"
    assert container_name_from_storage_def_name("a") == "backup-a"
    assert container_name_from_storage_def_name("test__x--y_") == "test-x-y"
    assert validate_container_name("test-container-01") is None
    assert validate_container_name("test--container") is not None
    assert validate_container_name("-test") is not None
    assert validate_storage_account_name("sttest01") is None
    assert validate_storage_account_name("St_test") is not None
    assert suggest_location(["testregion1", "westus2"], -8 * 3600) == "westus2"
    # No match for the offset: the first location.
    assert suggest_location(["testregion1", "westus2"], 4 * 3600) == "testregion1"
