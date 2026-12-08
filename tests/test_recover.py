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
r"""Recover restores only the backup information stored in the destination
(objects named zz-backup-info-*), never other objects whose names happen to
start with the storage definition name.
"""

import os
from pathlib import Path
import shutil
import subprocess


def _run_atbu(env: dict, args: list) -> tuple[int, str]:
    atbu_path = shutil.which("atbu.exe") or shutil.which("atbu")
    assert atbu_path is not None
    proc = subprocess.run(
        [atbu_path, *args],
        env=env,
        capture_output=True,
        timeout=240,
        check=False,
    )
    return proc.returncode, proc.stdout.decode(errors="replace")


def test_recover_ignores_objects_named_like_the_destination(tmp_path: Path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    # Isolate the user's configuration. The encryption key is kept in the
    # destination's configuration, so no keyring is used.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file.txt").write_bytes(b"test data")
    dest_dir = tmp_path / "test-dest"
    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )
    assert returncode == 0, output
    # A backed up file is stored under a hash-based name, which can start with
    # the storage definition name ("test-dest") if that name looks like a hash.
    # Stand in for that with a copy of the backed up file named that way.
    backed_up_objects = list(dest_dir.glob("*/*.atbake"))
    assert len(backed_up_objects) == 1
    (dest_dir / "te").mkdir()
    shutil.copy2(backed_up_objects[0], dest_dir / "te" / "test-dest-0000.atbake")
    backup_info_dir = dest_dir / ".atbu" / "atbu-backup-info"
    files_before = sorted(p.name for p in backup_info_dir.iterdir())

    returncode, output = _run_atbu(env, ["recover", str(dest_dir), "--no-prompt"])

    assert returncode == 0, output
    assert "test-dest-0000" not in output
    recovered_files = sorted(
        p.name for p in backup_info_dir.iterdir() if p.name not in files_before
    )
    assert len(recovered_files) == 1
    assert recovered_files[0].startswith("test-dest-")
    assert recovered_files[0].endswith(".atbuinf")
