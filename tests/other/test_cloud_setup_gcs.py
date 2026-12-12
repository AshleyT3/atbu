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
r"""'atbu cloud setup' for Google Cloud Storage, with a fake Google API: no
sign-in, no cloud, no keyring. Checks the questions, the plan, what is created,
the bucket roles, and what is passed to save the storage definition.
"""

import re

import pytest

from atbu.common.exception import InvalidCommandLineArgument
from atbu.tools.backup import cloud_setup, creds_cmdline
from atbu.tools.backup.command_line import create_argparse
from atbu.tools.backup.constants import (
    CONFIG_INTERFACE_TYPE_GOOGLE,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET,
    ENV_GCS_OAUTH_CLIENT_FILE,
)
from atbu.tools.backup.cloud_setup import (
    CloudSetupResult,
    run_cloud_setup,
    save_cloud_storage_def,
)
from atbu.tools.backup.cloud_setup_gcs import (
    GCS_SERVICE_ACCOUNT_ROLES,
    GcsBucket,
    GcsCloudSetupProvider,
    GcsProject,
    GcsServiceAccount,
    service_account_id_from_storage_def_name,
    suggest_location,
    validate_bucket_name,
    validate_service_account_id,
)

# Test data only.
_STORAGE_DEF_NAME = "test_backup-01"
_PROJECTS = [
    GcsProject(project_id="test-project-nobilling", name="Test Project No Billing"),
    GcsProject(project_id="test-project-01", name="Test Project 01"),
]
_BILLING = {"test-project-nobilling": False, "test-project-01": True}
_PACIFIC_UTC_OFFSET_SECONDS = -8 * 3600
_FAKE_PRIVATE_KEY = "test-data-private-key"


def _test_sa_email(account_id: str, project_id: str = "test-project-01") -> str:
    return f"{account_id}@{project_id}.iam.gserviceaccount.example"


class FakeGcsApi:
    """Records calls. Has no delete or overwrite methods, like GcsApi."""

    def __init__(
        self,
        buckets=None,
        service_accounts=None,
        key_counts=None,
        is_key_creation_blocked=False,
        taken_bucket_names=None,
    ):
        self.calls = []
        self.buckets = buckets or []
        self.service_accounts = service_accounts or []
        # {service account email: number of keys}
        self.key_counts = key_counts or {}
        self._is_key_creation_blocked = is_key_creation_blocked
        self.taken_bucket_names = set(taken_bucket_names or [])
        self.project_id = None

    def sign_in(self):
        self.calls.append("sign_in")
        return "test-user@example.com"

    def list_projects(self):
        return list(_PROJECTS)

    def get_billing_enabled(self, project_id):
        return _BILLING.get(project_id)

    def select_project(self, project_id):
        self.calls.append(("select_project", project_id))
        self.project_id = project_id

    def list_buckets(self):
        return list(self.buckets)

    def is_bucket_name_available(self, name):
        return name not in self.taken_bucket_names and name not in [
            b.name for b in self.buckets
        ]

    def create_bucket(self, name, location):
        self.calls.append(("create_bucket", name, location))

    def is_key_creation_blocked(self):
        return self._is_key_creation_blocked

    def list_service_accounts(self):
        return list(self.service_accounts)

    def count_service_account_keys(self, email):
        return self.key_counts.get(email, 0)

    def create_service_account(self, account_id, display_name):
        self.calls.append(("create_service_account", account_id, display_name))
        return _test_sa_email(account_id, self.project_id)

    def add_bucket_roles(self, bucket_name, member, roles):
        self.calls.append(("add_bucket_roles", bucket_name, member, tuple(roles)))

    def create_service_account_key(self, email):
        self.calls.append(("create_service_account_key", email))
        return email, _FAKE_PRIVATE_KEY

    def wait_for_key(self, client_email, private_key, bucket_name):
        self.calls.append(("wait_for_key", client_email, bucket_name))


def _feed_input(monkeypatch, answers: list[str], sign_in_answer: str = "y"):
    # The first prompt asks to continue to the sign-in.
    answers_iter = iter([sign_in_answer] + answers)

    def _input(prompt=""):
        try:
            return next(answers_iter)
        except StopIteration:
            pytest.fail(f"Unexpected prompt: {prompt}")

    monkeypatch.setattr("builtins.input", _input)


def _run(api):
    saved = []
    provider = GcsCloudSetupProvider(
        storage_def_name=_STORAGE_DEF_NAME,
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
    return [
        c
        for c in api.calls
        if isinstance(c, tuple)
        and c[0] in ("create_bucket", "create_service_account", "add_bucket_roles",
                     "create_service_account_key")
    ]


def test_new_resources_created_and_storage_def_saved(monkeypatch, capsys):
    api = FakeGcsApi()
    # Enter accepts each default: the project with billing, a generated bucket
    # name, the suggested location, a service account named after the storage
    # definition; then confirm.
    _feed_input(monkeypatch, ["", "", "", "", "y"])

    completed, saved, provider = _run(api)

    assert completed
    output = capsys.readouterr().out
    # The summary fits a terminal of reasonable width.
    assert max(len(line) for line in output.splitlines()) <= 100
    assert "*** SETUP SUCCESS ***" in output
    assert "test-project-nobilling (Test Project No Billing) - NO billing" in output
    assert provider.project.project_id == "test-project-01"
    bucket_name = provider.bucket
    assert re.fullmatch(r"atbu-[0-9a-f]{12}", bucket_name)
    sa_email = _test_sa_email("atbu-test-backup-01")
    assert _creating_calls(api) == [
        ("create_bucket", bucket_name, "us-west1"),
        ("create_service_account", "atbu-test-backup-01", f"atbu backup to {bucket_name}"),
        (
            "add_bucket_roles",
            bucket_name,
            f"serviceAccount:{sa_email}",
            ("roles/storage.objectCreator", "roles/storage.objectViewer"),
        ),
        ("create_service_account_key", sa_email),
    ]
    # The credential is checked before the storage definition is saved.
    assert api.calls[-1] == ("wait_for_key", sa_email, bucket_name)

    assert saved == [
        (
            _STORAGE_DEF_NAME,
            CloudSetupResult(
                interface=CONFIG_INTERFACE_TYPE_GOOGLE,
                provider="google_storage",
                container=bucket_name,
                storage_key=sa_email,
                storage_secret=_FAKE_PRIVATE_KEY,
                other_driver_kv_pairs={
                    CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT: "test-project-01"
                },
            ),
        )
    ]


def test_existing_bucket_and_service_account_used(monkeypatch):
    sa_email = _test_sa_email("atbu-test-sa-01")
    api = FakeGcsApi(
        buckets=[GcsBucket(name="atbu-test-bucket-01", location="us-east1")],
        service_accounts=[
            GcsServiceAccount(email=sa_email, display_name="test"),
            # Not atbu's: not offered.
            GcsServiceAccount(email=_test_sa_email("test-other-sa"), display_name="test"),
        ],
    )
    # Project by name, bucket by number, service account by name.
    _feed_input(monkeypatch, ["test-project-01", "1", "atbu-test-sa-01", "y"])

    completed, saved, provider = _run(api)

    assert completed
    assert provider.location == "us-east1"
    assert _creating_calls(api) == [
        (
            "add_bucket_roles",
            "atbu-test-bucket-01",
            f"serviceAccount:{sa_email}",
            tuple(GCS_SERVICE_ACCOUNT_ROLES),
        ),
        ("create_service_account_key", sa_email),
    ]
    assert saved[0][1].container == "atbu-test-bucket-01"
    assert saved[0][1].storage_key == sa_email


def test_other_service_accounts_not_offered(monkeypatch):
    api = FakeGcsApi(
        service_accounts=[
            GcsServiceAccount(email=_test_sa_email("test-other-sa"), display_name="test"),
        ],
    )
    # The other account is not offered, and its name is refused as a new name
    # (it exists), so setup asks again.
    _feed_input(monkeypatch, ["", "", "", "test-other-sa", "atbu-test-new-01", "y"])

    completed, _, provider = _run(api)

    assert completed
    assert provider.service_account_id == "atbu-test-new-01"
    assert provider.is_new_service_account
    assert ("create_service_account_key", _test_sa_email("test-other-sa")) not in api.calls


def test_declined_sign_in_does_nothing(monkeypatch):
    api = FakeGcsApi()
    # Anything but y/yes cancels, Enter included.
    _feed_input(monkeypatch, [], sign_in_answer="")

    completed, saved, _ = _run(api)

    assert not completed
    assert api.calls == []
    assert saved == []


def test_declined_creates_nothing(monkeypatch):
    api = FakeGcsApi()
    _feed_input(monkeypatch, ["", "", "", "", "n"])

    completed, saved, _ = _run(api)

    assert not completed
    assert _creating_calls(api) == []
    assert saved == []


def test_new_bucket_in_project_without_billing_refused(monkeypatch):
    api = FakeGcsApi()
    _feed_input(monkeypatch, ["test-project-nobilling", "", "", ""])

    with pytest.raises(InvalidCommandLineArgument, match="no billing account"):
        _run(api)
    assert _creating_calls(api) == []


def test_key_creation_blocked_by_policy_refused(monkeypatch):
    api = FakeGcsApi(is_key_creation_blocked=True)
    _feed_input(monkeypatch, ["", "", "", ""])

    with pytest.raises(InvalidCommandLineArgument, match="disableServiceAccountKeyCreation"):
        _run(api)
    assert _creating_calls(api) == []


def test_service_account_with_most_keys_refused(monkeypatch):
    sa_email = _test_sa_email("atbu-test-sa-01")
    api = FakeGcsApi(
        service_accounts=[GcsServiceAccount(email=sa_email, display_name="test")],
        key_counts={sa_email: 10},
    )
    _feed_input(monkeypatch, ["", "", "", "atbu-test-sa-01"])

    with pytest.raises(InvalidCommandLineArgument, match="10 keys"):
        _run(api)
    assert _creating_calls(api) == []


def test_invalid_or_taken_bucket_name_asked_again(monkeypatch):
    api = FakeGcsApi(taken_bucket_names=["atbu-test-taken-01"])
    _feed_input(
        monkeypatch,
        ["", "Invalid_Name", "atbu-test-taken-01", "atbu-test-free-01", "", "", "y"],
    )

    completed, _, provider = _run(api)

    assert completed
    assert provider.bucket == "atbu-test-free-01"
    assert ("create_bucket", "atbu-test-free-01", "us-west1") in api.calls


def test_names_and_location_suggestion():
    assert service_account_id_from_storage_def_name("test_backup-01") == "atbu-test-backup-01"
    assert service_account_id_from_storage_def_name("a") == "atbu-a"
    assert len(service_account_id_from_storage_def_name("x" * 50)) == 30
    assert validate_service_account_id("atbu-test-01") is None
    assert validate_service_account_id("atbu") is not None
    assert validate_service_account_id("1atbu-test") is not None
    assert validate_bucket_name("atbu-test-bucket-01") is None
    assert validate_bucket_name("Atbu-Test") is not None
    assert validate_bucket_name("test-google-bucket") is not None
    assert suggest_location(-8 * 3600) == "us-west1"
    # No match for the offset: the first location.
    assert suggest_location(4 * 3600) == "us-west1"


def test_save_passes_project_to_storage_def(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        creds_cmdline,
        "create_storage_definition",
        lambda **kwargs: captured.update(kwargs),
    )
    save_cloud_storage_def(
        _STORAGE_DEF_NAME,
        CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_GOOGLE,
            provider="google_storage",
            container="atbu-test-bucket-01",
            storage_key=_test_sa_email("atbu-test-sa-01"),
            storage_secret=_FAKE_PRIVATE_KEY,
            other_driver_kv_pairs={CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT: "test-project-01"},
        ),
    )
    driver_kv_pairs = captured["driver_kv_pairs"]
    assert driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT] == "test-project-01"
    assert driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY] == _test_sa_email(
        "atbu-test-sa-01"
    )
    assert bytes(driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET]) == (
        _FAKE_PRIVATE_KEY.encode("utf-8")
    )


@pytest.mark.parametrize("client_file", [None, "test-missing-client-file.json"])
def test_gcs_without_oauth_client_file_refused(monkeypatch, tmp_path, client_file):
    monkeypatch.delenv(ENV_GCS_OAUTH_CLIENT_FILE, raising=False)
    # The name check reads the keyring; not needed here.
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )
    command = ["cloud", "setup", _STORAGE_DEF_NAME, "--provider", "gcs"]
    if client_file is not None:
        command += ["--oauth-client-file", str(tmp_path / client_file)]
    args = create_argparse().parse_args(command)

    with pytest.raises(InvalidCommandLineArgument, match="OAuth client file"):
        cloud_setup.handle_cloud(args)
