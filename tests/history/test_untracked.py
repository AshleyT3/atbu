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
r"""untracked: list a local destination's backup files its history does not
use, and history entries whose backup file is missing. These tests do not use
the OS keyring: the backup encryption key is stored in the destination's
configuration.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


@pytest.fixture(name="backed_up_dest")
def fixture_backed_up_dest(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file-0.txt").write_bytes(b"test data 0")
    (source_dir / "test-file-1.txt").write_bytes(b"test data 1")
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ, USERPROFILE=str(home_dir), HOME=str(home_dir))
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None

    def run_atbu(args):
        proc = subprocess.run(
            [atbu_path, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
            check=False,
        )
        return proc.returncode, proc.stdout + proc.stderr

    dest_dir = tmp_path / "test-dest"
    returncode, output = run_atbu(
        ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key", "--no-hints"]
    )
    assert returncode == 0, output
    return source_dir, dest_dir, run_atbu


def _assert_count(output: str, label: str, count: int):
    assert re.search(rf"^{label} \.+ {count}$", output, re.MULTILINE), output


def _get_backup_files(dest_dir: Path) -> list[Path]:
    return sorted(dest_dir.rglob("*.atbake"))


def test_untracked_none(backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest

    returncode, output = run_atbu(["untracked", str(dest_dir)])

    assert returncode == 0, output
    _assert_count(output, "Backup files in the history", 2)
    _assert_count(output, "Backup files the history does not use", 0)
    _assert_count(output, "Backup files missing", 0)


def test_untracked_listed_and_moved_out(tmp_path: Path, backed_up_dest):
    source_dir, dest_dir, run_atbu = backed_up_dest
    backup_files_before = _get_backup_files(dest_dir)
    # As if a backup ended without saving its history: back up a new file,
    # then put back the history from before that backup.
    history_path = dest_dir / ".oakchet" / "backup" / "history" / "test-dest.atbuinf"
    saved_history = tmp_path / "saved-history.atbuinf"
    shutil.copy2(history_path, saved_history)
    # Test data only.
    (source_dir / "test-file-2.txt").write_bytes(b"test data 2")
    returncode, output = run_atbu(
        ["backup", str(source_dir), str(dest_dir), "--incremental", "--no-hints"]
    )
    assert returncode == 0, output
    shutil.copy2(saved_history, history_path)
    untracked_paths = [
        p for p in _get_backup_files(dest_dir) if p not in backup_files_before
    ]
    assert len(untracked_paths) == 1
    # And a backup file the history uses goes missing.
    missing_path = backup_files_before[0]
    missing_path.unlink()

    returncode, output = run_atbu(["untracked", str(dest_dir)])

    assert returncode != 0, output
    _assert_count(output, "Backup files the history does not use", 1)
    assert f"  {untracked_paths[0]}" in output.splitlines(), output
    _assert_count(output, "Backup files missing", 1)
    assert f"  {missing_path.name}" in output.splitlines(), output
    assert untracked_paths[0].exists()

    # Another backup file can share the folder, named by the first two
    # characters of the file name.
    is_folder_emptied = len(list(untracked_paths[0].parent.iterdir())) == 1
    move_to_dir = tmp_path / "test-moved-out"
    returncode, output = run_atbu(
        ["untracked", str(dest_dir), "--move-to", str(move_to_dir)]
    )

    assert returncode != 0, output
    _assert_count(output, "Backup files moved out", 1)
    assert not untracked_paths[0].exists()
    assert (move_to_dir / untracked_paths[0].relative_to(dest_dir)).is_file()
    # A folder the move emptied is removed.
    assert untracked_paths[0].parent.exists() != is_folder_emptied

    returncode, output = run_atbu(["untracked", str(dest_dir)])

    _assert_count(output, "Backup files the history does not use", 0)
    _assert_count(output, "Backup files missing", 1)


def test_untracked_move_to_inside_destination_refused(backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest

    returncode, output = run_atbu(
        ["untracked", str(dest_dir), "--move-to", str(dest_dir / "test-moved-out")]
    )

    assert returncode != 0, output
    assert "The folder to move to must be outside the destination folder:" in output
