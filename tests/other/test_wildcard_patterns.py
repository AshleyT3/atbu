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
r"""The wildcard pattern behavior described by 'atbu help patterns', for backup
sources and exclusions: patterns are matched against full paths, and * matches
folder separators. A source pattern searches subfolders only if it has **.
Existing users' scripts rely on this, so it must not change unnoticed.
"""

import os
from pathlib import Path

import pytest

from oakchet_backup.backup.backup_selections import get_local_file_information

# Test data only.
TEST_FILES = [
    "top.txt",
    "top.exe",
    os.path.join("sub", "a.txt"),
    os.path.join("sub", "deeper", "b.txt"),
    os.path.join(".hidden", "c.txt"),
    os.path.join("proj", ".venv", "lib", "d.txt"),
]


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    for rel_path in TEST_FILES:
        path = tmp_path / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test data")
    return tmp_path


def _found(source_dir: Path, pattern: str, exclude_patterns: list[str]) -> list[str]:
    fi_list = get_local_file_information(
        src_dirs_wc=[str(source_dir) + pattern], exclude_patterns=exclude_patterns
    )
    return sorted(os.path.relpath(fi.path, source_dir) for fi in fi_list)


@pytest.mark.parametrize(
    "pattern,expected",
    [
        # A folder without a wildcard: everything, including hidden folders.
        ("", sorted(TEST_FILES)),
        # Without **: only the folder before the first wildcard.
        (os.sep + "*.txt", ["top.txt"]),
        # With **: subfolders too, and * matches folder separators.
        (
            os.sep + "**.txt",
            sorted(p for p in TEST_FILES if p.endswith(".txt")),
        ),
        # The separator after ** requires at least one subfolder.
        (
            os.sep + "**" + os.sep + "*.txt",
            sorted(p for p in TEST_FILES if p.endswith(".txt") and os.sep in p),
        ),
    ],
)
def test_source_patterns(source_dir: Path, pattern, expected):
    assert _found(source_dir, pattern, exclude_patterns=[]) == expected


def test_exclude_patterns_match_anywhere_in_path(source_dir: Path):
    found = _found(
        source_dir,
        "",
        exclude_patterns=[f"*{os.sep}.venv{os.sep}*", "*.exe"],
    )
    assert found == sorted(
        p for p in TEST_FILES if ".venv" not in p and not p.endswith(".exe")
    )
