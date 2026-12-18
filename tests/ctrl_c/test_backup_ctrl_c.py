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
r"""Ctrl+C during backup: everything backed up is recorded, and atbu exits.
"""

import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

# Runs atbu in its own hidden console and sends a real Ctrl+C to that console once
# a number of files have been backed up. A separate console is required: Ctrl+C
# goes to every process attached to a console, which would include pytest.
_HARNESS_SCRIPT = r'''
import ctypes, os, subprocess, sys, time

def count_backup_files(dest_dir):
    n = 0
    for root, dirs, files in os.walk(dest_dir):
        dirs[:] = [d for d in dirs if d not in (".atbu", ".oakchet")]
        n += sum(1 for f in files if f.endswith((".atbak", ".atbake")))
    return n

def main():
    # Processes started from some shells ignore Ctrl+C; re-enable it for this
    # console so atbu, started below, inherits Ctrl+C handling.
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
    dest_dir, trigger_count, output_path, stdin_text = sys.argv[1:5]
    cmd = sys.argv[5:]
    with open(output_path, "wb") as output:
        p = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT
        )
        p.stdin.write(stdin_text.encode())
        p.stdin.close()
        is_ctrl_c_sent = False
        t0 = time.time()
        while p.poll() is None and time.time() - t0 < 180:
            try:
                if not is_ctrl_c_sent and count_backup_files(dest_dir) >= int(trigger_count):
                    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)  # CTRL_C_EVENT
                    is_ctrl_c_sent = True
                time.sleep(0.05)
            except KeyboardInterrupt:
                pass  # This harness ignores the Ctrl+C it sends.
        if p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
            sys.exit(100)
    sys.exit(p.returncode if is_ctrl_c_sent else 101)

main()
'''


def _create_test_data(source_dir: Path, num_files: int, file_size: int):
    # Test data: random content in a few subdirectories.
    for i in range(num_files):
        sub_dir = source_dir / f"subdir-{i % 5}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        (sub_dir / f"test-file-{i:04d}.bin").write_bytes(os.urandom(file_size))


def _get_recorded_object_names(db_path: Path) -> set[str]:
    con = sqlite3.connect(db_path)
    try:
        return {
            row[0]
            for row in con.execute(
                "SELECT storage_object_name FROM backup_file_info WHERE is_successful=1"
            )
        }
    finally:
        con.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Ctrl+C harness is Windows-only.")
def test_backup_ctrl_c_records_backed_up_files(tmp_path: Path):
    num_files = 150
    source_dir = tmp_path / "source"
    dest_dir = tmp_path / "dest"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    _create_test_data(source_dir, num_files=num_files, file_size=1024 * 1024)

    atbu_path = shutil.which("oakchet-backup.exe")
    assert atbu_path is not None
    harness_path = tmp_path / "ctrl_c_harness.py"
    harness_path.write_text(_HARNESS_SCRIPT, encoding="utf-8")
    output_path = tmp_path / "atbu-output.txt"

    # Isolate the user's configuration: atbu's default config folder is in the
    # home directory. Encryption is not enabled, so no keyring is used.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    # A name no other test uses, since setup refuses a name with a keyring entry.
    stdin_text = f"test-dest-ctrl-c{os.linesep}n{os.linesep}"

    proc = subprocess.run(
        [
            sys.executable,
            str(harness_path),
            str(dest_dir),
            "10",
            str(output_path),
            stdin_text,
            atbu_path,
            "backup",
            str(source_dir),
            str(dest_dir),
            "--full",
            "--prompt",
            "--history-in-home",
        ],
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=240,
        check=False,
    )
    output = output_path.read_text(encoding="utf-8", errors="replace")

    assert proc.returncode != 101, f"Backup finished before Ctrl+C was sent.\n{output}"
    assert proc.returncode != 100, f"atbu did not exit after Ctrl+C.\n{output}"
    # atbu reports the stop as an error (exit code 1), not as an unhandled
    # KeyboardInterrupt (exit code 0xC000013A).
    assert proc.returncode == 1, output
    assert "The backup was stopped by the user (Ctrl+C)." in output

    backup_objects = {
        p.name
        for p in dest_dir.rglob("*")
        if p.is_file() and ".oakchet" not in p.parts and p.suffix in (".atbak", ".atbake")
    }
    assert 10 <= len(backup_objects) < num_files

    # Every backup file written to the destination is recorded in both the
    # primary (home) and secondary (destination) backup history databases.
    primary_db = home_dir / ".oakchet" / "backup" / "history" / "test-dest-ctrl-c.atbuinf"
    secondary_db = dest_dir / ".oakchet" / "backup" / "history" / "test-dest-ctrl-c.atbuinf"
    assert _get_recorded_object_names(primary_db) == backup_objects
    assert _get_recorded_object_names(secondary_db) == backup_objects
