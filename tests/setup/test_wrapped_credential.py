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
r"""Tests of credentials too long for the OS keyring, kept "wrapped": encrypted
in the storage definition, with the key to decrypt them in the keyring. Uses
an in-memory stand-in for the keyring, with the Windows keyring's size limit.
"""

# pylint: disable=missing-function-docstring

import json
from pathlib import Path

import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from oakchet_backup.backup import credentials
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.constants import *
from oakchet_backup.backup.credentials import (
    Credential,
    CredentialByteArray,
    CredentialNotFoundError,
    CredentialStoreProvider,
    DescribedCredential,
)
from oakchet_backup.backup.exception import CredentialInvalid, CredentialRequestInvalidError
from oakchet_backup.backup.storage_def_credentials import StorageDefCredentialSet
from oakchet_backup.backup.storage_interface.google import GoogleStorageInterface

# The Windows keyring's limit per secret, in characters (tested with python
# keyring: 1281 fails with "The stub received bad data").
WINDOWS_KEYRING_MAX_CHARS = 1280

TEST_STORAGE_DEF_NAME = "test-wrapped-cred"
TEST_PASSWORD = "test-data-password"

# Test data: the size of a GCS service account private key (PEM).
TEST_LONG_SECRET = ("test data, not a key " * 82)[:1704]
TEST_SHORT_SECRET = "test-data-short-secret"


class _SizeLimitedCredentialStoreProvider(CredentialStoreProvider):
    """An in-memory credential store standing in for the OS keyring, refusing
    values longer than the Windows keyring holds."""

    creds = {}

    def set_cred_bytes(self, config_name, credential_name, cred_ascii_bytes):
        if len(cred_ascii_bytes) > WINDOWS_KEYRING_MAX_CHARS:
            raise OSError(1783, "CredWrite", "The stub received bad data")
        _SizeLimitedCredentialStoreProvider.creds[(config_name, credential_name)] = (
            CredentialByteArray(cred_ascii_bytes)
        )

    def get_cred_bytes(self, config_name, credential_name):
        cred_ascii_bytes = _SizeLimitedCredentialStoreProvider.creds.get(
            (config_name, credential_name)
        )
        if cred_ascii_bytes is None:
            raise CredentialNotFoundError(
                f"The credential was not found: config_name={config_name}"
            )
        return CredentialByteArray(cred_ascii_bytes)

    def delete_cred_bytes(self, config_name, credential_name):
        del _SizeLimitedCredentialStoreProvider.creds[(config_name, credential_name)]


@pytest.fixture
def keyring_creds(monkeypatch):
    _SizeLimitedCredentialStoreProvider.creds = {}
    monkeypatch.setattr(
        credentials, "_credential_provider_cls", _SizeLimitedCredentialStoreProvider
    )
    return _SizeLimitedCredentialStoreProvider.creds


def _new_storage_def_dict() -> dict:
    return {
        CONFIG_VALUE_NAME_INTERFACE_TYPE: CONFIG_INTERFACE_TYPE_GOOGLE,
        CONFIG_VALUE_NAME_PROVIDER: "google_storage",
        CONFIG_VALUE_NAME_CONTAINER: "test-bucket",
        CONFIG_SECTION_DRIVER: {
            CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: "test-sa@test-project.example",
        },
    }


def _save_storage_secret(
    storage_def_dict: dict, secret: str, password: str = None
) -> bool:
    """Store secret as the storage definition's storage secret, as setup does.
    Returns what StorageDefCredentialSet.save returns."""
    credential = Credential(the_key=CredentialByteArray(secret.encode("utf-8")))
    if password is not None:
        credential.set(password=CredentialByteArray(password.encode("utf-8")))
    cred_set = StorageDefCredentialSet(
        storage_def_name=TEST_STORAGE_DEF_NAME,
        storage_def_dict=storage_def_dict,
    )
    cred_set.append(
        desc_cred=DescribedCredential(
            credential=credential,
            config_name=TEST_STORAGE_DEF_NAME,
            credential_name=CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD,
            credential_kind=CONFIG_PASSWORD_KIND_ACTUAL,
        ),
        affected_config_path_parts=CRED_SECRET_KIND_STORAGE.split("-"),
    )
    cred_set.protect()
    return cred_set.save()


def _load_storage_secret(storage_def_dict: dict, password: str = None) -> str:
    """Get the storage secret back, as a backup does."""
    cred_set = StorageDefCredentialSet(
        storage_def_name=TEST_STORAGE_DEF_NAME,
        storage_def_dict=storage_def_dict,
    )
    cred_set.populate()
    cred_set.unprotect(
        password=None if password is None else CredentialByteArray(password.encode("utf-8"))
    )
    return bytes(storage_def_dict[CONFIG_SECTION_DRIVER][CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET]).decode(
        "utf-8"
    )


def _keyring_value(keyring_creds: dict) -> bytes:
    return bytes(
        keyring_creds[(TEST_STORAGE_DEF_NAME, CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD)]
    )


WRAPPED_KEY = f"{CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET}{CONFIG_VALUE_NAME_WRAPPED_SUFFIX}"


def test_long_secret_is_wrapped(keyring_creds):
    storage_def_dict = _new_storage_def_dict()
    assert _save_storage_secret(storage_def_dict, TEST_LONG_SECRET)

    driver = storage_def_dict[CONFIG_SECTION_DRIVER]
    # The storage definition says "keyring", as for any keyring credential...
    assert driver[CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET] == CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    # ...and holds the encrypted secret, which does not contain the secret.
    assert TEST_LONG_SECRET not in driver[WRAPPED_KEY]
    # The keyring holds only the small wrap key, under the usual name.
    keyring_value = _keyring_value(keyring_creds)
    assert keyring_value.startswith(f"{KEYRING_WRAP_KEY_TYPE_CODE}:".encode("utf-8"))
    assert len(keyring_value) < 100

    assert _load_storage_secret(storage_def_dict) == TEST_LONG_SECRET
    # Once resolved, the secret is in the storage definition, not wrapped.
    assert WRAPPED_KEY not in driver


def test_long_password_protected_secret_is_wrapped(keyring_creds):
    storage_def_dict = _new_storage_def_dict()
    assert _save_storage_secret(storage_def_dict, TEST_LONG_SECRET, password=TEST_PASSWORD)
    assert WRAPPED_KEY in storage_def_dict[CONFIG_SECTION_DRIVER]
    assert (
        _load_storage_secret(storage_def_dict, password=TEST_PASSWORD) == TEST_LONG_SECRET
    )


def test_short_secret_is_not_wrapped(keyring_creds):
    storage_def_dict = _new_storage_def_dict()
    assert not _save_storage_secret(storage_def_dict, TEST_SHORT_SECRET)

    driver = storage_def_dict[CONFIG_SECTION_DRIVER]
    assert driver[CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET] == CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert WRAPPED_KEY not in driver
    assert _keyring_value(keyring_creds).startswith(b"a:")
    assert _load_storage_secret(storage_def_dict) == TEST_SHORT_SECRET


def test_long_secret_replaced_by_short_secret_is_unwrapped(keyring_creds):
    storage_def_dict = _new_storage_def_dict()
    _save_storage_secret(storage_def_dict, TEST_LONG_SECRET)

    # As 'creds set-password' does: load, change, save.
    cred_set = StorageDefCredentialSet(
        storage_def_name=TEST_STORAGE_DEF_NAME,
        storage_def_dict=storage_def_dict,
    )
    cred_set.populate()
    cred_set.unprotect()
    cred_set.get_storage_desc_cred().credential.set(
        the_key=CredentialByteArray(TEST_SHORT_SECRET.encode("utf-8"))
    )
    cred_set.protect()
    # The wrapped value is removed, so the configuration must be saved.
    assert cred_set.save()

    assert WRAPPED_KEY not in storage_def_dict[CONFIG_SECTION_DRIVER]
    assert _load_storage_secret(storage_def_dict) == TEST_SHORT_SECRET


def test_wrapped_secret_with_other_wrap_key_fails(keyring_creds):
    storage_def_dict = _new_storage_def_dict()
    _save_storage_secret(storage_def_dict, TEST_LONG_SECRET)
    wrapped_first = storage_def_dict[CONFIG_SECTION_DRIVER][WRAPPED_KEY]
    # Saving again creates a new wrap key; the first wrapped value no longer
    # matches the keyring.
    _save_storage_secret(storage_def_dict, TEST_LONG_SECRET)
    storage_def_dict[CONFIG_SECTION_DRIVER][WRAPPED_KEY] = wrapped_first
    with pytest.raises(CredentialInvalid, match="does not match"):
        _load_storage_secret(storage_def_dict)


def test_wrapped_secret_without_wrap_key_fails(keyring_creds):
    storage_def_dict = _new_storage_def_dict()
    _save_storage_secret(storage_def_dict, TEST_LONG_SECRET)
    wrapped = storage_def_dict[CONFIG_SECTION_DRIVER][WRAPPED_KEY]
    # The keyring holds an ordinary credential instead of a wrap key.
    _save_storage_secret(storage_def_dict, TEST_SHORT_SECRET)
    storage_def_dict[CONFIG_SECTION_DRIVER][WRAPPED_KEY] = wrapped
    with pytest.raises(CredentialInvalid, match="does not have its key"):
        _load_storage_secret(storage_def_dict)


TEST_CLIENT_EMAIL = "test-sa@test-project.iam.gserviceaccount.example"


def _new_test_private_key_pem() -> str:
    """Test data: a throwaway key generated for the test."""
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        .decode("utf-8")
    )


def test_google_interface_uses_email_and_private_key():
    private_key_pem = _new_test_private_key_pem()
    client_email = TEST_CLIENT_EMAIL
    storage_def = {
        CONFIG_SECTION_DRIVER: {
            CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: client_email,
            CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET: CredentialByteArray(
                private_key_pem.encode("utf-8")
            ),
            CONFIG_PASSWORD_TYPE: CONFIG_PASSWORD_KIND_ACTUAL,
        }
    }
    interface = GoogleStorageInterface(storage_def=storage_def)
    assert interface.scoped_credentials.service_account_email == client_email


def _isolate_home(monkeypatch, home_dir: Path):
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))


def _create_cloud_storage_def(storage_def_name: str):
    """Create a google storage definition in the user's configuration, with a
    short storage secret in the keyring, as 'creds create-storage-def' does
    with a key file path's value replaced."""
    atbu_cfg, _, _ = AtbuConfig.access_cloud_storage_config(
        storage_def_name=storage_def_name,
        create_if_not_exist=True,
        storage_def_dict_not_exist_ok=True,
    )
    storage_def_dict = _new_storage_def_dict()
    atbu_cfg.get_storage_defs_section()[storage_def_name] = storage_def_dict
    _save_storage_secret(storage_def_dict, TEST_SHORT_SECRET)
    atbu_cfg.save_config_file()


def _write_test_key_file(key_file_path: Path, key_info: dict):
    """Write a service account key file of test data."""
    key_file_path.write_text(json.dumps(key_info), encoding="utf-8")


def _set_storage_key_file(storage_def_name: str, key_file_path: Path):
    args = create_argparse().parse_args(
        ["creds", "set-password", storage_def_name, "key-file", str(key_file_path)]
    )
    args.func(args)


def test_set_password_key_file_stores_email_and_wrapped_private_key(
    keyring_creds, tmp_path: Path, monkeypatch
):
    _isolate_home(monkeypatch, tmp_path / "home")
    _create_cloud_storage_def(TEST_STORAGE_DEF_NAME)
    private_key_pem = _new_test_private_key_pem()
    key_file_path = tmp_path / "test-sa-key.json"
    _write_test_key_file(
        key_file_path,
        {
            "type": "service_account",
            "project_id": "test-project",
            "private_key_id": "test-data-key-id",
            "private_key": private_key_pem,
            "client_email": TEST_CLIENT_EMAIL,
            "token_uri": GOOGLE_SERVICE_ACCOUNT_TOKEN_URI,
        },
    )

    _set_storage_key_file(TEST_STORAGE_DEF_NAME, key_file_path)

    # The configuration file was saved with the email as the key and the
    # private key wrapped; the key file's path is not kept.
    atbu_cfg, _, storage_def_dict = AtbuConfig.access_cloud_storage_config(
        storage_def_name=TEST_STORAGE_DEF_NAME,
        must_exist=True,
    )
    config_text = atbu_cfg.path.read_text(encoding="utf-8")
    assert str(key_file_path.name) not in config_text
    assert "PRIVATE KEY" not in config_text
    driver = storage_def_dict[CONFIG_SECTION_DRIVER]
    assert driver[CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY] == TEST_CLIENT_EMAIL
    assert driver[CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET] == CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert WRAPPED_KEY in driver

    assert _load_storage_secret(storage_def_dict) == private_key_pem
    assert driver[CONFIG_PASSWORD_TYPE] == CONFIG_PASSWORD_KIND_ACTUAL
    interface = GoogleStorageInterface(storage_def=storage_def_dict)
    assert interface.scoped_credentials.service_account_email == TEST_CLIENT_EMAIL


def test_set_password_key_file_without_private_key_fails(
    keyring_creds, tmp_path: Path, monkeypatch
):
    _isolate_home(monkeypatch, tmp_path / "home")
    _create_cloud_storage_def(TEST_STORAGE_DEF_NAME)
    key_file_path = tmp_path / "test-sa-key.json"
    _write_test_key_file(key_file_path, {"client_email": TEST_CLIENT_EMAIL})
    keyring_before = dict(keyring_creds)

    with pytest.raises(CredentialRequestInvalidError, match="does not have both"):
        _set_storage_key_file(TEST_STORAGE_DEF_NAME, key_file_path)
    assert keyring_creds == keyring_before
