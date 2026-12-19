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
r"""'atbu cloud add' (a credential the user already has) and the first page
of 'atbu cloud setup', with fakes: no cloud, no keyring. Checks reading each
kind of credential file, the prompts, the check before saving, what is saved,
and the offer to delete the file.
"""

import json

import pytest

from atbu.common.exception import InvalidCommandLineArgument
from oakchet_backup.backup import cloud_setup, cloud_setup_existing, creds_cmdline
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.constants import (
    CLOUD_PROVIDER_AWS,
    CLOUD_PROVIDER_AZURE,
    CLOUD_PROVIDER_GCS,
    CONFIG_INTERFACE_TYPE_AZURE,
    CONFIG_INTERFACE_TYPE_GOOGLE,
    CONFIG_INTERFACE_TYPE_LIBCLOUD,
    CONFIG_PASSWORD_KIND_ACTUAL,
    CONFIG_PASSWORD_TYPE,
    CONFIG_SECTION_DRIVER,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION,
)
from oakchet_backup.backup.credentials import CredentialByteArray
from oakchet_backup.backup.cloud_setup import CloudSetupResult
from oakchet_backup.backup.cloud_setup_existing import (
    ATBU_CREDENTIAL_FILE_VERSION,
    CREDENTIAL_CHECK_PREFIX,
    ExistingCredential,
    ExistingCredentialSetup,
    azure_sas_warning,
    check_credential,
    credential_to_setup_result,
    is_azure_sas_refused_error,
    is_not_found_error,
    parse_azure_sas,
    read_credential_file,
)
from oakchet_backup.backup.storage_interface.azure import AzureStorageInterface
from oakchet_backup.backup.storage_interface.libcloud import LibCloudStorageInterface

# Test data only.
_STORAGE_DEF_NAME = "test_backup-01"
_AWS_KEY_ID = "AKIATESTDATA00000001"
_AWS_SECRET = "test-data-secret-access-key"
_AZURE_SAS = "sv=2024-11-04&si=test-policy&sr=c&sig=test-data-signature"
_GOOGLE_EMAIL = "atbu-test-sa-01@test-project-01.iam.gserviceaccount.example"
_GOOGLE_PRIVATE_KEY = "test-data-private-key"


def _write_json(tmp_path, name: str, data: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def _atbu_credential(**values) -> dict:
    return {"atbu_credential_version": ATBU_CREDENTIAL_FILE_VERSION, **values}


_AWS_ATBU_CREDENTIAL = _atbu_credential(
    provider="aws",
    container="atbu-test-bucket-01",
    region="us-west-2",
    key=_AWS_KEY_ID,
    secret=_AWS_SECRET,
)


#
# Reading credential files.
#


@pytest.mark.parametrize(
    "values,expected",
    [
        (
            _AWS_ATBU_CREDENTIAL,
            ("aws", "atbu-test-bucket-01", _AWS_KEY_ID, _AWS_SECRET, "us-west-2", None),
        ),
        (
            _atbu_credential(
                provider="azure", container="atbu-test-container-01", key="sttest01",
                secret=_AZURE_SAS,
            ),
            ("azure", "atbu-test-container-01", "sttest01", _AZURE_SAS, None, None),
        ),
        (
            _atbu_credential(
                provider="gcs", container="atbu-test-bucket-01", key=_GOOGLE_EMAIL,
                secret=_GOOGLE_PRIVATE_KEY, project="test-project-01",
            ),
            ("gcs", "atbu-test-bucket-01", _GOOGLE_EMAIL, _GOOGLE_PRIVATE_KEY, None,
             "test-project-01"),
        ),
    ],
)
def test_atbu_credential_file_read(tmp_path, values, expected):
    path = _write_json(tmp_path, "atbu-test-credential.json", values)

    credential = read_credential_file(path)

    assert (
        credential.provider,
        credential.container,
        credential.key,
        credential.secret,
        credential.region,
        credential.project,
    ) == expected
    assert credential.file_path == path


@pytest.mark.parametrize(
    "version_name", ["oakchet_backup_credential_version", "atbu_credential_version"]
)
def test_credential_file_read_with_new_or_old_version_name(tmp_path, version_name):
    values = {k: v for k, v in _AWS_ATBU_CREDENTIAL.items() if k != "atbu_credential_version"}
    values[version_name] = ATBU_CREDENTIAL_FILE_VERSION
    path = _write_json(tmp_path, "test-credential.json", values)

    credential = read_credential_file(path)

    assert (credential.provider, credential.container, credential.key) == (
        "aws",
        "atbu-test-bucket-01",
        _AWS_KEY_ID,
    )


@pytest.mark.parametrize(
    "values,expected_message",
    [
        ({**_AWS_ATBU_CREDENTIAL, "atbu_credential_version": 2}, "has version 2"),
        (
            {
                **{k: v for k, v in _AWS_ATBU_CREDENTIAL.items() if k != "atbu_credential_version"},
                "oakchet_backup_credential_version": 2,
            },
            "has version 2",
        ),
        ({**_AWS_ATBU_CREDENTIAL, "provider": "test-provider"}, "Unknown cloud provider"),
        ({k: v for k, v in _AWS_ATBU_CREDENTIAL.items() if k != "region"}, "missing region"),
        ({k: v for k, v in _AWS_ATBU_CREDENTIAL.items() if k != "secret"}, "missing secret"),
    ],
)
def test_bad_atbu_credential_file_refused(tmp_path, values, expected_message):
    path = _write_json(tmp_path, "atbu-test-credential.json", values)

    with pytest.raises(InvalidCommandLineArgument, match=expected_message):
        read_credential_file(path)


def test_google_key_file_read(tmp_path):
    path = _write_json(
        tmp_path,
        "test-key.json",
        {
            "type": "service_account",
            "project_id": "test-project-01",
            "client_email": _GOOGLE_EMAIL,
            "private_key": _GOOGLE_PRIVATE_KEY,
        },
    )

    credential = read_credential_file(path)

    assert credential.provider == CLOUD_PROVIDER_GCS
    assert (credential.key, credential.secret) == (_GOOGLE_EMAIL, _GOOGLE_PRIVATE_KEY)
    assert credential.project == "test-project-01"
    assert credential.container is None


@pytest.mark.parametrize(
    "text",
    [
        f"Access key ID,Secret access key\n{_AWS_KEY_ID},{_AWS_SECRET}\n",
        # With a byte order mark and more columns.
        f"﻿User name,Access key ID,Secret access key\ntest-user,{_AWS_KEY_ID},{_AWS_SECRET}\n",
    ],
)
def test_aws_access_key_csv_read(tmp_path, text):
    path = tmp_path / "test_accessKeys.csv"
    path.write_text(text, encoding="utf-8")

    credential = read_credential_file(str(path))

    assert credential.provider == CLOUD_PROVIDER_AWS
    assert (credential.key, credential.secret) == (_AWS_KEY_ID, _AWS_SECRET)
    assert credential.region is None


@pytest.mark.parametrize(
    "content,expected_message",
    [
        ("not a credential\n", "not a credential file OakChet Backup knows"),
        (json.dumps({"test": "data"}), "not a credential file OakChet Backup knows"),
        ("x" * (65 * 1024), "too big"),
    ],
)
def test_other_files_refused(tmp_path, content, expected_message):
    path = tmp_path / "test-other.txt"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(InvalidCommandLineArgument, match=expected_message):
        read_credential_file(str(path))


def test_missing_file_refused(tmp_path):
    with pytest.raises(InvalidCommandLineArgument, match="not found"):
        read_credential_file(str(tmp_path / "test-missing.json"))


#
# Azure SAS.
#


def test_azure_sas_url_and_sas_parsed():
    assert parse_azure_sas(
        f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"
    ) == ("sttest01", "atbu-test-container-01", _AZURE_SAS)
    assert parse_azure_sas(f"?{_AZURE_SAS}") == (None, None, _AZURE_SAS)
    assert parse_azure_sas(f"  {_AZURE_SAS}  ") == (None, None, _AZURE_SAS)


def test_azure_sas_that_allows_overwrite_or_delete_warned():
    assert azure_sas_warning("sv=2024-11-04&sp=rcl&sig=test") is None
    # A stored access policy does not show its permissions.
    assert azure_sas_warning(_AZURE_SAS) is None
    assert "be overwritten and deleted (permissions 'racwdl')" in azure_sas_warning(
        "sv=2024-11-04&sp=racwdl&sig=test"
    )
    assert "be deleted (permissions 'rcdl')" in azure_sas_warning("sv=2024-11-04&sp=rcdl&sig=test")


def test_azure_account_key_warned(monkeypatch, capsys):
    # Test data shaped like an account key (base64, ending in "==").
    account_key = "dGVzdC1kYXRhLWFjY291bnQta2V5LW5vdC1yZWFs" + "A" * 46 + "=="
    assert "looks like a storage account key" in azure_sas_warning(account_key)

    # Accepted, with the warning: the user may choose an account key.
    recorder = _Recorder()
    _feed_input(monkeypatch, ["sttest01", "atbu-test-container-01"])
    _feed_secrets(monkeypatch, [account_key])

    assert _setup(recorder, provider=CLOUD_PROVIDER_AZURE).run()

    output = capsys.readouterr().out
    assert "full\naccess to every container in the account, including deleting backups." in output
    assert account_key not in output
    assert recorder.saved[0][1].storage_secret == account_key


#
# What is saved, and the check.
#


def test_setup_result_for_each_provider():
    aws = credential_to_setup_result(
        ExistingCredential("aws", "atbu-test-bucket-01", _AWS_KEY_ID, _AWS_SECRET, "eu-west-2")
    )
    assert (aws.interface, aws.provider) == (CONFIG_INTERFACE_TYPE_LIBCLOUD, "s3")
    assert aws.other_driver_kv_pairs == {CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "eu-west-2"}

    azure = credential_to_setup_result(
        ExistingCredential("azure", "atbu-test-container-01", "sttest01", _AZURE_SAS)
    )
    assert (azure.interface, azure.provider) == (CONFIG_INTERFACE_TYPE_AZURE, "azure_blobs")
    assert (azure.storage_key, azure.storage_secret) == ("sttest01", _AZURE_SAS)
    assert azure.other_driver_kv_pairs == {}

    gcs = credential_to_setup_result(
        ExistingCredential(
            "gcs", "atbu-test-bucket-01", _GOOGLE_EMAIL, _GOOGLE_PRIVATE_KEY,
            project="test-project-01",
        )
    )
    assert (gcs.interface, gcs.provider) == (CONFIG_INTERFACE_TYPE_GOOGLE, "google_storage")
    assert gcs.other_driver_kv_pairs == {
        CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT: "test-project-01"
    }


class _FakeContainer:
    def __init__(self):
        self.prefixes = []

    def list_objects(self, prefix=None):
        self.prefixes.append(prefix)
        return []


class _FakeStorageInterface:
    def __init__(self, container):
        self.container = container
        self.container_names = []

    def get_container(self, container_name):
        self.container_names.append(container_name)
        return self.container


def test_check_lists_only_a_random_prefix(monkeypatch):
    # pylint: disable=import-outside-toplevel
    from oakchet_backup.backup.storage_interface import base

    container = _FakeContainer()
    storage_interface = _FakeStorageInterface(container)
    storage_defs = []

    class _FakeFactory:
        def __init__(self, storage_def_dict):
            storage_defs.append(storage_def_dict)

        def create_storage_interface(self):
            return storage_interface

    monkeypatch.setattr(base, "StorageInterfaceFactory", _FakeFactory)
    result = credential_to_setup_result(
        ExistingCredential("aws", "atbu-test-bucket-01", _AWS_KEY_ID, _AWS_SECRET, "us-west-2")
    )

    check_credential(result)
    check_credential(result)

    assert storage_interface.container_names == ["atbu-test-bucket-01"] * 2
    assert all(p.startswith(CREDENTIAL_CHECK_PREFIX) for p in container.prefixes)
    assert container.prefixes[0] != container.prefixes[1]
    driver = storage_defs[0][CONFIG_SECTION_DRIVER]
    assert driver[CONFIG_PASSWORD_TYPE] == CONFIG_PASSWORD_KIND_ACTUAL
    assert driver[CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION] == "us-west-2"


def _check_storage_def(result: CloudSetupResult) -> dict:
    """The storage definition check_credential builds, captured."""
    # pylint: disable=import-outside-toplevel
    from oakchet_backup.backup.storage_interface import base

    captured = {}

    class _CapturingFactory:
        def __init__(self, storage_def_dict):
            captured.update(storage_def_dict)

        def create_storage_interface(self):
            return _FakeStorageInterface(_FakeContainer())

    original = base.StorageInterfaceFactory
    base.StorageInterfaceFactory = _CapturingFactory
    try:
        check_credential(result)
    finally:
        base.StorageInterfaceFactory = original
    return captured


def test_checked_storage_def_accepted_by_backup_interfaces():
    """The storage definitions the check builds are accepted by the storage
    interfaces backups use (creating them sends nothing)."""
    aws_def = _check_storage_def(
        credential_to_setup_result(
            ExistingCredential("aws", "atbu-test-bucket-01", _AWS_KEY_ID, _AWS_SECRET, "eu-west-2")
        )
    )
    assert LibCloudStorageInterface(aws_def).storage_driver.region_name == "eu-west-2"
    azure_def = _check_storage_def(
        credential_to_setup_result(
            ExistingCredential("azure", "atbu-test-container-01", "sttest01", _AZURE_SAS)
        )
    )
    azure_interface = AzureStorageInterface(azure_def)
    assert azure_interface.blob_service_client.account_name == "sttest01"


#
# The 'cloud add' steps.
#


def _feed_input(monkeypatch, answers: list[str]):
    answers_iter = iter(answers)

    def _input(prompt=""):
        try:
            return next(answers_iter)
        except StopIteration:
            pytest.fail(f"Unexpected prompt: {prompt}")

    monkeypatch.setattr("builtins.input", _input)


def _feed_secrets(monkeypatch, secrets: list[str]):
    secrets_iter = iter(secrets)
    prompts = []

    def _password_prompt(what=None, hidden=True, allow_blank=False):
        prompts.append((what, hidden))
        return CredentialByteArray(next(secrets_iter).encode("utf-8"))

    monkeypatch.setattr(creds_cmdline, "password_prompt", _password_prompt)
    return prompts


class _Recorder:
    def __init__(self, check_failures: int = 0, region: str = "us-west-2", check_errors=None):
        self.check_failures = check_failures
        self.region = region
        # Exceptions the first checks raise, one per check.
        self.check_errors = list(check_errors or [])
        self.checked = []
        self.saved = []
        self.region_requests = []

    def check(self, result):
        self.checked.append(result)
        if self.check_errors:
            raise self.check_errors.pop(0)
        if len(self.checked) <= self.check_failures:
            raise RuntimeError("Test: access denied.")

    def save(self, name, result):
        self.saved.append((name, result))

    def find_region(self, key, secret, bucket):
        self.region_requests.append(bucket)
        return self.region


def _setup(recorder, provider=None, file_path=None) -> ExistingCredentialSetup:
    return ExistingCredentialSetup(
        storage_def_name=_STORAGE_DEF_NAME,
        save_storage_def_func=recorder.save,
        provider=provider,
        file_path=file_path,
        check_func=recorder.check,
        find_region_func=recorder.find_region,
    )


@pytest.mark.parametrize("delete_answer,is_deleted", [("y", True), ("", False), ("n", False)])
def test_atbu_credential_file_saved_then_deletion_offered(
    monkeypatch, tmp_path, capsys, delete_answer, is_deleted
):
    path = _write_json(tmp_path, "atbu-test-credential.json", _AWS_ATBU_CREDENTIAL)
    recorder = _Recorder()
    _feed_input(monkeypatch, [delete_answer])

    assert _setup(recorder, file_path=path).run()

    expected = credential_to_setup_result(
        ExistingCredential("aws", "atbu-test-bucket-01", _AWS_KEY_ID, _AWS_SECRET, "us-west-2")
    )
    assert recorder.checked == [expected]
    assert recorder.saved == [(_STORAGE_DEF_NAME, expected)]
    # The region came from the file.
    assert recorder.region_requests == []
    assert (tmp_path / "atbu-test-credential.json").exists() != is_deleted
    assert _AWS_SECRET not in capsys.readouterr().out


def test_aws_csv_asks_bucket_and_finds_region(monkeypatch, tmp_path, capsys):
    path = tmp_path / "test_accessKeys.csv"
    path.write_text(f"Access key ID,Secret access key\n{_AWS_KEY_ID},{_AWS_SECRET}\n")
    recorder = _Recorder(region="eu-west-2")
    _feed_input(monkeypatch, ["atbu-test-bucket-01", "n"])

    assert _setup(recorder, file_path=str(path)).run()

    assert recorder.region_requests == ["atbu-test-bucket-01"]
    assert "Bucket atbu-test-bucket-01 is in region eu-west-2." in capsys.readouterr().out
    assert recorder.saved[0][1].other_driver_kv_pairs == {
        CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "eu-west-2"
    }


def test_aws_region_asked_when_not_found(monkeypatch):
    recorder = _Recorder(region=None)
    _feed_input(monkeypatch, ["atbu-test-bucket-01", "us-east-2"])
    prompts = _feed_secrets(monkeypatch, [_AWS_KEY_ID, _AWS_SECRET])

    assert _setup(recorder, provider=CLOUD_PROVIDER_AWS).run()

    # Both the key ID and the secret are asked in hidden prompts.
    assert prompts == [("the access key ID", True), ("the secret access key", True)]
    result = recorder.saved[0][1]
    assert (result.storage_key, result.storage_secret) == (_AWS_KEY_ID, _AWS_SECRET)
    assert result.other_driver_kv_pairs == {CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "us-east-2"}


def test_aws_region_not_supported_refused(monkeypatch):
    recorder = _Recorder(region="test-region-1")
    _feed_input(monkeypatch, ["atbu-test-bucket-01"])
    _feed_secrets(monkeypatch, [_AWS_KEY_ID, _AWS_SECRET])

    with pytest.raises(InvalidCommandLineArgument, match="not supported"):
        _setup(recorder, provider=CLOUD_PROVIDER_AWS).run()
    assert recorder.checked == [] and recorder.saved == []


def test_azure_sas_url_needs_no_other_answers(monkeypatch, capsys):
    recorder = _Recorder()
    _feed_input(monkeypatch, [])
    _feed_secrets(
        monkeypatch,
        [f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"],
    )

    assert _setup(recorder, provider=CLOUD_PROVIDER_AZURE).run()

    result = recorder.saved[0][1]
    assert (result.container, result.storage_key, result.storage_secret) == (
        "atbu-test-container-01",
        "sttest01",
        _AZURE_SAS,
    )
    assert _AZURE_SAS not in capsys.readouterr().out


def test_azure_sas_alone_asks_account_and_container(monkeypatch, capsys):
    recorder = _Recorder()
    _feed_input(monkeypatch, ["sttest01", "atbu-test-container-01"])
    _feed_secrets(monkeypatch, ["sv=2024-11-04&sp=rcwl&sig=test-data-signature"])

    assert _setup(recorder, provider=CLOUD_PROVIDER_AZURE).run()

    result = recorder.saved[0][1]
    assert (result.container, result.storage_key) == ("atbu-test-container-01", "sttest01")
    # 'w' lets backup files be overwritten: warned, not refused.
    assert "WARNING: this SAS allows backup files to be overwritten" in capsys.readouterr().out


def test_provider_asked_when_not_given(monkeypatch, tmp_path):
    key_path = _write_json(
        tmp_path,
        "test-key.json",
        {"type": "service_account", "client_email": _GOOGLE_EMAIL,
         "private_key": _GOOGLE_PRIVATE_KEY},
    )
    recorder = _Recorder()
    # Provider by name, then the key file, the bucket, and keep the file.
    _feed_input(monkeypatch, ["gcs", key_path, "atbu-test-bucket-01", "n"])

    assert _setup(recorder).run()

    result = recorder.saved[0][1]
    assert (result.provider, result.container, result.storage_key) == (
        "google_storage",
        "atbu-test-bucket-01",
        _GOOGLE_EMAIL,
    )


@pytest.mark.parametrize("retry_answer,is_saved", [("", True), ("n", False)])
def test_failed_check_can_be_retried(monkeypatch, tmp_path, capsys, retry_answer, is_saved):
    path = _write_json(tmp_path, "atbu-test-credential.json", _AWS_ATBU_CREDENTIAL)
    recorder = _Recorder(check_failures=1)
    _feed_input(monkeypatch, [retry_answer] + (["n"] if is_saved else []))

    assert _setup(recorder, file_path=path).run() == is_saved

    output = capsys.readouterr().out
    assert "The credential did not work: Test: access denied." in output
    assert len(recorder.checked) == (2 if is_saved else 1)
    assert len(recorder.saved) == (1 if is_saved else 0)
    if not is_saved:
        assert "Nothing was saved." in output
        # Not offered for deletion: nothing was saved.
        assert (tmp_path / "atbu-test-credential.json").exists()


def _azure_not_found():
    import azure.core.exceptions

    return azure.core.exceptions.ResourceNotFoundError("Test: the specified container does not exist.")


def test_is_not_found_error():
    import google.api_core.exceptions
    import libcloud.storage.types

    assert is_not_found_error(_azure_not_found())
    assert is_not_found_error(google.api_core.exceptions.NotFound("Test: no such bucket."))
    assert is_not_found_error(
        libcloud.storage.types.ContainerDoesNotExistError(
            value=None, driver=None, container_name="atbu-test-bucket-01"
        )
    )
    assert not is_not_found_error(RuntimeError("Test: access denied."))


def test_container_not_found_asks_name_again(monkeypatch, capsys):
    recorder = _Recorder(check_errors=[_azure_not_found()])
    _feed_input(monkeypatch, ["atbu-test-container-02"])
    _feed_secrets(
        monkeypatch,
        [f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"],
    )

    assert _setup(recorder, provider=CLOUD_PROVIDER_AZURE).run()

    output = capsys.readouterr().out
    assert (
        "Container 'atbu-test-container-01' was not found in storage account 'sttest01'."
        in output
    )
    # Not the hint for a new credential, which does not fit.
    assert "can take a minute" not in output
    assert [r.container for r in recorder.checked] == [
        "atbu-test-container-01",
        "atbu-test-container-02",
    ]
    assert recorder.saved[0][1].container == "atbu-test-container-02"


def test_bucket_not_found_enter_stops(monkeypatch, tmp_path, capsys):
    import libcloud.storage.types

    path = _write_json(tmp_path, "atbu-test-credential.json", _AWS_ATBU_CREDENTIAL)
    not_found = libcloud.storage.types.ContainerDoesNotExistError(
        value=None, driver=None, container_name="atbu-test-bucket-01"
    )
    recorder = _Recorder(check_errors=[not_found])
    _feed_input(monkeypatch, [""])

    assert not _setup(recorder, file_path=path).run()

    output = capsys.readouterr().out
    assert "Bucket 'atbu-test-bucket-01' was not found." in output
    assert "Nothing was saved." in output
    assert recorder.saved == []


def test_aws_bucket_not_found_new_name_finds_region_again(monkeypatch, tmp_path):
    import libcloud.storage.types

    path = _write_json(tmp_path, "atbu-test-credential.json", _AWS_ATBU_CREDENTIAL)
    not_found = libcloud.storage.types.ContainerDoesNotExistError(
        value=None, driver=None, container_name="atbu-test-bucket-01"
    )
    recorder = _Recorder(region="eu-west-2", check_errors=[not_found])
    _feed_input(monkeypatch, ["atbu-test-bucket-02", "n"])

    assert _setup(recorder, file_path=path).run()

    # The file's region was for the first bucket.
    assert recorder.region_requests == ["atbu-test-bucket-02"]
    assert recorder.saved[0][1].other_driver_kv_pairs == {
        CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "eu-west-2"
    }


def test_azure_sas_refused_explains_and_asks_name_again(monkeypatch, capsys):
    import azure.core.exceptions

    refused = azure.core.exceptions.ClientAuthenticationError(
        "Test: server failed to authenticate the request."
    )
    assert is_azure_sas_refused_error(refused)
    assert not is_azure_sas_refused_error(_azure_not_found())
    recorder = _Recorder(check_errors=[refused])
    _feed_input(monkeypatch, ["atbu-test-container-02"])
    _feed_secrets(
        monkeypatch,
        [f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"],
    )

    assert _setup(recorder, provider=CLOUD_PROVIDER_AZURE).run()

    output = capsys.readouterr().out
    assert "The SAS did not work for container 'atbu-test-container-01'." in output
    assert "works only for the container it was made for" in output
    # Retrying the same SAS and container would not help.
    assert "can take a minute" not in output and "Try again?" not in output
    assert recorder.saved[0][1].container == "atbu-test-container-02"


def test_azure_prompt_names_the_portal_fields(monkeypatch, capsys):
    recorder = _Recorder()
    _feed_input(monkeypatch, [])
    prompts = _feed_secrets(
        monkeypatch,
        [f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"],
    )

    assert _setup(recorder, provider=CLOUD_PROVIDER_AZURE).run()

    output = capsys.readouterr().out
    assert '"Blob SAS URL"' in output and '"Blob SAS token"' in output
    assert prompts == [("the Blob SAS URL or token", True)]


def test_file_for_another_provider_refused(tmp_path):
    path = _write_json(tmp_path, "atbu-test-credential.json", _AWS_ATBU_CREDENTIAL)

    with pytest.raises(InvalidCommandLineArgument, match="for aws, not azure"):
        _setup(_Recorder(), provider=CLOUD_PROVIDER_AZURE, file_path=path).run()


#
# The first page of 'cloud setup', and the commands.
#


def _no_name_check(monkeypatch):
    # The name check reads the keyring; not needed here.
    monkeypatch.setattr(
        creds_cmdline, "check_new_storage_def_name", lambda storage_def_name: storage_def_name
    )


def test_setup_way_has_no_default(monkeypatch, capsys):
    _no_name_check(monkeypatch)
    runs = []
    monkeypatch.setattr(
        cloud_setup_existing.ExistingCredentialSetup, "run", lambda self: runs.append(self)
    )
    # Enter and an unknown answer ask again; then way 3.
    _feed_input(monkeypatch, ["", "4", "3"])
    args = create_argparse().parse_args(["cloud", "setup", _STORAGE_DEF_NAME])

    cloud_setup.handle_cloud(args)

    output = capsys.readouterr().out
    assert output.count("Please choose 1, 2 or 3.") == 2
    assert "OakChet Backup\n     will have broad access to your cloud account for a few minutes." in output
    assert len(runs) == 1


def test_setup_way_1_asks_provider_then_signs_in(monkeypatch):
    _no_name_check(monkeypatch)
    created = []
    monkeypatch.setattr(
        cloud_setup,
        "_create_setup_provider",
        lambda args, provider_name, storage_def_name: created.append(provider_name) or "test",
    )
    runs = []
    monkeypatch.setattr(cloud_setup, "run_cloud_setup", lambda **kwargs: runs.append(kwargs))
    _feed_input(monkeypatch, ["1", "aws"])
    args = create_argparse().parse_args(["cloud", "setup", _STORAGE_DEF_NAME])

    cloud_setup.handle_cloud(args)

    assert created == [CLOUD_PROVIDER_AWS]
    assert runs[0]["storage_def_name"] == _STORAGE_DEF_NAME


def test_setup_way_2_writes_script_then_adds_its_file(monkeypatch, tmp_path, capsys):
    _no_name_check(monkeypatch)
    setups = []

    def _run(self):
        setups.append((self.provider, self.file_path))
        return True

    monkeypatch.setattr(cloud_setup_existing.ExistingCredentialSetup, "run", _run)
    credential_path = _write_json(tmp_path, "atbu-test-credential.json", _AWS_ATBU_CREDENTIAL)
    script_folder = tmp_path / "scripts"
    script_folder.mkdir()
    # Way 2, the provider (asked: not given), then a path not found (asked
    # again), then the file, quoted as Windows' "Copy as path" gives it.
    _feed_input(
        monkeypatch,
        ["2", "aws", str(tmp_path / "test-not-there.json"), f'"{credential_path}"'],
    )
    args = create_argparse().parse_args(
        ["cloud", "setup", _STORAGE_DEF_NAME, "--out", str(script_folder)]
    )

    cloud_setup.handle_cloud(args)

    scripts = list(script_folder.iterdir())
    assert len(scripts) == 1 and scripts[0].name.endswith("-aws-setup.sh")
    output = capsys.readouterr().out
    assert "Come back here, and enter the downloaded file's path." in output
    assert "The file was not found:" in output
    assert setups == [(CLOUD_PROVIDER_AWS, credential_path)]
    assert "*** SETUP SUCCESS ***" in output


def test_setup_way_2_enter_stops(monkeypatch, tmp_path, capsys):
    _no_name_check(monkeypatch)
    runs = []
    monkeypatch.setattr(
        cloud_setup_existing.ExistingCredentialSetup, "run", lambda self: runs.append(self)
    )
    _feed_input(monkeypatch, ["2", ""])
    args = create_argparse().parse_args(
        ["cloud", "setup", _STORAGE_DEF_NAME, "--provider", "azure", "--out", str(tmp_path)]
    )

    cloud_setup.handle_cloud(args)

    output = capsys.readouterr().out
    assert "Nothing was saved." in output
    assert f"cloud add {_STORAGE_DEF_NAME} --file <the downloaded file>" in output
    assert runs == []


def _handle_cloud_catching_ctrl_c(args):
    # A Ctrl+C that escapes would stop pytest itself: fail the test instead.
    try:
        return cloud_setup.handle_cloud(args)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C was not handled: a traceback would be shown.")


def test_ctrl_c_stops_without_traceback(monkeypatch, capsys):
    _no_name_check(monkeypatch)

    def _ctrl_c(prompt=""):
        raise KeyboardInterrupt()

    monkeypatch.setattr("builtins.input", _ctrl_c)
    args = create_argparse().parse_args(["cloud", "setup", _STORAGE_DEF_NAME])

    assert _handle_cloud_catching_ctrl_c(args) == 1

    assert capsys.readouterr().out.endswith("\nStopped.\n")


def test_ctrl_c_while_creating_says_what_is_kept(monkeypatch, capsys):
    _no_name_check(monkeypatch)

    class _Provider:
        display_name = "Test"
        signed_out = False

        def sign_in(self):
            return "test-user@example.com"

        def next_choice(self):
            return None

        def check_plan(self):
            pass

        def describe_plan(self):
            return ["Create test bucket."]

        def apply(self):
            raise KeyboardInterrupt()

        def sign_out(self):
            _Provider.signed_out = True

    monkeypatch.setattr(
        cloud_setup, "_create_setup_provider", lambda args, provider_name, storage_def_name: _Provider()
    )
    _feed_input(monkeypatch, ["y", "y"])
    args = create_argparse().parse_args(["cloud", "create", _STORAGE_DEF_NAME, "--provider", "aws"])

    assert _handle_cloud_catching_ctrl_c(args) == 1

    output = capsys.readouterr().out
    assert "Anything already created is kept" in output
    assert output.endswith("\nStopped.\n")
    # The sign-in is still removed.
    assert _Provider.signed_out


def test_add_command_passes_provider_and_file(monkeypatch, capsys):
    _no_name_check(monkeypatch)
    setups = []

    def _run(self):
        setups.append((self.provider, self.file_path))
        return True

    monkeypatch.setattr(cloud_setup_existing.ExistingCredentialSetup, "run", _run)
    _feed_input(monkeypatch, [])
    args = create_argparse().parse_args(
        ["cloud", "add", _STORAGE_DEF_NAME, "--provider", "aws", "--file", "test-file.csv"]
    )

    cloud_setup.handle_cloud(args)

    assert setups == [(CLOUD_PROVIDER_AWS, "test-file.csv")]
    assert "*** SETUP SUCCESS ***" in capsys.readouterr().out


def test_create_command_skips_the_first_page(monkeypatch):
    _no_name_check(monkeypatch)
    created = []
    monkeypatch.setattr(
        cloud_setup,
        "_create_setup_provider",
        lambda args, provider_name, storage_def_name: created.append(provider_name) or "test",
    )
    monkeypatch.setattr(cloud_setup, "run_cloud_setup", lambda **kwargs: None)
    _feed_input(monkeypatch, [])
    args = create_argparse().parse_args(
        ["cloud", "create", _STORAGE_DEF_NAME, "--provider", "gcs"]
    )

    cloud_setup.handle_cloud(args)

    assert created == [CLOUD_PROVIDER_GCS]
