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
r"""A restore or verify naming two destinations uses each destination's own
backup information. A backup information file whose stored backup name differs
from its file name is refused.
"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from oakchet_backup.backup.backup_dao import BackupInformationDatabase, close_db_api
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


def test_restore_and_verify_two_destinations(tmp_path: Path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    # Isolate the user's configuration: atbu's default config folder is in the
    # home directory. Encryption keys are kept in each destination's
    # configuration, so no keyring is used.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)

    dest_dirs = []
    for n in [1, 2]:
        source_dir = tmp_path / f"source{n}"
        source_dir.mkdir()
        # Test data only.
        (source_dir / f"test-file-{n}.txt").write_bytes(
            f"test data for destination {n}".encode()
        )
        dest_dir = tmp_path / f"test-dest-multi-{n}"
        returncode, output = _run_atbu(
            env,
            ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"],
        )
        assert returncode == 0, output
        dest_dirs.append(dest_dir)

    restore_dir = tmp_path / "restore"
    returncode, output = _run_atbu(
        env, ["restore", str(dest_dirs[0]), str(dest_dirs[1]), str(restore_dir)]
    )

    assert returncode == 0, output
    for n in [1, 2]:
        assert (restore_dir / f"test-file-{n}.txt").read_bytes() == (
            tmp_path / f"source{n}" / f"test-file-{n}.txt"
        ).read_bytes()

    returncode, output = _run_atbu(
        env,
        ["verify", str(dest_dirs[0]), "backup:last", "files:*",
         str(dest_dirs[1]), "backup:last", "files:*"],
    )

    assert returncode == 0, output


def test_backup_information_file_with_another_name_is_refused(tmp_path: Path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file.txt").write_bytes(b"test data")
    dest_dir = tmp_path / "test-dest-original-name"
    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )
    assert returncode == 0, output
    # A storage definition imported under a new name, then recovered, has
    # backup information files with the new name, but the backup name stored
    # inside is the original one.
    renamed_info_dir = tmp_path / "test-renamed-info"
    renamed_info_dir.mkdir()
    renamed_info_path = renamed_info_dir / "test-dest-new-name.atbuinf"
    shutil.copy2(
        dest_dir / ".oakchet" / "backup" / "history" / "test-dest-original-name.atbuinf",
        renamed_info_path,
    )

    try:
        with pytest.raises(BackupInformationError) as exc_info:
            BackupInformationDatabase.load(
                backup_base_name="test-dest-new-name",
                backup_info_dir=renamed_info_dir,
            )
        # The refused file is not left open.
        renamed_info_path.unlink()
    finally:
        close_db_api()

    assert "does not match the name expected" in str(exc_info.value)
    assert "\ntest-dest-original-name\n" in str(exc_info.value)
    assert "\ntest-dest-new-name\n" in str(exc_info.value)
