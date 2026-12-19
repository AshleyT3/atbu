# Copyright 2026 Ashley R. Thomas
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
r"""The atbu-pkg shim (shim/atbu-pkg): the final atbu-pkg release, with no
code of its own, that installs oakchet-backup and keeps the atbu command.
"""

import importlib
import re
import tomllib
from pathlib import Path

from oakchet_backup.backup import constants

_SHIM_DIR = Path(__file__).resolve().parents[2] / "shim" / "atbu-pkg"

# The last atbu-pkg release before the shim. The shim must be newer, so
# "pip install -U atbu-pkg" picks it.
_LAST_ATBU_PKG_VERSION = (0, 0, 50)


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def _load_shim_project() -> dict:
    with open(_SHIM_DIR / "pyproject.toml", "rb") as f:
        return tomllib.load(f)


def test_shim_is_atbu_pkg_newer_than_the_last_release():
    project = _load_shim_project()["project"]
    assert project["name"] == "atbu-pkg"
    assert _version_tuple(project["version"]) > _LAST_ATBU_PKG_VERSION


def test_shim_has_no_code_of_its_own():
    # Old atbu-pkg releases installed atbu/tools; the shim must not bring
    # any package back.
    assert _load_shim_project()["tool"]["setuptools"]["packages"] == []


def test_shim_depends_on_the_current_release():
    deps = _load_shim_project()["project"]["dependencies"]
    assert len(deps) == 1
    m = re.fullmatch(r"\s*oakchet-backup\s*>=\s*([0-9.]+)\s*", deps[0])
    assert m, deps[0]
    # The minimum must not be newer than this release, or the shim could
    # not be installed with it.
    assert _version_tuple(m.group(1)) <= _version_tuple(
        constants.ATBU_VERSION_STRING
    )


def test_shim_atbu_command_runs_main():
    scripts = _load_shim_project()["project"]["scripts"]
    assert list(scripts) == ["atbu"]
    assert "atbu" in constants.PROGRAM_NAMES
    module_name, func_name = scripts["atbu"].split(":")
    module = importlib.import_module(module_name)
    assert callable(getattr(module, func_name))


def test_shim_files_present():
    for name in ["pyproject.toml", "README.md", "LICENSE"]:
        assert (_SHIM_DIR / name).is_file(), name
