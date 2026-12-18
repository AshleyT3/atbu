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
r"""Backup information stores the ID of the destination (storage definition) it
belongs to. Another destination with the same name, sharing the backup
information in the home folder, is refused. Backup information created before
IDs were stored gets the ID on the next backup.
"""

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess


def _run_atbu(env: dict, args: list) -> tuple[int, str]:
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None
    proc = subprocess.run(
        [atbu_path, *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=240,
        check=False,
    )
    return proc.returncode, proc.stdout.decode(errors="replace")


def _isolated_env(tmp_path: Path) -> dict:
    # Isolate the user's configuration. Encryption keys are kept in each
    # destination's configuration, so no keyring is used.
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    return env


def _make_source(tmp_path: Path) -> Path:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file.txt").write_bytes(b"test data")
    return source_dir


def _get_dest_id(dest_dir: Path) -> str:
    config = json.loads(
        (dest_dir / ".oakchet" / "backup" / "config.json").read_text(encoding="utf-8")
    )
    return config["storage-definitions"]["test-dest"]["id"]


def _get_stored_dest_id(history_path: Path) -> str:
    conn = sqlite3.connect(history_path)
    try:
        return conn.execute("SELECT storage_def_id FROM backups").fetchone()[0]
    finally:
        conn.close()


def _get_history_content(history_path: Path) -> list[str]:
    """The database content as SQL, without the query planner statistics
    (sqlite_stat1) that opening a database can update.
    """
    conn = sqlite3.connect(history_path)
    try:
        return [line for line in conn.iterdump() if "sqlite_stat" not in line]
    finally:
        conn.close()


def test_new_history_stores_destination_id(tmp_path: Path):
    env = _isolated_env(tmp_path)
    source_dir = _make_source(tmp_path)
    dest_dir = tmp_path / "test-dest"

    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )

    assert returncode == 0, output
    history_path = dest_dir / ".oakchet" / "backup" / "history" / "test-dest.atbuinf"
    assert _get_stored_dest_id(history_path) == _get_dest_id(dest_dir)


def test_same_name_destination_sharing_home_history_refused(tmp_path: Path):
    env = _isolated_env(tmp_path)
    source_dir = _make_source(tmp_path)
    dest_a_dir = tmp_path / "a" / "test-dest"
    dest_b_dir = tmp_path / "b" / "test-dest"
    home_info_dir = tmp_path / "home" / ".oakchet" / "backup" / "history"
    returncode, output = _run_atbu(
        env,
        ["backup", str(source_dir), str(dest_a_dir), "--full",
         "--unprotected-key", "--history-in-home"],
    )
    assert returncode == 0, output
    # Stand in for a second destination with the same name created before
    # atbu refused that: create it while the first one's home history is set
    # aside, then put the first one's history back.
    home_info_dir.rename(tmp_path / "home-info-a")
    returncode, output = _run_atbu(
        env,
        ["backup", str(source_dir), str(dest_b_dir), "--full",
         "--unprotected-key", "--history-in-home"],
    )
    assert returncode == 0, output
    shutil.rmtree(home_info_dir)
    (tmp_path / "home-info-a").rename(home_info_dir)
    home_history = home_info_dir / "test-dest.atbuinf"
    home_history_before = _get_history_content(home_history)

    returncode, backup_output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_b_dir), "--incremental"]
    )
    assert returncode != 0, backup_output
    returncode, restore_output = _run_atbu(
        env,
        ["restore", str(dest_b_dir), "backup:last", "files:*",
         str(tmp_path / "restore")],
    )
    assert returncode != 0, restore_output

    for output in [backup_output, restore_output]:
        assert "belongs to another destination with the same name" in output
        assert _get_dest_id(dest_a_dir) in output
        assert _get_dest_id(dest_b_dir) in output
    assert _get_history_content(home_history) == home_history_before
    assert not (tmp_path / "restore").exists()


def test_history_without_destination_id_gets_it_on_next_backup(tmp_path: Path):
    env = _isolated_env(tmp_path)
    source_dir = _make_source(tmp_path)
    dest_dir = tmp_path / "test-dest"
    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )
    assert returncode == 0, output
    # Make the history as it was at schema version 0.04, before IDs were stored.
    history_path = dest_dir / ".oakchet" / "backup" / "history" / "test-dest.atbuinf"
    conn = sqlite3.connect(history_path)
    try:
        conn.execute("ALTER TABLE backups DROP COLUMN storage_def_id")
        conn.execute("UPDATE backup_db SET version='0.04'")
        conn.commit()
    finally:
        conn.close()

    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--incremental"]
    )

    assert returncode == 0, output
    assert _get_stored_dest_id(history_path) == _get_dest_id(dest_dir)
    conn = sqlite3.connect(history_path)
    try:
        version = conn.execute("SELECT version FROM backup_db").fetchone()[0]
        backup_count = conn.execute("SELECT COUNT(*) FROM specific_backups").fetchone()[0]
    finally:
        conn.close()
    assert version == "0.05"
    assert backup_count == 2
