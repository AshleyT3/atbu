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
r"""'atbu cloud guide <provider>': the portal steps match what
'atbu cloud create' makes, and end with 'atbu cloud add'.
"""

import json
import re

import pytest

from oakchet_backup.backup import cloud_setup, creds_cmdline
from oakchet_backup.backup.cloud_guide import BUCKET_PLACEHOLDER, guide_lines
from oakchet_backup.backup.cloud_setup_aws import user_policy_document
from oakchet_backup.backup.cloud_setup_azure import AZURE_SAS_POLICY_PERMISSIONS
from oakchet_backup.backup.cloud_setup_gcs import GCS_SERVICE_ACCOUNT_ROLES
from oakchet_backup.backup.command_line import create_argparse
from oakchet_backup.backup.constants import (
    CLOUD_PROVIDER_AWS,
    CLOUD_PROVIDER_AZURE,
    CLOUD_PROVIDER_GCS,
    CLOUD_PROVIDERS,
)

# Test data only.
_BUCKET = "atbu-test-bucket-01"


@pytest.mark.parametrize("provider", CLOUD_PROVIDERS)
def test_guide_names_the_product_not_atbu(provider):
    text = "\n".join(guide_lines(provider, "test-bucket-01"))
    assert "OakChet Backup" in text
    assert re.search(r"\batbu\b", text) is None


def _policy_in(lines: list[str]) -> dict:
    start = lines.index("{")
    end = lines.index("}", start)
    return json.loads("\n".join(lines[start : end + 1]))


def test_aws_policy_is_the_one_setup_creates():
    lines = guide_lines(CLOUD_PROVIDER_AWS, _BUCKET)

    assert _policy_in(lines) == json.loads(user_policy_document(_BUCKET))
    assert f"Name it oakchet-{_BUCKET}." in "\n".join(lines)
    assert BUCKET_PLACEHOLDER not in "\n".join(lines)


def test_aws_policy_without_bucket_says_to_replace_the_placeholder():
    lines = guide_lines(CLOUD_PROVIDER_AWS)

    assert _policy_in(lines) == json.loads(user_policy_document(BUCKET_PLACEHOLDER))
    assert f"Replace {BUCKET_PLACEHOLDER} (twice)" in "\n".join(lines)


def test_azure_policy_permissions_are_the_ones_atbu_creates():
    text = "\n".join(guide_lines(CLOUD_PROVIDER_AZURE))

    names = {"r": "Read", "c": "Create", "l": "List"}
    assert set(AZURE_SAS_POLICY_PERMISSIONS) == set(names)
    assert "Read,\n   Create and List only" in text
    assert '"Blob SAS URL"' in text


def test_google_roles_are_the_ones_atbu_grants():
    text = " ".join(line.strip() for line in guide_lines(CLOUD_PROVIDER_GCS))

    for role in GCS_SERVICE_ACCOUNT_ROLES:
        # roles/storage.objectCreator is shown in the console as "Storage Object Creator".
        words = re.sub(r"([A-Z])", r" \1", role.removeprefix("roles/").replace(".", " "))
        assert f'"{words.title()}"' in text


@pytest.mark.parametrize("provider", CLOUD_PROVIDERS)
def test_guide_starts_with_the_fast_path_then_the_other_ways(provider):
    lines = guide_lines(provider)

    create = lines.index(f"   oakchet-backup cloud create <name> --provider {provider}")
    script = lines.index(f"        oakchet-backup cloud script <name> --provider {provider}")
    by_hand = lines.index("   - or by hand in the portal, as below.")
    assert lines[0].startswith("Fast path:")
    first_step = next(i for i, line in enumerate(lines) if line.startswith("1. "))
    assert create < script < by_hand < first_step


@pytest.mark.parametrize(
    "provider,add_command",
    [
        (CLOUD_PROVIDER_AWS, "oakchet-backup cloud add <name> --file <the .csv file>"),
        (CLOUD_PROVIDER_AZURE, "oakchet-backup cloud add <name> --provider azure"),
        (CLOUD_PROVIDER_GCS, "oakchet-backup cloud add <name> --file <the .json key file>"),
    ],
)
def test_guide_ends_with_cloud_add_then_set_credential(provider, add_command):
    lines = guide_lines(provider)

    assert f"5. {add_command}" in lines
    assert lines[-1] == "   oakchet-backup cloud set-credential <name>"
    # A link is followed by how to get there without it.
    assert "(Search the " in "\n".join(lines)
    # Fits a terminal.
    assert max(len(line) for line in lines) <= 80


def test_command_prints_the_guide_without_a_name(monkeypatch, capsys):
    def _new_name_check(storage_def_name):
        pytest.fail("The guide needs no destination name.")

    monkeypatch.setattr(creds_cmdline, "check_new_storage_def_name", _new_name_check)
    args = create_argparse().parse_args(["cloud", "guide", "aws", "--bucket", _BUCKET])

    assert cloud_setup.handle_cloud(args) == 0

    assert capsys.readouterr().out.splitlines() == guide_lines(CLOUD_PROVIDER_AWS, _BUCKET)


def test_command_accepts_only_known_providers(capsys):
    for provider in CLOUD_PROVIDERS:
        create_argparse().parse_args(["cloud", "guide", provider])
    with pytest.raises(SystemExit):
        create_argparse().parse_args(["cloud", "guide", "test-provider"])


def test_first_page_points_to_the_guide(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "3")

    cloud_setup.prompt_for_setup_way("test-backup-01")

    assert "oakchet-backup cloud guide <provider>" in capsys.readouterr().out
