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
r"""Backup information (history) is SQLite only. A JSON backup information
file, supported by earlier releases, is refused with a message saying how to
convert it. Saving refuses to replace a file that is not an SQLite database,
and an existing database is only added to, one backup at a time.
"""

import gzip
from pathlib import Path

import pytest

from oakchet_backup.backup.backup_dao import BackupInformationDatabase, close_db_api
from oakchet_backup.backup.exception import BackupInformationError


def test_json_backup_information_is_refused(tmp_path: Path):
    # Test data only: the start of a JSON backup information file.
    json_history_path = tmp_path / "test-dest.atbuinf"
    json_history_path.write_text(
        '{"name": "ATBU Backup Information", "version": "0.04", "backups": {}}',
        encoding="utf-8",
    )

    with pytest.raises(BackupInformationError) as exc_info:
        BackupInformationDatabase.load(
            backup_base_name="test-dest",
            backup_info_dir=tmp_path,
        )

    assert "Only SQLite backup information is supported" in str(exc_info.value)
    assert "--db-type sqlite" in str(exc_info.value)


def test_save_refuses_a_file_that_is_not_backup_information(tmp_path: Path):
    # Test data only: a gzip file where the backup information file belongs.
    not_history_path = tmp_path / "test-dest.atbuinf"
    not_history_bytes = gzip.compress(b"test data")
    not_history_path.write_bytes(not_history_bytes)
    bid = BackupInformationDatabase(
        backup_base_name="test-dest",
        backup_info_dir=tmp_path,
    )

    with pytest.raises(BackupInformationError) as exc_info:
        bid.save(dest_backup_info_dir=tmp_path, create_numbered_backup=False)

    assert "must be an SQLite database" in str(exc_info.value)
    assert not_history_path.read_bytes() == not_history_bytes


def test_save_without_a_backup_does_not_replace_existing_database(tmp_path: Path):
    try:
        bid = BackupInformationDatabase.load(
            backup_base_name="test-dest",
            backup_info_dir=tmp_path,
            create_if_not_exist=True,
        )
    finally:
        close_db_api()
    history_path = tmp_path / "test-dest.atbuinf"
    history_bytes = history_path.read_bytes()

    with pytest.raises(BackupInformationError) as exc_info:
        bid.save(dest_backup_info_dir=tmp_path, create_numbered_backup=False)

    assert "backup to add is required" in str(exc_info.value)
    assert history_path.read_bytes() == history_bytes
