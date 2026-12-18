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
r"""'atbu cloud set-credential' (replace a destination's credential), with
fakes: no cloud, no keyring. Checks the new credential is for the same
destination, is checked before it is saved, what is saved, the hints on
revoking the old one, and the Azure SAS URL handling of
'atbu creds set-password <name> storage'.
"""

import json

import pytest

from atbu.common.exception import InvalidCommandLineArgument
from oakchet_backup.backup import cloud_set_credential, cloud_setup, creds_cmdline
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.constants import (
    CLOUD_PROVIDER_AWS,
    CLOUD_PROVIDER_AZURE,
    CLOUD_PROVIDER_GCS,
    CONFIG_INTERFACE_TYPE_AZURE,
    CONFIG_INTERFACE_TYPE_FILESYSTEM,
    CONFIG_INTERFACE_TYPE_GOOGLE,
    CONFIG_INTERFACE_TYPE_LIBCLOUD,
    CONFIG_SECTION_DRIVER,
    CONFIG_VALUE_NAME_CONTAINER,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION,
    CONFIG_VALUE_NAME_INTERFACE_TYPE,
    CONFIG_VALUE_NAME_PROVIDER,
)
from oakchet_backup.backup.exception import CredentialRequestInvalidError
from oakchet_backup.backup.credentials import CredentialByteArray
from oakchet_backup.backup.cloud_set_credential import (
    CredentialReplacement,
    mask_key,
    provider_of_storage_def,
)
from oakchet_backup.backup.cloud_setup_existing import ATBU_CREDENTIAL_FILE_VERSION

# Test data only.
_STORAGE_DEF_NAME = "test-backup-01"
_OLD_AWS_KEY_ID = "AKIATESTDATAOLD00001"
_NEW_AWS_KEY_ID = "AKIATESTDATANEW00002"
_NEW_AWS_SECRET = "test-data-new-secret-access-key"
_AZURE_SAS = "sv=2024-11-04&si=test-policy&sr=c&sig=test-data-signature"
_OLD_GOOGLE_EMAIL = "atbu-test-sa-01@test-project-01.iam.gserviceaccount.example"
_NEW_GOOGLE_PRIVATE_KEY = "test-data-new-private-key"


def _storage_def(interface, provider, container, key, **driver) -> dict:
    return {
        CONFIG_VALUE_NAME_INTERFACE_TYPE: interface,
        CONFIG_VALUE_NAME_PROVIDER: provider,
        CONFIG_VALUE_NAME_CONTAINER: container,
        CONFIG_SECTION_DRIVER: {CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: key, **driver},
    }


_AWS_DEF = _storage_def(
    CONFIG_INTERFACE_TYPE_LIBCLOUD, "s3", "atbu-test-bucket-01", _OLD_AWS_KEY_ID,
    **{CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "us-west-2"},
)
_AZURE_DEF = _storage_def(
    CONFIG_INTERFACE_TYPE_AZURE, "azure_blobs", "atbu-test-container-01", "sttest01"
)
_GOOGLE_DEF = _storage_def(
    CONFIG_INTERFACE_TYPE_GOOGLE, "google_storage", "atbu-test-bucket-01", _OLD_GOOGLE_EMAIL,
    **{CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT: "test-project-01"},
)
_OTHER_DEF = _storage_def(
    CONFIG_INTERFACE_TYPE_LIBCLOUD, "test_other_provider", "atbu-test-bucket-01", "test-old-key"
)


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

    def _password_prompt(what=None, hidden=True, allow_blank=False):
        assert hidden
        return CredentialByteArray(next(secrets_iter).encode("utf-8"))

    monkeypatch.setattr(creds_cmdline, "password_prompt", _password_prompt)


class _Recorder:
    def __init__(self, storage_def: dict, check_errors=None):
        self.storage_def = storage_def
        # Exceptions the first checks raise, one per check.
        self.check_errors = list(check_errors or [])
        self.checked = []
        self.replaced = []

    def read_storage_def(self, storage_def_name):
        return storage_def_name, json.loads(json.dumps(self.storage_def))

    def check(self, result):
        self.checked.append(result)
        if self.check_errors:
            raise self.check_errors.pop(0)

    def replace(self, storage_def_name, key, secret):
        self.replaced.append((storage_def_name, key, secret))


def _replacement(recorder, file_path=None) -> CredentialReplacement:
    return CredentialReplacement(
        storage_def_name=_STORAGE_DEF_NAME,
        file_path=file_path,
        read_storage_def_func=recorder.read_storage_def,
        check_func=recorder.check,
        replace_func=recorder.replace,
    )


def _write_json(tmp_path, name: str, data: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "storage_def,expected",
    [
        (_AWS_DEF, CLOUD_PROVIDER_AWS),
        (_AZURE_DEF, CLOUD_PROVIDER_AZURE),
        (_GOOGLE_DEF, CLOUD_PROVIDER_GCS),
        (_OTHER_DEF, None),
    ],
)
def test_provider_of_storage_def(storage_def, expected):
    assert provider_of_storage_def(storage_def) == expected


def test_mask_key():
    assert mask_key(_OLD_AWS_KEY_ID) == "AKIA...0001"
    # Too short to show any of it.
    assert mask_key("test-key") == "..."


def test_aws_key_replaced_and_old_key_revoke_hint(monkeypatch, capsys):
    recorder = _Recorder(_AWS_DEF)
    _feed_secrets(monkeypatch, [_NEW_AWS_KEY_ID, _NEW_AWS_SECRET])
    _feed_input(monkeypatch, [])

    assert _replacement(recorder).run()

    # Checked with the new credential, against the same bucket and region.
    assert len(recorder.checked) == 1
    result = recorder.checked[0]
    assert (result.interface, result.provider, result.container) == (
        CONFIG_INTERFACE_TYPE_LIBCLOUD, "s3", "atbu-test-bucket-01"
    )
    assert (result.storage_key, result.storage_secret) == (_NEW_AWS_KEY_ID, _NEW_AWS_SECRET)
    assert result.other_driver_kv_pairs == {CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: "us-west-2"}
    assert recorder.replaced == [(_STORAGE_DEF_NAME, _NEW_AWS_KEY_ID, _NEW_AWS_SECRET)]
    output = capsys.readouterr().out
    assert "The old access key AKIA...0001 still works" in output
    assert _OLD_AWS_KEY_ID not in output and _NEW_AWS_SECRET not in output


def test_aws_csv_replaced_then_deletion_offered(monkeypatch, tmp_path):
    path = tmp_path / "test_accessKeys.csv"
    path.write_text(f"Access key ID,Secret access key\n{_NEW_AWS_KEY_ID},{_NEW_AWS_SECRET}\n")
    recorder = _Recorder(_AWS_DEF)
    _feed_input(monkeypatch, ["y"])

    assert _replacement(recorder, file_path=str(path)).run()

    assert recorder.replaced == [(_STORAGE_DEF_NAME, _NEW_AWS_KEY_ID, _NEW_AWS_SECRET)]
    assert not path.exists()


def test_azure_sas_url_saved_as_token(monkeypatch, capsys):
    recorder = _Recorder(_AZURE_DEF)
    _feed_secrets(
        monkeypatch,
        [f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"],
    )
    _feed_input(monkeypatch, [])

    assert _replacement(recorder).run()

    assert recorder.replaced == [(_STORAGE_DEF_NAME, "sttest01", _AZURE_SAS)]
    assert "revoked by deleting the policy" in capsys.readouterr().out


def test_azure_sas_token_alone_uses_the_storage_account(monkeypatch):
    recorder = _Recorder(_AZURE_DEF)
    _feed_secrets(monkeypatch, [f"?{_AZURE_SAS}"])
    # No storage account or container asked.
    _feed_input(monkeypatch, [])

    assert _replacement(recorder).run()

    assert recorder.replaced == [(_STORAGE_DEF_NAME, "sttest01", _AZURE_SAS)]


def test_google_key_replaced(monkeypatch, tmp_path, capsys):
    path = _write_json(
        tmp_path,
        "test-key.json",
        {
            "type": "service_account",
            "client_email": _OLD_GOOGLE_EMAIL,
            "private_key": _NEW_GOOGLE_PRIVATE_KEY,
            "project_id": "test-project-01",
        },
    )
    recorder = _Recorder(_GOOGLE_DEF)
    _feed_input(monkeypatch, ["n"])

    assert _replacement(recorder, file_path=path).run()

    assert recorder.checked[0].other_driver_kv_pairs == {
        CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT: "test-project-01"
    }
    assert recorder.replaced == [(_STORAGE_DEF_NAME, _OLD_GOOGLE_EMAIL, _NEW_GOOGLE_PRIVATE_KEY)]
    assert f"The old key of service account {_OLD_GOOGLE_EMAIL} still works" in (
        capsys.readouterr().out
    )


def test_other_cloud_enter_keeps_the_key(monkeypatch, capsys):
    recorder = _Recorder(_OTHER_DEF)
    _feed_secrets(monkeypatch, ["", "test-new-secret"])
    _feed_input(monkeypatch, [])

    assert _replacement(recorder).run()

    assert recorder.replaced == [(_STORAGE_DEF_NAME, "test-old-key", "test-new-secret")]
    assert "revoke it in your cloud" in capsys.readouterr().out


def test_other_cloud_file_refused(tmp_path):
    recorder = _Recorder(_OTHER_DEF)

    with pytest.raises(InvalidCommandLineArgument, match="--file cannot be used"):
        _replacement(recorder, file_path=str(tmp_path / "test-file.json")).run()


@pytest.mark.parametrize(
    "storage_def,credential,expected_message",
    [
        (
            _AWS_DEF,
            {"provider": "aws", "container": "atbu-test-bucket-02", "region": "us-west-2"},
            "is for 'atbu-test-bucket-02', but 'test-backup-01' backs up to 'atbu-test-bucket-01'",
        ),
        (
            _AWS_DEF,
            {"provider": "aws", "container": "atbu-test-bucket-01", "region": "eu-west-2"},
            "is for region eu-west-2",
        ),
        (
            _AZURE_DEF,
            {"provider": "azure", "container": "atbu-test-container-01", "key": "sttest02"},
            "is for storage account 'sttest02'",
        ),
        (
            _GOOGLE_DEF,
            {"provider": "aws", "container": "atbu-test-bucket-01", "region": "us-west-2"},
            "is for aws, not gcs",
        ),
    ],
)
def test_credential_for_another_destination_refused(
    tmp_path, storage_def, credential, expected_message
):
    path = _write_json(
        tmp_path,
        "atbu-test-credential.json",
        {
            "atbu_credential_version": ATBU_CREDENTIAL_FILE_VERSION,
            "key": "test-key",
            "secret": "test-secret",
            **credential,
        },
    )
    recorder = _Recorder(storage_def)

    with pytest.raises(InvalidCommandLineArgument, match=expected_message):
        _replacement(recorder, file_path=path).run()

    assert recorder.checked == [] and recorder.replaced == []


def test_azure_sas_url_for_another_container_refused(monkeypatch):
    recorder = _Recorder(_AZURE_DEF)
    _feed_secrets(
        monkeypatch,
        [f"https://sttest01.blob.core.windows.net/atbu-test-container-02?{_AZURE_SAS}"],
    )

    with pytest.raises(InvalidCommandLineArgument, match="is for 'atbu-test-container-02'"):
        _replacement(recorder).run()

    assert recorder.replaced == []


def _azure_not_found():
    import azure.core.exceptions

    return azure.core.exceptions.ResourceNotFoundError("Test: the specified container does not exist.")


def _azure_sas_refused():
    import azure.core.exceptions

    return azure.core.exceptions.ClientAuthenticationError(
        "Test: server failed to authenticate the request."
    )


@pytest.mark.parametrize(
    "check_error,expected_message",
    [
        (_azure_not_found, "'atbu-test-container-01' was not found with this credential"),
        (_azure_sas_refused, "Azure refused the SAS for container 'atbu-test-container-01'"),
    ],
)
def test_failed_check_changes_nothing(monkeypatch, capsys, check_error, expected_message):
    recorder = _Recorder(_AZURE_DEF, check_errors=[check_error()])
    _feed_secrets(monkeypatch, [_AZURE_SAS])
    # Retrying the same credential would not help: not asked.
    _feed_input(monkeypatch, [])

    assert not _replacement(recorder).run()

    output = capsys.readouterr().out
    assert expected_message in output
    assert output.endswith("Nothing was changed.\n")
    assert recorder.replaced == []


@pytest.mark.parametrize("retry_answer,is_replaced", [("y", True), ("n", False)])
def test_failed_check_can_be_retried(monkeypatch, capsys, retry_answer, is_replaced):
    recorder = _Recorder(_AWS_DEF, check_errors=[RuntimeError("Test: access denied.")])
    _feed_secrets(monkeypatch, [_NEW_AWS_KEY_ID, _NEW_AWS_SECRET])
    _feed_input(monkeypatch, [retry_answer])

    assert _replacement(recorder).run() == is_replaced

    assert len(recorder.checked) == (2 if is_replaced else 1)
    assert len(recorder.replaced) == (1 if is_replaced else 0)
    if not is_replaced:
        assert capsys.readouterr().out.endswith("Nothing was changed.\n")


def test_local_destination_refused():
    recorder = _Recorder(
        {CONFIG_VALUE_NAME_INTERFACE_TYPE: CONFIG_INTERFACE_TYPE_FILESYSTEM}
    )

    with pytest.raises(InvalidCommandLineArgument, match="is not a cloud destination"):
        _replacement(recorder).run()


def test_command_passes_name_and_file_without_new_name_check(monkeypatch):
    def _new_name_check(storage_def_name):
        pytest.fail("The name of an existing destination was checked as a new one.")

    monkeypatch.setattr(creds_cmdline, "check_new_storage_def_name", _new_name_check)
    runs = []

    def _run(self):
        runs.append((self.storage_def_name, self.file_path))
        return False

    monkeypatch.setattr(cloud_set_credential.CredentialReplacement, "run", _run)
    args = create_argparse().parse_args(
        ["cloud", "set-credential", _STORAGE_DEF_NAME, "--file", "test-file.csv"]
    )

    assert cloud_setup.handle_cloud(args) == 1

    assert runs == [(_STORAGE_DEF_NAME, "test-file.csv")]


def test_command_ctrl_c_stops_without_traceback(monkeypatch, capsys):
    def _ctrl_c(self):
        raise KeyboardInterrupt()

    monkeypatch.setattr(cloud_set_credential.CredentialReplacement, "run", _ctrl_c)
    args = create_argparse().parse_args(["cloud", "set-credential", _STORAGE_DEF_NAME])

    try:
        assert cloud_setup.handle_cloud(args) == 1
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C was not handled: a traceback would be shown.")

    assert capsys.readouterr().out.endswith("Stopped.\n")


#
# 'atbu creds set-password <name> storage' with an Azure Blob SAS URL.
#


def _sas_from_url(storage_def: dict, value: str) -> str:
    return creds_cmdline._azure_sas_from_url(
        _STORAGE_DEF_NAME, storage_def, CredentialByteArray.create_from_string(value)
    ).decode("utf-8")


def test_set_password_azure_sas_url_becomes_token():
    url = f"https://sttest01.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}"

    assert _sas_from_url(_AZURE_DEF, url) == _AZURE_SAS
    assert _sas_from_url(_AZURE_DEF, f"?{_AZURE_SAS}") == _AZURE_SAS
    # Not Azure: unchanged.
    assert _sas_from_url(_AWS_DEF, url) == url


@pytest.mark.parametrize(
    "url",
    [
        f"https://sttest01.blob.core.windows.net/atbu-test-container-02?{_AZURE_SAS}",
        f"https://sttest02.blob.core.windows.net/atbu-test-container-01?{_AZURE_SAS}",
    ],
)
def test_set_password_azure_sas_url_for_another_container_refused(url):
    with pytest.raises(CredentialRequestInvalidError, match="The SAS URL is for container"):
        _sas_from_url(_AZURE_DEF, url)
