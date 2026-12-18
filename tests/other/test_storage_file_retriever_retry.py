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
r"""A download that fails partway with a retryable error (for example, a
network error during a cloud restore or verify) is retried from the start, and
the retried download restores or verifies the file. Temp files of a failed
attempt or a failed file are removed.
"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from oakchet_backup.backup.backup_core import StorageDefinition, StorageFileRetriever
from oakchet_backup.backup.backup_dao import BackupFileInformation, close_db_api
from oakchet_backup.backup.backup_selections import (
    get_all_specific_backup_file_info,
    user_specifiers_to_selections,
)
from oakchet_backup.backup.restore import RestoreFile
from oakchet_backup.backup.verify import VerifyFile

from ..setup.test_local_dest_setup import _isolate_home

TEST_FILE_NAME = "test-file.bin"
TEST_CHUNK_SIZE = 64 * 1024


class _TestRetryableError(Exception):
    pass


class _TestNotRetryableError(Exception):
    pass


def _backup_test_file(
    tmp_path: Path, monkeypatch, is_encrypted: bool, compression: str
) -> tuple[Path, BackupFileInformation, StorageDefinition]:
    """Back up one test file to a local destination. Returns the source
    directory, and the file's backup information and storage definition.
    """
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    # Test data only.
    (source_dir / TEST_FILE_NAME).write_bytes(os.urandom(1024 * 1024))
    dest_name = f"test-dest-retry-{'enc' if is_encrypted else 'noenc'}-{compression}"
    dest_dir = tmp_path / dest_name
    _isolate_home(monkeypatch, tmp_path / "home")
    atbu_path = shutil.which("oakchet-backup.exe") or shutil.which("oakchet-backup")
    args = [atbu_path, "backup", str(source_dir), str(dest_dir), "--full", "-z", compression]
    if is_encrypted:
        args.append("--unprotected-key")
        stdin_text = None
    else:
        # Answers: the storage definition name, then no encryption.
        args.append("--prompt")
        stdin_text = f"{dest_name}{os.linesep}n{os.linesep}"
    proc = subprocess.run(
        args,
        input=None if stdin_text is None else stdin_text.encode(),
        env=dict(os.environ),
        capture_output=True,
        timeout=240,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout.decode(errors="replace")

    sbs_list_list = user_specifiers_to_selections(
        specifiers=[str(dest_dir), "backup:last", "files:*"],
        use_default_selections=True,
    )
    try:
        sbs_list = sbs_list_list[0]
        file_info = get_all_specific_backup_file_info(sbs_list=sbs_list)[0]
        return source_dir, file_info, sbs_list[0].storage_def
    finally:
        for sbs_list in sbs_list_list:
            for sbs in sbs_list:
                sbs.sel_info.storage_def_process_lock.release()
        # The backup information database stays open for this thread (see
        # get_db_api).
        close_db_api()


def _fail_first_download_partway(
    monkeypatch, retriever: StorageFileRetriever, error_type: type
) -> list:
    """The first download raises error_type after three chunks. Returns a list
    with an entry for each download attempt.
    """
    # Small chunks, so the first attempt fails after a few of them.
    retriever._download_chunk_size = TEST_CHUNK_SIZE  # pylint: disable=protected-access
    monkeypatch.setattr(StorageFileRetriever, "RETRY_DEFAULT_DELAY_SECONDS", 0)
    original_get_download_iterator = retriever.get_download_iterator
    attempts = []

    def get_download_iterator():
        download_iter, _ = original_get_download_iterator()
        attempts.append(1)
        if len(attempts) > 1:
            return download_iter, (_TestRetryableError,)

        def fail_after_three_chunks():
            for count, chunk in enumerate(download_iter):
                if count == 3:
                    raise error_type("Test: connection lost.")
                yield chunk

        return fail_after_three_chunks(), (_TestRetryableError,)

    retriever.get_download_iterator = get_download_iterator
    return attempts


@pytest.mark.parametrize("compression", ["normal", "none"])
@pytest.mark.parametrize("is_encrypted", [True, False])
def test_restore_retry_after_partial_download(
    tmp_path: Path, monkeypatch, compression, is_encrypted
):
    source_dir, file_info, storage_def = _backup_test_file(
        tmp_path, monkeypatch, is_encrypted, compression
    )
    restore_dir = tmp_path / "restore"
    restore_dir.mkdir()
    temp_dir = restore_dir / "test-temp"
    temp_dir.mkdir()
    restore_file = RestoreFile(
        file_info=file_info,
        dest_root_location=str(restore_dir),
        allow_overwrite=False,
        storage_def=storage_def,
        temp_dir=str(temp_dir),
    )
    attempts = _fail_first_download_partway(
        monkeypatch, restore_file, _TestRetryableError
    )

    fi, ex = restore_file.run(wi=None)

    assert len(attempts) == 2
    assert ex is None, f"The retried download failed: {ex!r}"
    assert fi.is_successful
    restored_path = restore_dir / file_info.restore_path
    assert restored_path.read_bytes() == (source_dir / TEST_FILE_NAME).read_bytes()
    assert not any(temp_dir.iterdir())


@pytest.mark.parametrize("is_local_compare", [True, False])
@pytest.mark.parametrize("compression", ["normal", "none"])
def test_verify_retry_after_partial_download(
    tmp_path: Path, monkeypatch, compression, is_local_compare
):
    _, file_info, storage_def = _backup_test_file(
        tmp_path, monkeypatch, is_encrypted=True, compression=compression
    )
    temp_dir = tmp_path / "test-temp"
    temp_dir.mkdir()
    verify_file = VerifyFile(
        storage_def=storage_def,
        file_info=file_info,
        is_perform_local_compare=is_local_compare,
        local_compare_root_location=None,
        temp_dir=str(temp_dir),
    )
    attempts = _fail_first_download_partway(
        monkeypatch, verify_file, _TestRetryableError
    )

    fi, ex = verify_file.run(wi=None)

    assert len(attempts) == 2
    assert ex is None, f"The retried download failed: {ex!r}"
    assert fi.is_successful
    assert not any(temp_dir.iterdir())


@pytest.mark.parametrize("compression", ["normal", "none"])
def test_verify_failure_removes_temp_files(tmp_path: Path, monkeypatch, compression):
    _, file_info, storage_def = _backup_test_file(
        tmp_path, monkeypatch, is_encrypted=True, compression=compression
    )
    temp_dir = tmp_path / "test-temp"
    temp_dir.mkdir()
    verify_file = VerifyFile(
        storage_def=storage_def,
        file_info=file_info,
        is_perform_local_compare=True,
        local_compare_root_location=None,
        temp_dir=str(temp_dir),
    )
    attempts = _fail_first_download_partway(
        monkeypatch, verify_file, _TestNotRetryableError
    )

    fi, ex = verify_file.run(wi=None)

    assert len(attempts) == 1
    assert isinstance(ex, _TestNotRetryableError)
    assert not fi.is_successful
    assert not any(temp_dir.iterdir())
