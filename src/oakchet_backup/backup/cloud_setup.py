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
r"""'atbu cloud setup': a wizard that signs the user in to a cloud provider,
creates (or picks existing) cloud storage, creates a credential limited to
that storage, and saves a storage definition using it.

This module is the provider-independent part (the prompts and the flow). Each
provider (e.g., cloud_setup_azure.py) supplies the questions, the plan, and
the cloud calls through the CloudSetupProvider interface.

Design principle: atbu never deletes or overwrites anything in a backup
destination. Setup only creates resources, or uses existing ones as they are.
"""

import logging
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from atbu.common.util_helpers import prompt_YN
from atbu.mp_pipeline.mp_global import switch_to_non_queued_logging

from atbu.common.exception import InvalidCommandLineArgument
from .constants import *

# Something new in the cloud (e.g., a service account, a role grant, or a key)
# can take a minute or two to take effect across the provider.
CLOUD_PROPAGATION_TIMEOUT_SECONDS = 180
CLOUD_PROPAGATION_RETRY_SECONDS = 2
# While waiting, a line is printed at most this often so the user sees setup
# is still working.
CLOUD_PROPAGATION_MESSAGE_SECONDS = 5


class PropagationWaiter:
    """Waits between retries of a call that fails until something new takes
    effect in the cloud. Retries every CLOUD_PROPAGATION_RETRY_SECONDS, prints
    waiting_message at most every CLOUD_PROPAGATION_MESSAGE_SECONDS, and times
    out after CLOUD_PROPAGATION_TIMEOUT_SECONDS."""

    def __init__(self, waiting_message: str):
        self.waiting_message = waiting_message
        self.start_time = time.monotonic()
        self.last_message_time = None

    def is_timed_out(self) -> bool:
        return time.monotonic() - self.start_time > CLOUD_PROPAGATION_TIMEOUT_SECONDS

    def wait(self):
        now = time.monotonic()
        if (
            self.last_message_time is None
            or now - self.last_message_time >= CLOUD_PROPAGATION_MESSAGE_SECONDS
        ):
            elapsed_seconds = int(now - self.start_time)
            elapsed_text = f" ({elapsed_seconds} seconds)" if elapsed_seconds > 0 else ""
            print(f"{self.waiting_message}{elapsed_text}")
            self.last_message_time = now
        time.sleep(CLOUD_PROPAGATION_RETRY_SECONDS)


@dataclass
class SetupChoiceItem:
    value: str
    description: str


@dataclass
class SetupChoice:
    """One question of the wizard: pick one of the items, or (if allow_new)
    enter a name for something new.

    Attributes:
        key: The provider's name for the answer (e.g., "subscription").
        title: What is being chosen, shown to the user (e.g., "Subscription").
        items: Existing things to choose from.
        default_value: The value chosen when the user presses Enter: an item's
            value, or a new name if allow_new.
        allow_new: True if the user may enter a new name.
        new_name_hint: Describes valid new names, shown with the prompt.
        validate_new: Returns an error message for an invalid new name, else
            None.
    """

    key: str
    title: str
    items: list[SetupChoiceItem] = field(default_factory=list)
    default_value: Optional[str] = None
    allow_new: bool = False
    new_name_hint: Optional[str] = None
    validate_new: Optional[Callable[[str], Optional[str]]] = None


@dataclass
class SetupAnswer:
    value: str
    is_new: bool


@dataclass
class CloudSetupResult:
    """What the provider created, used to save the storage definition."""

    interface: str
    provider: str
    container: str
    storage_key: str
    storage_secret: str
    # Other driver values to save (e.g., a GCS project).
    other_driver_kv_pairs: dict = field(default_factory=dict)


class CloudSetupProvider:
    """A cloud provider's part of 'atbu cloud setup'."""

    @property
    def display_name(self) -> str:
        raise NotImplementedError()

    def sign_in(self) -> str:
        """Sign the user in. Returns the signed-in account's name."""
        raise NotImplementedError()

    def sign_out(self):
        """Remove the access the sign-in gave atbu, if the provider allows it.
        Called when the cloud work is done, whether setup succeeded or not,
        including when sign_in failed. Must not raise."""

    def next_choice(self) -> Optional[SetupChoice]:
        """Returns the next question, or None when all are answered."""
        raise NotImplementedError()

    def set_answer(self, choice: SetupChoice, answer: SetupAnswer):
        """Record the answer to the question last returned by next_choice."""
        raise NotImplementedError()

    def check_plan(self):
        """Raise an exception if the plan cannot work (e.g., an existing
        storage account that does not allow the credential atbu creates).
        Called after all questions are answered, before the summary."""

    def describe_plan(self) -> list[str]:
        """The steps apply() will do, shown before the user confirms. A step
        may have detail lines after its first line, separated by '\\n'."""
        raise NotImplementedError()

    def apply(self) -> CloudSetupResult:
        """Create what the plan says. Never deletes or overwrites."""
        raise NotImplementedError()


def _print_choice(choice: SetupChoice):
    print()
    print(f"{choice.title}:")
    for idx, item in enumerate(choice.items, start=1):
        default_mark = " (default)" if item.value == choice.default_value else ""
        print(f"  {idx}) {item.description}{default_mark}")
    if choice.allow_new:
        is_new_default = choice.default_value is not None and choice.default_value not in [
            i.value for i in choice.items
        ]
        default_mark = f" (default: {choice.default_value})" if is_new_default else ""
        print(f"  Or type a new name to create one{default_mark}.")
        if choice.new_name_hint:
            print(f"     {choice.new_name_hint}")


def prompt_for_choice(choice: SetupChoice) -> SetupAnswer:
    """Ask the user one question. A lone item without allow_new is chosen
    without asking."""
    if not choice.allow_new and len(choice.items) == 1:
        item = choice.items[0]
        print(f"{choice.title}: {item.description}")
        return SetupAnswer(value=item.value, is_new=False)
    if not choice.allow_new and len(choice.items) == 0:
        raise InvalidCommandLineArgument(f"No {choice.title.lower()} found to choose from.")

    item_values = [i.value for i in choice.items]
    _print_choice(choice)
    while True:
        default_text = f" [Enter={choice.default_value}]" if choice.default_value else ""
        a = input(f"Choose {choice.title.lower()}{default_text}: ").strip()
        if a == "":
            if choice.default_value is None:
                print("Please choose one.")
                continue
            a = choice.default_value
            if a in item_values:
                return SetupAnswer(value=a, is_new=False)
        elif a.isdigit():
            idx = int(a)
            if 1 <= idx <= len(choice.items):
                return SetupAnswer(value=choice.items[idx - 1].value, is_new=False)
            print(f"Invalid number: {a}")
            continue
        elif a in item_values:
            return SetupAnswer(value=a, is_new=False)

        if not choice.allow_new:
            print(f"Invalid choice: {a}")
            continue
        if choice.validate_new is not None:
            error_message = choice.validate_new(a)
            if error_message is not None:
                print(error_message)
                continue
        return SetupAnswer(value=a, is_new=True)


def _print_plan(provider: CloudSetupProvider, account_name: str, storage_def_name: str):
    print()
    print(f"Signed in to {provider.display_name} as {account_name}.")
    print(f"Setup will:")
    for item in provider.describe_plan():
        # An item's first line is the step; any further lines are its details.
        item_lines = item.split("\n")
        print(f"  - {item_lines[0]}")
        for detail_line in item_lines[1:]:
            print(f"      {detail_line}")
    print(f"  - Save the storage definition '{storage_def_name}' with that credential.")
    print(f"Nothing will be deleted or overwritten.")


def run_cloud_setup(
    provider: CloudSetupProvider,
    storage_def_name: str,
    save_storage_def_func: Callable[[str, CloudSetupResult], None],
) -> bool:
    """Run the wizard with the given provider.

    Args:
        provider: The cloud provider's part of the setup.
        storage_def_name: The new storage definition's name (already checked).
        save_storage_def_func: Saves the storage definition and its
            credentials, given storage_def_name and the CloudSetupResult.

    Returns:
        bool: True if the setup completed, False if the user declined.
    """
    print(f"Setting up the {provider.display_name} backup destination '{storage_def_name}'.")
    print()
    print(f"First, sign in to {provider.display_name}: a sign-in window will open, where you")
    print(f"choose the account to use. Your sign-in is used only during this setup, and")
    print(f"nothing is created until you confirm at the end.")
    a = input("Continue? [y/N] ").strip().lower()
    if a not in ("y", "yes"):
        print(f"Setup canceled.")
        return False

    print(f"Signing in to {provider.display_name}...")
    try:
        account_name = provider.sign_in()
        print(f"Signed in to {provider.display_name} as {account_name}.")

        while True:
            choice = provider.next_choice()
            if choice is None:
                break
            answer = prompt_for_choice(choice)
            provider.set_answer(choice, answer)

        provider.check_plan()

        _print_plan(provider, account_name, storage_def_name)
        a = prompt_YN(
            prompt_msg="",
            prompt_question="Proceed?",
            default_enter_ans="n",
        )
        if a != "y":
            print(f"Setup canceled. Nothing was created.")
            return False

        try:
            result = provider.apply()
        except KeyboardInterrupt:
            print()
            print(f"Stopped while creating. Anything already created is kept ({PRODUCT_NAME}")
            print(f"never deletes): see the plan above.")
            raise
    finally:
        # The sign-in is needed only to create the cloud resources: remove
        # atbu's access to the account as soon as that is done, whether setup
        # succeeded or not. Backups use the limited credential.
        provider.sign_out()

    save_storage_def_func(storage_def_name, result)
    logging.debug(f"Cloud setup of '{storage_def_name}' completed.")
    print_setup_success(storage_def_name)
    return True


def print_setup_success(storage_def_name: str):
    example_source = "C:\\MyData" if sys.platform == "win32" else "~/MyData"
    dest = f"storage-def:{storage_def_name}"
    print()
    print(f"*********************")
    print(f"*** SETUP SUCCESS ***")
    print(f"*********************")
    print()
    print(f"You can now back up to '{storage_def_name}'. For example:")
    print()
    print(f"    Back up (all files the first time; after that, changed files only,")
    print(f"    with deduplication):")
    print(f"        {ATBU_PROGRAM_NAME} backup {example_source} {dest} --ih")
    print()
    print(f"    To force a full backup of all files:")
    print(f"        {ATBU_PROGRAM_NAME} backup {example_source} {dest} --full")
    print()
    print(f"    Restore the last backup:")
    print(f"        {ATBU_PROGRAM_NAME} restore {dest} {example_source}-restored")
    print()
    print(f"    Verify every file of the last backup:")
    print(f"        {ATBU_PROGRAM_NAME} verify {dest} backup:last files:*")


def save_cloud_storage_def(storage_def_name: str, result: CloudSetupResult):
    """Save the storage definition created by the setup, prompting for
    encryption as 'creds create-storage-def' does."""
    # pylint: disable=import-outside-toplevel
    from .credentials import CredentialByteArray
    from .creds_cmdline import create_storage_definition

    create_storage_definition(
        storage_def_name=storage_def_name,
        interface=result.interface,
        provider=result.provider,
        container=result.container,
        driver_kv_pairs={
            **result.other_driver_kv_pairs,
            CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: result.storage_key,
            CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET: CredentialByteArray(
                result.storage_secret.encode("utf-8")
            ),
        },
        include_iv=True,
    )


CLOUD_PROVIDER_DISPLAY_NAMES = {
    CLOUD_PROVIDER_AZURE: "Azure",
    CLOUD_PROVIDER_GCS: "Google Cloud",
    CLOUD_PROVIDER_AWS: "AWS",
}

# The ways to set up a cloud backup destination ('cloud setup' asks which).
SETUP_WAY_CREATE = "create"
SETUP_WAY_ADD = "add"
SETUP_WAY_SCRIPT = "script"


def prompt_for_provider() -> str:
    # No default: the user chooses.
    return prompt_for_choice(
        SetupChoice(
            key="provider",
            title="Cloud provider",
            items=[
                SetupChoiceItem(value=p, description=f"{CLOUD_PROVIDER_DISPLAY_NAMES[p]} ({p})")
                for p in CLOUD_PROVIDERS
            ],
        )
    ).value


def prompt_for_setup_way(storage_def_name: str) -> str:
    """Ask how to set up the cloud side. No default: it is a security choice."""
    print(f"How do you want to set up the cloud side of '{storage_def_name}'?")
    print()
    print(f"  1) {PRODUCT_NAME} sets it up for you: you sign in, and it creates the bucket")
    print(f"     (or container) and a credential limited to it. Easiest, but {PRODUCT_NAME}")
    print(f"     will have broad access to your cloud account for a few minutes.")
    print(f"     (Same as: {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_CREATE} <name>)")
    print()
    print(f"  2) {PRODUCT_NAME} writes a short script that you read, then run in your")
    print(f"     cloud provider's browser terminal (e.g., AWS CloudShell), signed in")
    print(f"     there as yourself. It creates the bucket (or container) and the")
    print(f"     credential limited to it. {PRODUCT_NAME} never has access to your account.")
    print(f"     (Same as: {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_SCRIPT} <name>)")
    print()
    print(f"  3) You already have a credential, made in your cloud provider's own site")
    print(f"     (best: one limited to a bucket or container, for example made by hand")
    print(f"     in its portal): enter it. {PRODUCT_NAME} never signs in to your account.")
    print(f"     (Same as: {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_ADD} <name>)")
    print()
    print(f"For general steps to set it up by hand in your provider's portal:")
    print(f"     {ATBU_PROGRAM_NAME} cloud {CLOUD_SUBCMD_GUIDE} <provider>")
    print()
    ways = {"1": SETUP_WAY_CREATE, "2": SETUP_WAY_SCRIPT, "3": SETUP_WAY_ADD}
    while True:
        a = input("Choose 1, 2 or 3: ").strip()
        if a in ways:
            print()
            return ways[a]
        print("Please choose 1, 2 or 3.")


def _create_setup_provider(args, provider_name: str, storage_def_name: str) -> CloudSetupProvider:
    # pylint: disable=import-outside-toplevel
    if provider_name == CLOUD_PROVIDER_AZURE:
        # Imported here: the Azure management packages are slow to import and
        # only needed for setup.
        from .cloud_setup_azure import AzureCloudSetupProvider

        return AzureCloudSetupProvider(
            storage_def_name=storage_def_name,
            credential_years=args.credential_years,
        )
    if provider_name == CLOUD_PROVIDER_GCS:
        oauth_client_file = (
            args.oauth_client_file
            or os.getenv(ENV_GCS_OAUTH_CLIENT_FILE_CURRENT)
            or os.getenv(ENV_GCS_OAUTH_CLIENT_FILE)
        )
        if not oauth_client_file:
            raise InvalidCommandLineArgument(
                f"Google Cloud setup needs a Google OAuth client file for {PRODUCT_NAME}: use "
                f"--oauth-client-file <path>, or set {ENV_GCS_OAUTH_CLIENT_FILE_CURRENT}."
            )
        if not os.path.isfile(oauth_client_file):
            raise InvalidCommandLineArgument(
                f"The Google OAuth client file was not found: {oauth_client_file}"
            )
        if args.credential_years is not None:
            logging.warning(
                f"WARNING: --credential-years is ignored for {CLOUD_PROVIDER_GCS}: "
                f"service account keys do not expire. They can be revoked at any time "
                f"(setup shows how)."
            )
        from .cloud_setup_gcs import GcsApi, GcsCloudSetupProvider

        return GcsCloudSetupProvider(
            storage_def_name=storage_def_name,
            api=GcsApi(oauth_client_file=oauth_client_file),
        )
    if provider_name == CLOUD_PROVIDER_AWS:
        if args.credential_years is not None:
            logging.warning(
                f"WARNING: --credential-years is ignored for {CLOUD_PROVIDER_AWS}: "
                f"access keys do not expire. They can be revoked at any time "
                f"(setup shows how)."
            )
        from .cloud_setup_aws import AwsApi, AwsCloudSetupProvider

        return AwsCloudSetupProvider(
            storage_def_name=storage_def_name,
            api=AwsApi(),
        )
    raise InvalidCommandLineArgument(f"Unsupported cloud provider: {provider_name}")


def handle_cloud(args):
    try:
        return _handle_cloud(args)
    except KeyboardInterrupt:
        # Ctrl+C: stop without a traceback.
        print()
        print(f"Stopped.")
        return 1


def _handle_cloud(args):
    if args.subcmd not in (
        CLOUD_SUBCMD_SETUP,
        CLOUD_SUBCMD_CREATE,
        CLOUD_SUBCMD_ADD,
        CLOUD_SUBCMD_SCRIPT,
        CLOUD_SUBCMD_SET_CREDENTIAL,
        CLOUD_SUBCMD_GUIDE,
    ):
        raise InvalidCommandLineArgument(f"Unknown cloud command: {args.subcmd}")

    # Disable MP queued logging to ensure any console
    # logging is in sync with print statements.
    switch_to_non_queued_logging()

    if args.subcmd == CLOUD_SUBCMD_GUIDE:
        # pylint: disable=import-outside-toplevel
        from .cloud_guide import print_guide

        print_guide(args.provider, args.bucket)
        return 0

    if args.subcmd == CLOUD_SUBCMD_SET_CREDENTIAL:
        # pylint: disable=import-outside-toplevel
        from .cloud_set_credential import CredentialReplacement

        # An existing storage definition: its name is not checked as a new one.
        is_replaced = CredentialReplacement(
            storage_def_name=args.storage_def_name,
            file_path=args.file,
        ).run()
        return 0 if is_replaced else 1

    # pylint: disable=import-outside-toplevel
    from .creds_cmdline import check_new_storage_def_name

    # Check the name before anything else so a bad name fails early.
    storage_def_name = check_new_storage_def_name(storage_def_name=args.storage_def_name)

    if args.subcmd == CLOUD_SUBCMD_SCRIPT:
        from .cloud_script import handle_cloud_script

        handle_cloud_script(args, storage_def_name)
        return

    if args.subcmd == CLOUD_SUBCMD_CREATE:
        way = SETUP_WAY_CREATE
    elif args.subcmd == CLOUD_SUBCMD_ADD:
        way = SETUP_WAY_ADD
    else:
        way = prompt_for_setup_way(storage_def_name)

    file_path = getattr(args, "file", None)
    if way == SETUP_WAY_SCRIPT:
        from .cloud_script import handle_cloud_script, prompt_for_credential_file

        provider_name = handle_cloud_script(args, storage_def_name, is_setup=True)
        file_path = prompt_for_credential_file(storage_def_name)
        if file_path is None:
            return
        # The script's credential file is added as 'cloud add --file' does.
        args.provider = provider_name
        way = SETUP_WAY_ADD

    if way == SETUP_WAY_ADD:
        from .cloud_setup_existing import ExistingCredentialSetup

        is_saved = ExistingCredentialSetup(
            storage_def_name=storage_def_name,
            save_storage_def_func=save_cloud_storage_def,
            provider=args.provider,
            file_path=file_path,
        ).run()
        if is_saved:
            print_setup_success(storage_def_name)
        return

    provider_name = args.provider or prompt_for_provider()
    run_cloud_setup(
        provider=_create_setup_provider(args, provider_name, storage_def_name),
        storage_def_name=storage_def_name,
        save_storage_def_func=save_cloud_storage_def,
    )
