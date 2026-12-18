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
r"""Backup-related command line handlers.
"""

import os
from pathlib import Path
import logging
from typing import Union

from atbu.common.util_helpers import (
    convert_to_pathlib_path,
)

from .constants import *
from .exception import *

from .config import (
    AtbuConfig,
    get_config_dir_layout,
    is_storage_def_name_ok,
    parse_storage_def_specifier,
)
from .storage_def_credentials import StorageDefCredentialSet
from .credentials import (
    CredentialByteArray,
    CredentialStore,
    get_keyring_username,
    prompt_for_password_with_yubikey_opt,
)
from .creds_cmdline import (
    create_backup_encryption_credential,
    setup_backup_encryption_wizard,
)
from .backup_selections import get_local_file_information
from .backup_constants import BACKUP_INFO_EXTENSION
from .backup_core import Backup, StorageDefinition


def get_local_filesystem_backup_info(
    storage_location_path: Union[str, Path],
    resolve_storage_def_secrets: bool = False,
    create_if_not_exist: bool = False,
    prompt_to_create: bool = False,
):
    storage_location_path = convert_to_pathlib_path(storage_location_path)
    if storage_location_path is None or storage_location_path.is_file():
        raise InvalidCommandLineArgument(
            "The backup storage location must be a directory and not an existing file."
        )
    # A relative location is made absolute using the current working directory.
    storage_location_path = Path(os.path.abspath(storage_location_path))

    storage_atbu_cfg: AtbuConfig
    (
        storage_atbu_cfg,
        storage_def_name,
        storage_def,
    ) = AtbuConfig.access_filesystem_storage_config(
        storage_location_path=storage_location_path,
        resolve_storage_def_secrets=resolve_storage_def_secrets,
        create_if_not_exist=create_if_not_exist,
        prompt_to_create=prompt_to_create,
    )
    return storage_atbu_cfg, storage_def_name, storage_def


def get_local_filesystem_backup_with_wizard(
    storage_location_path: Union[str, Path],
    default_storage_def_name: str = None,
    is_prompt: bool = False,
    is_unprotected_key: bool = False,
    is_keyring: bool = False,
    is_history_in_home: bool = False,
    is_no_encryption: bool = False,
) -> tuple[AtbuConfig, str, dict, CredentialByteArray, str]:
    """Get the storage definition of a local filesystem backup destination,
    creating it if it does not exist.

    When created, the storage definition name is the destination folder name,
    and the backup is encrypted with a key stored in the destination's
    configuration, protected by a password the user is asked for. If is_keyring
    is True, the key is stored in the OS keyring instead. If is_unprotected_key
    is True, the key is stored without password protection. If is_no_encryption
    is True, the backup is not encrypted. If is_prompt is True, the user is
    instead asked for the name and encryption choices, where the key is stored
    in the OS keyring.

    When created, the backup history is kept only in the destination, unless
    is_history_in_home is True, where the user's home directory has the primary
    backup history and the destination has a copy.

    The returned password is the one the user entered when the key was created
    without is_prompt, so the caller can use the key without asking again.
    Otherwise, it is None. The returned key location is where the key was
    stored when created without is_prompt, for log_key_export_suggestion.
    Otherwise, it is None.
    """
    if is_prompt and (is_unprotected_key or is_keyring):
        raise InvalidCommandLineArgument(
            f"The --prompt option cannot be used with --unprotected-key or --keyring."
        )
    if is_no_encryption and (is_prompt or is_unprotected_key or is_keyring):
        raise InvalidCommandLineArgument(
            f"The --no-encryption option cannot be used with --prompt, "
            f"--unprotected-key or --keyring."
        )
    storage_location_path = convert_to_pathlib_path(storage_location_path)
    if storage_location_path is None or storage_location_path.is_file():
        raise InvalidCommandLineArgument(
            "The backup storage location must be a directory and not an existing file."
        )
    # A relative location is made absolute using the current working directory.
    storage_location_path = Path(os.path.abspath(storage_location_path))

    storage_atbu_cfg, storage_def_name, storage_def = get_local_filesystem_backup_info(
        storage_location_path=storage_location_path,
        create_if_not_exist=True,
        prompt_to_create=False,
    )
    print(f"Storage location: {str(storage_location_path)}")
    print(f"Storage definition: {str(storage_atbu_cfg.path)}")
    if storage_def is not None:
        setup_options = [
            option_name
            for option_name, is_set in [
                ("--name", default_storage_def_name is not None),
                ("--prompt", is_prompt),
                ("--unprotected-key", is_unprotected_key),
                ("--keyring", is_keyring),
                ("--history-in-home", is_history_in_home),
                ("--no-encryption", is_no_encryption),
            ]
            if is_set
        ]
        if setup_options:
            logging.warning(
                f"WARNING: Ignoring {', '.join(setup_options)} because '{storage_def_name}' "
                f"already exists. Setup options only apply when creating a new destination."
            )
        return storage_atbu_cfg, storage_def_name, storage_def, None, None

    if not default_storage_def_name:
        default_storage_def_name = os.path.split(storage_location_path)[1]
    default_storage_def_name = default_storage_def_name.lower()

    if not is_prompt:
        return create_local_filesystem_storage_def(
            storage_atbu_cfg=storage_atbu_cfg,
            storage_location_path=storage_location_path,
            storage_def_name=default_storage_def_name,
            is_unprotected_key=is_unprotected_key,
            is_keyring=is_keyring,
            is_history_in_home=is_history_in_home,
            is_no_encryption=is_no_encryption,
        )

    print(
        f"Backup destinations require a storage definition which retains information about the"
    )
    print(
        f"storage location, including how to access it and whether it's cloud or filesystem-based."
    )
    print(
        f"Enter a user-friendly name for this backup destination's storage definition."
    )
    print(f"Any name you enter will be converted to all lower case.")
    print(
        f"If you press ENTER without entering anything, '{default_storage_def_name}' will be used."
    )
    while True:
        storage_def_name = input("Enter a name (letters, numbers, - and _): ")
        if len(storage_def_name) == 0:
            print(f"Using '{default_storage_def_name}'.")
            storage_def_name = default_storage_def_name
        storage_def_name = storage_def_name.lower()
        # A key, if created, is stored in the OS keyring, so an existing entry
        # with the name is checked now rather than overwritten later.
        name_problem = get_new_storage_def_name_problem(
            storage_location_path=storage_location_path,
            storage_def_name=storage_def_name,
            is_history_in_home=is_history_in_home,
            is_keyring=True,
        )
        if name_problem is not None:
            print(f"{name_problem} Try another name.")
            continue
        print(f"Using the name '{storage_def_name}'...")
        break
    print(f"Creating backup storage definition...")
    storage_def_name, storage_def = storage_atbu_cfg.create_filesystem_storage_def(
        storage_location_path=storage_location_path,
        unique_storage_def_name=storage_def_name,
    )
    print(f"Created storage definition {storage_def_name} for {storage_location_path}")
    if not is_history_in_home:
        set_backup_history_in_destination(storage_atbu_cfg=storage_atbu_cfg)

    desc_cred = setup_backup_encryption_wizard(
        storage_atbu_cfg=storage_atbu_cfg,
        storage_def_name=storage_def_name,
    )
    if desc_cred is not None:
        cred_set = StorageDefCredentialSet(
            storage_def_name=storage_def_name,
            storage_def_dict=storage_def,
        )
        cred_set.append(
            desc_cred=desc_cred,
            affected_config_path_parts=CRED_SECRET_KIND_ENCRYPTION.split("-"),
        )
        print(f"Storing...")
        cred_set.protect()
        cred_set.save()
        print(f"Your key is stored.")

    print(f"Saving {storage_atbu_cfg.path}")
    storage_atbu_cfg.save_config_file()
    print(f"{storage_atbu_cfg.path} has been saved.")

    return storage_atbu_cfg, storage_def_name, storage_def, None, None


def get_new_storage_def_name_problem(
    storage_location_path: Path,
    storage_def_name: str,
    is_history_in_home: bool,
    is_keyring: bool = False,
) -> str:
    """Return why storage_def_name cannot be used for a new local destination
    at storage_location_path, or None if it can be used. The name cannot be
    used if anything keyed by it already exists (a storage definition, a
    backup history file, or, if is_keyring is True, a keyring entry), so a new
    destination never takes on the state of another destination.
    """
    if not is_storage_def_name_ok(storage_def_name=storage_def_name):
        return (
            f"The name '{storage_def_name}' cannot be used as a storage definition "
            f"name (letters, numbers, - and _)."
        )
    if AtbuConfig.is_user_storage_def_exists(storage_def_name=storage_def_name):
        return f"A storage definition named '{storage_def_name}' already exists."
    history_file_name = f"{storage_def_name}{BACKUP_INFO_EXTENSION}"
    history_paths = [
        get_config_dir_layout(storage_location_path).backup_info_dir / history_file_name
    ]
    if is_history_in_home:
        # Not get_default_backup_info_dir(), which creates the directory.
        history_paths.append(
            AtbuConfig.get_user_config_dir_layout().backup_info_dir / history_file_name
        )
    for history_path in history_paths:
        if history_path.exists():
            return (
                f"Backup history for '{storage_def_name}' already exists, possibly "
                f"from another destination with the same name: {history_path}"
            )
    if is_keyring:
        # The keyring entry is named after the storage definition. An existing
        # entry may hold the key of another destination with the same name, so
        # it is never overwritten.
        try:
            CredentialStore().provider.get_cred_bytes(
                config_name=storage_def_name,
                credential_name=CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION,
            )
            return (
                f"The OS keyring already has a backup encryption key for "
                f"'{storage_def_name}', possibly for another destination with the "
                f"same name."
            )
        except CredentialNotFoundError:
            pass
    return None


def set_backup_history_in_destination(storage_atbu_cfg: AtbuConfig):
    """Keep the backup history (backup information) only in the destination's
    configuration directory (i.e., "{CONFIG_DIR}/history", or
    "{CONFIG_DIR}/atbu-backup-info" in an older .atbu folder) rather than the
    user's home directory being the primary location.
    """
    storage_atbu_cfg.get_general_section()[
        CONFIG_VALUE_NAME_BACKUP_INFO_DIR_NO_DEFAULTS
    ] = True
    layout = storage_atbu_cfg.get_filesystem_storage_def_config_dir_layout()
    storage_atbu_cfg.set_config_backup_info_dirs(
        bid_list=[f"{REPLACEMENT_FIELD_CONFIG_DIR}/{layout.backup_info_subdir}"]
    )
    print(f"The backup history is kept in the destination.")


def create_local_filesystem_storage_def(
    storage_atbu_cfg: AtbuConfig,
    storage_location_path: Path,
    storage_def_name: str,
    is_unprotected_key: bool,
    is_keyring: bool = False,
    is_history_in_home: bool = False,
    is_no_encryption: bool = False,
) -> tuple[AtbuConfig, str, dict, CredentialByteArray, str]:
    """Create a local filesystem storage definition without asking the user
    questions other than a password for the backup encryption key. The key is
    stored in the destination's configuration, or in the OS keyring if
    is_keyring is True. If is_no_encryption is True, the backup is not
    encrypted and there is no key. The backup history is kept in the
    destination unless is_history_in_home is True. The password is returned, or
    None if is_unprotected_key or is_no_encryption is True. The key location is
    also returned, or None if is_no_encryption is True.
    """
    name_problem = get_new_storage_def_name_problem(
        storage_location_path=storage_location_path,
        storage_def_name=storage_def_name,
        is_history_in_home=is_history_in_home,
        is_keyring=is_keyring,
    )
    if name_problem is not None:
        raise InvalidCommandLineArgument(f"{name_problem} Use --name to choose another name.")
    key_location = "the OS keyring" if is_keyring else "the destination"
    print(f"Creating backup storage definition '{storage_def_name}'...")
    storage_def_name, storage_def = storage_atbu_cfg.create_filesystem_storage_def(
        storage_location_path=storage_location_path,
        unique_storage_def_name=storage_def_name,
    )
    print(f"Created storage definition {storage_def_name} for {storage_location_path}")
    if not is_history_in_home:
        set_backup_history_in_destination(storage_atbu_cfg=storage_atbu_cfg)

    if is_no_encryption:
        print(f"Saving {storage_atbu_cfg.path}")
        storage_atbu_cfg.save_config_file()
        print(f"{storage_atbu_cfg.path} has been saved.")
        logging.warning(
            f"WARNING: The backup is not encrypted. Anyone who can read the "
            f"destination can read the backed up files."
        )
        return storage_atbu_cfg, storage_def_name, storage_def, None, None

    password = None
    if not is_unprotected_key:
        print(
            f"The backup will be encrypted. Its encryption key is stored in "
            f"{key_location}, protected by a password you will need for each backup "
            f"and restore."
        )
        password = prompt_for_password_with_yubikey_opt(
            prompt="Enter a password for this backup:",
            prompt_again="Enter a password for this backup again:",
        )
    # The credential gets its own copy of the password because protect() clears
    # it, while the password is returned for the caller's use.
    desc_cred = create_backup_encryption_credential(
        storage_def_name=storage_def_name,
        password=CredentialByteArray(password) if password is not None else None,
    )
    cred_set = StorageDefCredentialSet(
        storage_def_name=storage_def_name,
        storage_def_dict=storage_def,
    )
    cred_set.append(
        desc_cred=desc_cred,
        affected_config_path_parts=CRED_SECRET_KIND_ENCRYPTION.split("-"),
    )
    cred_set.protect()
    if is_keyring:
        cred_set.save()
    else:
        cred_set.save_to_config()

    print(f"Saving {storage_atbu_cfg.path}")
    storage_atbu_cfg.save_config_file()
    print(f"{storage_atbu_cfg.path} has been saved.")
    if is_unprotected_key and is_keyring:
        logging.warning(
            f"WARNING: The backup encryption key is stored without password "
            f"protection in the OS keyring. Programs and people with access to "
            f"your user account may be able to use it to decrypt the backup."
        )
    elif is_unprotected_key:
        logging.warning(
            f"WARNING: The backup encryption key is stored without password "
            f"protection in {storage_atbu_cfg.path}. Anyone who can read that file "
            f"can decrypt the backup."
        )
    if is_keyring:
        key_location = (
            f"OS keyring: service '{storage_def_name}', "
            f"username "
            f"'{get_keyring_username(storage_def_name, CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION)}'"
        )
    else:
        key_location = str(storage_atbu_cfg.path.parent)

    return storage_atbu_cfg, storage_def_name, storage_def, password, key_location


def log_key_export_suggestion(storage_location_path: Path, key_location: str):
    # Logged rather than printed so it stays in order with the backup's output.
    # The location and command are on their own lines so long paths do not
    # disturb the text around them.
    logging.info(f"")
    logging.info(f"*****************")
    logging.info(f"*** IMPORTANT ***")
    logging.info(f"*****************")
    logging.info(f"You just created a new encrypted backup destination.")
    logging.info(f"Its encryption key is stored in the following location:")
    logging.info(f"    {key_location}")
    logging.info(f"Without the key, the backup cannot be restored. Consider exporting")
    logging.info(f"a copy of the key to offline storage, such as removable media,")
    logging.info(f"in case you need it for recovery:")
    logging.info(f"    {ATBU_PROGRAM_NAME} creds export {storage_location_path} <file>.json")


def establish_storage_path_location():
    while True:
        print(
            f"Enter an absolute path to directory to act as the storage location for the backup."
        )
        print(f"The directory should either be non-existent or empty.")
        storage_location_path = input(f"Enter storage location path:")
        if (
            os.path.exists(storage_location_path)
            and len(os.listdir(storage_location_path)) != 0
        ):
            print(
                f"The specified storage location path exists and is not empty, try again."
            )
            continue
        return storage_location_path


def handle_new_local_filesystem_storage_def(
    default_storage_def_name: str,
    storage_location: str,
    is_prompt: bool = False,
    is_unprotected_key: bool = False,
    is_keyring: bool = False,
    is_history_in_home: bool = False,
    is_no_encryption: bool = False,
) -> tuple[AtbuConfig, str, dict, CredentialByteArray, str]:

    if not storage_location:
        storage_location = establish_storage_path_location()
    #
    # Local filesystem storage:
    #
    (
        atbu_cfg_to_use,
        storage_def_name,
        storage_def,
        password,
        key_location,
    ) = get_local_filesystem_backup_with_wizard(
        storage_location_path=storage_location,
        default_storage_def_name=default_storage_def_name,
        is_prompt=is_prompt,
        is_unprotected_key=is_unprotected_key,
        is_keyring=is_keyring,
        is_history_in_home=is_history_in_home,
        is_no_encryption=is_no_encryption,
    )

    return atbu_cfg_to_use, storage_def_name, storage_def, password, key_location


def handle_backup(args):
    is_dryrun  = args.dryrun
    dryrun_str = "(dry run) " if is_dryrun else ""
    if is_dryrun:
        logging.info(f"*** Dry run, backup will *not* actually be performed.")

    backup_type = None
    sneaky_corruption_detection: bool = args.detect_bitrot
    if args.full:
        backup_type = ATBU_BACKUP_TYPE_FULL
    elif args.incremental:
        backup_type = ATBU_BACKUP_TYPE_INCREMENTAL
    elif args.incremental_plus:
        backup_type = ATBU_BACKUP_TYPE_INCREMENTAL_PLUS
    elif args.incremental_hybrid:
        backup_type = ATBU_BACKUP_TYPE_INCREMENTAL_HYBRID
    else:
        raise ValueError(f"Could not derive backup type.")

    deduplication_option = None
    if args.dedup is not None:
        if backup_type not in ATBU_BACKUP_TYPE_ALL_PLUS:
            raise InvalidCommandLineArgument(
                f"The --dedup option can only be specified with "
                f"--{ATBU_BACKUP_TYPE_INCREMENTAL_PLUS} or "
                f"--{ATBU_BACKUP_TYPE_INCREMENTAL_HYBRID}"
            )
        deduplication_option = args.dedup[0]

    if backup_type == ATBU_BACKUP_TYPE_INCREMENTAL_HYBRID and deduplication_option is None:
        # Hybrid is only useful with deduplication, so it is the default.
        deduplication_option = ATBU_BACKUP_DEDUPLICATION_TYPE_DIGEST

    source_locations: list[str] = args.source_dirs
    dest_location: str = args.dest_storage_specifier
    exclude_patterns: list[str] = args.exclude

    logging.debug(f"Backup type: {backup_type}")
    logging.debug(f"Source locations: {source_locations}")
    logging.debug(f"Dest location: {dest_location}")
    logging.debug(f"Exclude patterns: {exclude_patterns}")
    logging.debug(f"sneaky_corruption_detection: {sneaky_corruption_detection}")

    #
    # The config to use is the one relating to the backup destination.
    # If it's a filesystem local disk then atbu_cfg_to_use is usually
    # the config file found in that disk's config folder, otherwise
    # it's a storage config in the user's default config directory.
    #
    atbu_cfg_to_use: AtbuConfig = None
    # The password entered when a new local destination is created, if any.
    new_storage_def_password = None
    # Where the key of a new local destination is stored, if any.
    new_storage_def_key_location = None

    storage_def_name = parse_storage_def_specifier(storage_location=dest_location)
    if storage_def_name:
        #
        # A "storage:<storage_def_name>" was specified.
        # The storage_def_name may or may not exist,
        # and if it exists, may be either cloud/local.
        #
        atbu_cfg_to_use, _, storage_def_dict = AtbuConfig.access_cloud_storage_config(
            storage_def_name=storage_def_name,
            must_exist=False,
            create_if_not_exist=False,
        )
        if not atbu_cfg_to_use or not storage_def_dict:
            # Does not exist yet.
            raise StorageDefinitionNotFoundError(
                f"The storage definition '{storage_def_name}' was not found. "
                f"You can create a storage definition using '{ATBU_PROGRAM_NAME} "
                f"creds {CREDS_SUBCMD_CREATE_STORAGE_DEF}...'."
            )
    else:
        #
        # Local filesystem storage:
        #
        (
            atbu_cfg_to_use,
            storage_def_name,
            _,
            new_storage_def_password,
            new_storage_def_key_location,
        ) = handle_new_local_filesystem_storage_def(
            default_storage_def_name=args.name,
            storage_location=dest_location,
            is_prompt=args.prompt,
            is_unprotected_key=args.unprotected_key,
            is_keyring=args.keyring,
            is_history_in_home=args.history_in_home,
            is_no_encryption=args.no_encryption,
        )

    backup_process_lock = atbu_cfg_to_use.access_process_lock()
    try:
        with backup_process_lock:

            backup_info_dirs = [str(bid) for bid in atbu_cfg_to_use.get_backup_info_dirs()]

            storage_def_dict = atbu_cfg_to_use.get_storage_def_with_resolved_secrets_deep_copy(
                storage_def_name=storage_def_name,
                password=new_storage_def_password,
            )
            if new_storage_def_password is not None:
                new_storage_def_password.zero_array()
                new_storage_def_password = None

            storage_def = StorageDefinition.storage_def_from_dict(
                storage_def_name=storage_def_name, storage_def_dict=storage_def_dict
            )

            logging.info(f"Backup location(s)...")
            for idx, source_location in enumerate(source_locations):
                idx_str = f"  Source location #{idx} "
                logging.info(f"{idx_str:.<35} {source_location}")

            logging.info(f"Searching for files...")
            file_info_list = get_local_file_information(
                src_dirs_wc=source_locations, exclude_patterns=exclude_patterns
            )
            if len(file_info_list) == 0:
                logging.info(f"No files found, nothing to backup.")
                return

            file_info_list.sort(key=lambda fi: fi.nc_path)

            compression_settings = atbu_cfg_to_use.get_compression_settings_deep_copy(
                storage_def_name=storage_def_name,
            )
            if args.compression is not None:
                compression_settings[CONFIG_VALUE_NAME_COMPRESSION_LEVEL] = args.compression

            logging.info(f"Backup destination: {dest_location}")
            with Backup(
                backup_type=backup_type,
                deduplication_option=deduplication_option,
                compression_settings=compression_settings,
                sneaky_corruption_detection=sneaky_corruption_detection,
                primary_backup_info_dir=backup_info_dirs[0],
                secondary_backup_info_dirs=backup_info_dirs[1:],
                source_file_info_list=file_info_list,
                storage_def=storage_def,
                is_dryrun=is_dryrun,
            ) as backup:
                backup.backup_files()

            if backup.is_completely_successful():
                logging.info(f"{dryrun_str}Success, no errors detected.")
                if is_dryrun:
                    # Never return 0 for pseudo dry run backups.
                    # Return a non-zero success code to be interpreted by caller as needed.
                    exit_code = ATBU_BACKUP_DRYRUN_SUCCESS_EXIT_CODE
                else:
                    exit_code = 0
            else:
                logging.info(
                    f"{dryrun_str}Some errors were detected. "
                    f"See prior messages and/or logs for details."
                )
                exit_code = 1
            if new_storage_def_key_location is not None and not args.no_hints:
                # The last output, so it is not missed.
                log_key_export_suggestion(
                    storage_location_path=atbu_cfg_to_use.get_filesystem_storage_def_root_dir(),
                    key_location=new_storage_def_key_location,
                )
            return exit_code
    except LockError as ex:
        logging.debug(exc_to_string(ex=ex))
        raise BackupAlreadyInUseError(
            f"The backup '{ex.cause}' is already in use. "
            f"Wait for the current operation to complete and try again later. "
            f"Use --loglevel DEBUG for more information."
        ).with_traceback(ex.__traceback__) from ex
