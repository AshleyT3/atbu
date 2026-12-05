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
r"""File operation result tests.
"""

from concurrent.futures import Future
from pathlib import Path

from atbu.tools.backup.backup_constants import BACKUP_OPERATION_NAME_BACKUP
from atbu.tools.backup.backup_core import (
    BackupAnomaly,
    BackupPipelineWorkItem,
    file_operation_future_result,
)
from atbu.tools.backup.backup_dao import BackupFileInformation


def test_work_item_exception_fails_successful_file_info(tmp_path: Path):
    # A later stage marked the file successful (e.g., its upload completed), but
    # an earlier stage failed (e.g., its process stopped), adding an exception to
    # the work item only.
    file_info = BackupFileInformation(path=str(tmp_path / "test-file.txt"))
    file_info.is_successful = True
    wi = BackupPipelineWorkItem(
        operation_name=BACKUP_OPERATION_NAME_BACKUP,
        file_info=file_info,
        is_qualified=True,
    )
    wi.append_exception(RuntimeError("Test stage failure."))
    f = Future()
    f.set_result(wi)
    anomalies: list[BackupAnomaly] = []

    result_fi = file_operation_future_result(
        f=f,
        anomalies=anomalies,
        the_operation="Backup",
    )

    assert result_fi is file_info
    assert not result_fi.is_successful
    assert isinstance(result_fi.exception, RuntimeError)
    assert len(anomalies) == 1
