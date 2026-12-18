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
r"""Console logging level tests.
"""

from pathlib import Path

import pytest
from pytest import ExitCode, Pytester

from oakchet_backup.backup.command_line import get_console_loglevel
from oakchet_backup.backup.constants import ATBU_PERSIST_TYPE_PER_DIR

from ..common_helpers import run_atbu


@pytest.mark.parametrize(
    "logfile,loglevel,console_loglevel,expected",
    [
        (None, None, None, None),
        (None, "DEBUG", None, "DEBUG"),
        ("test.log", None, None, None),
        ("test.log", "DEBUG", None, "INFO"),
        ("test.log", "DEBUG", "DEBUG", "DEBUG"),
        (None, "INFO", "WARNING", "WARNING"),
    ],
)
def test_get_console_loglevel(logfile, loglevel, console_loglevel, expected):
    assert (
        get_console_loglevel(
            logfile=logfile,
            loglevel=loglevel,
            console_loglevel=console_loglevel,
        )
        == expected
    )


@pytest.mark.parametrize("console_loglevel", [None, "DEBUG"])
def test_debug_logfile_not_console(
    tmp_path: Path,
    pytester: Pytester,
    console_loglevel: str,
):
    # run_atbu logs to a file with --loglevel DEBUG.
    location_a = tmp_path / "location-a"
    location_b = tmp_path / "location-b"
    for location in [location_a, location_b]:
        location.mkdir()
        # Test data only.
        (location / "test-file.txt").write_text("test data", encoding="utf-8")

    argv = [
        "diff",
        f"--{ATBU_PERSIST_TYPE_PER_DIR}",
        "--location-a",
        str(location_a),
        "--location-b",
        str(location_b),
    ]
    rr = run_atbu(
        pytester,
        tmp_path,
        *argv,
        log_base_name="console-loglevel",
        console_loglevel=console_loglevel,
    )
    assert rr.ret == ExitCode.OK

    # main logs argv at DEBUG.
    logfile_text = (tmp_path / "atbu-console-loglevel.log").read_text(
        encoding="utf-8"
    )
    assert "argv=" in logfile_text
    assert any("argv=" in line for line in rr.outlines) == (
        console_loglevel == "DEBUG"
    )
