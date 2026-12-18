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
r"""Restore/verify progress line tests."""

from concurrent.futures import Future
import logging

import oakchet_backup.backup.backup_core as backup_core
from oakchet_backup.backup.backup_core import FileOperationProgress


def test_file_operation_progress(monkeypatch, caplog):
    now = [1000.0]
    monkeypatch.setattr(backup_core.time, "perf_counter", lambda: now[0])
    monkeypatch.setattr(backup_core, "BACKUP_PROGRESS_LOG_INTERVAL_SECONDS", 5)
    caplog.set_level(logging.INFO)

    progress = FileOperationProgress(total_files=3, done_description="restored")
    test_futures = [Future() for _ in range(3)]
    for future, size in zip(test_futures, [1000000, 2500000, None]):
        progress.add(future=future, size_in_bytes=size)

    # Nothing is logged before the interval has passed, so short operations
    # look as they did before.
    test_futures[0].set_result(None)
    now[0] += 4.9
    progress.log()
    assert "Completed" not in caplog.text

    # Only completed files are counted.
    now[0] += 0.1
    progress.log()
    assert caplog.messages == ["Completed 1 of 3 files (1.0 MB restored)"]

    # At most once per interval.
    test_futures[1].set_result(None)
    test_futures[2].set_result(None)
    now[0] += 1
    progress.log()
    assert len(caplog.messages) == 1

    now[0] += 5
    progress.log()
    assert caplog.messages[-1] == "Completed 3 of 3 files (3.5 MB restored)"
