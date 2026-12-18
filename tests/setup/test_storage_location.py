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
r"""Filesystem storage location tests.
"""

import os
from pathlib import Path

import pytest

from oakchet_backup.backup.constants import (
    ATBU_DEFAULT_CONFIG_DIR_NAME,
    ATBU_USER_DEFAULT_CONFIG_FILE_NAME,
    CONFIG_VALUE_NAME_CONTAINER,
)
from oakchet_backup.backup.config import (
    AtbuConfig,
    is_existing_filesystem_storage_path,
)


def test_relative_storage_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    storage_dir = tmp_path / "test-dest"
    storage_dir.mkdir()
    monkeypatch.chdir(tmp_path)
    relative_location = f".{os.sep}test-dest"

    assert is_existing_filesystem_storage_path(storage_location=relative_location)

    # First access creates the config in the storage location's config folder.
    atbu_cfg, storage_def_name, _ = AtbuConfig.access_filesystem_storage_config(
        storage_location_path=relative_location,
        create_if_not_exist=True,
        prompt_to_create=False,
    )
    assert storage_def_name is None
    assert atbu_cfg.path == (
        storage_dir / ATBU_DEFAULT_CONFIG_DIR_NAME / ATBU_USER_DEFAULT_CONFIG_FILE_NAME
    )
    created_name, _ = atbu_cfg.create_filesystem_storage_def(
        storage_location_path=storage_dir,
        unique_storage_def_name="test-dest",
    )
    atbu_cfg.save_config_file()

    # Second access, again relative, finds the storage definition just created.
    atbu_cfg, storage_def_name, storage_def = AtbuConfig.access_filesystem_storage_config(
        storage_location_path=relative_location,
        create_if_not_exist=False,
        prompt_to_create=False,
    )
    assert storage_def_name == created_name
    assert storage_def[CONFIG_VALUE_NAME_CONTAINER] == str(storage_dir)
