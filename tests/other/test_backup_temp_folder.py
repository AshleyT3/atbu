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
r"""A backup removes its temp folder (oakchet_bktmp_*), including when the backup
is refused at the start, such as when loading the backup history fails.
A verify refused at the start creates no temp folder (oakchet_vertmp_*).
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from oakchet_backup.backup.constants import TEMP_NAME_PREFIX
from oakchet_backup.backup.verify import Verify


def _run_atbu(env: dict, args: list) -> tuple[int, str]:
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    assert atbu_path is not None
    proc = subprocess.run(
        [atbu_path, *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=240,
        check=False,
    )
    return proc.returncode, proc.stdout.decode(errors="replace")


def test_backup_refused_at_start_removes_temp_folder(tmp_path: Path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    # Isolate the user's configuration, and the temp folder so only this
    # test's temp folders are seen. The encryption key is kept in the
    # destination's configuration, so no keyring is used.
    env = dict(os.environ)
    env["USERPROFILE"] = str(home_dir)
    env["HOME"] = str(home_dir)
    env["TEMP"] = str(temp_dir)
    env["TMP"] = str(temp_dir)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / "test-file.txt").write_bytes(b"test data")
    dest_dir = tmp_path / "test-dest"
    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--full", "--unprotected-key"]
    )
    assert returncode == 0, output
    assert list(temp_dir.glob(f"{TEMP_NAME_PREFIX}bktmp_*")) == []
    # Give the destination another ID, so loading its backup history is
    # refused: the history belongs to another destination.
    config_path = dest_dir / ".oakchet" / "backup" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    # Test data only.
    config["storage-definitions"]["test-dest"]["id"] = (
        "00000000-0000-4000-8000-000000000000"
    )
    config_path.write_text(json.dumps(config, indent=4), encoding="utf-8")

    returncode, output = _run_atbu(
        env, ["backup", str(source_dir), str(dest_dir), "--incremental"]
    )

    assert returncode != 0, output
    assert "belongs to another destination" in output
    assert list(temp_dir.glob(f"{TEMP_NAME_PREFIX}bktmp_*")) == []


class _TestSelection:
    # Test data only: a selection whose storage_def is not a StorageDefinition.
    storage_def = "not-a-storage-definition"


def test_verify_refused_at_start_creates_no_temp_folder(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with pytest.raises(ValueError):
        Verify(verify_selections=[_TestSelection()])
    assert list(tmp_path.glob(f"{TEMP_NAME_PREFIX}vertmp_*")) == []
