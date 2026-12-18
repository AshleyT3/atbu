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
r"""The backup file preamble is parsed whatever its number of fields, and the
path, always last, can contain commas.
"""

import struct

from oakchet_backup.backup.constants import BACKUP_COMPRESSION_NONE
from oakchet_backup.backup.backup_core import parse_backup_file_preamble


def _make_preamble(preamble_string: str) -> bytes:
    preamble_string_encoded = preamble_string.encode()
    # Padding as if more file data follows the preamble.
    return struct.pack(
        f"<H{len(preamble_string_encoded)}s",
        len(preamble_string_encoded),
        preamble_string_encoded,
    ) + bytes(32)


# Test data only.
_PATH_WITH_COMMAS = "test-dir/test,file,name.txt"


def test_preamble_current_fields():
    preamble_dict, _ = parse_backup_file_preamble(
        _make_preamble(
            "v=1,z=gz,sha256=00ff,size=9,modified=1.5,accessed=2.5,"
            f"path={_PATH_WITH_COMMAS}"
        )
    )
    assert preamble_dict == {
        "v": "1",
        "z": "gz",
        "sha256": "00ff",
        "size": "9",
        "modified": "1.5",
        "accessed": "2.5",
        "path": _PATH_WITH_COMMAS,
    }


def test_preamble_without_compression_field():
    preamble_dict, _ = parse_backup_file_preamble(
        _make_preamble(
            "v=1,sha256=00ff,size=9,modified=1.5,accessed=2.5,"
            f"path={_PATH_WITH_COMMAS}"
        )
    )
    assert preamble_dict["z"] == BACKUP_COMPRESSION_NONE
    assert preamble_dict["path"] == _PATH_WITH_COMMAS


def test_preamble_with_added_field():
    preamble_dict, _ = parse_backup_file_preamble(
        _make_preamble(
            "v=1,z=gz,sha256=00ff,size=9,modified=1.5,accessed=2.5,b=3,"
            f"path={_PATH_WITH_COMMAS}"
        )
    )
    assert preamble_dict["b"] == "3"
    assert preamble_dict["path"] == _PATH_WITH_COMMAS
    assert preamble_dict["accessed"] == "2.5"
