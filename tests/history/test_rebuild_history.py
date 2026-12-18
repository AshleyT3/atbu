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
r"""rebuild-history: rebuild a local destination's backup history from its
backup files, found anywhere inside the destination folder. These tests do not
use the OS keyring: the backup encryption key is stored in the destination's
configuration.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

# Test data only.
_TEST_FILES = {
    "test-file-0.txt": b"test data 0",
    "test-dir/test-file-1.txt": b"test data 1",
    "test-dir/test-file-2.bin": os.urandom(64 * 1024),
}


@pytest.fixture(name="backed_up_dest")
def fixture_backed_up_dest(tmp_path: Path):
    """A destination with two backups, the second after one file changed and
    one was added. Its backup history and stored history copies are then
    deleted.
    """
    source_dir = tmp_path / "source"
    for rel_path, data in _TEST_FILES.items():
        (source_dir / rel_path).parent.mkdir(parents=True, exist_ok=True)
        (source_dir / rel_path).write_bytes(data)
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
    # Test data only.
    (source_dir / "test-file-0.txt").write_bytes(b"test data 0, changed")
    (source_dir / "test-dir" / "test-file-3.txt").write_bytes(b"test data 3")
    returncode, output = run_atbu(
        ["backup", str(source_dir), str(dest_dir), "--incremental", "--no-hints"]
    )
    assert returncode == 0, output
    shutil.rmtree(dest_dir / ".oakchet" / "backup" / "history")
    shutil.rmtree(dest_dir / "zz")
    return source_dir, dest_dir, run_atbu


def _assert_count(output: str, label: str, count: int):
    assert re.search(rf"^{label} \.+ {count}$", output, re.MULTILINE), output


def _get_backup_files(dest_dir: Path) -> list[Path]:
    return sorted(dest_dir.rglob("*.atbake"))


def _scramble(dest_dir: Path):
    """Move the backup files into another folder layout."""
    for idx, p in enumerate(_get_backup_files(dest_dir)):
        new_dir = dest_dir / "test-scrambled" / f"test-sub-{idx % 2}" / "test-sub"
        new_dir.mkdir(parents=True, exist_ok=True)
        p.rename(new_dir / p.name)


def _assert_in_place(dest_dir: Path, backup_files: list[Path]):
    for p in backup_files:
        assert p.parent.parent == dest_dir
        assert p.parent.name == p.name[:2]


def test_rebuild_history(tmp_path: Path, backed_up_dest):
    source_dir, dest_dir, run_atbu = backed_up_dest
    # 3 files in the first backup, 2 in the second (1 changed, 1 added).
    assert len(_get_backup_files(dest_dir)) == 5
    _scramble(dest_dir)

    returncode, rebuild_output = run_atbu(["rebuild-history", str(dest_dir)])

    assert returncode == 0, rebuild_output
    output = rebuild_output
    _assert_count(output, "Backups in the history", 2)
    _assert_count(output, "Backup files in the history", 5)
    backup_files = _get_backup_files(dest_dir)
    assert len(backup_files) == 5
    _assert_in_place(dest_dir, backup_files)

    returncode, output = run_atbu(["verify", str(dest_dir), "backup:*", "files:*"])
    assert returncode == 0, output

    restore_dir = tmp_path / "restore"
    returncode, output = run_atbu(["restore", str(dest_dir), str(restore_dir)])
    assert returncode == 0, output
    restored = sorted(
        p.relative_to(restore_dir).as_posix()
        for p in restore_dir.rglob("*")
        if p.is_file()
    )
    expected = sorted(
        p.relative_to(source_dir).as_posix() for p in source_dir.rglob("*") if p.is_file()
    )
    assert restored == expected
    for rel_path in expected:
        assert (restore_dir / rel_path).read_bytes() == (source_dir / rel_path).read_bytes()

    # The first made-up backup has the first version of every file, including
    # test-file-3.txt, which has one version, though it was added in the second
    # real backup.
    first_versions = dict(_TEST_FILES)
    first_versions["test-dir/test-file-3.txt"] = b"test data 3"
    first_backup_name = re.findall(
        r"^Inserting backup into database: (\S+)$", rebuild_output, re.MULTILINE
    )[0]
    first_restore_dir = tmp_path / "restore-first"
    returncode, output = run_atbu(
        ["restore", str(dest_dir), f"backup:{first_backup_name}", str(first_restore_dir)]
    )
    assert returncode == 0, output
    assert sorted(
        p.relative_to(first_restore_dir).as_posix()
        for p in first_restore_dir.rglob("*")
        if p.is_file()
    ) == sorted(first_versions)
    for rel_path, data in first_versions.items():
        assert (first_restore_dir / rel_path).read_bytes() == data

    # The next incremental backup finds the files unchanged.
    returncode, output = run_atbu(
        ["backup", str(source_dir), str(dest_dir), "--incremental", "--no-hints"]
    )
    assert returncode == 0, output
    assert len(_get_backup_files(dest_dir)) == 5


def test_rebuild_history_refused_when_history_exists(backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest
    returncode, output = run_atbu(["rebuild-history", str(dest_dir)])
    assert returncode == 0, output
    backup_files = _get_backup_files(dest_dir)

    returncode, output = run_atbu(["rebuild-history", str(dest_dir)])

    assert returncode != 0, output
    assert "The destination already has a backup history" in output, output
    assert _get_backup_files(dest_dir) == backup_files


def test_rebuild_history_leaves_out_damaged_file(backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest
    _scramble(dest_dir)
    damaged_path = _get_backup_files(dest_dir)[0]
    data = bytearray(damaged_path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    damaged_path.write_bytes(bytes(data))

    returncode, output = run_atbu(["rebuild-history", str(dest_dir)])

    assert returncode != 0, output
    _assert_count(output, "Backup files in the history", 4)
    _assert_count(output, "Backup files left out", 1)
    # The damaged file is not moved.
    assert damaged_path.exists()
    backup_files = [p for p in _get_backup_files(dest_dir) if p != damaged_path]
    assert len(backup_files) == 4
    _assert_in_place(dest_dir, backup_files)


def test_rebuild_history_leaves_out_copy(backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest
    original_path = _get_backup_files(dest_dir)[0]
    copy_path = dest_dir / "test-copies" / original_path.name
    copy_path.parent.mkdir()
    shutil.copy2(original_path, copy_path)

    returncode, output = run_atbu(["rebuild-history", str(dest_dir)])

    assert returncode != 0, output
    _assert_count(output, "Backup files in the history", 5)
    _assert_count(output, "Backup files left out", 1)
    assert "A copy: another file with the same name is used:" in output, output
    # The file already in place is used, the copy stays where it is.
    assert original_path.exists()
    assert copy_path.exists()


def test_rebuild_history_no_encryption(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file-0.txt").write_bytes(b"test data 0")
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
        ["backup", str(source_dir), str(dest_dir), "--full", "--no-encryption", "--no-hints"]
    )
    assert returncode == 0, output
    shutil.rmtree(dest_dir / ".oakchet" / "backup" / "history")
    backup_files = sorted(dest_dir.rglob("*.atbak"))
    assert len(backup_files) == 1
    backup_files[0].rename(dest_dir / backup_files[0].name)

    returncode, output = run_atbu(["rebuild-history", str(dest_dir)])

    assert returncode == 0, output
    restore_dir = tmp_path / "restore"
    returncode, output = run_atbu(["restore", str(dest_dir), str(restore_dir)])
    assert returncode == 0, output
    assert (restore_dir / "test-file-0.txt").read_bytes() == b"test data 0"


def test_rebuild_history_refuses_config_of_another_folder(tmp_path: Path, backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest
    _scramble(dest_dir)
    backup_files = _get_backup_files(dest_dir)
    config_path = tmp_path / "test-dest-config.json"
    returncode, output = run_atbu(["creds", "export", str(dest_dir), str(config_path)])
    assert returncode == 0, output
    other_dir = tmp_path / "test-other-dest"
    other_dir.mkdir()

    returncode, output = run_atbu(
        ["rebuild-history", str(other_dir), str(config_path), "--no-prompt"]
    )

    assert returncode != 0, output
    assert "The configuration belongs to another destination folder." in output, output
    # The destination the configuration belongs to is untouched.
    assert _get_backup_files(dest_dir) == backup_files
    assert not (dest_dir / ".oakchet" / "backup" / "history").exists()
