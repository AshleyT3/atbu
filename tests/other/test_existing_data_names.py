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
r"""Names that existing backups depend on: they are written to disk, the OS
keyring or backup storage. A renamed product must still find them, so each
one is pinned to its literal value here. A new name can be added for new
items, but code must keep reading these. A new name joins this list once
it is written.
"""

import pytest

from oakchet_backup.backup import (
    backup_constants,
    cloud_setup_aws,
    cloud_setup_azure,
    cloud_setup_existing,
    cloud_setup_gcs,
    constants,
)


@pytest.mark.parametrize(
    "module, name, value",
    [
        # Configuration directory and files, in <HOME> and at destinations.
        (constants, "ATBU_DEFAULT_CONFIG_DIR_NAME", ".atbu"),
        (constants, "ATBU_USER_DEFAULT_CONFIG_FILE_NAME", "atbu-config.json"),
        (constants, "ATBU_STGDEF_CONFIG_FILE_NAME_PREFIX", "atbu-stgdef--"),
        (constants, "ATBU_DEFAULT_BACKUP_INFO_SUBDIR", "atbu-backup-info"),
        (constants, "ATBU_CONFIG_NAME", "ATBU Configuration"),
        # OS keyring usernames (the service name is the storage definition name).
        (constants, "CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION", "ATBU-backup-enc-key"),
        (constants, "CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD", "ATBU-storage-password"),
        # Backup files in storage.
        (constants, "ATBU_FILE_BACKUP_EXTENSION", ".atbak"),
        (constants, "ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED", ".atbake"),
        # Backup history.
        (backup_constants, "BACKUP_INFO_EXTENSION", ".atbuinf"),
        (backup_constants, "BACKUP_INFO_TEMP_EXTENSION", ".atbuinf.tmp"),
        (backup_constants, "BACKUP_INFO_STORAGE_PREFIX", "zz-backup-info"),
        (backup_constants, "BACKUP_DATABASE_DEFAULT_NAME", "ATBU Backup Information"),
        # Persistent file information next to users' files.
        (constants, "ATBU_PERSISTENT_INFO_EXTENSION", ".atbu"),
        (constants, "ATBU_PERSISTENT_INFO_DB_EXTENSION", ".atbudb"),
        (
            constants,
            "ATBU_DEFAULT_PERSISTENT_DB_FILENAME",
            "c4198ead-0b50-4f0e-b52b-685b64e7b9f0.atbudb",
        ),
        # Credential files made by 'cloud script', and a user's environment.
        (cloud_setup_existing, "ATBU_CREDENTIAL_VERSION_NAME", "atbu_credential_version"),
        (constants, "ENV_GCS_OAUTH_CLIENT_FILE", "ATBU_GCS_OAUTH_CLIENT_FILE"),
        # Cloud resources made by 'cloud setup' are found by these names.
        (cloud_setup_aws, "AWS_NAME_PREFIX", "atbu"),
        (cloud_setup_gcs, "GCS_NAME_PREFIX", "atbu"),
        (cloud_setup_azure, "AZURE_DEFAULT_RESOURCE_GROUP_NAME", "rg-atbu-backups"),
        (cloud_setup_azure, "AZURE_STORAGE_ACCOUNT_NAME_PREFIX", "atbu"),
        # Names written since the rename to OakChet Backup.
        (constants, "CONFIG_NAME_CURRENT", "OakChet Backup Configuration"),
        (
            cloud_setup_existing,
            "CREDENTIAL_VERSION_NAME_CURRENT",
            "oakchet_backup_credential_version",
        ),
        (
            constants,
            "ENV_GCS_OAUTH_CLIENT_FILE_CURRENT",
            "OAKCHET_BACKUP_GCS_OAUTH_CLIENT_FILE",
        ),
        (
            constants,
            "CONFIG_KEYRING_USERNAME_BACKUP_ENCRYPTION_CURRENT",
            "OakChet-Backup-enc-key",
        ),
        (
            constants,
            "CONFIG_KEYRING_USERNAME_STORAGE_PASSWORD_CURRENT",
            "OakChet-Backup-storage-password",
        ),
        (constants, "CONFIG_DIR_PARTS_CURRENT", (".oakchet", "backup")),
        (constants, "USER_DEFAULT_CONFIG_FILE_NAME_CURRENT", "config.json"),
        (constants, "STGDEF_CONFIG_FILE_NAME_PREFIX_CURRENT", "stgdef--"),
        (constants, "BACKUP_INFO_SUBDIR_CURRENT", "history"),
        (cloud_setup_aws, "AWS_NAME_PREFIX_CURRENT", "oakchet"),
        (cloud_setup_gcs, "GCS_NAME_PREFIX_CURRENT", "oakchet"),
        (cloud_setup_azure, "AZURE_DEFAULT_RESOURCE_GROUP_NAME_CURRENT", "rg-oakchet-backups"),
        (cloud_setup_azure, "AZURE_STORAGE_ACCOUNT_NAME_PREFIX_CURRENT", "oakchet"),
        (cloud_setup_azure, "AZURE_POLICY_ID_PREFIX_CURRENT", "oakchet"),
    ],
)
def test_existing_data_name_is_unchanged(module, name, value):
    assert getattr(module, name) == value
