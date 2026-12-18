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
r"""Backup file selection tests.
"""

import os
from pathlib import Path

import pytest

from atbu.common.exception import InvalidStateError
import oakchet_backup.backup.backup_selections as backup_selections
from oakchet_backup.backup.backup_selections import get_local_file_information


def _create_source_files(source_dir: Path) -> tuple[str, str]:
    # Test data: one top-level file and one file in a subdirectory.
    (source_dir / "subdir").mkdir(parents=True)
    top_file = source_dir / "test-file-1.txt"
    sub_file = source_dir / "subdir" / "test-file-2.txt"
    top_file.write_text("test data 1")
    sub_file.write_text("test data 2")
    return str(top_file), str(sub_file)


@pytest.mark.parametrize(
    "relative_selection",
    [
        "source",
        f".{os.sep}source{os.sep}",
        f"source{os.sep}**",
        f".{os.sep}source{os.sep}*",
    ],
)
def test_relative_selection_finds_files(
    relative_selection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    top_file, sub_file = _create_source_files(tmp_path / "source")
    monkeypatch.chdir(tmp_path)

    abs_selection = os.path.join(str(tmp_path), relative_selection)
    abs_file_info_list = get_local_file_information(
        src_dirs_wc=[abs_selection], exclude_patterns=[]
    )
    rel_file_info_list = get_local_file_information(
        src_dirs_wc=[relative_selection], exclude_patterns=[]
    )

    if relative_selection.endswith("**") or not relative_selection.endswith("*"):
        expected_paths = sorted([top_file, sub_file])
    else:
        # No '**' means no recursion, only the top-level file.
        expected_paths = [top_file]
    assert sorted([fi.path for fi in abs_file_info_list]) == expected_paths
    assert sorted([fi.path for fi in rel_file_info_list]) == expected_paths
    assert sorted([fi.discovery_path for fi in rel_file_info_list]) == sorted(
        [fi.discovery_path for fi in abs_file_info_list]
    )


def test_discovered_path_outside_source_reports_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _create_source_files(tmp_path / "source")
    outside_file = str(tmp_path / "outside" / "test-file-3.txt")
    # The search returns a path outside the source directory, which must
    # raise a clear error naming the path.
    monkeypatch.setattr(
        backup_selections,
        "iwalk_fnmatch",
        lambda root_no_wildcards, fnmatch_pat: iter([outside_file]),
    )

    with pytest.raises(InvalidStateError) as exc_info:
        get_local_file_information(
            src_dirs_wc=[str(tmp_path / "source")], exclude_patterns=[]
        )
    assert f"file_path={outside_file}" in str(exc_info.value)
