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
r"""Compare a local destination's backup files with its backup history.

Lists backup files the history does not use, such as those left by a backup
that ended without saving its history (for example, a power cut), and
history entries whose backup file is missing. Optionally moves the unused
backup files out. Never changes the history and never deletes a file.
"""

import logging
import os
from pathlib import Path

from atbu.common.exception import InvalidCommandLineArgument

from .constants import (
    ATBU_FILE_BACKUP_EXTENSION,
    ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED,
)
from .config import AtbuConfig
from .exception import StorageDefinitionNotFoundError
from .storage_interface.filesystem import get_filesystem_storage_path
from .backup_dao import (
    BackupInformationDatabase,
    close_db_api,
    get_db_api,
)


def _get_history_object_paths(
    atbu_cfg: AtbuConfig,
    storage_def_name: str,
    storage_def_id: str,
) -> dict[str, str]:
    try:
        backup_history = BackupInformationDatabase.load(
            backup_base_name=storage_def_name,
            backup_info_dir=atbu_cfg.get_primary_backup_info_dir(),
            create_if_not_exist=False,
            storage_def_id=storage_def_id,
        )
        return get_db_api(
            db_file_path=backup_history.loaded_backup_db_file_path
        ).get_storage_object_paths()
    finally:
        close_db_api()


def _find_unused_backup_files(
    dest_root: Path,
    object_paths: dict[str, str],
) -> list[Path]:
    """Return the backup files that are not where the history expects one."""
    unused: list[Path] = []
    for p in sorted(dest_root.rglob("*")):
        name_lc = p.name.lower()
        if not (
            name_lc.endswith(ATBU_FILE_BACKUP_EXTENSION)
            or name_lc.endswith(ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED)
        ):
            continue
        if not p.is_file():
            continue
        if p.name in object_paths and p == get_filesystem_storage_path(
            root=dest_root, object_name=p.name
        ):
            continue
        unused.append(p)
    return unused


def _move_out(dest_root: Path, move_to_dir: Path, paths: list[Path]) -> int:
    """Move each file to the same relative path under move_to_dir. Return the
    number moved.
    """
    move_count = 0
    for p in paths:
        target = move_to_dir / p.relative_to(dest_root)
        try:
            if target.exists():
                raise FileExistsError(f"The file already exists:\n{target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            # A rename on the same drive, never a copy.
            os.rename(p, target)
            move_count += 1
        except OSError as ex:
            logging.error(f"The move failed:\n{p}\n{ex}")
            continue
        # Remove the folders the move emptied, up to the destination folder.
        # rmdir removes only an empty folder.
        folder = p.parent
        while folder != dest_root and dest_root in folder.parents:
            try:
                folder.rmdir()
            except OSError:
                break
            folder = folder.parent
    return move_count


def handle_untracked(args):
    dest_dir = os.path.abspath(args.destination_folder)
    if not os.path.isdir(dest_dir):
        raise InvalidCommandLineArgument(
            f"The destination folder was not found:\n{dest_dir}"
        )
    move_to_dir: Path = None
    if args.move_to is not None:
        move_to_dir = Path(os.path.abspath(args.move_to))
        if move_to_dir == Path(dest_dir) or Path(dest_dir) in move_to_dir.parents:
            raise InvalidCommandLineArgument(
                f"The folder to move to must be outside the destination folder:\n"
                f"{move_to_dir}"
            )
        move_to_dir.mkdir(parents=True, exist_ok=True)
        if os.stat(move_to_dir).st_dev != os.stat(dest_dir).st_dev:
            raise InvalidCommandLineArgument(
                f"The folder to move to must be on the destination's drive, so "
                f"files are moved, not copied:\n"
                f"{move_to_dir}"
            )

    atbu_cfg: AtbuConfig
    atbu_cfg, storage_def_name, _ = AtbuConfig.access_filesystem_storage_config(
        storage_location_path=dest_dir,
        resolve_storage_def_secrets=False,
        create_if_not_exist=False,
        prompt_to_create=False,
    )
    if not atbu_cfg.is_storage_def_exists(storage_def_name=storage_def_name):
        raise StorageDefinitionNotFoundError(
            f"The storage definition was not found: {storage_def_name}"
        )

    # Locked so a backup in progress, whose files are not in the history yet,
    # is not running.
    with atbu_cfg.access_process_lock():
        object_paths = _get_history_object_paths(
            atbu_cfg=atbu_cfg,
            storage_def_name=storage_def_name,
            storage_def_id=atbu_cfg.storage_def_id,
        )
        dest_root = Path(dest_dir)
        unused = _find_unused_backup_files(dest_root=dest_root, object_paths=object_paths)
        missing = {
            name: path
            for name, path in object_paths.items()
            if not get_filesystem_storage_path(root=dest_root, object_name=name).is_file()
        }

        logging.info(f"{'Backup files in the history ':.<45} {len(object_paths)}")
        logging.info(f"{'Backup files the history does not use ':.<45} {len(unused)}")
        for p in unused:
            logging.info(f"  {p}")
        logging.info(f"{'Backup files missing ':.<45} {len(missing)}")
        for name, path in sorted(missing.items()):
            logging.info(f"  {name}")
            logging.info(f"    (backs up {path})")

        if move_to_dir is not None and len(unused) > 0:
            move_count = _move_out(dest_root=dest_root, move_to_dir=move_to_dir, paths=unused)
            logging.info(f"{'Backup files moved out ':.<45} {move_count}")
            logging.info(f"Moved to:\n{move_to_dir}")

    if len(unused) == 0 and len(missing) == 0:
        logging.info(f"Finished... all backup files are accounted for.")
        return 0
    logging.info(f"Finished... see the lists above.")
    return 1
