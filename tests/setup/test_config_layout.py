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
r"""The config folder of a root (the home directory or a local destination).
A root with the older .atbu folder keeps using it, with the older names in it.
Any other root gets .oakchet/backup, with config.json, stgdef--<name>.json and
history. A root with both folders is refused, and nothing is moved.
"""

from pathlib import Path

import pytest

from oakchet_backup.backup.backup_cmdline import get_local_filesystem_backup_with_wizard
from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.exception import InvalidConfiguration


@pytest.fixture(name="home_dir")
def fixture_home_dir(tmp_path: Path, monkeypatch) -> Path:
    # The user's default configuration folder is in the home directory.
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    return home_dir


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _create_dest(dest_dir: Path, is_history_in_home: bool = False) -> AtbuConfig:
    atbu_cfg, _, _, _, _ = get_local_filesystem_backup_with_wizard(
        storage_location_path=dest_dir,
        is_unprotected_key=True,
        is_history_in_home=is_history_in_home,
    )
    return atbu_cfg


def test_new_destination_uses_current_layout(home_dir: Path, tmp_path: Path):
    dest_dir = tmp_path / "test-dest"
    atbu_cfg = _create_dest(dest_dir)

    assert atbu_cfg.path == dest_dir / ".oakchet" / "backup" / "config.json"
    assert atbu_cfg.path.is_file()
    assert [str(bid) for bid in atbu_cfg.get_config_backup_info_dirs()] == [
        str(Path("{CONFIG_DIR}/history"))
    ]
    assert [bid.resolve() for bid in atbu_cfg.get_backup_info_dirs()] == [
        (dest_dir / ".oakchet" / "backup" / "history").resolve()
    ]
    assert not (dest_dir / ".atbu").exists()
    assert not (home_dir / ".atbu").exists()


def test_new_destination_with_history_in_new_home(home_dir: Path, tmp_path: Path):
    dest_dir = tmp_path / "test-dest"
    atbu_cfg = _create_dest(dest_dir, is_history_in_home=True)

    assert [bid.resolve() for bid in atbu_cfg.get_backup_info_dirs()] == [
        (home_dir / ".oakchet" / "backup" / "history").resolve(),
        (dest_dir / ".oakchet" / "backup" / "history").resolve(),
    ]
    assert not (home_dir / ".atbu").exists()


def test_destination_with_old_folder_keeps_old_layout(home_dir: Path, tmp_path: Path):
    dest_dir = tmp_path / "test-dest"
    (dest_dir / ".atbu").mkdir(parents=True)
    atbu_cfg = _create_dest(dest_dir)

    assert atbu_cfg.path == dest_dir / ".atbu" / "atbu-config.json"
    assert atbu_cfg.path.is_file()
    # The history directory saved in the configuration, and where it resolves.
    assert [str(bid) for bid in atbu_cfg.get_config_backup_info_dirs()] == [
        str(Path("{CONFIG_DIR}/atbu-backup-info"))
    ]
    assert [bid.resolve() for bid in atbu_cfg.get_backup_info_dirs()] == [
        (dest_dir / ".atbu" / "atbu-backup-info").resolve()
    ]
    assert not (dest_dir / ".oakchet").exists()

    # Accessed again, the same configuration is found.
    found_cfg, storage_def_name, _ = AtbuConfig.access_filesystem_storage_config(
        storage_location_path=dest_dir,
        create_if_not_exist=False,
        prompt_to_create=False,
    )
    assert found_cfg.path == atbu_cfg.path
    assert storage_def_name == "test-dest"


def test_old_home_folder_keeps_old_layout(home_dir: Path, tmp_path: Path):
    (home_dir / ".atbu").mkdir()
    dest_dir = tmp_path / "test-dest"
    atbu_cfg = _create_dest(dest_dir, is_history_in_home=True)

    # The destination is new, so it gets the current layout. The home
    # directory already has .atbu, so the history there keeps its old place.
    assert [bid.resolve() for bid in atbu_cfg.get_backup_info_dirs()] == [
        (home_dir / ".atbu" / "atbu-backup-info").resolve(),
        (dest_dir / ".oakchet" / "backup" / "history").resolve(),
    ]
    assert not (home_dir / ".oakchet").exists()


@pytest.mark.parametrize(
    "folder, file_names, expected_path",
    [
        (
            ".atbu",
            ["atbu-stgdef--test-old.json", "stgdef--test-new.json"],
            Path(".atbu") / "atbu-stgdef--test-name.json",
        ),
        (
            ".oakchet/backup",
            ["atbu-stgdef--test-old.json", "stgdef--test-new.json"],
            Path(".oakchet") / "backup" / "stgdef--test-name.json",
        ),
    ],
)
def test_home_storage_def_names(
    home_dir: Path, folder: str, file_names: list[str], expected_path: Path
):
    config_dir = home_dir / folder
    config_dir.mkdir(parents=True)
    for file_name in file_names:
        (config_dir / file_name).write_text("{}", encoding="utf-8")

    # Only the names used in that folder are read; a folder is never mixed.
    expected_name = "test-old" if folder == ".atbu" else "test-new"
    assert AtbuConfig.get_user_storage_def_names() == [expected_name]
    assert AtbuConfig.get_user_storage_def_config_file_path(
        storage_def_name="test-name"
    ) == home_dir / expected_path


def test_destination_with_both_folders_is_refused(home_dir: Path, tmp_path: Path):
    dest_dir = tmp_path / "test-dest"
    (dest_dir / ".atbu").mkdir(parents=True)
    (dest_dir / ".oakchet" / "backup").mkdir(parents=True)
    before = _tree(tmp_path)

    with pytest.raises(InvalidConfiguration) as exc_info:
        AtbuConfig.access_filesystem_storage_config(
            storage_location_path=dest_dir,
            create_if_not_exist=True,
            prompt_to_create=False,
        )
    message = str(exc_info.value)
    assert str(dest_dir / ".atbu") in message
    assert str(dest_dir / ".oakchet" / "backup") in message
    assert _tree(tmp_path) == before


def test_home_with_both_folders_is_refused(home_dir: Path):
    (home_dir / ".atbu").mkdir()
    (home_dir / ".oakchet" / "backup").mkdir(parents=True)
    before = _tree(home_dir)

    with pytest.raises(InvalidConfiguration, match="Only one can be used"):
        AtbuConfig.get_user_storage_def_names()
    assert _tree(home_dir) == before


def test_other_oakchet_folder_content_does_not_count(home_dir: Path, tmp_path: Path):
    # A .oakchet folder without a backup folder in it does not conflict
    # with .atbu.
    (home_dir / ".atbu").mkdir()
    (home_dir / ".oakchet" / "test-other").mkdir(parents=True)
    assert AtbuConfig.get_user_default_config_dir() == home_dir / ".atbu"
