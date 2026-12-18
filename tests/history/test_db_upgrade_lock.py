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
r"""Opening a history database that needs a schema upgrade leaves no write
lock held. A held lock made the pre-read of a history over 1 GiB fail on
Windows (Errno 13, Permission denied) right after the upgrade.
"""

import sqlite3
from pathlib import Path

from oakchet_backup.backup.db_api import DbAppApi, DbSchema


def _make_history_at_0_04(path: Path):
    # Test data only.
    api = DbAppApi.create_new_db(
        new_db_file_path=str(path), backup_base_name="test-backup", storage_def_id="test-id"
    )
    api.close()
    conn = sqlite3.connect(path)
    try:
        conn.execute("ALTER TABLE backups DROP COLUMN storage_def_id")
        conn.execute("UPDATE backup_db SET version='0.04'")
        conn.commit()
    finally:
        conn.close()


def _is_write_lock_held(path: Path) -> bool:
    other = sqlite3.connect(path, timeout=0, autocommit=True)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError as ex:
        assert "locked" in str(ex)
        return True
    finally:
        other.close()


def test_upgrade_on_open_leaves_no_write_lock(tmp_path: Path):
    path = tmp_path / "test-backup.atbuinf"
    _make_history_at_0_04(path)

    api = DbAppApi.open_db(path)
    try:
        assert not _is_write_lock_held(path)
        version = api.db.execute("SELECT version FROM backup_db").fetchone()[0]
        assert version == DbSchema.VERSION
    finally:
        api.close()
