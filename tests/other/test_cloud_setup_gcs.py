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

import base64
import json
import re

import pytest

from atbu.common.exception import InvalidCommandLineArgument
from oakchet_backup.backup import cloud_setup, cloud_setup_gcs, creds_cmdline
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.constants import (
    CONFIG_INTERFACE_TYPE_GOOGLE,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET,
    ENV_GCS_OAUTH_CLIENT_FILE,
    ENV_GCS_OAUTH_CLIENT_FILE_CURRENT,
)
from oakchet_backup.backup.cloud_setup import (
    CLOUD_PROPAGATION_RETRY_SECONDS,
    CLOUD_PROPAGATION_TIMEOUT_SECONDS,
    CloudSetupResult,
    run_cloud_setup,
    save_cloud_storage_def,
)
from oakchet_backup.backup.cloud_setup_gcs import (
    GCS_REQUIRED_SCOPES,
    GCS_SERVICE_ACCOUNT_ROLES,
    GCS_SIGN_IN_SCOPES,
    GcsApi,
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
    GcsProject(project_id="test-project-00", name="Test Project 00"),
    GcsProject(project_id="test-project-01", name="Test Project 01"),
]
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
        sign_in_error=None,
    ):
        self.calls = []
        self.sign_in_error = sign_in_error
        self.buckets = buckets or []
        self.service_accounts = service_accounts or []
        # {service account email: number of keys}
        self.key_counts = key_counts or {}
        self._is_key_creation_blocked = is_key_creation_blocked
        self.taken_bucket_names = set(taken_bucket_names or [])
        self.project_id = None

    def sign_in(self):
        self.calls.append("sign_in")
        if self.sign_in_error is not None:
            raise self.sign_in_error
        return "test-user@example.com"

    def sign_out(self):
        self.calls.append("sign_out")

    def list_projects(self):
        return list(_PROJECTS)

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

    def _save(name, result):
        api.calls.append("save")
        saved.append((name, result))

    provider = GcsCloudSetupProvider(
        storage_def_name=_STORAGE_DEF_NAME,
        api=api,
        utc_offset_seconds=_PACIFIC_UTC_OFFSET_SECONDS,
    )
    completed = run_cloud_setup(
        provider=provider,
        storage_def_name=_STORAGE_DEF_NAME,
        save_storage_def_func=_save,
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
    # The second project (there is no default project), then Enter accepts
    # each default: a generated bucket
    # name, the suggested location, a service account named after the storage
    # definition; then confirm.
    _feed_input(monkeypatch, ["2", "", "", "", "y"])

    completed, saved, provider = _run(api)

    assert completed
    output = capsys.readouterr().out
    # The summary fits a terminal of reasonable width.
    assert max(len(line) for line in output.splitlines()) <= 100
    assert "*** SETUP SUCCESS ***" in output
    assert "  1) test-project-00 (Test Project 00)\n" in output
    # The service account email (can be long) is on a line of its own.
    assert f"\n    {_test_sa_email('oakchet-test-backup-01')}\n" in output
    # Billing is not checked (it would need one more consent checkbox).
    assert "billing" not in output.lower()
    assert provider.project.project_id == "test-project-01"
    bucket_name = provider.bucket
    assert re.fullmatch(r"oakchet-[0-9a-f]{12}", bucket_name)
    sa_email = _test_sa_email("oakchet-test-backup-01")
    assert _creating_calls(api) == [
        ("create_bucket", bucket_name, "us-west1"),
        ("create_service_account", "oakchet-test-backup-01", f"OakChet Backup credential for {bucket_name}"),
        (
            "add_bucket_roles",
            bucket_name,
            f"serviceAccount:{sa_email}",
            ("roles/storage.objectCreator", "roles/storage.objectViewer"),
        ),
        ("create_service_account_key", sa_email),
    ]
    # The credential is checked, then atbu signs out, before the storage
    # definition is saved.
    assert api.calls[-3:] == [("wait_for_key", sa_email, bucket_name), "sign_out", "save"]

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


# Service accounts from setups before the rename (atbu-) and since (oakchet-).
@pytest.mark.parametrize("account_id", ["atbu-test-sa-01", "oakchet-test-sa-02"])
def test_service_accounts_from_setup_offered(monkeypatch, account_id):
    api = FakeGcsApi(
        service_accounts=[
            GcsServiceAccount(email=_test_sa_email("atbu-test-sa-01"), display_name="test"),
            GcsServiceAccount(email=_test_sa_email("oakchet-test-sa-02"), display_name="test"),
        ],
    )
    # A name that is not offered would be refused as a new name and asked again.
    _feed_input(monkeypatch, ["2", "", "", account_id, "y"])

    completed, _, provider = _run(api)

    assert completed
    assert provider.service_account_id == account_id
    assert not provider.is_new_service_account
    assert ("create_service_account_key", _test_sa_email(account_id)) in api.calls


def test_other_service_accounts_not_offered(monkeypatch):
    api = FakeGcsApi(
        service_accounts=[
            GcsServiceAccount(email=_test_sa_email("test-other-sa"), display_name="test"),
        ],
    )
    # The other account is not offered, and its name is refused as a new name
    # (it exists), so setup asks again.
    _feed_input(monkeypatch, ["2", "", "", "test-other-sa", "atbu-test-new-01", "y"])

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
    _feed_input(monkeypatch, ["2", "", "", "", "n"])

    completed, saved, _ = _run(api)

    assert not completed
    assert _creating_calls(api) == []
    assert saved == []
    assert api.calls[-1] == "sign_out"


def test_project_has_no_default(monkeypatch, capsys):
    api = FakeGcsApi()
    # Enter at the project question asks again; then the first project.
    _feed_input(monkeypatch, ["", "1", "", "", "", "y"])

    completed, _, provider = _run(api)

    assert completed
    assert "Please choose one." in capsys.readouterr().out
    assert provider.project.project_id == "test-project-00"


def test_failure_after_sign_in_signs_out(monkeypatch):
    api = FakeGcsApi(is_key_creation_blocked=True)
    _feed_input(monkeypatch, ["2", "", "", ""])

    with pytest.raises(InvalidCommandLineArgument):
        _run(api)
    assert _creating_calls(api) == []
    assert api.calls[-1] == "sign_out"


def test_key_creation_blocked_by_policy_refused(monkeypatch):
    api = FakeGcsApi(is_key_creation_blocked=True)
    _feed_input(monkeypatch, ["2", "", "", ""])

    with pytest.raises(InvalidCommandLineArgument, match="disableServiceAccountKeyCreation"):
        _run(api)
    assert _creating_calls(api) == []


def test_service_account_with_most_keys_refused(monkeypatch):
    sa_email = _test_sa_email("atbu-test-sa-01")
    api = FakeGcsApi(
        service_accounts=[GcsServiceAccount(email=sa_email, display_name="test")],
        key_counts={sa_email: 10},
    )
    _feed_input(monkeypatch, ["2", "", "", "atbu-test-sa-01"])

    with pytest.raises(InvalidCommandLineArgument, match="10 keys"):
        _run(api)
    assert _creating_calls(api) == []


def test_invalid_or_taken_bucket_name_asked_again(monkeypatch):
    api = FakeGcsApi(taken_bucket_names=["atbu-test-taken-01"])
    _feed_input(
        monkeypatch,
        ["2", "Invalid_Name", "atbu-test-taken-01", "atbu-test-free-01", "", "", "y"],
    )

    completed, _, provider = _run(api)

    assert completed
    assert provider.bucket == "atbu-test-free-01"
    assert ("create_bucket", "atbu-test-free-01", "us-west1") in api.calls


def test_names_and_location_suggestion():
    assert service_account_id_from_storage_def_name("test_backup-01") == "oakchet-test-backup-01"
    assert service_account_id_from_storage_def_name("a") == "oakchet-a"
    assert len(service_account_id_from_storage_def_name("x" * 40)) == 30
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
    monkeypatch.delenv(ENV_GCS_OAUTH_CLIENT_FILE_CURRENT, raising=False)
    # The name check reads the keyring; not needed here.
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )
    command = ["cloud", "create", _STORAGE_DEF_NAME, "--provider", "gcs"]
    if client_file is not None:
        command += ["--oauth-client-file", str(tmp_path / client_file)]
    args = create_argparse().parse_args(command)

    with pytest.raises(InvalidCommandLineArgument, match="OAuth client file"):
        cloud_setup.handle_cloud(args)


@pytest.mark.parametrize(
    "env_values, expected_file",
    [
        ({ENV_GCS_OAUTH_CLIENT_FILE_CURRENT: "test-new-name.json"}, "test-new-name.json"),
        ({ENV_GCS_OAUTH_CLIENT_FILE: "test-old-name.json"}, "test-old-name.json"),
        (
            {
                ENV_GCS_OAUTH_CLIENT_FILE_CURRENT: "test-new-name.json",
                ENV_GCS_OAUTH_CLIENT_FILE: "test-old-name.json",
            },
            "test-new-name.json",
        ),
    ],
)
def test_gcs_oauth_client_file_from_new_or_old_variable(
    monkeypatch, tmp_path, env_values, expected_file
):
    monkeypatch.delenv(ENV_GCS_OAUTH_CLIENT_FILE, raising=False)
    monkeypatch.delenv(ENV_GCS_OAUTH_CLIENT_FILE_CURRENT, raising=False)
    for name, file_name in env_values.items():
        monkeypatch.setenv(name, str(tmp_path / file_name))
    # The name check reads the keyring; not needed here.
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )
    args = create_argparse().parse_args(
        ["cloud", "create", _STORAGE_DEF_NAME, "--provider", "gcs"]
    )

    # The file does not exist, and the message names the file that was used.
    with pytest.raises(InvalidCommandLineArgument, match=f"not found: .*{expected_file}"):
        cloud_setup.handle_cloud(args)


class _FakeTime:
    """A clock that moves only when sleep() is called, so waits take no time."""

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float):
        self.sleeps.append(seconds)
        self.now += seconds


class _FakeResponse:
    def __init__(self, status_code: int, json_value: dict):
        self.status_code = status_code
        self._json_value = json_value
        self.text = json.dumps(json_value)

    def json(self) -> dict:
        return self._json_value


class _FakeKeySession:
    """Answers key creation with 404 ("does not exist") not_found_count times,
    then with a new key."""

    def __init__(self, not_found_count: int):
        self.not_found_count = not_found_count
        self.post_count = 0

    def post(self, url, **kwargs):
        self.post_count += 1
        if self.post_count <= self.not_found_count:
            return _FakeResponse(
                404, {"error": {"message": "Test: service account does not exist."}}
            )
        key_info = {"client_email": _TEST_SA_EMAIL, "private_key": _FAKE_PRIVATE_KEY}
        private_key_data = base64.b64encode(json.dumps(key_info).encode("utf-8"))
        return _FakeResponse(200, {"privateKeyData": private_key_data.decode("utf-8")})


_TEST_SA_EMAIL = "atbu-test-01@test-project-01.iam.gserviceaccount.example"


def _api_with_fake_key_session(monkeypatch, not_found_count: int):
    fake_time = _FakeTime()
    monkeypatch.setattr(cloud_setup, "time", fake_time)
    api = GcsApi(oauth_client_file="unused-test-file.json")
    api._session = _FakeKeySession(not_found_count=not_found_count)
    api._project_id = "test-project-01"
    return api, fake_time


def test_key_creation_waits_for_new_service_account(monkeypatch, capsys):
    api, fake_time = _api_with_fake_key_session(monkeypatch, not_found_count=4)

    client_email, private_key = api.create_service_account_key(_TEST_SA_EMAIL)

    assert (client_email, private_key) == (_TEST_SA_EMAIL, _FAKE_PRIVATE_KEY)
    assert api._session.post_count == 5
    assert fake_time.sleeps == [CLOUD_PROPAGATION_RETRY_SECONDS] * 4
    assert "Waiting for the new service account to be ready..." in capsys.readouterr().out


def test_key_creation_not_found_times_out(monkeypatch):
    api, _ = _api_with_fake_key_session(monkeypatch, not_found_count=1000)

    with pytest.raises(InvalidCommandLineArgument, match=r"\(404\).*does not exist"):
        api.create_service_account_key(_TEST_SA_EMAIL)
    max_post_count = CLOUD_PROPAGATION_TIMEOUT_SECONDS // CLOUD_PROPAGATION_RETRY_SECONDS + 2
    assert api._session.post_count <= max_post_count


def test_waiting_message_printed_at_most_every_few_seconds(monkeypatch, capsys):
    fake_time = _FakeTime()
    monkeypatch.setattr(cloud_setup, "time", fake_time)
    waiter = cloud_setup.PropagationWaiter("Test: waiting...")

    # 7 waits of 2 seconds, at 0, 2, ... 12 seconds: a message at 0, then at
    # the first wait at least 5 seconds after the last message (6, then 12).
    for _ in range(7):
        waiter.wait()

    assert capsys.readouterr().out.splitlines() == [
        "Test: waiting...",
        "Test: waiting... (6 seconds)",
        "Test: waiting... (12 seconds)",
    ]


class _FakeCanceledFlow:
    """A sign-in where the user clicks Cancel on Google's page."""

    def __init__(self, description: str):
        self.description = description

    def run_local_server(self, **kwargs):
        # pylint: disable=import-outside-toplevel
        from oauthlib.oauth2.rfc6749.errors import AccessDeniedError

        raise AccessDeniedError(description=self.description)


@pytest.mark.parametrize(
    "description,expected_message",
    [
        (
            "",
            "Google sign-in was canceled, or access was denied (access_denied). "
            "Nothing was created.",
        ),
        (
            "Test: access blocked.",
            "Google sign-in was canceled, or access was denied (access_denied). "
            "Test: access blocked. Nothing was created.",
        ),
    ],
)
def test_canceled_sign_in_is_a_clear_error(monkeypatch, description, expected_message):
    # pylint: disable=import-outside-toplevel
    from google_auth_oauthlib.flow import InstalledAppFlow

    # sign_in sets this; restore it after the test.
    monkeypatch.delenv("OAUTHLIB_RELAX_TOKEN_SCOPE", raising=False)
    monkeypatch.setattr(
        InstalledAppFlow,
        "from_client_secrets_file",
        lambda *args, **kwargs: _FakeCanceledFlow(description=description),
    )
    api = GcsApi(oauth_client_file="unused-test-file.json")

    with pytest.raises(InvalidCommandLineArgument) as exc_info:
        api.sign_in()
    assert str(exc_info.value) == expected_message


def test_signed_out_when_sign_in_fails(monkeypatch):
    api = FakeGcsApi(sign_in_error=InvalidCommandLineArgument("Test: sign-in failed."))
    _feed_input(monkeypatch, [])

    with pytest.raises(InvalidCommandLineArgument, match="Test: sign-in failed."):
        _run(api)
    # E.g., the Cloud permission was unchecked: the partial grant is removed.
    assert api.calls == ["sign_in", "sign_out"]


class _FakeUserCredentials:
    def __init__(self):
        self.refresh_token = "test-data-refresh-token"
        self.token = "test-data-access-token"


class _FakeRevokeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code
        self.text = "Test: revoke response."

    def json(self) -> dict:
        return {"error": {"message": "Test: token not found."}}


def _api_signed_in_with_fake_revoke(monkeypatch, revoke_result):
    """revoke_result: a status code, or an exception to raise."""
    # pylint: disable=import-outside-toplevel
    import requests

    posts = []

    def _post(url, data=None, timeout=None):
        posts.append((url, data))
        if isinstance(revoke_result, Exception):
            raise revoke_result
        return _FakeRevokeResponse(revoke_result)

    monkeypatch.setattr(requests, "post", _post)
    api = GcsApi(oauth_client_file="unused-test-file.json")
    api._credentials = _FakeUserCredentials()
    api._session = object()
    return api, posts


def test_sign_out_revokes_sign_in(monkeypatch, capsys):
    api, posts = _api_signed_in_with_fake_revoke(monkeypatch, 200)

    api.sign_out()

    # The long-lived refresh token is revoked, sent in the body.
    assert posts == [(cloud_setup_gcs.GCS_REVOKE_URL, {"token": "test-data-refresh-token"})]
    assert "the access of OakChet Backup to your Google account was removed" in capsys.readouterr().out
    assert api._credentials is None and api._session is None

    # Signed out: a second call does nothing.
    api.sign_out()
    assert len(posts) == 1


@pytest.mark.parametrize(
    "revoke_result",
    [400, ConnectionError("Test: no network.")],
    ids=["refused", "no-network"],
)
def test_sign_out_failure_shows_how_to_remove_access(monkeypatch, capsys, revoke_result):
    api, _ = _api_signed_in_with_fake_revoke(monkeypatch, revoke_result)

    api.sign_out()  # Does not raise.

    output = capsys.readouterr().out
    assert "Could not remove the access of OakChet Backup to your Google account" in output
    assert cloud_setup_gcs.GCS_CONNECTIONS_URL in output


def test_sign_out_when_not_signed_in_does_nothing(monkeypatch, capsys):
    api, posts = _api_signed_in_with_fake_revoke(monkeypatch, 200)
    api._credentials = None

    api.sign_out()

    assert posts == []
    assert capsys.readouterr().out == ""


def test_sign_in_asks_for_narrow_scopes_only():
    # Not cloud-platform, which would allow changing or deleting anything in
    # the user's Google Cloud.
    assert "https://www.googleapis.com/auth/cloud-platform" not in GCS_SIGN_IN_SCOPES
    assert set(GCS_REQUIRED_SCOPES) <= set(GCS_SIGN_IN_SCOPES)


class _FakeGrantedCredentials:
    def __init__(self, granted_scopes):
        self.granted_scopes = granted_scopes
        self.refresh_token = "test-data-refresh-token"
        self.token = "test-data-access-token"


class _FakePartialGrantFlow:
    """A sign-in where the user left a checkbox unchecked."""

    def __init__(self, granted_scopes):
        self.granted_scopes = granted_scopes

    def run_local_server(self, **kwargs):
        return _FakeGrantedCredentials(self.granted_scopes)


def test_sign_in_with_unchecked_permission_names_it(monkeypatch):
    # pylint: disable=import-outside-toplevel
    from google_auth_oauthlib.flow import InstalledAppFlow

    granted = [s for s in GCS_SIGN_IN_SCOPES if s != cloud_setup_gcs.GCS_IAM_SCOPE]
    monkeypatch.delenv("OAUTHLIB_RELAX_TOKEN_SCOPE", raising=False)
    monkeypatch.setattr(
        InstalledAppFlow,
        "from_client_secrets_file",
        lambda *args, **kwargs: _FakePartialGrantFlow(granted),
    )
    api = GcsApi(oauth_client_file="unused-test-file.json")

    with pytest.raises(InvalidCommandLineArgument) as exc_info:
        api.sign_in()
    message = str(exc_info.value)
    assert "Manage your Identity and Access Management (IAM) Policies" in message
    assert "Cloud Storage" not in message
    # The partial grant can still be revoked (setup signs out after a failure).
    assert api._credentials is not None


class _FakeStorageClient:
    def __init__(self, error):
        self.error = error

    def create_bucket(self, bucket, location=None):
        raise self.error


@pytest.mark.parametrize("is_billing_error", [True, False], ids=["billing", "other"])
def test_create_bucket_without_billing_is_a_clear_error(is_billing_error):
    # pylint: disable=import-outside-toplevel
    from google.api_core.exceptions import Forbidden

    error_text = (
        "Test: The billing account for the owning project is disabled in state absent"
        if is_billing_error
        else "Test: permission denied."
    )
    # Shaped like Google's: the message starts with the request line, and the
    # details hold Google's own text.
    error = Forbidden(
        f"POST https://storage.example.com/b?project=test-project-00: {error_text}",
        errors=[{"message": error_text, "reason": "test"}],
    )
    api = GcsApi(oauth_client_file="unused-test-file.json")
    api._project_id = "test-project-00"
    api._storage_client = _FakeStorageClient(error)

    if is_billing_error:
        with pytest.raises(InvalidCommandLineArgument) as exc_info:
            api.create_bucket("atbu-test-bucket-01", "us-west1")
        message = str(exc_info.value)
        assert "requires a billing account" in message
        assert f"does not have one ({error_text}). Nothing was created." in message
        assert "POST" not in message
        assert "Nothing was created." in message
    else:
        with pytest.raises(Forbidden):
            api.create_bucket("atbu-test-bucket-01", "us-west1")
