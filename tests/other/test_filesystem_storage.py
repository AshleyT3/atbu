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
r"""Filesystem storage interface tests.
"""

from pathlib import Path

import pytest

from oakchet_backup.backup.constants import (
    ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED,
    CONFIG_INTERFACE_TYPE_FILESYSTEM,
    CONFIG_VALUE_NAME_CONTAINER,
    CONFIG_VALUE_NAME_PROVIDER,
)
from oakchet_backup.backup.storage_interface.filesystem import (
    FileSystemStorageInterface,
    get_filesystem_storage_path,
)

OBJECT_NAME = f"0123456789abcdef{ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED}"
TEST_DATA = b"test data"


def create_interface(storage_dir: Path) -> FileSystemStorageInterface:
    return FileSystemStorageInterface(
        storage_def={
            CONFIG_VALUE_NAME_PROVIDER: CONFIG_INTERFACE_TYPE_FILESYSTEM,
            CONFIG_VALUE_NAME_CONTAINER: str(storage_dir),
        }
    )


def test_upload_object_exists_only_when_complete(tmp_path: Path):
    interface = create_interface(tmp_path)
    container = interface.get_container(container_name=str(tmp_path))
    object_path = get_filesystem_storage_path(root=tmp_path, object_name=OBJECT_NAME)
    exists_during_upload = []

    def stream():
        yield TEST_DATA
        exists_during_upload.append(object_path.exists())
        yield TEST_DATA

    interface.upload_stream_to_object(
        container=container,
        object_name=OBJECT_NAME,
        stream=stream(),
        source_path="test-source",
    )
    assert exists_during_upload == [False]
    assert object_path.read_bytes() == TEST_DATA + TEST_DATA
    assert list(object_path.parent.iterdir()) == [object_path]


def test_upload_failure_leaves_no_file(tmp_path: Path):
    interface = create_interface(tmp_path)
    container = interface.get_container(container_name=str(tmp_path))
    object_path = get_filesystem_storage_path(root=tmp_path, object_name=OBJECT_NAME)

    def stream():
        yield TEST_DATA
        raise OSError("Test read failure.")

    with pytest.raises(OSError):
        interface.upload_stream_to_object(
            container=container,
            object_name=OBJECT_NAME,
            stream=stream(),
            source_path="test-source",
        )
    assert list(object_path.parent.iterdir()) == []


def test_delete_incomplete_objects(tmp_path: Path):
    interface = create_interface(tmp_path)
    container = interface.get_container(container_name=str(tmp_path))
    interface.upload_stream_to_object(
        container=container,
        object_name=OBJECT_NAME,
        stream=iter([TEST_DATA]),
        source_path="test-source",
    )
    object_path = get_filesystem_storage_path(root=tmp_path, object_name=OBJECT_NAME)
    # As left by an upload that was interrupted, such as by Ctrl+C.
    incomplete_name = f"fedcba9876543210{ATBU_FILE_BACKUP_EXTENSION_ENCRYPTED}"
    incomplete_path = get_filesystem_storage_path(
        root=tmp_path, object_name=incomplete_name
    )
    incomplete_path = incomplete_path.with_name(incomplete_path.name + ".partial")
    incomplete_path.parent.mkdir(parents=True)
    incomplete_path.write_bytes(TEST_DATA)

    # Incomplete files are not objects.
    names = [o.name for o in container.list_objects(prefix="fedcba")]
    assert names == []

    assert interface.delete_incomplete_objects(container_name=str(tmp_path)) == 1
    assert not incomplete_path.exists()
    assert object_path.read_bytes() == TEST_DATA
    assert interface.delete_incomplete_objects(container_name=str(tmp_path)) == 0
