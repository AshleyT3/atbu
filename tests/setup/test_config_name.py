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
r"""The configuration file's name field: a new configuration gets "OakChet
Backup Configuration", an existing one with "ATBU Configuration" still loads
and keeps its name when saved again, and any other name is refused.
"""

import json
from pathlib import Path

import pytest

from atbu.common.exception import InvalidConfiguration, InvalidConfigurationFile
from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.constants import (
    ATBU_CONFIG_FILE_VERSION_STRING_CURRENT,
    CONFIG_SECTION_GENERAL,
    CONFIG_SECTION_STORAGE_DEFINITIONS,
    CONFIG_VALUE_NAME_CONFIG_NAME,
    CONFIG_VALUE_NAME_VERSION,
)

_NEW_NAME = "OakChet Backup Configuration"
_OLD_NAME = "ATBU Configuration"


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path: Path, monkeypatch):
    # The user's default configuration folder is in the home directory.
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))


def _write_config(path: Path, name: str) -> None:
    path.write_text(
        json.dumps(
            {
                CONFIG_VALUE_NAME_CONFIG_NAME: name,
                CONFIG_VALUE_NAME_VERSION: ATBU_CONFIG_FILE_VERSION_STRING_CURRENT,
                CONFIG_SECTION_GENERAL: {},
                CONFIG_SECTION_STORAGE_DEFINITIONS: {},
            },
            indent=4,
        ),
        encoding="utf-8",
    )


def _name_in_file(path: Path) -> str:
    return json.loads(path.read_text(encoding="utf-8"))[CONFIG_VALUE_NAME_CONFIG_NAME]


def test_new_config_gets_the_new_name(tmp_path: Path):
    cfg_path = tmp_path / "test-config.json"

    atbu_cfg = AtbuConfig(path=cfg_path)
    atbu_cfg.create_default_config()

    assert _name_in_file(cfg_path) == _NEW_NAME
    atbu_cfg.validate_name_version()


@pytest.mark.parametrize("name", [_OLD_NAME, _NEW_NAME])
def test_existing_config_loads_and_keeps_its_name(tmp_path: Path, name: str):
    cfg_path = tmp_path / "test-config.json"
    _write_config(cfg_path, name)

    atbu_cfg = AtbuConfig.create_from_file(path=cfg_path)
    atbu_cfg.validate_name_version()
    atbu_cfg.save_config_file()

    assert _name_in_file(cfg_path) == name
    assert _name_in_file(AtbuConfig.create_from_file(path=cfg_path).path) == name


def test_other_config_name_is_refused(tmp_path: Path):
    cfg_path = tmp_path / "test-config.json"
    _write_config(cfg_path, "Test Other Configuration")

    with pytest.raises(InvalidConfigurationFile):
        AtbuConfig.create_from_file(path=cfg_path)


def test_validate_refuses_other_config_name(tmp_path: Path):
    atbu_cfg = AtbuConfig(path=tmp_path / "test-config.json")
    atbu_cfg.create_default_config()
    atbu_cfg.cfg[CONFIG_VALUE_NAME_CONFIG_NAME] = "Test Other Configuration"

    with pytest.raises(InvalidConfiguration):
        atbu_cfg.validate_name_version()
