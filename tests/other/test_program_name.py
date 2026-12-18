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
r"""The program's name in help and hints: OakChet Backup, and the command the
user typed (oakchet-backup, ocbackup, oakbak, or atbu from the atbu-pkg shim).
"""

import argparse
import re
import sys

import pytest

from oakchet_backup.backup import constants
from oakchet_backup.backup.command_line import create_argparse

# A standalone "atbu", which is not part of a name existing data uses
# (.atbu, atbu-config.json, *.atbuinf, ATBU-backup-enc-key, ...).
_OLD_NAME_RE = re.compile(r"(?<![.\w-])atbu(?![\w-])", re.IGNORECASE)


@pytest.mark.parametrize(
    "argv0, expected",
    [
        (r"C:\test-venv\Scripts\oakchet-backup", "oakchet-backup"),
        (r"C:\test-venv\Scripts\ocbackup.exe", "ocbackup"),
        ("/test-venv/bin/oakbak", "oakbak"),
        (r"C:\test-venv\Scripts\ATBU.EXE", "atbu"),
        (r"C:\test-venv\Scripts\pytest.exe", "oakchet-backup"),
        ("", "oakchet-backup"),
    ],
)
def test_program_name_is_the_command_typed(monkeypatch, argv0, expected):
    monkeypatch.setattr(sys, "argv", [argv0])
    assert constants._get_program_name() == expected  # pylint: disable=protected-access


def _all_parsers(parser: argparse.ArgumentParser):
    yield parser
    for action in parser._actions:  # pylint: disable=protected-access
        if isinstance(action, argparse._SubParsersAction):  # pylint: disable=protected-access
            for sub_parser in action.choices.values():
                yield from _all_parsers(sub_parser)


def test_help_uses_the_new_name():
    parser = create_argparse()
    assert parser.description == f"OakChet Backup v{constants.ATBU_VERSION_STRING}"
    assert parser.prog == constants.ATBU_PROGRAM_NAME

    for p in _all_parsers(parser):
        help_text = p.format_help()
        assert not _OLD_NAME_RE.search(help_text), f"{p.prog}: {help_text}"
        assert "{PRODUCT_NAME}" not in help_text, p.prog
        assert "{ATBU_PROGRAM_NAME}" not in help_text, p.prog
