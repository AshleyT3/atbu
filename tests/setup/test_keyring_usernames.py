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
r"""OS keyring usernames: a new entry gets the current username
(OakChet-Backup-...). An entry made before the rename (ATBU-...) is still
read, updated where it is, and deleted with its storage definition. Uses an
in-memory keyring, never the OS keyring.
"""

from pathlib import Path

import keyring
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError
import pytest

from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.constants import (
    CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION,
    CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD,
)
from oakchet_backup.backup.creds_cmdline import check_new_storage_def_name
from oakchet_backup.backup.credentials import (
    CredentialByteArray,
    CredentialStoreKeyringProvider,
)
from oakchet_backup.backup.exception import (
    CredentialNotFoundError,
    StorageDefinitionAlreadyExists,
)
from oakchet_backup.backup.storage_def_credentials import get_keyring_credential_names

_SERVICE = "test-dest"
_OLD_ENC = "ATBU-backup-enc-key"
_NEW_ENC = "OakChet-Backup-enc-key"
_OLD_STORAGE = "ATBU-storage-password"
_NEW_STORAGE = "OakChet-Backup-storage-password"


class _MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.entries.get((service, username))

    def set_password(self, service, username, password):
        self.entries[(service, username)] = password

    def delete_password(self, service, username):
        if self.entries.pop((service, username), None) is None:
            raise PasswordDeleteError("not found")


@pytest.fixture(name="entries")
def fixture_entries():
    previous_keyring = keyring.get_keyring()
    test_keyring = _MemoryKeyring()
    keyring.set_keyring(test_keyring)
    yield test_keyring.entries
    keyring.set_keyring(previous_keyring)


@pytest.mark.parametrize(
    "credential_name, username",
    [
        (CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION, _NEW_ENC),
        (CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD, _NEW_STORAGE),
    ],
)
def test_new_entry_gets_the_current_username(entries, credential_name, username):
    CredentialStoreKeyringProvider().set_cred_bytes(
        _SERVICE, credential_name, CredentialByteArray(b"test-secret-1")
    )

    assert entries == {(_SERVICE, username): "test-secret-1"}


def test_old_entry_is_read_and_updated_where_it_is(entries):
    entries[(_SERVICE, _OLD_ENC)] = "test-secret-1"
    provider = CredentialStoreKeyringProvider()

    cba = provider.get_cred_bytes(_SERVICE, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)
    assert bytes(cba) == b"test-secret-1"

    provider.set_cred_bytes(
        _SERVICE, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION, CredentialByteArray(b"test-secret-2")
    )
    assert entries == {(_SERVICE, _OLD_ENC): "test-secret-2"}


def test_current_username_is_read_first(entries):
    entries[(_SERVICE, _OLD_ENC)] = "test-secret-old"
    entries[(_SERVICE, _NEW_ENC)] = "test-secret-new"

    cba = CredentialStoreKeyringProvider().get_cred_bytes(
        _SERVICE, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION
    )

    assert bytes(cba) == b"test-secret-new"


def test_missing_entry_not_found(entries):
    entries[("test-other-dest", _OLD_ENC)] = "test-secret-1"
    provider = CredentialStoreKeyringProvider()

    with pytest.raises(CredentialNotFoundError):
        provider.get_cred_bytes(_SERVICE, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)
    with pytest.raises(PasswordDeleteError):
        provider.delete_cred_bytes(_SERVICE, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)
    assert entries == {("test-other-dest", _OLD_ENC): "test-secret-1"}


def test_delete_removes_the_entry_under_both_usernames(entries):
    entries[(_SERVICE, _OLD_ENC)] = "test-secret-old"
    entries[(_SERVICE, _NEW_ENC)] = "test-secret-new"
    entries[(_SERVICE, _OLD_STORAGE)] = "test-secret-storage"

    CredentialStoreKeyringProvider().delete_cred_bytes(
        _SERVICE, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION
    )

    assert entries == {(_SERVICE, _OLD_STORAGE): "test-secret-storage"}


def test_storage_def_secrets_deleted_under_both_usernames(entries, tmp_path: Path):
    for username in [_OLD_ENC, _NEW_ENC, _OLD_STORAGE, _NEW_STORAGE]:
        entries[(_SERVICE, username)] = "test-secret"
    entries[("test-other-dest", _OLD_ENC)] = "test-secret-other"

    AtbuConfig(path=tmp_path / "test-config.json").delete_storage_def_secrets(_SERVICE)

    assert entries == {("test-other-dest", _OLD_ENC): "test-secret-other"}


@pytest.mark.parametrize("username", [_OLD_ENC, _NEW_ENC])
def test_new_name_refused_when_keyring_has_an_entry(entries, username):
    entries[(_SERVICE, username)] = "test-secret-1"

    assert get_keyring_credential_names(_SERVICE) == [CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION]
    with pytest.raises(StorageDefinitionAlreadyExists, match=f"username {username}"):
        check_new_storage_def_name(_SERVICE)
