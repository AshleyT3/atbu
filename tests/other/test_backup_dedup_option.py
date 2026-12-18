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
r"""Backup --dedup option tests. These tests do not use the OS keyring: the
backup encryption key is stored in the destination's configuration.
"""

from pathlib import Path

import pytest

import oakchet_backup.backup.backup_cmdline as backup_cmdline
from oakchet_backup.backup.command_line import create_argparse


class _StubBackup:
    """Stands in for Backup, capturing the deduplication option it is given."""

    deduplication_options = []

    def __init__(self, deduplication_option, **kwargs):
        _StubBackup.deduplication_options.append(deduplication_option)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def backup_files(self):
        pass

    def is_completely_successful(self):
        return True


@pytest.mark.parametrize(
    "options,expected_deduplication_option",
    [
        (["--ih"], "digest"),
        (["--ih", "--dedup", "digest-ext"], "digest-ext"),
        (["--ip"], None),
        (["--ip", "--dedup", "digest"], "digest"),
    ],
)
def test_backup_dedup_option(
    tmp_path: Path, monkeypatch, options, expected_deduplication_option
):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    # Test data only.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "test-file.txt").write_text("test data")
    _StubBackup.deduplication_options = []
    monkeypatch.setattr(backup_cmdline, "Backup", _StubBackup)

    args = create_argparse().parse_args(
        [
            "backup", str(source_dir), str(tmp_path / "test-dest"),
            "--unprotected-key", "--no-hints", *options,
        ]
    )
    assert args.func(args) == 0
    assert _StubBackup.deduplication_options == [expected_deduplication_option]
