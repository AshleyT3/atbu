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
r"""New local backup destination setup tests. These tests do not use the OS
keyring: the backup encryption key is stored in the destination's configuration.
"""

import logging
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

import oakchet_backup.backup.backup_cmdline as backup_cmdline
import oakchet_backup.backup.credentials as credentials
import oakchet_backup.backup.creds_cmdline as creds_cmdline
from oakchet_backup.backup.backup_cmdline import get_local_filesystem_backup_with_wizard
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.constants import (
    CONFIG_KEY_VALUE_KEYRING_INDIRECTION,
    CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION,
    CONFIG_PASSWORD_TYPE,
    CONFIG_SECTION_ENCRYPTION,
    CONFIG_VALUE_NAME_ENCRYPTION_KEY,
)
from oakchet_backup.backup.credentials import CredentialByteArray, CredentialStoreProvider
from oakchet_backup.backup.exception import (
    CredentialNotFoundError,
    InvalidCommandLineArgument,
    PasswordAuthenticationFailure,
)

TEST_PASSWORD = "test-password"


def _isolate_home(monkeypatch, home_dir: Path):
    # The user's default configuration folder is in the home directory.
    home_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))


def _get_encryption_section(dest_dir: Path) -> tuple[str, dict]:
    atbu_cfg, storage_def_name, storage_def = (
        backup_cmdline.get_local_filesystem_backup_info(storage_location_path=dest_dir)
    )
    assert atbu_cfg is not None
    return storage_def_name, storage_def[CONFIG_SECTION_ENCRYPTION]


def _resolve_encryption_key(dest_dir: Path) -> CredentialByteArray:
    atbu_cfg, storage_def_name, _ = backup_cmdline.get_local_filesystem_backup_info(
        storage_location_path=dest_dir
    )
    storage_def_dict = atbu_cfg.get_storage_def_with_resolved_secrets_deep_copy(
        storage_def_name=storage_def_name
    )
    return storage_def_dict[CONFIG_SECTION_ENCRYPTION][CONFIG_VALUE_NAME_ENCRYPTION_KEY]


def test_new_dest_key_password_protected_in_dest(tmp_path: Path, monkeypatch):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    entered_passwords = [TEST_PASSWORD]

    def prompt_password(prompt, prompt_again=None, hidden=True):
        return CredentialByteArray(entered_passwords[-1].encode("utf-8"))

    monkeypatch.setattr(
        backup_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password
    )
    monkeypatch.setattr(
        credentials, "prompt_for_password_with_yubikey_opt", prompt_password
    )

    _, storage_def_name, _, _, _ = get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
    )

    # The name defaults to the destination folder name, and the key is in the
    # destination's configuration, not the keyring.
    assert storage_def_name == "test-dest"
    _, enc_section = _get_encryption_section(dest_dir)
    assert enc_section[CONFIG_VALUE_NAME_ENCRYPTION_KEY] != CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert CONFIG_PASSWORD_TYPE in enc_section

    # The key is usable with the password.
    assert len(_resolve_encryption_key(dest_dir)) * 8 == 256

    # The key is not usable with another password.
    entered_passwords.append("test-wrong-password")
    with pytest.raises(PasswordAuthenticationFailure):
        _resolve_encryption_key(dest_dir)


class _StubBackup:
    """Stands in for Backup, capturing the storage definition and backup
    history directories it is given.
    """

    storage_defs = []
    backup_info_dirs = []

    def __init__(
        self,
        storage_def,
        primary_backup_info_dir,
        secondary_backup_info_dirs,
        **kwargs,
    ):
        _StubBackup.storage_defs.append(storage_def)
        _StubBackup.backup_info_dirs.append(
            [Path(primary_backup_info_dir)]
            + [Path(bid) for bid in secondary_backup_info_dirs]
        )

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def backup_files(self):
        pass

    def is_completely_successful(self):
        return True


def test_new_dest_backup_asks_password_once(tmp_path: Path, monkeypatch):
    _isolate_home(monkeypatch, tmp_path / "home")
    # Test data only.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "test-file.txt").write_text("test data")
    dest_dir = tmp_path / "test-dest"
    prompts = []

    def prompt_password(prompt, prompt_again=None, hidden=True):
        prompts.append(prompt)
        return CredentialByteArray(TEST_PASSWORD.encode("utf-8"))

    monkeypatch.setattr(
        backup_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password
    )
    monkeypatch.setattr(
        credentials, "prompt_for_password_with_yubikey_opt", prompt_password
    )
    _StubBackup.storage_defs = []
    _StubBackup.backup_info_dirs = []
    monkeypatch.setattr(backup_cmdline, "Backup", _StubBackup)

    args = create_argparse().parse_args(
        ["backup", str(source_dir), str(dest_dir), "--full"]
    )
    assert args.func(args) == 0

    # Creating the destination asks for the password (entered twice, one call),
    # and the backup uses that password rather than asking again.
    assert len(prompts) == 1
    assert len(_StubBackup.storage_defs) == 1


def test_new_dest_unprotected_key_in_dest(tmp_path: Path, monkeypatch):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"

    def prompt_password(prompt, prompt_again=None, hidden=True):
        raise AssertionError("No password prompt expected.")

    monkeypatch.setattr(
        backup_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password
    )
    monkeypatch.setattr(
        credentials, "prompt_for_password_with_yubikey_opt", prompt_password
    )

    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_unprotected_key=True,
    )

    _, enc_section = _get_encryption_section(dest_dir)
    assert enc_section[CONFIG_VALUE_NAME_ENCRYPTION_KEY] != CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert len(_resolve_encryption_key(dest_dir)) * 8 == 256


@pytest.mark.parametrize(
    "other_option",
    [
        {"is_unprotected_key": True},
        {"is_keyring": True},
    ],
)
def test_new_dest_prompt_option_conflict(tmp_path: Path, monkeypatch, other_option):
    _isolate_home(monkeypatch, tmp_path / "home")
    with pytest.raises(Exception, match="cannot be used with"):
        get_local_filesystem_backup_with_wizard(
            storage_location_path=tmp_path / "test-dest",
            is_prompt=True,
            **other_option,
        )


class _TestCredentialStoreProvider(CredentialStoreProvider):
    """An in-memory credential store standing in for the OS keyring."""

    creds = {}

    def set_cred_bytes(self, config_name, credential_name, cred_ascii_bytes):
        _TestCredentialStoreProvider.creds[(config_name, credential_name)] = (
            CredentialByteArray(cred_ascii_bytes)
        )

    def get_cred_bytes(self, config_name, credential_name):
        cred_ascii_bytes = _TestCredentialStoreProvider.creds.get(
            (config_name, credential_name)
        )
        if cred_ascii_bytes is None:
            raise CredentialNotFoundError(
                f"The credential was not found: config_name={config_name}"
            )
        return CredentialByteArray(cred_ascii_bytes)

    def delete_cred_bytes(self, config_name, credential_name):
        del _TestCredentialStoreProvider.creds[(config_name, credential_name)]


@pytest.fixture
def test_credential_store(monkeypatch):
    _TestCredentialStoreProvider.creds = {}
    monkeypatch.setattr(
        credentials, "_credential_provider_cls", _TestCredentialStoreProvider
    )
    return _TestCredentialStoreProvider.creds


def _run_backup_new_dest(tmp_path: Path, monkeypatch, options: list[str]) -> list[str]:
    """Run 'atbu backup' to a new local destination with a stand-in Backup.
    Returns the password prompts.
    """
    _isolate_home(monkeypatch, tmp_path / "home")
    # Test data only.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "test-file.txt").write_text("test data")
    prompts = []

    def prompt_password(prompt, prompt_again=None, hidden=True):
        prompts.append(prompt)
        return CredentialByteArray(TEST_PASSWORD.encode("utf-8"))

    monkeypatch.setattr(
        backup_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password
    )
    monkeypatch.setattr(
        credentials, "prompt_for_password_with_yubikey_opt", prompt_password
    )
    # With --prompt, ENTER answers each setup question with its default.
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    _StubBackup.storage_defs = []
    _StubBackup.backup_info_dirs = []
    monkeypatch.setattr(backup_cmdline, "Backup", _StubBackup)

    args = create_argparse().parse_args(
        ["backup", str(source_dir), str(tmp_path / "test-dest"), "--full", *options]
    )
    assert args.func(args) == 0
    assert len(_StubBackup.storage_defs) == 1
    return prompts


@pytest.mark.parametrize(
    "options,expected_prompt_count",
    [
        (["--keyring"], 1),
        (["--keyring", "--unprotected-key"], 0),
    ],
)
def test_new_dest_key_in_keyring(
    tmp_path: Path, monkeypatch, test_credential_store, options, expected_prompt_count
):
    prompts = _run_backup_new_dest(tmp_path, monkeypatch, options)

    assert len(prompts) == expected_prompt_count
    _, enc_section = _get_encryption_section(tmp_path / "test-dest")
    assert enc_section[CONFIG_VALUE_NAME_ENCRYPTION_KEY] == CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert ("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION) in test_credential_store
    assert len(_resolve_encryption_key(tmp_path / "test-dest")) * 8 == 256


def test_new_dest_keyring_entry_exists_not_overwritten(
    tmp_path: Path, monkeypatch, test_credential_store
):
    # Test data only: stands in for another destination's key.
    existing = CredentialByteArray(b"a:dGVzdC1rZXk=")
    test_credential_store[("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)] = (
        existing
    )

    with pytest.raises(InvalidCommandLineArgument, match="already has a backup encryption key"):
        _run_backup_new_dest(tmp_path, monkeypatch, ["--keyring", "--unprotected-key"])

    assert test_credential_store[
        ("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)
    ] == CredentialByteArray(b"a:dGVzdC1rZXk=")


@pytest.mark.parametrize("is_keyring", [False, True])
def test_new_dest_export_suggested_last(
    tmp_path: Path, monkeypatch, caplog, test_credential_store, is_keyring
):
    caplog.set_level(logging.INFO)
    _run_backup_new_dest(
        tmp_path, monkeypatch, ["--unprotected-key"] + (["--keyring"] if is_keyring else [])
    )
    dest_dir = tmp_path / "test-dest"
    key_location = (
        "OS keyring: service 'test-dest', username 'OakChet-Backup-enc-key'"
        if is_keyring
        else str(dest_dir / ".oakchet" / "backup")
    )
    messages = [record.getMessage() for record in caplog.records]
    # The suggestion follows the backup's final result line.
    assert messages[-12:] == [
        "Success, no errors detected.",
        "",
        "*****************",
        "*** IMPORTANT ***",
        "*****************",
        "You just created a new encrypted backup destination.",
        "Its encryption key is stored in the following location:",
        f"    {key_location}",
        "Without the key, the backup cannot be restored. Consider exporting",
        "a copy of the key to offline storage, such as removable media,",
        "in case you need it for recovery:",
        f"    oakchet-backup creds export {dest_dir} <file>.json",
    ]


def test_new_dest_export_not_suggested_with_no_hints(tmp_path: Path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    _run_backup_new_dest(tmp_path, monkeypatch, ["--unprotected-key", "--no-hints"])
    assert "creds export" not in caplog.text


def test_existing_dest_export_not_suggested(tmp_path: Path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    _run_backup_new_dest(tmp_path, monkeypatch, ["--unprotected-key"])
    caplog.clear()
    args = create_argparse().parse_args(
        ["backup", str(tmp_path / "source"), str(tmp_path / "test-dest"), "--full"]
    )
    assert args.func(args) == 0
    assert "creds export" not in caplog.text


def test_backup_restore_unprotected_key(tmp_path: Path):
    # Test data only: random content.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for i in range(5):
        (source_dir / f"test-file-{i}.bin").write_bytes(os.urandom(64 * 1024))
    dest_dir = tmp_path / "test-dest"
    restore_dir = tmp_path / "restore"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ, USERPROFILE=str(home_dir), HOME=str(home_dir))
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None

    def change_source():
        # A second backup must use the backup history to skip unchanged files.
        (source_dir / "test-file-0.bin").write_bytes(os.urandom(64 * 1024))

    # No stdin: a new destination with --unprotected-key asks no questions.
    # The backup history is kept only in the destination.
    outputs = []
    for args in [
        ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"],
        change_source,
        ["backup", str(source_dir), str(dest_dir), "--incremental-plus"],
        ["verify", str(dest_dir), "backup:last", "files:*", "--compare"],
        ["restore", str(dest_dir), "backup:last", "files:*", str(restore_dir)],
    ]:
        if callable(args):
            args()
            continue
        proc = subprocess.run(
            [atbu_path, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
            check=False,
        )
        outputs.append(proc.stdout + proc.stderr)
        assert proc.returncode == 0, outputs[-1]

    assert "without password protection" in outputs[0]
    # The incremental backup found the first backup in the history.
    assert "Total unchanged files ....................... 4" in outputs[1]
    assert list((dest_dir / ".oakchet" / "backup" / "history").glob("test-dest.atbuinf"))
    # Nothing is kept in the home directory. The config folder itself is
    # created for the process lock file, which is deleted after use.
    assert not list((home_dir / ".oakchet" / "backup").iterdir())
    assert not (home_dir / ".atbu").exists()
    for i in range(5):
        name = f"test-file-{i}.bin"
        assert (restore_dir / name).read_bytes() == (source_dir / name).read_bytes()


def test_new_dest_no_encryption(tmp_path: Path, monkeypatch, caplog):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"

    def prompt_password(prompt, prompt_again=None, hidden=True):
        raise AssertionError("No password prompt expected.")

    monkeypatch.setattr(
        backup_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password
    )

    _, storage_def_name, _, password, key_location = (
        get_local_filesystem_backup_with_wizard(
            storage_location_path=dest_dir,
            is_no_encryption=True,
        )
    )

    assert storage_def_name == "test-dest"
    assert password is None
    assert key_location is None
    _, _, storage_def = backup_cmdline.get_local_filesystem_backup_info(
        storage_location_path=dest_dir
    )
    assert CONFIG_SECTION_ENCRYPTION not in storage_def
    assert "WARNING: The backup is not encrypted." in caplog.text


@pytest.mark.parametrize(
    "other_option",
    [
        {"is_prompt": True},
        {"is_unprotected_key": True},
        {"is_keyring": True},
    ],
)
def test_new_dest_no_encryption_option_conflict(
    tmp_path: Path, monkeypatch, other_option
):
    _isolate_home(monkeypatch, tmp_path / "home")
    with pytest.raises(
        InvalidCommandLineArgument, match="--no-encryption option cannot be used with"
    ):
        get_local_filesystem_backup_with_wizard(
            storage_location_path=tmp_path / "test-dest",
            is_no_encryption=True,
            **other_option,
        )
    assert not (tmp_path / "test-dest" / ".oakchet").exists()
    assert not (tmp_path / "test-dest" / ".atbu").exists()


def test_existing_dest_no_encryption_ignored_with_warning(
    tmp_path: Path, monkeypatch, caplog
):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_unprotected_key=True,
    )

    caplog.clear()
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_no_encryption=True,
    )

    assert "Ignoring --no-encryption because 'test-dest' already exists." in caplog.text
    assert len(_resolve_encryption_key(dest_dir)) * 8 == 256


def test_backup_restore_no_encryption(tmp_path: Path):
    # Test data only: random content.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for i in range(3):
        (source_dir / f"test-file-{i}.bin").write_bytes(os.urandom(64 * 1024))
    dest_dir = tmp_path / "test-dest"
    restore_dir = tmp_path / "restore"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ, USERPROFILE=str(home_dir), HOME=str(home_dir))
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None

    # No stdin: a new destination with --no-encryption asks no questions.
    outputs = []
    for args in [
        ["backup", str(source_dir), str(dest_dir), "--full", "--no-encryption"],
        ["restore", str(dest_dir), "backup:last", "files:*", str(restore_dir)],
    ]:
        proc = subprocess.run(
            [atbu_path, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
            check=False,
        )
        outputs.append(proc.stdout + proc.stderr)
        assert proc.returncode == 0, outputs[-1]

    assert "WARNING: The backup is not encrypted." in outputs[0]
    # No key, so no suggestion to export one.
    assert "IMPORTANT" not in outputs[0]
    for i in range(3):
        name = f"test-file-{i}.bin"
        assert (restore_dir / name).read_bytes() == (source_dir / name).read_bytes()


@pytest.mark.parametrize(
    "options,is_history_in_home",
    [
        ([], False),
        (["--keyring", "--unprotected-key"], False),
        (["--prompt"], False),
        (["--history-in-home"], True),
        (["--prompt", "--history-in-home"], True),
    ],
)
def test_new_dest_history_location(
    tmp_path: Path, monkeypatch, test_credential_store, options, is_history_in_home
):
    _run_backup_new_dest(tmp_path, monkeypatch, options)

    home_bid = (tmp_path / "home" / ".oakchet" / "backup" / "history").resolve()
    dest_bid = (tmp_path / "test-dest" / ".oakchet" / "backup" / "history").resolve()
    if is_history_in_home:
        # As before: the primary backup history is in the home directory, with
        # a copy in the destination.
        assert _StubBackup.backup_info_dirs == [[home_bid, dest_bid]]
    else:
        assert _StubBackup.backup_info_dirs == [[dest_bid]]


def test_existing_dest_setup_options_ignored_with_warning(
    tmp_path: Path, monkeypatch, caplog
):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_unprotected_key=True,
    )
    atbu_cfg, _, _ = backup_cmdline.get_local_filesystem_backup_info(
        storage_location_path=dest_dir
    )
    backup_info_dirs = atbu_cfg.get_backup_info_dirs()

    caplog.clear()
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_keyring=True,
        is_history_in_home=True,
    )

    assert (
        "Ignoring --keyring, --history-in-home because 'test-dest' already exists."
        in caplog.text
    )
    atbu_cfg, _, _ = backup_cmdline.get_local_filesystem_backup_info(
        storage_location_path=dest_dir
    )
    assert atbu_cfg.get_backup_info_dirs() == backup_info_dirs


@pytest.mark.parametrize(
    "options",
    [
        ["--unprotected-key"],
        # With --prompt, ENTER uses the --name value.
        ["--prompt"],
    ],
)
def test_new_dest_name_option(tmp_path: Path, monkeypatch, test_credential_store, options):
    _run_backup_new_dest(tmp_path, monkeypatch, ["--name", "Test-Name", *options])

    storage_def_name, _ = _get_encryption_section(tmp_path / "test-dest")
    assert storage_def_name == "test-name"


@pytest.mark.parametrize(
    "name,expected_error",
    [
        ("test-dest", "already exists. Use --name"),
        ("test*name", "cannot be used as a storage definition name"),
    ],
)
def test_new_dest_name_not_usable(tmp_path: Path, monkeypatch, name, expected_error):
    _isolate_home(monkeypatch, tmp_path / "home")
    # Test data only: a storage definition in the home folder (such as a cloud
    # destination) already uses the name. Another local destination using the
    # same name is not detected, since its definition is kept in its own folder.
    config_dir = tmp_path / "home" / ".oakchet" / "backup"
    config_dir.mkdir(parents=True)
    (config_dir / "stgdef--test-dest.json").write_text("{}")
    with pytest.raises(InvalidCommandLineArgument, match=re.escape(expected_error)):
        get_local_filesystem_backup_with_wizard(
            storage_location_path=tmp_path / "other-dest",
            default_storage_def_name=name,
            is_unprotected_key=True,
        )


def _write_test_history_file(history_dir: Path) -> Path:
    # Test data only: stands in for another destination's backup history.
    history_dir.mkdir(parents=True)
    history_path = history_dir / "test-dest.atbuinf"
    history_path.write_bytes(b"test history data")
    return history_path


@pytest.mark.parametrize(
    "is_history_in_home,history_in",
    [
        (True, "home"),
        (True, "dest"),
        (False, "dest"),
    ],
)
def test_new_dest_history_exists_refused(
    tmp_path: Path, monkeypatch, is_history_in_home, history_in
):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    history_dir = {
        "home": tmp_path / "home" / ".oakchet" / "backup" / "history",
        "dest": dest_dir / ".oakchet" / "backup" / "history",
    }[history_in]
    history_path = _write_test_history_file(history_dir)

    with pytest.raises(
        InvalidCommandLineArgument,
        match=re.escape(
            f"Backup history for 'test-dest' already exists, possibly from another "
            f"destination with the same name: {history_path} "
            f"Use --name to choose another name."
        ),
    ):
        get_local_filesystem_backup_with_wizard(
            storage_location_path=dest_dir,
            is_unprotected_key=True,
            is_history_in_home=is_history_in_home,
        )

    # No storage definition was created, and the history is untouched.
    _, _, storage_def = backup_cmdline.get_local_filesystem_backup_info(
        storage_location_path=dest_dir
    )
    assert storage_def is None
    assert history_path.read_bytes() == b"test history data"


def test_new_dest_home_history_unused_not_refused(tmp_path: Path, monkeypatch):
    _isolate_home(monkeypatch, tmp_path / "home")
    _write_test_history_file(tmp_path / "home" / ".oakchet" / "backup" / "history")

    # The history is kept only in the destination, so the home history file
    # with the same name is not used and does not block the name.
    _, storage_def_name, _, _, _ = get_local_filesystem_backup_with_wizard(
        storage_location_path=tmp_path / "test-dest",
        is_unprotected_key=True,
    )
    assert storage_def_name == "test-dest"


def test_new_dest_prompt_history_exists_asks_again(
    tmp_path: Path, monkeypatch, capsys, test_credential_store
):
    _isolate_home(monkeypatch, tmp_path / "home")
    _write_test_history_file(tmp_path / "home" / ".oakchet" / "backup" / "history")
    # ENTER (the default name, whose history exists), then another name. Any
    # further question raises StopIteration rather than looping forever.
    answers = iter(["", "test-other-name"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(
        backup_cmdline, "setup_backup_encryption_wizard", lambda **kwargs: None
    )

    _, storage_def_name, _, _, _ = get_local_filesystem_backup_with_wizard(
        storage_location_path=tmp_path / "test-dest",
        is_prompt=True,
        is_history_in_home=True,
    )
    assert storage_def_name == "test-other-name"
    assert "Backup history for 'test-dest' already exists" in capsys.readouterr().out


def test_new_dest_prompt_keyring_entry_exists_asks_again(
    tmp_path: Path, monkeypatch, capsys, test_credential_store
):
    _isolate_home(monkeypatch, tmp_path / "home")
    # Test data only: stands in for another destination's key.
    test_credential_store[("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)] = (
        CredentialByteArray(b"a:dGVzdC1rZXk=")
    )
    # ENTER (the default name, whose keyring entry exists), then another name,
    # then ENTER to each encryption question (key in the keyring, no password).
    # Running out of answers raises StopIteration rather than looping forever.
    answers = iter(["", "test-other-name", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    _, storage_def_name, _, _, _ = get_local_filesystem_backup_with_wizard(
        storage_location_path=tmp_path / "test-dest",
        is_prompt=True,
    )
    assert storage_def_name == "test-other-name"
    assert "The OS keyring already has a backup encryption key for 'test-dest'" in (
        capsys.readouterr().out
    )
    # The existing entry is unchanged, and the new key has its own entry.
    assert test_credential_store[
        ("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)
    ] == CredentialByteArray(b"a:dGVzdC1rZXk=")
    assert (
        "test-other-name", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION
    ) in test_credential_store


def test_backup_recreated_dest_with_home_history_refused(tmp_path: Path):
    # Test data only: random content.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for i in range(3):
        (source_dir / f"test-file-{i}.bin").write_bytes(os.urandom(16 * 1024))
    dest_dir = tmp_path / "test-dest"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ, USERPROFILE=str(home_dir), HOME=str(home_dir))
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None
    home_history = home_dir / ".oakchet" / "backup" / "history" / "test-dest.atbuinf"

    def run_atbu(args):
        return subprocess.run(
            [atbu_path, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
            check=False,
        )

    proc = run_atbu([
        "backup", str(source_dir), str(dest_dir), "--full",
        "--unprotected-key", "--history-in-home",
    ])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    home_history_before = home_history.read_bytes()

    # The destination is deleted and a new one is created with the same name.
    # Its backup must not use the old destination's history in the home folder,
    # where the source files would be seen as unchanged and not backed up.
    shutil.rmtree(dest_dir)
    proc = run_atbu([
        "backup", str(source_dir), str(dest_dir), "--incremental-plus",
        "--unprotected-key", "--history-in-home",
    ])
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0, output
    assert "Backup history for 'test-dest' already exists" in output
    assert "Starting backup" not in output
    assert home_history.read_bytes() == home_history_before


def test_existing_dest_name_option_ignored_with_warning(
    tmp_path: Path, monkeypatch, caplog
):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_unprotected_key=True,
    )
    caplog.clear()
    _, storage_def_name, _, _, _ = get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        default_storage_def_name="test-other-name",
    )
    assert storage_def_name == "test-dest"
    assert "Ignoring --name because 'test-dest' already exists." in caplog.text


def _set_backup_password(
    monkeypatch, dest_dir: Path, old_password: str, new_password: str
):
    """Run 'atbu creds set-password <dest> backup', unlocking the key with
    old_password. If new_password is None, choose automatic use of the key
    (no password).
    """
    answers = iter(["a" if new_password is None else "p"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    def prompt_password(prompt, prompt_again=None, hidden=True):
        if prompt.startswith("Enter the password for"):
            return CredentialByteArray(old_password.encode("utf-8"))
        return CredentialByteArray(new_password.encode("utf-8"))

    monkeypatch.setattr(credentials, "prompt_for_password_with_yubikey_opt", prompt_password)
    monkeypatch.setattr(creds_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password)
    args = create_argparse().parse_args(
        ["creds", "set-password", str(dest_dir), "backup"]
    )
    args.func(args)


def _get_saved_backup_info_dirs(dest_dir: Path) -> list[str]:
    atbu_cfg = AtbuConfig(path=dest_dir / ".oakchet" / "backup" / "config.json")
    atbu_cfg.load_config_file(create_if_not_exist=False)
    return [str(bid) for bid in atbu_cfg.get_config_backup_info_dirs()]


def test_load_dest_config_keeps_backup_info_dirs(tmp_path: Path, monkeypatch):
    # Loading a destination's configuration must not change its backup
    # history directories, which are saved if the configuration is saved.
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_unprotected_key=True,
    )
    for _ in range(2):
        atbu_cfg, _, _ = AtbuConfig.access_filesystem_storage_config(
            storage_location_path=dest_dir,
            resolve_storage_def_secrets=False,
            create_if_not_exist=False,
        )
        assert [str(bid) for bid in atbu_cfg.get_config_backup_info_dirs()] == [
            str(Path("{CONFIG_DIR}/history"))
        ]


def _use_password(monkeypatch, password: str):
    def prompt_password(prompt, prompt_again=None, hidden=True):
        return CredentialByteArray(password.encode("utf-8"))

    monkeypatch.setattr(backup_cmdline, "prompt_for_password_with_yubikey_opt", prompt_password)
    monkeypatch.setattr(credentials, "prompt_for_password_with_yubikey_opt", prompt_password)


@pytest.mark.parametrize("new_password", ["test-new-password", None])
def test_set_password_key_in_dest_config(
    tmp_path: Path, monkeypatch, caplog, test_credential_store, new_password
):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    _use_password(monkeypatch, TEST_PASSWORD)
    get_local_filesystem_backup_with_wizard(storage_location_path=dest_dir)
    key_before = bytes(_resolve_encryption_key(dest_dir))
    backup_info_dirs_before = _get_saved_backup_info_dirs(dest_dir)
    assert len(backup_info_dirs_before) == 1

    _set_backup_password(
        monkeypatch, dest_dir, old_password=TEST_PASSWORD, new_password=new_password
    )

    # The key stays in the destination's configuration, unchanged, and nothing
    # is written to the keyring.
    assert len(test_credential_store) == 0
    # The rest of the saved configuration is unchanged.
    assert _get_saved_backup_info_dirs(dest_dir) == backup_info_dirs_before
    _, enc_section = _get_encryption_section(dest_dir)
    assert enc_section[CONFIG_VALUE_NAME_ENCRYPTION_KEY] != CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    if new_password is None:
        # No password is needed.
        _use_password(monkeypatch, "test-wrong-password")
        assert bytes(_resolve_encryption_key(dest_dir)) == key_before
        assert "WARNING: The backup encryption key is stored without password" in caplog.text
    else:
        _use_password(monkeypatch, new_password)
        assert bytes(_resolve_encryption_key(dest_dir)) == key_before
        _use_password(monkeypatch, TEST_PASSWORD)
        with pytest.raises(PasswordAuthenticationFailure):
            _resolve_encryption_key(dest_dir)


def test_set_password_key_in_keyring(tmp_path: Path, monkeypatch, test_credential_store):
    _isolate_home(monkeypatch, tmp_path / "home")
    dest_dir = tmp_path / "test-dest"
    _use_password(monkeypatch, TEST_PASSWORD)
    get_local_filesystem_backup_with_wizard(storage_location_path=dest_dir, is_keyring=True)
    key_before = bytes(_resolve_encryption_key(dest_dir))
    keyring_entry_before = bytes(
        test_credential_store[("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)]
    )

    _set_backup_password(
        monkeypatch, dest_dir, old_password=TEST_PASSWORD, new_password="test-new-password"
    )

    # The key stays in the keyring, protected by the new password.
    _, enc_section = _get_encryption_section(dest_dir)
    assert enc_section[CONFIG_VALUE_NAME_ENCRYPTION_KEY] == CONFIG_KEY_VALUE_KEYRING_INDIRECTION
    assert list(test_credential_store.keys()) == [
        ("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)
    ]
    assert bytes(
        test_credential_store[("test-dest", CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)]
    ) != keyring_entry_before
    _use_password(monkeypatch, "test-new-password")
    assert bytes(_resolve_encryption_key(dest_dir)) == key_before
