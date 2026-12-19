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
r"""'atbu cloud setup' for AWS S3, with a fake AWS API: no sign-in, no cloud,
no keyring. Checks the questions, the plan, what is created, the IAM user's
policy, what is passed to save the storage definition, and the sign-in pieces
that need no AWS (PKCE, DPoP, the local reply page).
"""

import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.request

import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from atbu.common.exception import InvalidCommandLineArgument
from oakchet_backup.backup import cloud_setup, creds_cmdline
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.constants import (
    CLOUD_PROVIDER_AWS,
    CONFIG_INTERFACE_TYPE_LIBCLOUD,
    CONFIG_SECTION_DRIVER,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET,
    CONFIG_VALUE_NAME_PROVIDER,
)
from oakchet_backup.backup.cloud_setup import (
    CLOUD_PROPAGATION_RETRY_SECONDS,
    CLOUD_PROPAGATION_TIMEOUT_SECONDS,
    CloudSetupResult,
    run_cloud_setup,
    save_cloud_storage_def,
)
from oakchet_backup.backup.cloud_setup_aws import (
    AWS_CODE_VERIFIER_CHARACTERS,
    AWS_CODE_VERIFIER_LENGTH,
    AWS_SIGN_IN_REDIRECT_PATH,
    AwsApi,
    AwsBucket,
    AwsCloudSetupProvider,
    AwsUser,
    _SignInReplyReceiver,
    build_dpop_header,
    check_sign_in_reply,
    code_challenge_from_verifier,
    make_code_verifier,
    suggest_region,
    user_name_from_storage_def_name,
    user_policy_document,
    validate_bucket_name,
    validate_user_name,
)
from oakchet_backup.backup.storage_interface.libcloud import LibCloudStorageInterface

# Test data only.
_STORAGE_DEF_NAME = "test_backup-01"
_PACIFIC_UTC_OFFSET_SECONDS = -8 * 3600
_FAKE_ACCESS_KEY_ID = "AKIATESTDATA00000001"
_FAKE_SECRET = "test-data-secret-access-key"
_TEST_SESSION_ARN = "arn:aws:signin:us-west-2:000000000000:session/test-session-01"


class FakeAwsApi:
    """Records calls. Has no delete or overwrite methods, like AwsApi."""

    def __init__(
        self,
        buckets=None,
        versioning=None,
        users=None,
        key_counts=None,
        user_policies=None,
        taken_bucket_names=None,
    ):
        self.calls = []
        self.buckets = buckets or []
        # {bucket name: versioning status}
        self.versioning = versioning or {}
        self.users = users or []
        # {user name: number of access keys}
        self.key_counts = key_counts or {}
        # {(user name, policy name)}
        self.user_policies = set(user_policies or [])
        self.taken_bucket_names = set(taken_bucket_names or [])

    def sign_in(self):
        self.calls.append("sign_in")
        return "arn:aws:iam::000000000000:root"

    def sign_out(self):
        self.calls.append("sign_out")

    def list_buckets(self):
        return list(self.buckets)

    def is_bucket_name_available(self, name):
        return name not in self.taken_bucket_names and name not in [
            b.name for b in self.buckets
        ]

    def get_bucket_versioning(self, name, region):
        return self.versioning.get(name)

    def create_bucket(self, name, region):
        self.calls.append(("create_bucket", name, region))

    def list_users(self):
        return list(self.users)

    def count_access_keys(self, user_name):
        return self.key_counts.get(user_name, 0)

    def has_user_policy(self, user_name, policy_name):
        return (user_name, policy_name) in self.user_policies

    def create_user(self, user_name, bucket_name):
        self.calls.append(("create_user", user_name, bucket_name))

    def add_user_policy(self, user_name, policy_name, policy_document):
        self.calls.append(("add_user_policy", user_name, policy_name, policy_document))

    def create_access_key(self, user_name):
        self.calls.append(("create_access_key", user_name))
        return _FAKE_ACCESS_KEY_ID, _FAKE_SECRET

    def wait_for_key(self, access_key_id, secret_access_key, bucket_name, region):
        self.calls.append(("wait_for_key", access_key_id, bucket_name, region))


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

    provider = AwsCloudSetupProvider(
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
        and c[0] in ("create_bucket", "create_user", "add_user_policy", "create_access_key")
    ]


def test_new_resources_created_and_storage_def_saved(monkeypatch, capsys):
    api = FakeAwsApi()
    # Enter accepts each default: a generated bucket name, the suggested
    # region, an IAM user named after the storage definition; then confirm.
    _feed_input(monkeypatch, ["", "", "", "y"])

    completed, saved, provider = _run(api)

    assert completed
    output = capsys.readouterr().out
    # The summary fits a terminal of reasonable width.
    assert max(len(line) for line in output.splitlines()) <= 100
    assert "*** SETUP SUCCESS ***" in output
    assert "versioning on" in output
    # The IAM user is on a line of its own, in the revoke hint.
    assert "\n    oakchet-test-backup-01\n" in output
    bucket_name = provider.bucket
    assert bucket_name.startswith("oakchet-") and len(bucket_name) == len("oakchet-") + 12
    assert _creating_calls(api) == [
        ("create_bucket", bucket_name, "us-west-2"),
        ("create_user", "oakchet-test-backup-01", bucket_name),
        (
            "add_user_policy",
            "oakchet-test-backup-01",
            f"oakchet-{bucket_name}",
            user_policy_document(bucket_name),
        ),
        ("create_access_key", "oakchet-test-backup-01"),
    ]
    # The credential is checked, then atbu signs out, before the storage
    # definition is saved.
    assert api.calls[-3:] == [
        ("wait_for_key", _FAKE_ACCESS_KEY_ID, bucket_name, "us-west-2"),
        "sign_out",
        "save",
    ]
    assert saved == [
        (
            _STORAGE_DEF_NAME,
            CloudSetupResult(
                interface=CONFIG_INTERFACE_TYPE_LIBCLOUD,
                provider="s3",
                container=bucket_name,
                storage_key=_FAKE_ACCESS_KEY_ID,
                storage_secret=_FAKE_SECRET,
                other_driver_kv_pairs={CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "us-west-2"},
            ),
        )
    ]


def test_existing_bucket_and_user_used(monkeypatch):
    api = FakeAwsApi(
        buckets=[AwsBucket(name="atbu-test-bucket-01", region="us-east-2")],
        versioning={"atbu-test-bucket-01": "Enabled"},
        users=[AwsUser(name="atbu-test-user-01")],
    )
    # Bucket by number (an existing bucket keeps its region: no region
    # question), IAM user by name.
    _feed_input(monkeypatch, ["1", "atbu-test-user-01", "y"])

    completed, saved, provider = _run(api)

    assert completed
    assert provider.region == "us-east-2"
    assert _creating_calls(api) == [
        (
            "add_user_policy",
            "atbu-test-user-01",
            "oakchet-atbu-test-bucket-01",
            user_policy_document("atbu-test-bucket-01"),
        ),
        ("create_access_key", "atbu-test-user-01"),
    ]
    assert saved[0][1].other_driver_kv_pairs == {
        CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "us-east-2"
    }


# The policy's name from setups before the rename to OakChet Backup, and now.
@pytest.mark.parametrize(
    "policy_name", ["atbu-atbu-test-bucket-01", "oakchet-atbu-test-bucket-01"]
)
def test_existing_policy_kept(monkeypatch, capsys, policy_name):
    api = FakeAwsApi(
        buckets=[AwsBucket(name="atbu-test-bucket-01", region="us-west-2")],
        versioning={"atbu-test-bucket-01": "Enabled"},
        users=[AwsUser(name="atbu-test-user-01")],
        user_policies=[("atbu-test-user-01", policy_name)],
    )
    _feed_input(monkeypatch, ["1", "1", "y"])

    completed, _, _ = _run(api)

    assert completed
    assert f"Keep the IAM user's existing policy '{policy_name}'" in (
        capsys.readouterr().out
    )
    assert _creating_calls(api) == [("create_access_key", "atbu-test-user-01")]


def test_other_users_not_offered(monkeypatch, capsys):
    # Users from setups before the rename (atbu-) and since (oakchet-) are offered.
    api = FakeAwsApi(
        users=[
            AwsUser(name="atbu-test-user-01"),
            AwsUser(name="oakchet-test-user-02"),
            AwsUser(name="test-other-user"),
        ]
    )
    # The other user's name is refused as a new name; then the default.
    _feed_input(monkeypatch, ["", "", "test-other-user", "", "y"])

    completed, _, provider = _run(api)

    assert completed
    output = capsys.readouterr().out
    assert "  1) atbu-test-user-01" in output
    assert "  2) oakchet-test-user-02" in output
    assert ") test-other-user" not in output
    assert "test-other-user already exists and was not made by OakChet Backup" in output
    assert provider.user_name == "oakchet-test-backup-01"


@pytest.mark.parametrize("versioning", [None, "Suspended"])
def test_existing_bucket_without_versioning_refused(monkeypatch, versioning):
    api = FakeAwsApi(
        buckets=[AwsBucket(name="atbu-test-bucket-01", region="us-west-2")],
        versioning={"atbu-test-bucket-01": versioning},
    )
    _feed_input(monkeypatch, ["1", ""])

    with pytest.raises(InvalidCommandLineArgument, match="does not have versioning on"):
        _run(api)
    assert _creating_calls(api) == []
    assert api.calls[-1] == "sign_out"


def test_existing_bucket_in_unsupported_region_refused(monkeypatch):
    api = FakeAwsApi(
        buckets=[AwsBucket(name="atbu-test-bucket-01", region="test-region-1")],
        versioning={"atbu-test-bucket-01": "Enabled"},
    )
    _feed_input(monkeypatch, ["1", ""])

    with pytest.raises(InvalidCommandLineArgument, match="do not support yet"):
        _run(api)
    assert _creating_calls(api) == []


def test_user_with_most_access_keys_refused(monkeypatch):
    api = FakeAwsApi(users=[AwsUser(name="atbu-test-user-01")], key_counts={"atbu-test-user-01": 2})
    _feed_input(monkeypatch, ["", "", "1"])

    with pytest.raises(InvalidCommandLineArgument, match="2 access keys"):
        _run(api)
    assert _creating_calls(api) == []


def test_declined_creates_nothing(monkeypatch):
    api = FakeAwsApi()
    _feed_input(monkeypatch, ["", "", "", "n"])

    completed, saved, _ = _run(api)

    assert not completed
    assert _creating_calls(api) == []
    assert saved == []
    assert api.calls[-1] == "sign_out"


def test_invalid_or_taken_bucket_name_asked_again(monkeypatch):
    api = FakeAwsApi(taken_bucket_names=["atbu-test-taken-01"])
    _feed_input(
        monkeypatch,
        ["Invalid_Name", "atbu.test.dots", "atbu-test-taken-01", "atbu-test-free-01", "", "", "y"],
    )

    completed, _, provider = _run(api)

    assert completed
    assert provider.bucket == "atbu-test-free-01"
    assert ("create_bucket", "atbu-test-free-01", "us-west-2") in api.calls


def test_names_and_region_suggestion():
    assert user_name_from_storage_def_name("test_backup-01") == "oakchet-test-backup-01"
    assert len(user_name_from_storage_def_name("x" * 80)) == 64
    assert validate_user_name("atbu-test-01") is None
    assert validate_user_name("atbu test") is not None
    assert validate_user_name("x" * 65) is not None
    assert validate_bucket_name("atbu-test-bucket-01") is None
    assert validate_bucket_name("Atbu-Test") is not None
    assert validate_bucket_name("atbu.test") is not None
    assert validate_bucket_name("xn--atbu-test") is not None
    assert validate_bucket_name("atbu-test-s3alias") is not None
    assert suggest_region(-8 * 3600) == "us-west-2"
    assert suggest_region(1 * 3600) == "eu-central-1"
    # No match for the offset: the first region.
    assert suggest_region(4 * 3600) == "us-west-2"


def test_policy_allows_only_this_bucket_and_no_delete():
    policy = json.loads(user_policy_document("atbu-test-bucket-01"))
    actions = set()
    resources = set()
    for statement in policy["Statement"]:
        assert statement["Effect"] == "Allow"
        actions.update(statement["Action"])
        resources.add(statement["Resource"])
    assert actions == {
        "s3:ListBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:AbortMultipartUpload",
    }
    assert resources == {"arn:aws:s3:::atbu-test-bucket-01", "arn:aws:s3:::atbu-test-bucket-01/*"}


def test_save_passes_region_to_storage_def(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        creds_cmdline,
        "create_storage_definition",
        lambda **kwargs: captured.update(kwargs),
    )
    save_cloud_storage_def(
        _STORAGE_DEF_NAME,
        CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_LIBCLOUD,
            provider="s3",
            container="atbu-test-bucket-01",
            storage_key=_FAKE_ACCESS_KEY_ID,
            storage_secret=_FAKE_SECRET,
            other_driver_kv_pairs={CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "us-west-2"},
        ),
    )
    assert captured["interface"] == CONFIG_INTERFACE_TYPE_LIBCLOUD
    assert captured["provider"] == "s3"
    driver_kv_pairs = captured["driver_kv_pairs"]
    assert driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION] == "us-west-2"
    assert driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY] == _FAKE_ACCESS_KEY_ID
    assert bytes(driver_kv_pairs[CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET]) == (
        _FAKE_SECRET.encode("utf-8")
    )


def test_backups_use_the_saved_region():
    """The saved storage definition's region reaches libcloud's S3 driver
    (no network: creating the driver sends nothing)."""
    interface = LibCloudStorageInterface(
        storage_def={
            CONFIG_VALUE_NAME_PROVIDER: "s3",
            CONFIG_SECTION_DRIVER: {
                CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: _FAKE_ACCESS_KEY_ID,
                CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET: _FAKE_SECRET,
                CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "eu-west-2",
            },
        }
    )
    assert interface.storage_driver.region_name == "eu-west-2"


def test_aws_provider_accepted_on_command_line():
    args = create_argparse().parse_args(
        ["cloud", "setup", _STORAGE_DEF_NAME, "--provider", CLOUD_PROVIDER_AWS]
    )
    assert args.provider == CLOUD_PROVIDER_AWS


#
# The sign-in pieces that need no AWS.
#


def test_pkce_code_verifier_and_challenge():
    verifier = make_code_verifier()
    assert len(verifier) == AWS_CODE_VERIFIER_LENGTH
    assert set(verifier) <= set(AWS_CODE_VERIFIER_CHARACTERS)
    assert make_code_verifier() != verifier
    challenge = code_challenge_from_verifier(verifier)
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
    assert challenge == expected.rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_dpop_header_is_signed_with_its_key():
    private_key = ec.generate_private_key(ec.SECP256R1())
    url = "https://signin.example.com/v1/token"

    header_text, payload_text, signature_text = build_dpop_header(private_key, url).split(".")

    header = json.loads(_b64url_decode(header_text))
    payload = json.loads(_b64url_decode(payload_text))
    assert header["typ"] == "dpop+jwt"
    assert header["alg"] == "ES256"
    assert payload["htm"] == "POST"
    assert payload["htu"] == url
    assert abs(payload["iat"] - time.time()) < 60
    # The JWK is the key's public key, and the signature (raw r || s)
    # verifies with it.
    public_numbers = private_key.public_key().public_numbers()
    assert _b64url_decode(header["jwk"]["x"]) == public_numbers.x.to_bytes(32, "big")
    assert _b64url_decode(header["jwk"]["y"]) == public_numbers.y.to_bytes(32, "big")
    signature = _b64url_decode(signature_text)
    assert len(signature) == 64
    der_signature = encode_dss_signature(
        int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    )
    private_key.public_key().verify(
        der_signature,
        f"{header_text}.{payload_text}".encode("ascii"),
        ec.ECDSA(hashes.SHA256()),
    )


def _get(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as ex:
        return ex.code


def test_reply_page_takes_only_this_sign_in_reply():
    receiver = _SignInReplyReceiver(expected_state="test-state-01")
    try:
        assert receiver.redirect_uri.startswith("http://127.0.0.1:")
        assert receiver.redirect_uri.endswith(AWS_SIGN_IN_REDIRECT_PATH)
        # Another sign-in's reply, or another page: refused, still waiting.
        assert _get(f"{receiver.redirect_uri}?state=test-other-state&code=test-code") == 400
        assert _get(receiver.redirect_uri.replace(AWS_SIGN_IN_REDIRECT_PATH, "/other")) == 404
        assert receiver.wait(0) is None
        assert _get(f"{receiver.redirect_uri}?state=test-state-01&code=test-code-01") == 200
        assert check_sign_in_reply(receiver.wait(5)) == "test-code-01"
    finally:
        receiver.close()


@pytest.mark.parametrize(
    "reply,expected_message",
    [
        (None, "No reply from the AWS sign-in within 300 seconds"),
        (
            {"state": "test-state-01", "error": "access_denied"},
            r"canceled, or access was denied \(access_denied\)\. Nothing was created",
        ),
        (
            {"state": "test-state-01", "error": "test_error", "error_description": "Test: denied."},
            r"\(test_error\)\. Test: denied\. Nothing was created",
        ),
    ],
)
def test_failed_sign_in_is_a_clear_error(reply, expected_message):
    with pytest.raises(InvalidCommandLineArgument, match=expected_message):
        check_sign_in_reply(reply)


#
# AwsApi with fake boto3 clients.
#


def _client_error(code: str, operation: str = "TestOperation") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"Test: {code}."}}, operation)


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


class _FakeS3Client:
    """Fails list_objects_v2 with error_code error_count times, then works."""

    def __init__(self, error_count: int = 0, error_code: str = "InvalidAccessKeyId"):
        self.error_count = error_count
        self.error_code = error_code
        self.calls = []

    def list_objects_v2(self, **kwargs):
        self.calls.append(("list_objects_v2", kwargs))
        if len(self.calls) <= self.error_count:
            raise _client_error(self.error_code, "ListObjectsV2")
        return {}

    def create_bucket(self, **kwargs):
        self.calls.append(("create_bucket", kwargs))
        if self.error_code == "BucketAlreadyExists":
            raise _client_error(self.error_code, "CreateBucket")

    def put_public_access_block(self, **kwargs):
        self.calls.append(("put_public_access_block", kwargs))

    def put_bucket_versioning(self, **kwargs):
        self.calls.append(("put_bucket_versioning", kwargs))


def _api_with_limited_client(monkeypatch, fake_s3):
    fake_time = _FakeTime()
    monkeypatch.setattr(cloud_setup, "time", fake_time)
    api = AwsApi()
    monkeypatch.setattr(api, "_limited_s3_client", lambda *args: fake_s3)
    return api, fake_time


def test_wait_for_key_waits_until_new_key_works(monkeypatch, capsys):
    fake_s3 = _FakeS3Client(error_count=4)
    api, fake_time = _api_with_limited_client(monkeypatch, fake_s3)

    api.wait_for_key(_FAKE_ACCESS_KEY_ID, _FAKE_SECRET, "atbu-test-bucket-01", "us-west-2")

    assert len(fake_s3.calls) == 5
    assert fake_time.sleeps == [CLOUD_PROPAGATION_RETRY_SECONDS] * 4
    assert "Waiting for the backup credential to be ready..." in capsys.readouterr().out


def test_wait_for_key_times_out(monkeypatch):
    fake_s3 = _FakeS3Client(error_count=1000, error_code="AccessDenied")
    api, _ = _api_with_limited_client(monkeypatch, fake_s3)

    with pytest.raises(InvalidCommandLineArgument, match="did not take effect"):
        api.wait_for_key(_FAKE_ACCESS_KEY_ID, _FAKE_SECRET, "atbu-test-bucket-01", "us-west-2")
    max_call_count = CLOUD_PROPAGATION_TIMEOUT_SECONDS // CLOUD_PROPAGATION_RETRY_SECONDS + 2
    assert len(fake_s3.calls) <= max_call_count


def test_wait_for_key_other_error_not_retried(monkeypatch):
    fake_s3 = _FakeS3Client(error_count=1, error_code="NoSuchBucket")
    api, fake_time = _api_with_limited_client(monkeypatch, fake_s3)

    with pytest.raises(InvalidCommandLineArgument, match="NoSuchBucket"):
        api.wait_for_key(_FAKE_ACCESS_KEY_ID, _FAKE_SECRET, "atbu-test-bucket-01", "us-west-2")
    assert fake_time.sleeps == []


def _api_with_fake_clients(monkeypatch, clients: dict):
    """An AwsApi whose _client(service_name, region) returns clients[service_name]
    and records the region."""
    api = AwsApi()
    api.client_regions = []

    def _client(service_name, region="us-west-2"):
        api.client_regions.append((service_name, region))
        return clients[service_name]

    monkeypatch.setattr(api, "_client", _client)
    return api


@pytest.mark.parametrize("region", ["us-west-2", "us-east-1"])
def test_create_bucket_versioning_on_and_public_access_blocked(monkeypatch, region):
    fake_s3 = _FakeS3Client()
    api = _api_with_fake_clients(monkeypatch, {"s3": fake_s3})

    api.create_bucket("atbu-test-bucket-01", region)

    assert api.client_regions == [("s3", region)]
    create_kwargs = fake_s3.calls[0][1]
    if region == "us-east-1":
        # The default region must not be given as a location.
        assert "CreateBucketConfiguration" not in create_kwargs
    else:
        assert create_kwargs["CreateBucketConfiguration"] == {"LocationConstraint": region}
    assert fake_s3.calls[1][0] == "put_public_access_block"
    assert all(fake_s3.calls[1][1]["PublicAccessBlockConfiguration"].values())
    assert fake_s3.calls[2] == (
        "put_bucket_versioning",
        {"Bucket": "atbu-test-bucket-01", "VersioningConfiguration": {"Status": "Enabled"}},
    )


def test_create_bucket_that_exists_is_a_clear_error(monkeypatch):
    fake_s3 = _FakeS3Client(error_code="BucketAlreadyExists")
    api = _api_with_fake_clients(monkeypatch, {"s3": fake_s3})

    with pytest.raises(InvalidCommandLineArgument, match="already exists: atbu-test-bucket-01"):
        api.create_bucket("atbu-test-bucket-01", "us-west-2")
    assert [c[0] for c in fake_s3.calls] == ["create_bucket"]


class _FakeIamClient:
    def __init__(self, existing_policies=()):
        self.existing_policies = set(existing_policies)
        self.calls = []

    def get_user_policy(self, UserName, PolicyName):  # pylint: disable=invalid-name
        self.calls.append(("get_user_policy", UserName, PolicyName))
        if (UserName, PolicyName) not in self.existing_policies:
            raise _client_error("NoSuchEntity", "GetUserPolicy")
        return {}

    def put_user_policy(self, **kwargs):
        self.calls.append(("put_user_policy", kwargs["UserName"], kwargs["PolicyName"]))

    def create_user(self, **kwargs):
        self.calls.append(("create_user", kwargs["UserName"], kwargs.get("Tags")))


def test_create_user_tags_use_only_allowed_characters(monkeypatch):
    fake_iam = _FakeIamClient()
    api = _api_with_fake_clients(monkeypatch, {"iam": fake_iam})

    api.create_user("atbu-test-user-01", "atbu-test-bucket-01")

    (_, user_name, tags), = fake_iam.calls
    assert user_name == "atbu-test-user-01"
    assert tags
    for tag in tags:
        # AWS: [\p{L}\p{Z}\p{N}_.:/=+\-@]* (letters, spaces, digits, _.:/=+-@).
        assert re.fullmatch(r"[\w .:/=+\-@]{1,256}", tag["Value"]), tag["Value"]
        assert re.fullmatch(r"[\w .:/=+\-@]{1,128}", tag["Key"]), tag["Key"]
        assert "atbu-test-bucket-01" in tag["Value"]


def test_add_user_policy_never_replaces_one(monkeypatch):
    fake_iam = _FakeIamClient(existing_policies=[("atbu-test-user-01", "atbu-test-policy")])
    api = _api_with_fake_clients(monkeypatch, {"iam": fake_iam})

    with pytest.raises(InvalidCommandLineArgument, match="already has a policy"):
        api.add_user_policy("atbu-test-user-01", "atbu-test-policy", "{}")
    api.add_user_policy("atbu-test-user-02", "atbu-test-policy", "{}")

    assert [c for c in fake_iam.calls if c[0] == "put_user_policy"] == [
        ("put_user_policy", "atbu-test-user-02", "atbu-test-policy")
    ]


class _FakeSignInClient:
    def __init__(self, revoke_error=None, revoke_result_errors=None):
        self.revoke_error = revoke_error
        self.revoke_result_errors = revoke_result_errors or []
        self.calls = []

    def batch_revoke_sessions(self, **kwargs):
        self.calls.append(("batch_revoke_sessions", kwargs["sessionArns"]))
        if self.revoke_error is not None:
            raise self.revoke_error
        return {"revokedSessions": [], "errors": self.revoke_result_errors}

    def create_o_auth2_token(self, tokenInput):  # pylint: disable=invalid-name
        self.calls.append(("create_o_auth2_token", tokenInput["grantType"]))
        return {
            "tokenOutput": {
                "accessToken": {
                    "accessKeyId": "ASIATESTDATA00000002",
                    "secretAccessKey": "test-data-refreshed-secret",
                    "sessionToken": "test-data-refreshed-session-token",
                },
                "refreshToken": "test-data-refresh-token-02",
                "expiresIn": 900,
            }
        }


def _signed_in_api(monkeypatch, fake_signin, session_arn=_TEST_SESSION_ARN):
    api = _api_with_fake_clients(monkeypatch, {"signin": fake_signin})
    api._access_token = {"accessKeyId": "ASIATESTDATA00000001"}
    api._refresh_token = "test-data-refresh-token-01"
    api._session_arn = session_arn
    return api


def test_sign_out_revokes_the_sign_in_session(monkeypatch, capsys):
    fake_signin = _FakeSignInClient()
    api = _signed_in_api(monkeypatch, fake_signin)

    api.sign_out()

    assert fake_signin.calls == [("batch_revoke_sessions", [_TEST_SESSION_ARN])]
    assert "AWS sign-in session of OakChet Backup was revoked" in capsys.readouterr().out
    # The sign-in is forgotten: signing out again does nothing.
    assert api._access_token is None and api._refresh_token is None
    api.sign_out()
    assert len(fake_signin.calls) == 1


@pytest.mark.parametrize(
    "revoke_error,revoke_result_errors,session_arn",
    [
        (_client_error("AccessDenied", "BatchRevokeSessions"), None, _TEST_SESSION_ARN),
        (None, [{"code": "TestError", "message": "Test: not revoked."}], _TEST_SESSION_ARN),
        (None, None, None),
    ],
)
def test_sign_out_failure_is_reported_not_raised(
    monkeypatch, capsys, revoke_error, revoke_result_errors, session_arn
):
    fake_signin = _FakeSignInClient(revoke_error, revoke_result_errors)
    api = _signed_in_api(monkeypatch, fake_signin, session_arn=session_arn)

    api.sign_out()

    output = capsys.readouterr().out
    assert "Could not revoke the AWS sign-in session" in output
    assert "temporary credentials expire" in output
    assert api._access_token is None and api._refresh_token is None


def test_sign_out_when_not_signed_in_does_nothing(monkeypatch, capsys):
    fake_signin = _FakeSignInClient()
    api = _api_with_fake_clients(monkeypatch, {"signin": fake_signin})

    api.sign_out()

    assert fake_signin.calls == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("seconds_left,expect_refresh", [(60, True), (600, False)])
def test_credentials_refreshed_when_they_expire_soon(seconds_left, expect_refresh):
    fake_signin = _FakeSignInClient()
    api = AwsApi()
    api._signin_client = fake_signin
    api._access_token = {
        "accessKeyId": "ASIATESTDATA00000001",
        "secretAccessKey": "test-data-secret",
        "sessionToken": "test-data-session-token",
    }
    api._refresh_token = "test-data-refresh-token-01"
    api._credentials_expire_time = time.monotonic() + seconds_left

    # Creating a client sends nothing.
    client = api._client("sts")

    refreshed = fake_signin.calls == [("create_o_auth2_token", "refresh_token")]
    assert refreshed == expect_refresh
    expected_key_id = "ASIATESTDATA00000002" if expect_refresh else "ASIATESTDATA00000001"
    assert client._request_signer._credentials.access_key == expected_key_id
    if expect_refresh:
        assert api._refresh_token == "test-data-refresh-token-02"
