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
r"""Restore default selection tests: without a backup specifier, backup:last is
used, and without a files specifier, files:* is used. These tests do not use the
OS keyring: the backup encryption key is stored in the destination's configuration.
"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

# Test data only: random content.
_TEST_FILE_NAMES = ["test-file-0.txt", "test-file-1.txt", "test-file-2.bin"]


@pytest.fixture(name="backed_up_dest")
def fixture_backed_up_dest(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for name in _TEST_FILE_NAMES:
        (source_dir / name).write_bytes(os.urandom(16 * 1024))
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = dict(os.environ, USERPROFILE=str(home_dir), HOME=str(home_dir))
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None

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

    dest_dir = tmp_path / "test-dest"
    proc = run_atbu(
        ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key", "--no-hints"]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return source_dir, dest_dir, run_atbu


@pytest.mark.parametrize(
    "specifiers,expected_names",
    [
        ([], _TEST_FILE_NAMES),
        (["backup:last"], _TEST_FILE_NAMES),
        (["backup:test-dest-*"], _TEST_FILE_NAMES),
        (["files:*.txt"], ["test-file-0.txt", "test-file-1.txt"]),
        (["backup:last", "files:*"], _TEST_FILE_NAMES),
    ],
)
def test_restore_default_selections(
    tmp_path: Path, backed_up_dest, specifiers, expected_names
):
    source_dir, dest_dir, run_atbu = backed_up_dest
    restore_dir = tmp_path / "restore"

    proc = run_atbu(["restore", str(dest_dir), *specifiers, str(restore_dir)])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    assert sorted(p.name for p in restore_dir.iterdir()) == sorted(expected_names)
    for name in expected_names:
        assert (restore_dir / name).read_bytes() == (source_dir / name).read_bytes()


def test_restore_location_specifier_refused(backed_up_dest):
    _, dest_dir, run_atbu = backed_up_dest

    # The restore location was left out, so the last argument is a specifier.
    proc = run_atbu(["restore", str(dest_dir), "backup:last"])
    assert proc.returncode != 0
    assert "The restore location 'backup:last' looks like a specifier." in (
        proc.stdout + proc.stderr
    )


@pytest.mark.parametrize(
    "specifiers,expected_lines",
    [
        (
            ["files:files:*.txt"],
            [
                "No files matched for 'test-dest' using these specifiers:",
                "    backup:last",
                "    files:files:*.txt",
                "This specifier repeats its prefix, which may be a typo:",
            ],
        ),
        (
            ["files:*.no-such-ext"],
            [
                "No files matched for 'test-dest' using these specifiers:",
                "    backup:last",
                "    files:*.no-such-ext",
            ],
        ),
        (
            ["backup:no-such-backup"],
            [
                "No backups matched for 'test-dest' using these specifiers:",
                "    backup:no-such-backup",
                "    files:*",
            ],
        ),
    ],
)
def test_restore_nothing_matched(tmp_path: Path, backed_up_dest, specifiers, expected_lines):
    _, dest_dir, run_atbu = backed_up_dest
    restore_dir = tmp_path / "restore"

    proc = run_atbu(["restore", str(dest_dir), *specifiers, str(restore_dir)])
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0, output
    output_lines = output.splitlines()
    for line in expected_lines:
        assert any(l.endswith(line) for l in output_lines), output
    assert ("repeats its prefix" in output) == ("files:files:" in specifiers[0])
