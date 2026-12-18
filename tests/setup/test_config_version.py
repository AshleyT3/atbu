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
r"""Only configuration version 0.03 (since 2022-10) is read. An earlier
configuration is refused, left as it is, and the message says which release
can upgrade it. A configuration file in the home configuration folder is not
touched when storage definitions are listed.
"""

import json
from pathlib import Path

import pytest

from atbu.common.exception import InvalidConfigurationFile
from oakchet_backup.backup.config import AtbuConfig
from oakchet_backup.backup.constants import (
    ATBU_DEFAULT_CONFIG_DIR_NAME,
    ATBU_USER_DEFAULT_CONFIG_FILE_NAME,
    CONFIG_SECTION_GENERAL,
    CONFIG_SECTION_STORAGE_DEFINITIONS,
    CONFIG_VALUE_NAME_CONFIG_NAME,
    CONFIG_VALUE_NAME_VERSION,
)


@pytest.fixture(name="home_dir")
def fixture_home_dir(tmp_path: Path, monkeypatch) -> Path:
    # The user's default configuration folder is in the home directory.
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    return home_dir


def _config_text(version: str) -> str:
    return json.dumps(
        {
            CONFIG_VALUE_NAME_CONFIG_NAME: "ATBU Configuration",
            CONFIG_VALUE_NAME_VERSION: version,
            CONFIG_SECTION_GENERAL: {},
            CONFIG_SECTION_STORAGE_DEFINITIONS: {},
        },
        indent=4,
    )


@pytest.mark.parametrize("version", ["0.01", "0.02"])
def test_earlier_config_version_is_refused_and_left_as_is(
    home_dir: Path, tmp_path: Path, version: str
):  # pylint: disable=unused-argument
    cfg_path = tmp_path / "test-config.json"
    cfg_text = _config_text(version)
    cfg_path.write_text(cfg_text, encoding="utf-8")

    with pytest.raises(InvalidConfigurationFile, match="atbu-pkg 0.0.50 or earlier"):
        AtbuConfig.create_from_file(path=cfg_path)

    assert cfg_path.read_text(encoding="utf-8") == cfg_text
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", "test-config.json"]


def test_home_config_file_is_not_touched_when_listing(home_dir: Path):
    config_dir = home_dir / ATBU_DEFAULT_CONFIG_DIR_NAME
    config_dir.mkdir()
    home_cfg_path = config_dir / ATBU_USER_DEFAULT_CONFIG_FILE_NAME
    cfg_text = _config_text("0.03")
    home_cfg_path.write_text(cfg_text, encoding="utf-8")

    assert AtbuConfig.get_user_storage_def_names() == []

    assert home_cfg_path.read_text(encoding="utf-8") == cfg_text
