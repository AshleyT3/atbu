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
r"""Recover restores only the backup information stored in the destination
(objects named zz-backup-info-*), never other objects whose names happen to
start with the storage definition name. Backup information recovered under a
new storage definition name is renamed inside to match, keeping each specific
backup's timestamp.
"""

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest

from oakchet_backup.backup.backup_dao import (
    BackupInformationDatabase,
    close_db_api,
    rename_backup_information,
)
from oakchet_backup.backup.exception import BackupInformationError


def _run_atbu(env: dict, args: list) -> tuple[int, str]:
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None
    proc = subprocess.run(
        [atbu_path, *args],
        env=env,
        capture_output=True,
        timeout=240,
        check=False,
    )
    return proc.returncode, proc.stdout.decode(errors="replace")


def test_recover_ignores_objects_named_like_the_destination(tmp_path: Path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    # Isolate the user's configuration. The encryption key is kept in the
    # destination's configuration, so no keyring is used.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file.txt").write_bytes(b"test data")
    dest_dir = tmp_path / "test-dest"
    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )
    assert returncode == 0, output
    # A backed up file is stored under a hash-based name, which can start with
    # the storage definition name ("test-dest") if that name looks like a hash.
    # Stand in for that with a copy of the backed up file named that way.
    backed_up_objects = list(dest_dir.glob("*/*.atbake"))
    assert len(backed_up_objects) == 1
    (dest_dir / "te").mkdir()
    shutil.copy2(backed_up_objects[0], dest_dir / "te" / "test-dest-0000.atbake")
    backup_info_dir = dest_dir / ".oakchet" / "backup" / "history"
    files_before = sorted(p.name for p in backup_info_dir.iterdir())

    returncode, output = _run_atbu(env, ["recover", str(dest_dir), "--no-prompt"])

    assert returncode == 0, output
    assert "test-dest-0000" not in output
    recovered_files = sorted(
        p.name for p in backup_info_dir.iterdir() if p.name not in files_before
    )
    assert len(recovered_files) == 1
    assert recovered_files[0].startswith("test-dest-")
    assert recovered_files[0].endswith(".atbuinf")


def _create_test_history(history_path: Path, specific_backup_names: list[str]):
    """Create backup information named after the file, holding the given
    specific backups with no files.
    """
    try:
        BackupInformationDatabase.load(
            backup_database_file_path=history_path,
            create_if_not_exist=True,
        )
    finally:
        close_db_api()
    conn = sqlite3.connect(history_path)
    try:
        for sb_name in specific_backup_names:
            # Test data only.
            conn.execute(
                "INSERT INTO specific_backups (backups_id, name, "
                "backup_start_time_utc, object_name_hash_salt, backup_type) "
                "VALUES (1, ?, '2026-12-08 06:47:00+00:00', 'test-salt', 'full')",
                (sb_name,),
            )
        conn.commit()
    finally:
        conn.close()


def _get_stored_names(history_path: Path) -> tuple[list, list]:
    conn = sqlite3.connect(history_path)
    try:
        backups_names = [r[0] for r in conn.execute("SELECT name FROM backups")]
        sb_names = [
            r[0] for r in conn.execute("SELECT name FROM specific_backups ORDER BY id")
        ]
    finally:
        conn.close()
    return backups_names, sb_names


def test_rename_backup_information_then_load(tmp_path: Path):
    history_path = tmp_path / "test-dest-new-name.atbuinf"
    # Created as "test-dest", then given the new file name, as recover does.
    _create_test_history(
        tmp_path / "test-dest.atbuinf",
        ["test-dest-20261207-064700", "test-dest-20261208-064700"],
    )
    (tmp_path / "test-dest.atbuinf").rename(history_path)

    old_name = rename_backup_information(
        db_file_path=history_path, new_backup_base_name="test-dest-new-name"
    )

    assert old_name == "test-dest"
    try:
        backup_history = BackupInformationDatabase.load(
            backup_database_file_path=history_path,
        )
        sb_names = sorted(
            sbi.specific_backup_name for sbi in backup_history.get_specific_backups()
        )
    finally:
        close_db_api()
    assert sb_names == [
        "test-dest-new-name-20261207-064700",
        "test-dest-new-name-20261208-064700",
    ]


@pytest.mark.parametrize(
    "bad_sb_name",
    ["test-dest-other-20261208-064700", "test-dest-20261208", "other-20261208-064700"],
)
def test_rename_backup_information_unexpected_name_changes_nothing(
    tmp_path: Path, bad_sb_name
):
    history_path = tmp_path / "test-dest.atbuinf"
    _create_test_history(history_path, ["test-dest-20261207-064700", bad_sb_name])

    with pytest.raises(BackupInformationError) as exc_info:
        rename_backup_information(
            db_file_path=history_path, new_backup_base_name="test-dest-new-name"
        )

    assert f"\n{bad_sb_name}" in str(exc_info.value)
    assert _get_stored_names(history_path) == (
        ["test-dest"],
        ["test-dest-20261207-064700", bad_sb_name],
    )


def test_recover_under_new_name_then_backup(tmp_path: Path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file.txt").write_bytes(b"test data")
    dest_dir = tmp_path / "test-dest"
    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )
    assert returncode == 0, output
    # Stand in for importing the storage definition under a new name: rename it
    # in the destination's configuration. The local backup information is lost.
    config_path = dest_dir / ".oakchet" / "backup" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    storage_defs = config["storage-definitions"]
    storage_defs["test-dest-new-name"] = storage_defs.pop("test-dest")
    config_path.write_text(json.dumps(config, indent=4), encoding="utf-8")
    backup_info_dir = dest_dir / ".oakchet" / "backup" / "history"
    shutil.rmtree(backup_info_dir)

    returncode, output = _run_atbu(env, ["recover", str(dest_dir), "--no-prompt"])
    assert returncode == 0, output

    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--incremental"]
    )
    assert returncode == 0, output
    try:
        backup_history = BackupInformationDatabase.load(
            backup_base_name="test-dest-new-name",
            backup_info_dir=backup_info_dir,
        )
        sb_names = [
            sbi.specific_backup_name for sbi in backup_history.get_specific_backups()
        ]
    finally:
        close_db_api()
    assert len(sb_names) == 2
    assert all(n.startswith("test-dest-new-name-") for n in sb_names)
