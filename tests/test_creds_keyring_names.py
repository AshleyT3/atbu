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
r"""'creds' commands must not overwrite an existing keyring entry with the
same storage definition name. These tests do not use the OS keyring: an
in-memory credential store stands in for it.
"""

from pathlib import Path

import pytest

from atbu.tools.backup.config import AtbuConfig
from atbu.tools.backup.constants import (
    CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION,
    CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD,
)
from atbu.tools.backup.credentials import CredentialByteArray
from atbu.tools.backup.creds_cmdline import handle_create_storage_definition
from atbu.tools.backup.exception import StorageDefinitionAlreadyExists

from .test_local_dest_setup import (  # pylint: disable=unused-import
    _isolate_home,
    test_credential_store,
)


@pytest.mark.parametrize(
    "credential_name",
    [
        CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION,
        CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD,
    ],
)
def test_create_storage_def_keyring_entry_exists_refused(
    tmp_path: Path, monkeypatch, test_credential_store, credential_name
):
    _isolate_home(monkeypatch, tmp_path / "home")
    # Another destination with the same name, such as a local destination
    # whose configuration is on its drive, has this keyring entry. Test data
    # only.
    test_credential_store[("test-name", credential_name)] = CredentialByteArray(
        b"test-existing-entry"
    )

    with pytest.raises(StorageDefinitionAlreadyExists, match="already has credentials"):
        handle_create_storage_definition(
            storage_def_name="test-name",
            interface="test-interface",
            provider="test-provider",
            container="test-container",
            driver_params=None,
            create_container=False,
            include_iv=False,
            secrets_visible=False,
        )

    # The keyring entry is unchanged, and no storage definition was created.
    assert list(test_credential_store.keys()) == [("test-name", credential_name)]
    assert bytes(test_credential_store[("test-name", credential_name)]) == (
        b"test-existing-entry"
    )
    atbu_cfg, _, _ = AtbuConfig.access_cloud_storage_config(
        storage_def_name="test-name",
        must_exist=False,
        create_if_not_exist=False,
    )
    assert atbu_cfg is None
