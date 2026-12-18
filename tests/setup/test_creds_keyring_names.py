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

import logging
from pathlib import Path
import shutil

import pytest

from oakchet_backup.backup.backup_cmdline import get_local_filesystem_backup_with_wizard
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.constants import (
    CONFIG_KEY_VALUE_KEYRING_INDIRECTION,
    CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION,
    CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD,
    CONFIG_VALUE_NAME_ENCRYPTION_KEY,
)
from oakchet_backup.backup.credentials import CredentialByteArray
from oakchet_backup.backup.creds_cmdline import handle_create_storage_definition
from oakchet_backup.backup.exception import StorageDefinitionAlreadyExists

from .test_local_dest_setup import (  # pylint: disable=unused-import
    TEST_PASSWORD,
    _get_encryption_section,
    _isolate_home,
    _resolve_encryption_key,
    _use_password,
    test_credential_store,
)

ENC_KEYRING_ENTRY = ("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)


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


def _run_creds(monkeypatch, argv: list[str], answers: list[str] = None):
    answers_iter = iter(answers or [])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers_iter))
    args = create_argparse().parse_args(["creds", *argv])
    args.func(args)


def _create_dest_and_export(
    tmp_path: Path, monkeypatch, is_keyring: bool, is_unprotected_key: bool = False
) -> tuple[Path, Path, bytes]:
    """Create a local destination and export its storage definition. Returns
    the destination, the export file, and the encryption key.
    """
    _isolate_home(monkeypatch, tmp_path / "home")
    _use_password(monkeypatch, TEST_PASSWORD)
    dest_dir = tmp_path / "test-dest"
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_keyring=is_keyring,
        is_unprotected_key=is_unprotected_key,
    )
    export_file = tmp_path / "test-export.json"
    _run_creds(monkeypatch, ["export", str(dest_dir), str(export_file)])
    return dest_dir, export_file, bytes(_resolve_encryption_key(dest_dir))


def _get_dest_key_value(dest_dir: Path):
    _, enc_section = _get_encryption_section(dest_dir)
    return enc_section[CONFIG_VALUE_NAME_ENCRYPTION_KEY]


@pytest.mark.parametrize("is_unprotected_key", [False, True])
def test_import_lost_dest_config_key_to_dest_config(
    tmp_path: Path, monkeypatch, caplog, test_credential_store, is_unprotected_key
):
    dest_dir, export_file, key = _create_dest_and_export(
        tmp_path, monkeypatch, is_keyring=False, is_unprotected_key=is_unprotected_key
    )
    caplog.clear()
    # Another destination with the same name has a keyring entry.
    test_credential_store[ENC_KEYRING_ENTRY] = CredentialByteArray(b"test-other-entry")
    (dest_dir / ".oakchet" / "backup" / "config.json").unlink()

    # 'y' to create the destination's configuration. Nothing is overwritten,
    # so there is no other question.
    _run_creds(monkeypatch, ["import", str(dest_dir), str(export_file)], answers=["y"])

    # The key is back in the destination's configuration, and the keyring
    # entry is untouched.
    assert _get_dest_key_value(dest_dir) != CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert bytes(_resolve_encryption_key(dest_dir)) == key
    assert list(test_credential_store.keys()) == [ENC_KEYRING_ENTRY]
    assert bytes(test_credential_store[ENC_KEYRING_ENTRY]) == b"test-other-entry"
    assert (
        "WARNING: The backup encryption key is stored without password" in caplog.text
    ) == is_unprotected_key


@pytest.mark.parametrize("is_keyring", [False, True])
def test_import_existing_dest_no_prompt_refused(
    tmp_path: Path, monkeypatch, test_credential_store, is_keyring
):
    dest_dir, export_file, _ = _create_dest_and_export(
        tmp_path, monkeypatch, is_keyring=is_keyring
    )
    key_value_before = _get_dest_key_value(dest_dir)
    keyring_before = {k: bytes(v) for k, v in test_credential_store.items()}

    with pytest.raises(StorageDefinitionAlreadyExists) as exc_info:
        _run_creds(
            monkeypatch, ["import", str(dest_dir), str(export_file), "--no-prompt"]
        )

    # The keyring entry is listed only when the key is kept in the keyring.
    message = str(exc_info.value)
    assert "Storage definition 'test-dest'" in message
    assert ("OS keyring: service 'test-dest'" in message) == is_keyring
    assert "Use --force to overwrite." in message
    assert _get_dest_key_value(dest_dir) == key_value_before
    assert {k: bytes(v) for k, v in test_credential_store.items()} == keyring_before


@pytest.mark.parametrize("is_keyring", [False, True])
@pytest.mark.parametrize(
    "options,answers,is_imported",
    [
        (["--force"], [], True),
        (["--no-prompt", "--force"], [], True),
        ([], ["y"], True),
        ([], ["n"], False),
    ],
)
def test_import_existing_dest_overwrite(
    tmp_path: Path,
    monkeypatch,
    caplog,
    test_credential_store,
    is_keyring,
    options,
    answers,
    is_imported,
):
    dest_dir, export_file, key = _create_dest_and_export(
        tmp_path, monkeypatch, is_keyring=is_keyring
    )
    # Recreate the destination with a new key, so the import is observable.
    shutil.rmtree(dest_dir / ".oakchet")
    test_credential_store.clear()
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir, is_keyring=is_keyring
    )
    other_key = bytes(_resolve_encryption_key(dest_dir))
    assert other_key != key
    caplog.clear()

    _run_creds(
        monkeypatch, ["import", str(dest_dir), str(export_file), *options], answers=answers
    )

    # The key stays where the destination keeps it.
    assert (_get_dest_key_value(dest_dir) == CONFIG_KEY_VALUE_KEYRING_INDIRECTION) == (
        is_keyring
    )
    assert list(test_credential_store.keys()) == ([ENC_KEYRING_ENTRY] if is_keyring else [])
    assert bytes(_resolve_encryption_key(dest_dir)) == (key if is_imported else other_key)
    # With --force, what is overwritten is logged.
    assert ("Overwriting the following (--force):" in caplog.text) == (
        "--force" in options
    )
    assert ("    Storage definition 'test-dest'" in caplog.text) == ("--force" in options)


@pytest.mark.parametrize(
    "options,answers,is_imported",
    [
        (["--no-prompt"], [], False),
        (["--force"], [], True),
        ([], ["n"], False),
        ([], ["y"], True),
    ],
)
def test_import_by_name_keyring_entry_exists(
    tmp_path: Path,
    monkeypatch,
    test_credential_store,
    options,
    answers,
    is_imported,
):
    # Importing by name (not a local destination) puts the key in the
    # keyring, where another destination with the same name has an entry.
    _, export_file, _ = _create_dest_and_export(tmp_path, monkeypatch, is_keyring=False)
    test_credential_store[ENC_KEYRING_ENTRY] = CredentialByteArray(b"test-other-entry")

    if "--no-prompt" in options:
        with pytest.raises(StorageDefinitionAlreadyExists, match="OS keyring"):
            _run_creds(monkeypatch, ["import", "test-dest", str(export_file), *options])
    else:
        _run_creds(
            monkeypatch,
            ["import", "test-dest", str(export_file), *options],
            answers=answers,
        )

    assert (bytes(test_credential_store[ENC_KEYRING_ENTRY]) != b"test-other-entry") == (
        is_imported
    )


def test_import_keyring_dest_no_missing_storage_secret_message(
    tmp_path: Path, monkeypatch, capsys, caplog, test_credential_store
):
    # A local destination has no storage secret, which is not worth a message.
    dest_dir, export_file, _ = _create_dest_and_export(
        tmp_path, monkeypatch, is_keyring=True
    )
    capsys.readouterr()
    caplog.clear()

    _run_creds(monkeypatch, ["import", str(dest_dir), str(export_file), "--force"])

    output = capsys.readouterr().out + "".join(
        r.getMessage() for r in caplog.records if r.levelno > logging.DEBUG
    )
    assert "Restoring secrets from backup file to keyring." in output
    assert "not found. Continuing" not in output
