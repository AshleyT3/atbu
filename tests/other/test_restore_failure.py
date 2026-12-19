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
r"""A file that fails to restore leaves nothing at its restore path, wherever
the backup file is damaged, and a file already at that path is left untouched.
"""

import glob
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest

from oakchet_backup.backup.constants import TEMP_NAME_PREFIX

DAMAGED_FILE_NAME = "test-file-damaged.bin"
GOOD_FILE_NAME = "test-file-good.bin"
EXISTING_FILE_CONTENT = b"test data: file existing before the restore"


def _run_atbu(env: dict, args: list, stdin_text: str = None) -> tuple[int, str]:
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None
    proc = subprocess.run(
        [atbu_path, *args],
        input=None if stdin_text is None else stdin_text.encode(),
        env=env,
        capture_output=True,
        timeout=240,
        check=False,
    )
    return proc.returncode, proc.stdout.decode(errors="replace")


@pytest.fixture(scope="module")
def backups(tmp_path_factory):
    """Backups of the same test data, with and without encryption and
    compression. Encryption keys are kept in each destination's configuration,
    so no keyring is used.
    """
    tmp_path = tmp_path_factory.mktemp("restore_failure")
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / DAMAGED_FILE_NAME).write_bytes(os.urandom(1024 * 1024))
    (source_dir / GOOD_FILE_NAME).write_bytes(b"test data " * 100000)
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    # Isolate the user's configuration: atbu's default config folder is in the
    # home directory.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)

    dest_dirs = {}
    for is_encrypted in [True, False]:
        for compression in ["normal", "none"]:
            name = f"test-dest-restore-failure-{'enc' if is_encrypted else 'noenc'}-{compression}"
            dest_dir = tmp_path / name
            if is_encrypted:
                returncode, output = _run_atbu(
                    env,
                    ["backup", str(source_dir), str(dest_dir), "--full",
                     "-z", compression, "--unprotected-key"],
                )
            else:
                # Answers: the storage definition name, then no encryption.
                returncode, output = _run_atbu(
                    env,
                    ["backup", str(source_dir), str(dest_dir), "--full",
                     "-z", compression, "--prompt"],
                    stdin_text=f"{name}{os.linesep}n{os.linesep}",
                )
            assert returncode == 0, output
            # Each test damages the destination, then restores it from this copy.
            # (A destination is found only at the path in its configuration.)
            shutil.copytree(dest_dir, tmp_path / f"{name}-pristine")
            dest_dirs[(is_encrypted, compression)] = dest_dir
    return tmp_path, source_dir, env, dest_dirs


def _get_storage_object_path(dest_dir: Path, file_name: str) -> Path:
    con = sqlite3.connect(glob.glob(str(dest_dir / ".oakchet" / "backup" / "history" / "*.atbuinf"))[0])
    try:
        for path, object_name in con.execute(
            "SELECT pv.path, b.storage_object_name FROM backup_file_info b "
            "JOIN path_values pv ON pv.id = b.path_value_id"
        ):
            if os.path.basename(path) == file_name:
                return next(dest_dir.rglob(object_name))
    finally:
        con.close()
    raise AssertionError(f"No storage object for {file_name}")


def _damage(object_path: Path, damage: str):
    size = object_path.stat().st_size
    if damage == "end":
        with open(object_path, "r+b") as f:
            f.truncate(size - 16)
        return
    # One flipped byte, either early in the file (the encrypted preamble) or
    # in the middle of the file data.
    offset = 60 if damage == "preamble" else size // 2
    with open(object_path, "r+b") as f:
        f.seek(offset)
        b = f.read(1)
        f.seek(offset)
        f.write(bytes([b[0] ^ 0xFF]))


def _get_restore_path(restore_dir: Path, file_name: str) -> Path:
    # The test files are in one folder, which the restore maps to restore_dir.
    return restore_dir / file_name


DAMAGE_CASES = [
    (True, "normal", "preamble"),
    (True, "normal", "data"),
    (True, "normal", "end"),
    (True, "none", "preamble"),
    (True, "none", "data"),
    (True, "none", "end"),
    # Without encryption, a flipped byte in the plaintext preamble may not fail
    # the restore (for example, a changed digit of the accessed time).
    (False, "normal", "data"),
    (False, "normal", "end"),
    (False, "none", "data"),
    (False, "none", "end"),
]


@pytest.mark.parametrize("is_encrypted,compression,damage", DAMAGE_CASES)
@pytest.mark.parametrize("is_existing_file", [False, True])
def test_restore_failure_leaves_nothing(
    backups, is_encrypted, compression, damage, is_existing_file
):
    tmp_path, source_dir, env, dest_dirs = backups
    case_name = (
        f"{'enc' if is_encrypted else 'noenc'}-{compression}-{damage}-"
        f"{'existing' if is_existing_file else 'new'}"
    )
    dest_dir = dest_dirs[(is_encrypted, compression)]
    shutil.rmtree(dest_dir)
    shutil.copytree(dest_dir.parent / f"{dest_dir.name}-pristine", dest_dir)
    _damage(_get_storage_object_path(dest_dir, DAMAGED_FILE_NAME), damage)
    restore_dir = tmp_path / case_name / "restore"
    damaged_path = _get_restore_path(restore_dir, DAMAGED_FILE_NAME)
    good_path = _get_restore_path(restore_dir, GOOD_FILE_NAME)
    if is_existing_file:
        for path in [damaged_path, good_path]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(EXISTING_FILE_CONTENT)

    args = ["restore", str(dest_dir), "backup:last", "files:*", str(restore_dir)]
    if is_existing_file:
        args.append("--overwrite")
    returncode, output = _run_atbu(env, args)

    assert returncode == 1, output
    assert "Restore failed" in output
    # Nothing restored at the damaged file's path, and a file already there is
    # untouched.
    if is_existing_file:
        assert damaged_path.read_bytes() == EXISTING_FILE_CONTENT
    else:
        assert not damaged_path.exists()
    # The other file is restored, with its modified time.
    source_good = source_dir / GOOD_FILE_NAME
    assert good_path.read_bytes() == source_good.read_bytes()
    assert abs(good_path.stat().st_mtime - source_good.stat().st_mtime) < 0.01
    # No temp files are left.
    assert not [p for p in restore_dir.rglob(f"{TEMP_NAME_PREFIX}*")]
