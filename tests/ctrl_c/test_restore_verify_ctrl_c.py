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
r"""Ctrl+C during restore and verify: files in progress finish, no file is left
partially restored, and atbu reports the stop as an error.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from oakchet_backup.backup.constants import TEMP_NAME_PREFIX

# Runs atbu in its own hidden console and sends a real Ctrl+C to that console once
# a folder has a number of files ("files" trigger), or atbu's output has a number
# of lines containing some text ("text" trigger). A separate console is required:
# Ctrl+C goes to every process attached to a console, which would include pytest.
_HARNESS_SCRIPT = r'''
import ctypes, os, subprocess, sys, time

def count_files(watch_dir):
    n = 0
    for root, dirs, files in os.walk(watch_dir):
        # The restore's temp folder (TEMP_NAME_PREFIX + "resttmp_") is not counted.
        dirs[:] = [d for d in dirs if d not in (".atbu", ".oakchet") and not d.startswith("oakchet_resttmp_")]
        n += len(files)
    return n

def count_lines_with_text(output_path, text):
    with open(output_path, "rb") as f:
        return f.read().count(text.encode())

def main():
    # Processes started from some shells ignore Ctrl+C; re-enable it for this
    # console so atbu, started below, inherits Ctrl+C handling.
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
    trigger_kind, trigger_value, trigger_count, output_path = sys.argv[1:5]
    cmd = sys.argv[5:]

    def count():
        if trigger_kind == "files":
            return count_files(trigger_value)
        return count_lines_with_text(output_path, trigger_value)
    with open(output_path, "wb") as output:
        p = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT
        )
        is_ctrl_c_sent = False
        t0 = time.time()
        while p.poll() is None and time.time() - t0 < 180:
            try:
                if not is_ctrl_c_sent and count() >= int(trigger_count):
                    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)  # CTRL_C_EVENT
                    is_ctrl_c_sent = True
                time.sleep(0.02)
            except KeyboardInterrupt:
                pass  # This harness ignores the Ctrl+C it sends.
        if p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
            sys.exit(100)
    sys.exit(p.returncode if is_ctrl_c_sent else 101)

main()
'''

NUM_FILES = 60
# Ctrl+C is sent once this many files were restored or verified. At most 5 files
# are in progress at once, so by then the worker processes needed have started.
# A worker still starting up does not ignore Ctrl+C yet, and its exit fails the
# files in progress (backlog B17, B28).
CTRL_C_TRIGGER_COUNT = 10


def _create_test_data(source_dir: Path):
    # Test data: half random content, half compressible content (restored through
    # decompression), in a few subdirectories.
    for i in range(NUM_FILES):
        sub_dir = source_dir / f"subdir-{i % 5}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        if i % 2 == 0:
            content = os.urandom(4 * 1024 * 1024)
        else:
            content = (b"test data %d " % i) * (4 * 1024 * 1024 // 12)
        (sub_dir / f"test-file-{i:04d}.bin").write_bytes(content)


@pytest.fixture(scope="module")
def backed_up(tmp_path_factory):
    """A backup of test data to a local destination without encryption, and the
    environment for atbu.
    """
    tmp_path = tmp_path_factory.mktemp("restore_verify_ctrl_c")
    source_dir = tmp_path / "source"
    dest_dir = tmp_path / "dest"
    home_dir = tmp_path / "home"
    temp_dir = tmp_path / "temp"
    home_dir.mkdir()
    temp_dir.mkdir()
    _create_test_data(source_dir)

    # Isolate the user's configuration: atbu's default config folder is in the
    # home directory. Encryption is not enabled, so no keyring is used. TEMP
    # is where verify downloads files.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    env["TEMP"] = str(temp_dir)
    env["TMP"] = str(temp_dir)
    # A name no other test uses, since setup refuses a name with a keyring entry.
    stdin_text = f"test-dest-restore-ctrl-c{os.linesep}n{os.linesep}"

    atbu_path = shutil.which("oakchet-backup.exe")
    assert atbu_path is not None
    proc = subprocess.run(
        [atbu_path, "backup", str(source_dir), str(dest_dir), "--full", "--prompt"],
        input=stdin_text.encode(),
        env=env,
        capture_output=True,
        timeout=240,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout.decode(errors="replace")
    return tmp_path, source_dir, dest_dir, temp_dir, env, atbu_path


def _run_with_ctrl_c(
    tmp_path: Path,
    env: dict,
    trigger_kind: str,
    trigger_value: str,
    trigger_count: int,
    atbu_args: list,
) -> tuple[int, str]:
    harness_path = tmp_path / "ctrl_c_harness.py"
    harness_path.write_text(_HARNESS_SCRIPT, encoding="utf-8")
    output_path = tmp_path / "atbu-output.txt"
    proc = subprocess.run(
        [
            sys.executable,
            str(harness_path),
            trigger_kind,
            trigger_value,
            str(trigger_count),
            str(output_path),
            *atbu_args,
        ],
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=240,
        check=False,
    )
    output = output_path.read_text(encoding="utf-8", errors="replace")
    assert proc.returncode != 101, f"atbu finished before Ctrl+C was sent.\n{output}"
    assert proc.returncode != 100, f"atbu did not exit after Ctrl+C.\n{output}"
    return proc.returncode, output


@pytest.mark.skipif(sys.platform != "win32", reason="Ctrl+C harness is Windows-only.")
def test_restore_ctrl_c_no_partial_files(backed_up):
    tmp_path, source_dir, dest_dir, _, env, atbu_path = backed_up
    restore_dir = tmp_path / "restore"

    returncode, output = _run_with_ctrl_c(
        tmp_path=tmp_path,
        env=env,
        trigger_kind="files",
        trigger_value=str(restore_dir),
        trigger_count=CTRL_C_TRIGGER_COUNT,
        atbu_args=[atbu_path, "restore", str(dest_dir), "backup:last", "files:*", str(restore_dir)],
    )

    # atbu reports the stop as an error (exit code 1), not as an unhandled
    # KeyboardInterrupt (exit code 0xC000013A).
    assert returncode == 1, output
    assert "The restore was stopped by the user (Ctrl+C)." in output
    assert "Restore failed" not in output

    # Files in progress finished, so each restored file is complete.
    restored_files = [p for p in restore_dir.rglob("*") if p.is_file()]
    assert CTRL_C_TRIGGER_COUNT <= len(restored_files) < NUM_FILES
    for restored_file in restored_files:
        source_file = source_dir / restored_file.relative_to(restore_dir)
        assert restored_file.read_bytes() == source_file.read_bytes(), restored_file
    assert f'startswith("{TEMP_NAME_PREFIX}resttmp_")' in _HARNESS_SCRIPT
    assert not any(p.name.startswith(f"{TEMP_NAME_PREFIX}resttmp_") for p in restore_dir.iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="Ctrl+C harness is Windows-only.")
def test_verify_ctrl_c_files_in_progress_finish(backed_up):
    tmp_path, _, dest_dir, temp_dir, env, atbu_path = backed_up

    # Verify logs this line at DEBUG for each file verified.
    returncode, output = _run_with_ctrl_c(
        tmp_path=tmp_path,
        env=env,
        trigger_kind="text",
        trigger_value="VerifyFile: Completed for",
        trigger_count=CTRL_C_TRIGGER_COUNT,
        atbu_args=[
            atbu_path,
            "verify",
            str(dest_dir),
            "backup:last",
            "files:*",
            "--console-loglevel",
            "DEBUG",
        ],
    )

    assert returncode == 1, output
    assert "The verify was stopped by the user (Ctrl+C)." in output
    # Files in progress are not reported as failed: the stop is the only error.
    assert "Total errors ................................ 1" in output
    assert not any(temp_dir.iterdir())
