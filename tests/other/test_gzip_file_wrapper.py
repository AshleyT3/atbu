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
r"""GzipFileWrapper tests."""

import gzip
import io
import logging

import pytest

import oakchet_backup.backup.backup_core as backup_core


@pytest.mark.parametrize("is_very_verbose", [False, True])
def test_gzip_file_wrapper_write(monkeypatch, caplog, is_very_verbose):
    # --loglevel DEBUG with -vv logs each write, which must not fail.
    monkeypatch.setattr(
        backup_core, "_is_very_verbose_debug_logging", lambda: is_very_verbose
    )
    caplog.set_level(logging.DEBUG)
    # Test data only.
    data = b"test data " * 100
    output_file = io.BytesIO()

    with backup_core.GzipFileWrapper(mode="wb", fileobj=output_file) as gzip_file:
        gzip_file.write(data)

    assert gzip.decompress(output_file.getvalue()) == data
    assert gzip_file.compressed_bytes == len(data)
    assert ("GzipFileWrapper: writing" in caplog.text) == is_very_verbose
