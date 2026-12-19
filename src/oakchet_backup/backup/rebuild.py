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
r"""Rebuild the backup history of a local destination from its backup files.

Used when the backup history and all its copies are lost or corrupted. The
backup files can be anywhere inside the destination folder, in any folder
layout. Each file is read in full and checked against its preamble, then
moved to where restore looks for it, then the history is written.

The backup files do not record which backup each file came from, so the
history has made-up backups: two backup files with the same path come from
two different backups, so version i (by modified time) of each path goes in
made-up backup i. Each made-up backup also lists, for every path, its newest
version up to that backup, as unchanged, the way a real incremental backup
does. The newest made-up backup therefore holds the newest version of every
file.
"""

from concurrent import futures
from concurrent.futures import FIRST_COMPLETED
from datetime import datetime, timedelta, timezone
import logging
import math
import os
from pathlib import Path
import shutil
import tempfile
from typing import Iterator

from atbu.common.exception import InvalidCommandLineArgument
from atbu.mp_pipeline.mp_global import (
    get_process_pool_exec_init_args,
    switch_to_non_queued_logging,
    reinitialize_logging,
)
from atbu.mp_pipeline.mp_pipeline import (
    MultiprocessingPipeline,
    SubprocessPipelineStage,
)
from atbu.mp_pipeline.mp_helper import wait_futures_to_regulate

from .constants import (
    TEMP_NAME_PREFIX,
    ATBU_BACKUP_TYPE_FULL,
    ATBU_BACKUP_TYPE_INCREMENTAL,
    ATBU_FILE_BACKUP_EXTENSION,
    ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED,
)
from .backup_constants import (
    BACKUP_INFO_EXTENSION,
    BACKUP_INFO_STORAGE_PREFIX,
    BACKUP_INFO_TIME_STAMP_FORMAT,
)
from .exception import (
    BackupInformationRecoveryFailed,
    StorageDefinitionNotFoundError,
)
from .chunk_reader import ChunkSizeFileReader
from .config import AtbuConfig
from .storage_interface.base import DEFAULT_MAX_SIMULTANEOUS_FILE_BACKUPS
from .storage_interface.filesystem import get_filesystem_storage_path
from .backup_core import (
    BACKUP_OPERATION_NAME_VERIFY,
    BACKUP_PROGRESS_LOG_INTERVAL_SECONDS,
    FileOperationProgress,
    BackupAnomaly,
    CtrlCStopRequest,
    _backup_subprocess_init,
    log_anomalies_report,
    StorageDefinition,
    BackupFileInformation,
    file_operation_futures_to_results,
    BackupPipelineWorkItem,
    is_qualified_for_operation,
    run_operation_stage,
)
from .backup_dao import BackupInformationDatabase, SpecificBackupInformation
from .verify import VerifyFile


class RebuildReadFile(VerifyFile):
    """Read a backup file found anywhere in the destination folder, checking it
    as verify does, where the expected values come from the file's own preamble
    (populate_from_header). The preamble's path is kept in the file information
    as rebuild_preamble_path.
    """

    def __init__(
        self,
        storage_def: StorageDefinition,
        file_info: BackupFileInformation,
        temp_dir: str,
    ):
        super().__init__(
            storage_def=storage_def,
            file_info=file_info,
            is_perform_local_compare=False,
            local_compare_root_location=None,
            temp_dir=temp_dir,
        )

    def get_download_iterator(self) -> tuple[Iterator[bytes], tuple[Exception]]:
        # The file is read where it was found, not where the storage keeps it.
        iterator = ChunkSizeFileReader(
            path=self.file_info.path,
            fileobj=None,
            read_without_size=False,
            chunk_size=self._storage_def.download_chunk_size,
            user_func=None,
        )
        iterator.open()
        return iterator, ()

    def download_completed(self):
        super().download_completed()
        # Not persisted. Returned with the file information from the subprocess.
        self.file_info.rebuild_preamble_path = self.preamble_path_without_root


def _get_history_root() -> str:
    # The backup files do not store the drive of the backed up files.
    if os.name == "nt":
        return os.environ.get("SystemDrive", "C:") + "\\"
    return "/"


def _split_path(path: str) -> list[str]:
    return os.path.normcase(path).replace("\\", "/").split("/")


def _get_discovery_paths(
    history_root: str,
    preamble_paths: list[str],
) -> dict[str, str]:
    """Return the discovery path (the backed up folder) to record for each
    preamble path. It is not stored in the backup files, so the folder all
    files have in common is used, or if none, each file's first folder.
    """
    parent_parts_list = [_split_path(p)[:-1] for p in preamble_paths]
    common_count = min(len(parts) for parts in parent_parts_list)
    for idx in range(common_count):
        if any(parts[idx] != parent_parts_list[0][idx] for parts in parent_parts_list):
            common_count = idx
            break
    discovery_paths: dict[str, str] = {}
    for preamble_path in preamble_paths:
        # Keep the path's own spelling (case, separators) of the folder names.
        path_parts = preamble_path.replace("\\", "/").split("/")
        folder_count = common_count if common_count > 0 else min(1, len(path_parts) - 1)
        discovery_paths[preamble_path] = history_root + os.sep.join(
            path_parts[:folder_count]
        )
    return discovery_paths


def _create_history_file_info(
    fi_read: BackupFileInformation,
    path: str,
    discovery_path: str,
    is_unchanged_since_last: bool,
) -> BackupFileInformation:
    fi = BackupFileInformation(path=path, discovery_path=discovery_path)
    fi.implicit_refresh_allowed = False
    fi.size_in_bytes = fi_read.size_in_bytes
    fi.modified_time_posix = fi_read.modified_time_posix
    fi.accessed_time_posix = fi_read.accessed_time_posix
    fi.primary_digest = fi_read.primary_digest
    fi.is_backup_encrypted = fi_read.is_backup_encrypted
    if is_unchanged_since_last:
        # As a backup records an unchanged file: the backup file is found by
        # path in an earlier backup.
        fi.is_unchanged_since_last = True
        fi.is_successful = False
        return fi
    fi.is_successful = True
    fi.storage_object_name = fi_read.storage_object_name
    fi.encryption_IV = fi_read.encryption_IV
    if fi_read.is_backup_encrypted:
        fi.ciphertext_hash_during_backup = fi_read.ciphertext_hash_during_backup
    return fi


def create_rebuilt_specific_backups(
    storage_def_name: str,
    backup_database_file_path: Path,
    fi_read_list: list[BackupFileInformation],
) -> list[SpecificBackupInformation]:
    """Group the files read into made-up backups, see the module description."""
    versions_by_path: dict[str, list[BackupFileInformation]] = {}
    for fi_read in fi_read_list:
        versions_by_path.setdefault(
            os.path.normcase(fi_read.rebuild_preamble_path), []
        ).append(fi_read)
    for versions in versions_by_path.values():
        versions.sort(key=lambda fi: (fi.modified_time_posix, fi.storage_object_name))
    num_backups = max(len(versions) for versions in versions_by_path.values())

    history_root = _get_history_root()
    discovery_paths = _get_discovery_paths(
        history_root=history_root,
        preamble_paths=[fi.rebuild_preamble_path for fi in fi_read_list],
    )

    sbi_list: list[SpecificBackupInformation] = []
    prior_start_time: datetime = None
    for backup_idx in range(num_backups):
        file_info_list: list[BackupFileInformation] = []
        newest_modified_time_posix = None
        for versions in versions_by_path.values():
            is_unchanged_since_last = backup_idx >= len(versions)
            fi_read = versions[min(backup_idx, len(versions) - 1)]
            file_info_list.append(
                _create_history_file_info(
                    fi_read=fi_read,
                    path=history_root + fi_read.rebuild_preamble_path,
                    discovery_path=discovery_paths[fi_read.rebuild_preamble_path],
                    is_unchanged_since_last=is_unchanged_since_last,
                )
            )
            if not is_unchanged_since_last and (
                newest_modified_time_posix is None
                or fi_read.modified_time_posix > newest_modified_time_posix
            ):
                newest_modified_time_posix = fi_read.modified_time_posix
        # Dated just after its newest file, and after the backup before it.
        start_time = datetime.fromtimestamp(
            math.floor(newest_modified_time_posix) + 1, tz=timezone.utc
        )
        if prior_start_time is not None and start_time <= prior_start_time:
            start_time = prior_start_time + timedelta(seconds=1)
        prior_start_time = start_time
        sbi = SpecificBackupInformation(
            backup_database_file_path=backup_database_file_path,
            backup_base_name=storage_def_name,
            specific_backup_name=(
                f"{storage_def_name}-"
                f"{start_time.strftime(BACKUP_INFO_TIME_STAMP_FORMAT)}"
            ),
            backup_start_time_utc=start_time,
            backup_type=(
                ATBU_BACKUP_TYPE_FULL if backup_idx == 0 else ATBU_BACKUP_TYPE_INCREMENTAL
            ),
        )
        sbi.extend(file_info_list)
        sbi_list.append(sbi)
    return sbi_list


class RebuildHistory:
    """Find, read and check the backup files, move them into place, then
    write the history. Nothing is moved or written until all files are read.
    """

    def __init__(
        self,
        atbu_cfg: AtbuConfig,
        storage_def_name: str,
        storage_def: StorageDefinition,
        dest_root: Path,
    ):
        self._atbu_cfg = atbu_cfg
        self._storage_def_name = storage_def_name
        self._storage_def = storage_def
        # The folder named by the user, the only one searched and changed.
        self._dest_root = dest_root
        # (path, reason) of each backup file left out, besides read failures.
        self.left_out: list[tuple[str, str]] = []
        self.anomalies: list[BackupAnomaly] = []

    def _leave_out(self, path: Path, reason: str):
        self.left_out.append((str(path), reason))

    def _find_backup_files(self) -> list[Path]:
        """Return the backup files to read, one per name."""
        if self._storage_def.is_encryption_used:
            ext_expected = ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED
            ext_other = ATBU_FILE_BACKUP_EXTENSION
        else:
            ext_expected = ATBU_FILE_BACKUP_EXTENSION
            ext_other = ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED
        paths_by_name: dict[str, list[Path]] = {}
        for p in sorted(self._dest_root.rglob("*")):
            if not p.is_file():
                continue
            name_lc = p.name.lower()
            if name_lc.endswith(ext_other):
                self._leave_out(
                    path=p,
                    reason=(
                        f"Not encrypted, but the destination uses encryption."
                        if self._storage_def.is_encryption_used
                        else f"Encrypted, but the destination does not use encryption."
                    ),
                )
                continue
            if not name_lc.endswith(ext_expected):
                continue
            paths_by_name.setdefault(p.name, []).append(p)
        result: list[Path] = []
        for name, paths in paths_by_name.items():
            in_place_path = get_filesystem_storage_path(
                root=self._dest_root, object_name=name
            )
            # The file already in place is kept, else the first found.
            chosen = in_place_path if in_place_path in paths else paths[0]
            result.append(chosen)
            for p in paths:
                if p != chosen:
                    self._leave_out(
                        path=p,
                        reason=f"A copy: another file with the same name is used:\n{chosen}",
                    )
        return result

    def _read_backup_files(self, paths: list[Path]) -> list[BackupFileInformation]:
        """Read and check each backup file. Return the file information of
        those that passed. Returns None if stopped by Ctrl+C.
        """
        fi_read_list: list[BackupFileInformation] = []
        progress = FileOperationProgress(
            total_files=len(paths),
            done_description="read",
        )
        temp_dir = tempfile.mkdtemp(prefix=f"{TEMP_NAME_PREFIX}rbtmp_")
        subprocess_pipeline = MultiprocessingPipeline(
            name="RebuildHistory",
            max_simultaneous_work_items=min(os.cpu_count() // 2, 15),
            stages=[
                SubprocessPipelineStage(
                    fn_determiner=is_qualified_for_operation,
                    fn_worker=run_operation_stage,
                )
            ],
            # The subprocesses ignore Ctrl+C, see ctrl_c.
            process_initfunc=_backup_subprocess_init,
            process_initargs=get_process_pool_exec_init_args(),
        )
        ctrl_c = CtrlCStopRequest(
            operation_name="rebuild",
            waiting_for="the files being read to finish",
            no_wait_risk="nothing; no file was moved and no history written",
        )
        pending = set()
        is_stopped = False
        try:
            with ctrl_c:
                try:
                    for p in paths:
                        fi = BackupFileInformation(path=str(p))
                        fi.populate_from_header = True
                        fi.storage_object_name = p.name
                        read_file = RebuildReadFile(
                            storage_def=self._storage_def,
                            file_info=fi,
                            temp_dir=temp_dir,
                        )
                        wait_futures_to_regulate(
                            fs=pending,
                            max_allowed_pending=DEFAULT_MAX_SIMULTANEOUS_FILE_BACKUPS,
                        )
                        progress.log()
                        if ctrl_c.is_stop_requested:
                            is_stopped = True
                            break
                        future = subprocess_pipeline.submit(
                            work_item=BackupPipelineWorkItem(
                                operation_name=BACKUP_OPERATION_NAME_VERIFY,
                                file_info=fi,
                                is_qualified=True,
                                operation_runner=read_file,
                            )
                        )
                        pending.add(future)
                        progress.add(future=future, size_in_bytes=p.stat().st_size)
                finally:
                    while len(pending) > 0:
                        # The timeout allows progress to be logged while waiting.
                        done, pending = futures.wait(
                            fs=pending,
                            timeout=BACKUP_PROGRESS_LOG_INTERVAL_SECONDS,
                            return_when=FIRST_COMPLETED,
                        )
                        progress.log()
                        file_operation_futures_to_results(
                            fs=done,
                            fi_list=fi_read_list,
                            anomalies=self.anomalies,
                            the_operation="Reading the backup file",
                        )
                    subprocess_pipeline.shutdown()
                    self.anomalies.extend(subprocess_pipeline.anomalies)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        if is_stopped:
            return None
        # A file that failed is also returned, with its error in the anomalies.
        return [fi for fi in fi_read_list if fi.is_successful and fi.exception is None]

    def _move_into_place(
        self, fi_read_list: list[BackupFileInformation]
    ) -> list[BackupFileInformation]:
        """Move each file to where restore looks for it. Return the file
        information of those in place.
        """
        in_place_list: list[BackupFileInformation] = []
        move_count = 0
        for fi in fi_read_list:
            found_path = Path(fi.path)
            in_place_path = get_filesystem_storage_path(
                root=self._dest_root, object_name=fi.storage_object_name
            )
            if found_path == in_place_path:
                in_place_list.append(fi)
                continue
            try:
                if in_place_path.exists():
                    raise FileExistsError(f"The file already exists:\n{in_place_path}")
                in_place_path.parent.mkdir(exist_ok=True)
                # A rename within the destination folder, never a copy.
                os.rename(found_path, in_place_path)
            except OSError as ex:
                self._leave_out(path=found_path, reason=f"The move failed: {ex}")
                continue
            move_count += 1
            in_place_list.append(fi)
        logging.info(f"{'Backup files moved into place ':.<45} {move_count}")
        return in_place_list

    def rebuild(self) -> bool:
        """Returns True if all backup files found are in the history."""
        logging.info(f"Searching for backup files in {self._dest_root} ...")
        paths = self._find_backup_files()
        logging.info(f"{'Backup files found ':.<45} {len(paths)}")
        if len(paths) == 0:
            logging.error(f"No backup files found, no backup history written.")
            return False

        logging.info(f"Reading and checking the backup files...")
        fi_read_list = self._read_backup_files(paths=paths)
        if fi_read_list is None:
            logging.error(
                f"Stopped by Ctrl+C. No file was moved and no backup history written."
            )
            return False
        if len(fi_read_list) == 0:
            log_anomalies_report(anomalies=self.anomalies)
            logging.error(f"No backup file could be read, no backup history written.")
            return False

        logging.info(f"Moving backup files into place...")
        fi_read_list = self._move_into_place(fi_read_list=fi_read_list)
        if len(fi_read_list) == 0:
            self._log_left_out()
            logging.error(f"No backup file could be moved, no backup history written.")
            return False

        backup_info_dirs = self._atbu_cfg.get_backup_info_dirs()
        sbi_list = create_rebuilt_specific_backups(
            storage_def_name=self._storage_def_name,
            backup_database_file_path=(
                Path(backup_info_dirs[0])
                / f"{self._storage_def_name}{BACKUP_INFO_EXTENSION}"
            ),
            fi_read_list=fi_read_list,
        )
        backup_history = BackupInformationDatabase(
            backup_base_name=self._storage_def_name,
            backup_info_dir=backup_info_dirs[0],
            storage_def_id=self._storage_def.storage_def_id,
        )
        for sbi in sbi_list:
            backup_history.append(sbi=sbi)
        for backup_info_dir in backup_info_dirs:
            logging.info(f"Writing the backup history to '{backup_info_dir}' ...")
            Path(backup_info_dir).mkdir(parents=True, exist_ok=True)
            backup_history.save(dest_backup_info_dir=backup_info_dir)

        if len(self.anomalies) > 0:
            log_anomalies_report(anomalies=self.anomalies)
        self._log_left_out()
        logging.info(f"{'Backups in the history ':.<45} {len(sbi_list)}")
        logging.info(f"{'Backup files in the history ':.<45} {len(fi_read_list)}")
        logging.info(
            f"{'Backup files left out ':.<45} "
            f"{len(self.left_out) + len(self.anomalies)}"
        )
        logging.info(
            f"The backups in the history are made up: the backup files do not record "
            f"which backup they came from. Run a backup to also store a copy of the "
            f"history in the destination."
        )
        return len(self.left_out) == 0 and len(self.anomalies) == 0

    def _log_left_out(self):
        for path, reason in self.left_out:
            logging.warning(f"Left out:\n{path}\n{reason}")


def _raise_if_history_exists(atbu_cfg: AtbuConfig, storage_def_name: str):
    for backup_info_dir in atbu_cfg.get_backup_info_dirs():
        history_path = Path(backup_info_dir) / f"{storage_def_name}{BACKUP_INFO_EXTENSION}"
        if history_path.exists():
            raise InvalidCommandLineArgument(
                f"The destination already has a backup history, which a rebuild "
                f"never replaces. The history:\n"
                f"{history_path}"
            )


def handle_rebuild_history(args):

    switch_to_non_queued_logging()

    dest_dir: str = os.path.abspath(args.destination_folder)
    storage_def_config_filename: str = args.config_backup_file
    if not os.path.isdir(dest_dir):
        raise InvalidCommandLineArgument(
            f"The destination folder was not found:\n{dest_dir}"
        )
    # A configuration is created only to import one into.
    is_import = storage_def_config_filename is not None
    atbu_cfg: AtbuConfig
    atbu_cfg, storage_def_name, _ = AtbuConfig.access_filesystem_storage_config(
        storage_location_path=dest_dir,
        resolve_storage_def_secrets=False,
        create_if_not_exist=is_import,
        prompt_to_create=is_import and args.prompt,
    )
    # If a config/cred backup file was supplied, import.
    if storage_def_config_filename is not None:
        storage_def_name = atbu_cfg.restore_storage_def(
            storage_def_new_name=None,
            backup_file_path=storage_def_config_filename,
            prompt_if_exists=args.prompt,
            is_force=args.force,
            is_local_destination=True,
        )
        if storage_def_name is None:
            raise BackupInformationRecoveryFailed(
                f"Could not import the configuration from {storage_def_config_filename}"
            )
    if not atbu_cfg.is_storage_def_exists(storage_def_name=storage_def_name):
        raise StorageDefinitionNotFoundError(
            f"The storage definition was not found: {storage_def_name}"
        )
    # An imported configuration can belong to another folder. Only the folder
    # named is changed, so it must be the configuration's folder. As elsewhere,
    # the drive can differ, such as for an external drive.
    config_folder = atbu_cfg.get_storage_container()
    if os.path.normcase(os.path.splitdrive(config_folder)[1]) != os.path.normcase(
        os.path.splitdrive(dest_dir)[1]
    ):
        raise InvalidCommandLineArgument(
            f"The configuration belongs to another destination folder. The "
            f"configuration's folder:\n"
            f"{config_folder}\n"
            f"The folder given:\n"
            f"{dest_dir}"
        )

    reinitialize_logging()

    with atbu_cfg.access_process_lock():
        _raise_if_history_exists(atbu_cfg=atbu_cfg, storage_def_name=storage_def_name)
        stored_history = list(
            Path(dest_dir).glob(f"*/{BACKUP_INFO_STORAGE_PREFIX}*{BACKUP_INFO_EXTENSION}")
        )
        if len(stored_history) > 0:
            logging.warning(
                f"WARNING: The destination holds stored copies of the backup history. "
                f"'recover' restores them with the real backups; use rebuild-history "
                f"only if they cannot be recovered."
            )
        storage_def_dict = atbu_cfg.get_storage_def_with_resolved_secrets_deep_copy(
            storage_def_name=storage_def_name
        )
        storage_def = StorageDefinition.storage_def_from_dict(
            storage_def_name=storage_def_name, storage_def_dict=storage_def_dict
        )
        is_success = RebuildHistory(
            atbu_cfg=atbu_cfg,
            storage_def_name=storage_def_name,
            storage_def=storage_def,
            dest_root=Path(dest_dir),
        ).rebuild()
    if is_success:
        logging.info(f"Finished... all backup files found are in the history.")
        return 0
    logging.info(f"Finished... some backup files were left out, see above.")
    return 1
