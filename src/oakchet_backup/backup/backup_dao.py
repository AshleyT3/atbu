# Copyright 2022-2024 Ashley R. Thomas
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
r"""Backup configuration/data access objects.
"""

import os
from pathlib import Path
import logging
from enum import Enum
import re
from datetime import datetime
import threading
from time import perf_counter
from typing import Union

from atbu.common.util_helpers import (
    create_numbered_backup_of_file,
)

from .constants import *
from .exception import *
from .backup_entities import (
    BackupFileInformationEntity,
    BackupInformationDatabaseEntity,
    SpecificBackupInformationEntity,
    is_bfi_modiifed,
)

from .backup_constants import *
from .db_api import (
    DbAppApi,
    BackupInfoRetriever,
    BackupInfoRetrieverResult,
)


class DetectedFileType(Enum):
    UNKNOWN = 0
    NOTFOUND = 1
    GZIP = 3
    SQLITE = 4


_GZIP_MAGIC = b"\x1f\x8b"
_SQLITE_MAGIC = b"SQLite format 3\x00"


def get_file_type(path):
    try:
        with open(path, "rb") as f:
            header = f.read(20)
        if header[: len(_SQLITE_MAGIC)] == _SQLITE_MAGIC:
            return DetectedFileType.SQLITE
        if header[: len(_GZIP_MAGIC)] == _GZIP_MAGIC:
            return DetectedFileType.GZIP
        return DetectedFileType.UNKNOWN
    except FileNotFoundError:
        return DetectedFileType.NOTFOUND


_DBAPI_INSTANCES = threading.local()


def _get_db_api_key(db_file_path) -> str:
    return os.path.normcase(os.path.abspath(str(db_file_path)))


def get_db_api(db_file_path) -> DbAppApi:
    # One open database per backup information file, for each thread. One
    # command can read more than one, such as a restore from two destinations.
    if not hasattr(_DBAPI_INSTANCES, "db_apis"):
        _DBAPI_INSTANCES.db_apis = dict[str, DbAppApi]()
    db_key = _get_db_api_key(db_file_path)
    db_api = _DBAPI_INSTANCES.db_apis.get(db_key)
    if db_api is None:
        db_api = DbAppApi.open_db(db_file_path=db_file_path)
        _DBAPI_INSTANCES.db_apis[db_key] = db_api
    return db_api


def close_db_api_for_file(db_file_path):
    """Close the database opened by get_db_api for this file and thread, if any."""
    if not hasattr(_DBAPI_INSTANCES, "db_apis"):
        return
    db_api = _DBAPI_INSTANCES.db_apis.pop(_get_db_api_key(db_file_path), None)
    if db_api is not None:
        db_api.close()


def close_db_api():
    """Close all databases opened by get_db_api for this thread."""
    if not hasattr(_DBAPI_INSTANCES, "db_apis"):
        return
    db_apis: dict[str, DbAppApi] = _DBAPI_INSTANCES.db_apis
    delattr(_DBAPI_INSTANCES, "db_apis")
    # Close every database even if closing one fails, then raise the first error.
    first_ex = None
    for db_api in db_apis.values():
        try:
            db_api.close()
        except Exception as ex:  # pylint: disable=broad-exception-caught
            if first_ex is None:
                first_ex = ex
    if first_ex is not None:
        raise first_ex


def rename_backup_information(
    db_file_path: Union[str, Path], new_backup_base_name: str
) -> str:
    """Rename the backup stored in a backup information file, so it matches a
    new file name (see DbAppApi.rename_backup). Returns the original name.
    """
    # Close any database open for this file, so none holds the original name.
    close_db_api_for_file(db_file_path=db_file_path)
    with DbAppApi.open_db(db_file_path=db_file_path) as db_api:
        return db_api.rename_backup(new_backup_base_name=new_backup_base_name)


def sort_backup_info_filename_list(filename_list: list[str]):
    re_match_time_stamp = re.compile(rf"(.*)-(\d{{8}}-\d{{6}}){BACKUP_INFO_EXTENSION}")
    temp_list: list[str] = []
    for filename in filename_list:
        m = re_match_time_stamp.match(string=filename)
        if not m:
            continue
        date_time_stamp_str = m.groups()[1]
        dt = datetime.strptime(date_time_stamp_str, BACKUP_INFO_TIME_STAMP_FORMAT)
        temp_list.append(
            (
                filename,
                dt,
            )
        )
    temp_list.sort(key=lambda t: t[1])
    return list(map(lambda t: t[0], temp_list))


def remove_timestamp_from_backupinfo_filename(
    filename: str, timestamp_required: bool = True
) -> str:
    re_match_time_stamp = re.compile(
        rf"(.*)(-\d{{8}}-\d{{6}})({BACKUP_INFO_EXTENSION})"
    )
    m = re_match_time_stamp.match(filename)
    if not m:
        if not timestamp_required:
            return filename
        raise BackupInformationFileTimestampNotFound(
            f"The backup information timestamp was not found: {filename}"
        )
    return f"{m.groups()[0]}{m.groups()[2]}"


class BackupFileInformation(BackupFileInformationEntity):
    def __init__(
        self,
        path: str,
        discovery_path: str = None,
        sb_id: int = None,
        bfi_id: int = None,
    ):
        super().__init__(
            path=path, discovery_path=discovery_path, sb_id=sb_id, bfi_id=bfi_id
        )

    def insert_into_db(
        self,
        db_api: DbAppApi,
        specific_backup_id,
    ) -> int:
        return db_api.insert_specific_backup_file_info(
            specific_backup_id=specific_backup_id,
            path=self.path,
            last_modified=self.modified_time_posix,
            last_accessed=self.accessed_time_posix,
            lastmodified_stamp=self.modified_date_stamp_ISO8601_utc,
            size_in_bytes=self.size_in_bytes,
            digests=self.digests,
            discovery_path=self.discovery_path,
            is_successful=self.is_successful,
            exception=None if self.exception is None else str(self.exception),
            ciphertext_hash=self._ciphertext_hash_during_backup,
            encryption_iv=self.encryption_IV,
            storage_object_name=self.storage_object_name,
            is_unchanged_since_last=self.is_unchanged_since_last,
            is_backing_fi_digest=self.is_backing_fi_digest,
            deduplication_option=self.deduplication_option,
        )


class SpecificBackupInformation(SpecificBackupInformationEntity):
    """Represents information of a specific backup session, which includes a list
    BackupFileInformation instances representing files that were backed up.
    """

    def __init__(
        self,
        backup_database_file_path: str = None,
        backup_base_name: str = None,
        specific_backup_name: str = None,
        backup_start_time_utc: datetime = None,
        object_name_hash_salt: bytes = None,
        backup_type: str = None,
        sbi_id: int = None,
    ):
        super().__init__(
            backup_database_file_path=backup_database_file_path,
            backup_base_name=backup_base_name,
            specific_backup_name=specific_backup_name,
            backup_start_time_utc=backup_start_time_utc,
            object_name_hash_salt=object_name_hash_salt,
            backup_type=backup_type,
            sbi_id=sbi_id,
        )

    def insert_into_db(
        self,
        backups_root_id: int,
        db_api: DbAppApi,
    ) -> int:
        if db_api is None:
            raise ValueError(f"db_api cannot be None.")
        return db_api.insert_specific_backup(
            parent_backups_id=backups_root_id,
            backup_specific_name=self.specific_backup_name,
            backup_start_time_utc=self.backup_start_time_utc.isoformat(timespec="seconds"),
            object_name_hash_salt=self.object_name_hash_salt,
            backup_type=self.backup_type,
        )

    def get_bfi_matching_fnpat(
        self,
        normcase_pattern: str,
    ) -> list[BackupFileInformation]:

        nc_path_to_fi_dict: dict[str, BackupFileInformation] = {}
        if self.all_file_info is not None:
            for sb_fi in self.all_file_info:
                nc_path_to_fi_dict[sb_fi.nc_path_without_root] = sb_fi

        db_api = get_db_api(db_file_path=self.backup_database_file_path)
        fi_list = db_api.get_bfi_matching_fn_pat(
            specific_backup_id=self.sbi_id,
            fn_pat=normcase_pattern,
            cls_entity=BackupFileInformation,
        )
        if self.all_file_info is None:
            self.all_file_info = fi_list
            nc_path_to_fi_dict = {
                sb_fi.nc_path_without_root: sb_fi for sb_fi in fi_list
            }
        else:
            for sb_fi in fi_list:
                if nc_path_to_fi_dict.get(sb_fi.nc_path_without_root) is None:
                    nc_path_to_fi_dict[sb_fi.nc_path_without_root] = sb_fi
                    self.all_file_info.append(sb_fi)

        result: list[BackupFileInformation] = []

        for fi in nc_path_to_fi_dict.values():

            # Sanity check state, ensure file is resolved with backing_fi.
            if fi.is_unchanged_since_last and not fi.backing_fi:
                # If unchanged file has unresolved backing_fi, fail.
                raise BackingFileInformationNotFound(
                    f"An unchanged since last file has no backing file information: "
                    f"fi={fi.path}"
                )
            result.append(fi)

        return result


class BackupInformationDatabase(BackupInformationDatabaseEntity):
    def __init__(
        self,
        backup_base_name: str = None,
        backup_info_dir: Union[str, Path] = None,
        storage_def_id: str = None,
    ):
        super().__init__(
            backup_base_name=backup_base_name,
            backup_info_dir=backup_info_dir,
        )
        # The ID of the storage definition (destination) the backup information
        # belongs to. None if not stored yet (see claim_storage_def_id).
        self.storage_def_id = storage_def_id
        self.loaded_backup_db_file_path = None
        # The file opened by _open_db_persistent. Queries use it rather than
        # primary_db_full_path, which is built from the backup name stored in
        # the database and can differ from the file name, such as after a
        # storage definition is imported under a new name and recovered.
        self._persistent_db_file_path: Path = None
        self._bir: BackupInfoRetriever = None

    def populate_backup_info_cache(
        self,
        backup_file_list: list[BackupFileInformation],
    ):
        if self._bir is None:
            logging.info(f"Populating backup history cache...")
            start_populate = perf_counter()
            self._bir = BackupInfoRetriever(
                get_db_api(
                    db_file_path=self._persistent_db_file_path,
                ),
                BackupFileInformation
            )
            self._bir.populate_backup_info(
                backup_file_list=backup_file_list,
            )
            logging.info(
                f"Populating backup history cache completed in "
                f"{perf_counter()-start_populate:.3f} seconds."
            )

    @property
    def is_most_recent_backup_cache_valid(self):
        return self._bir is not None and self._bir.is_populated

    def get_cached_most_recent_backup_of_path(
        self,
        path: str,
    ) -> BackupFileInformation:
        if not self.is_most_recent_backup_cache_valid:
            return None
        return self._bir.get_cached_most_recent_backup_of_path(
            path=path,
        )

    def get_file_date_size_modified_state(
        self, cur_fi: BackupFileInformation
    ) -> tuple[bool, BackupFileInformation]:
        """For path, last backup info, if any, and related change status."""
        existing_fi = self.get_most_recent_backup_of_path(fi=cur_fi)
        is_changed = is_bfi_modiifed(
            cur_bfi=cur_fi,
            most_recent_backup_bfi=existing_fi,
            check_digests=False,
        )
        return is_changed, existing_fi

    def get_primary_digest_changed_info(
        self, cur_fi: BackupFileInformation
    ) -> tuple[bool, BackupFileInformation]:
        """For path, last backup info, if any, and related digest-based change status."""
        existing_fi = self.get_most_recent_backup_of_path(fi=cur_fi)
        is_changed = True
        if (
            existing_fi is not None
            and existing_fi.is_backed_up
            and cur_fi.primary_digest == existing_fi.primary_digest
        ):
            is_changed = False
        return is_changed, existing_fi

    def get_potential_bitrot_or_sneaky_corruption_info(
        self,
        cur_fi: BackupFileInformation,
    ) -> tuple[bool, BackupFileInformation]:
        """So-called sneaky corruption is when the the prior backup for the same
        path location as cur_fi has the same date/time and size, but the digests
        are different. In such a case, the file content has been modified while
        its date/time and size have not changed. This could be bitrot or a
        normal/malicious program updating the modified date/time after changing
        file content.

        Args:
            cur_fi (BackupFileInformation): The file info whose location will be
                used to find existing sneaky corruption info.

        Returns:
            tuple[bool, BackupFileInformation]: Tuple (is_potential,
                BackupFileInformation) where is_potential is True if there is
                potential sneaky corruption, else False. BackupFileInformation
                is the prior backup for the same path location as cur_fi.
        """
        # Get change state for same path location.
        is_changed, existing_fi = self.get_file_date_size_modified_state(cur_fi=cur_fi)
        if is_changed or existing_fi is None:
            return (False, existing_fi)
        # File date/time and size are not changed.
        # If digests are mismatched, potentially sneaky corruption exists.
        return (cur_fi.primary_digest != existing_fi.primary_digest, existing_fi)

    def get_duplicate_file(
        self,
        deduplication_option: str,
        bfi: BackupFileInformation,
    ) -> BackupFileInformation:
        db_api = get_db_api(db_file_path=self._persistent_db_file_path)
        return db_api.get_duplicate_file(
            deduplication_option=deduplication_option, bfi=bfi,
            cls_entity=BackupFileInformation,
        )

    def get_most_recent_backup_of_path(
        self, fi: BackupFileInformation
    ) -> BackupFileInformation:
        if self.is_most_recent_backup_cache_valid:
            fi_most_recent = self.get_cached_most_recent_backup_of_path(
                path=fi.path,
            )
        else:
            db_api = get_db_api(db_file_path=self._persistent_db_file_path)
            fi_most_recent = db_api.get_most_recent_backup_of_path(
                path_to_find=fi.path,
                cls_entity=BackupFileInformation,
            )
        return fi_most_recent

    def has_backup(self, backup_base_name: str, specific_backup_name: str) -> bool:
        if (
            self.backup_base_name is not None
            and self.backup_base_name != backup_base_name
        ):
            raise ValueError(
                f"Backup basename mismatch: db={self.backup_base_name} bn={backup_base_name}"
            )
        if self.backups.get(backup_base_name) is None:
            return False
        return specific_backup_name in self.backups[backup_base_name]

    def append(self, sbi: SpecificBackupInformation):
        if self.backups.get(sbi.backup_base_name) is None:
            if len(self.backups) > 0:
                # Multiple backup definitions could be supported per
                # file but current expectation is 1 per file.
                first_key = next(iter(self.backups.keys()))
                raise BackupInformationError(
                    f"The backup '{sbi.backup_base_name}' is mismatched "
                    f"to existing backup name '{first_key}'."
                )
            self.backups[sbi.backup_base_name] = {}
        if self.backups[sbi.backup_base_name].get(sbi.specific_backup_name) is not None:
            raise BackupInformationError(
                f"The backup information for '{sbi.specific_backup_name}' already exists."
            )
        self.backups[sbi.backup_base_name][sbi.specific_backup_name] = sbi

    def get_specific_backup(
        self, specific_backup_name: str
    ) -> SpecificBackupInformation:
        """Returns a specific backup instance."""
        return self.backups[self.backup_base_name].get(specific_backup_name)

    def get_specific_backups(self, descending=True) -> list[SpecificBackupInformation]:
        """Returns a list of specific backup instances in descending
        chronological order (most recent first).
        """
        b = sorted(
            [*self.backups[self.backup_base_name].values()],
            key=lambda s: s.backup_start_time_utc,
            reverse=descending,
        )
        return b

    @staticmethod
    def _resolve_backup_names_dirs(
        backup_database_file_path: Union[str, Path],
        backup_base_name: str,
        backup_info_dir: Union[str, Path],
    ) -> tuple[Path, str, Path]:
        """Resolve values relating to the location of the backup history DB file.
        All 3 values can be supplied, or at least backup_database_file_path alone or
        both backup_info_dir/backup_base_name as a pair must be supplied. Either
        can derive the other. Originally, there was a backup name (backup_base_name)
        which had its information placed within a dedicated directory (backup_info_dir).
        However, there are times (i.e., features, testing) where a path (backup_database_file_path)
        is known. The path essentially contains the backup dir and backup name, though
        getting at the backup name requires removing, for, the extension from the filename,
        and any timestamps if revelant.
        """
        if not backup_database_file_path and (
            not backup_info_dir or not backup_base_name
        ):
            raise ValueError(
                "Either backup_database_file_path or "
                "both backup_info_dir/backup_base_name required."
            )
        if backup_database_file_path and not isinstance(
            backup_database_file_path, (str, Path)
        ):
            raise ValueError(
                "backup_database_file_path, if specified, must be str or Path."
            )
        if backup_info_dir and not isinstance(backup_info_dir, (str, Path)):
            raise ValueError("backup_info_dir, if specified, must be str or Path.")
        if backup_base_name and not isinstance(backup_base_name, str):
            raise ValueError("backup_base_name, if specified, must be str or Path.")

        if backup_database_file_path:
            backup_database_file_path = Path(backup_database_file_path)

        if not backup_info_dir:
            # If not backup_info_dir, backup_database_file_path is valid (see above).
            backup_info_dir = backup_database_file_path.parent
        backup_info_dir = Path(backup_info_dir)

        if not backup_base_name:
            # If not backup_base_name, backup_database_file_path is valid (see above).
            filename_no_ts = remove_timestamp_from_backupinfo_filename(
                filename=backup_database_file_path.name,
                timestamp_required=False,
            )
            backup_base_name = Path(filename_no_ts).stem
        backup_base_name = str(backup_base_name).lower()

        if not backup_database_file_path:
            # If not backup_database_file_path, both backup_info_dir and backup_base_name are valid.
            backup_database_file_path = backup_info_dir / backup_base_name
            backup_database_file_path = backup_database_file_path.with_suffix(
                BACKUP_INFO_EXTENSION
            )

        return backup_database_file_path, backup_base_name, backup_info_dir

    def _insert_sbi_into_db(
        self,
        db_api: DbAppApi,
        sbi: SpecificBackupInformation,
    ) -> int:
        logging.info(f"Inserting backup into database: {sbi.specific_backup_name}")
        backups_root_id, _ = db_api.get_backups_root()
        sbi.sbi_id = sbi.insert_into_db(
            backups_root_id=backups_root_id,
            db_api=db_api,
        )
        fi: BackupFileInformation
        for fi in sbi.all_file_info:
            fi.bfi_id = fi.insert_into_db(
                db_api=db_api, specific_backup_id=sbi.sbi_id
            )
        return sbi.sbi_id
    
    def save_backup_into_db(
        self,
        sbi: SpecificBackupInformation,
        db_file_path: Union[str, Path] = None,
    ):
        close_db_api()
        db_api = get_db_api(db_file_path=db_file_path)
        try:
            self._insert_sbi_into_db(
                db_api=db_api,
                sbi=sbi,
            )
            db_api.commit()
        except:
            db_api.rollback()
            raise
        finally:
            close_db_api()

    def create_db(
        self,
        db_file_path: Union[str, Path],
        overwrite: bool = False,
    ):
        logging.info(f"Creating new SQL database: {db_file_path}")
        with DbAppApi.create_new_db(
            db_file_path,
            self.backup_base_name,
            overwrite=overwrite,
            storage_def_id=self.storage_def_id,
        ) as db_api:
            for sbi in self.get_specific_backups(descending=False):
                self._insert_sbi_into_db(
                    db_api=db_api,
                    sbi=sbi,
                )
            db_api.commit()

    def _load_backup_info_from_db(
        self, db_api: DbAppApi, db_file_path: Union[str, Path]
    ):

        _, db_name, db_ver = db_api.get_backup_db_root()

        self.all_backup_info[CONFIG_VALUE_NAME_CONFIG_NAME] = db_name
        self.all_backup_info[CONFIG_VALUE_NAME_VERSION] = db_ver

        _, self.backup_base_name = db_api.get_backups_root()
        self.storage_def_id = db_api.get_storage_def_id()

        # Currently only one backup config per DB.
        # Remove anything present, replace it with this DB's backup config.
        self.backups.clear()

        sbi_list = db_api.get_specific_backups(
            backup_database_file_path=db_file_path,
            backup_base_name=self.backup_base_name,
            cls_entity=SpecificBackupInformation,
        )

        self.backups[self.backup_base_name] = sbi_list

    def _open_db_persistent(self, db_file_path: Union[str, Path]):
        db_api = get_db_api(db_file_path=db_file_path)
        self._persistent_db_file_path = Path(db_file_path)
        self._load_backup_info_from_db(db_api=db_api, db_file_path=db_file_path)

    def claim_storage_def_id(self, storage_def_id: str):
        """Store the storage definition ID if none is stored yet, such as in
        backup information created before IDs were stored.
        """
        if self.storage_def_id is not None or not storage_def_id:
            return
        logging.info(
            f"Storing the destination ID in the backup information: {storage_def_id}"
        )
        get_db_api(db_file_path=self._persistent_db_file_path).set_storage_def_id(
            storage_def_id=storage_def_id
        )
        self.storage_def_id = storage_def_id

    def save(
        self,
        dest_backup_info_dir: Union[str, Path] = None,
        backup_database_file_path: Union[str, Path] = None,
        create_numbered_backup: bool = True,
        sbi_to_insert_hint: SpecificBackupInformation = None,
    ):
        backup_database_file_path, _, _ = (
            BackupInformationDatabase._resolve_backup_names_dirs(
                backup_database_file_path=backup_database_file_path,
                backup_base_name=self.backup_base_name,
                backup_info_dir=dest_backup_info_dir,
            )
        )

        if create_numbered_backup:
            logging.info(f"Create backup of DB...", extra={"verbosity": 1})
            db_backup_filename = create_numbered_backup_of_file(
                path=backup_database_file_path, not_exist_ok=True
            )
            # None when there is no database yet, so nothing to back up.
            if db_backup_filename is not None:
                logging.info(f"DB backup created: {db_backup_filename}", extra={"verbosity": 1})

        current_file_type = get_file_type(path=backup_database_file_path)
        if current_file_type not in [DetectedFileType.NOTFOUND, DetectedFileType.SQLITE]:
            raise BackupInformationError(
                f"The backup information file must be an SQLite database, or not "
                f"exist yet. The file:\n"
                f"{backup_database_file_path}"
            )

        if current_file_type == DetectedFileType.NOTFOUND:
            self.create_db(
                db_file_path=backup_database_file_path,
                overwrite=True,
            )
        elif not sbi_to_insert_hint:
            # An existing database is only added to, one backup at a time.
            raise BackupInformationError(
                f"The backup information file exists, so a backup to add is "
                f"required. The file:\n"
                f"{backup_database_file_path}"
            )
        else:
            self.save_backup_into_db(
                sbi=sbi_to_insert_hint,
                db_file_path=backup_database_file_path,
            )

    @staticmethod
    def load(
        backup_base_name: str = None,
        backup_info_dir: Union[str, Path] = None,
        backup_database_file_path: Union[str, Path] = None,
        create_if_not_exist: bool = False,
        storage_def_id: str = None,
    ) -> "BackupInformationDatabase":
        """Load the backup information. If storage_def_id is given, a new
        database stores it, and an existing database storing another ID is
        refused: it belongs to another destination with the same name.
        """

        backup_database_file_path, backup_base_name, backup_info_dir = (
            BackupInformationDatabase._resolve_backup_names_dirs(
                backup_database_file_path=backup_database_file_path,
                backup_base_name=backup_base_name,
                backup_info_dir=backup_info_dir,
            )
        )

        if not backup_database_file_path.exists():
            if not create_if_not_exist:
                raise BackupInformationError(
                    f"Backup information db not found: "
                    f"backup_database_file_path={backup_database_file_path} "
                    f"backup_base_name={backup_base_name} "
                    f"backup_info_dir={backup_info_dir} "
                )

            logging.info(
                f"No backup history for '{backup_base_name}'. Creating new history database."
            )
            bid = BackupInformationDatabase(
                backup_base_name=backup_base_name,
                backup_info_dir=backup_info_dir,
                storage_def_id=storage_def_id,
            )
            bid.save(
                dest_backup_info_dir=backup_info_dir,
            )
            bid._open_db_persistent(db_file_path=backup_database_file_path)
            return bid

        ft = get_file_type(path=backup_database_file_path)
        if ft == DetectedFileType.SQLITE:

            bid = BackupInformationDatabase(
                backup_base_name=backup_base_name,
                backup_info_dir=backup_info_dir,
            )
            bid._open_db_persistent(db_file_path=backup_database_file_path)
            # The backup name stored in the database must be the name the file
            # is known by, else lookups and saves use the wrong name.
            if bid.backup_base_name != backup_base_name:
                close_db_api_for_file(db_file_path=backup_database_file_path)
                raise BackupInformationError(
                    f"The backup name stored in the backup information file does "
                    f"not match the name expected from the file name. The stored "
                    f"name:\n"
                    f"{bid.backup_base_name}\n"
                    f"The expected name:\n"
                    f"{backup_base_name}\n"
                    f"The file:\n"
                    f"{backup_database_file_path}"
                )
            if (
                storage_def_id
                and bid.storage_def_id is not None
                and bid.storage_def_id != storage_def_id
            ):
                close_db_api_for_file(db_file_path=backup_database_file_path)
                raise BackupInformationError(
                    f"The backup information belongs to another destination "
                    f"with the same name. The destination ID stored in the "
                    f"backup information:\n"
                    f"{bid.storage_def_id}\n"
                    f"This destination's ID:\n"
                    f"{storage_def_id}\n"
                    f"The file:\n"
                    f"{backup_database_file_path}"
                )
            bid.loaded_backup_db_file_path = backup_database_file_path
            return bid
        else:
            raise BackupInformationError(
                f"Unknown backup information database file type. "
                f"Only SQLite backup information is supported. An earlier atbu-pkg "
                f"release that supports JSON backup information can convert it: "
                f"run a backup with '--db-type sqlite'. The file:\n"
                f"{backup_database_file_path}"
            )
