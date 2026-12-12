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
r"""Google Cloud Storage (GCS) part of 'atbu cloud setup'.

The user signs in once in the browser, with atbu's Google OAuth client (a
Desktop app client; its file is named on the command line for now). Using that
sign-in, setup picks a project, picks or creates a bucket, picks or creates a
service account, gives the service account two roles on that bucket only
(create objects, and read/list objects), and creates a key for it. The service
account can upload new objects and read and list them: it cannot overwrite or
delete. Only the key's client_email and private_key are saved (the private key
in the OS keyring, wrapped if too long, see KEYRING_MAX_UNWRAPPED_CREDENTIAL_CHARS);
the sign-in is not kept, and no key file is written.

GcsApi holds the Google calls. GcsCloudSetupProvider holds the logic and uses
GcsApi only through its methods, so tests can use a fake.

No method here deletes or overwrites anything. Adding the roles reads the
bucket's IAM policy and writes it back with the new members added; Google
refuses the write if the policy changed in between (etag).
"""

import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Optional

from atbu.common.exception import InvalidCommandLineArgument

from .constants import *
from .cloud_setup import (
    CloudSetupProvider,
    CloudSetupResult,
    SetupAnswer,
    SetupChoice,
    SetupChoiceItem,
)

# The sign-in's scopes, used only during setup. Narrower than cloud-platform
# (which would let atbu change or delete anything in the user's Google Cloud):
# tested 2026-12-11, these allow every call setup makes. Google's consent page
# shows one checkbox for each of the required scopes below; the user may leave
# one unchecked, so sign_in() checks all were granted.
GCS_STORAGE_SCOPE = "https://www.googleapis.com/auth/devstorage.full_control"
GCS_IAM_SCOPE = "https://www.googleapis.com/auth/iam"
GCS_CLOUD_READ_ONLY_SCOPE = "https://www.googleapis.com/auth/cloud-platform.read-only"
# {scope: its checkbox's text on Google's consent page}
GCS_REQUIRED_SCOPES = {
    # Create the bucket and set its roles.
    GCS_STORAGE_SCOPE: "Manage your data and permissions in Cloud Storage",
    # Create the service account and its key.
    GCS_IAM_SCOPE: "Manage your Identity and Access Management (IAM) Policies",
    # List projects, and check the key creation policy before creating
    # anything. (Checking billing would need one more checkbox, so it is not
    # checked: creating the bucket, the first thing created, fails instead.)
    GCS_CLOUD_READ_ONLY_SCOPE: "View your data across Google Cloud services",
}
GCS_SIGN_IN_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    *GCS_REQUIRED_SCOPES,
]
GCS_READ_ONLY_SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"

GCS_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
# Revoking the sign-in's token removes atbu's access to the account.
GCS_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GCS_CONNECTIONS_URL = "https://myaccount.google.com/connections"
GCS_PROJECTS_URL = "https://cloudresourcemanager.googleapis.com/v1/projects"
GCS_BUCKET_URL = "https://storage.googleapis.com/storage/v1/b/{bucket_name}"
GCS_SERVICE_ACCOUNTS_URL = "https://iam.googleapis.com/v1/projects/{project_id}/serviceAccounts"
GCS_KEY_CREATION_CONSTRAINT = "constraints/iam.disableServiceAccountKeyCreation"

# Upload new objects, and read and list objects. Overwriting an object needs
# delete permission in GCS, so neither overwrite nor delete is allowed.
GCS_SERVICE_ACCOUNT_ROLES = ["roles/storage.objectCreator", "roles/storage.objectViewer"]
GCS_SERVICE_ACCOUNT_ROLES_DESCRIPTION = (
    "upload new, read and list only (no overwrite, no delete)"
)
# Google allows at most 10 keys per service account.
GCS_MAX_SERVICE_ACCOUNT_KEYS = 10

GCS_NAME_PREFIX = "atbu"
GCS_BUCKET_NAME_RANDOM_BYTES = 6
GCS_BUCKET_SETTINGS_DESCRIPTION = (
    "Standard class, uniform bucket-level access, public access prevented"
)

# A new service account, role grant or key can take a minute or two to take
# effect across Google.
GCS_PROPAGATION_TIMEOUT_SECONDS = 180
GCS_PROPAGATION_RETRY_SECONDS = 2
# While waiting, a line is printed at most this often so the user sees setup
# is still working.
GCS_PROPAGATION_MESSAGE_SECONDS = 5

# Bucket locations offered. Any other region can be used by creating the
# bucket in the console first and choosing it here.
GCS_LOCATIONS = [
    ("us-west1", "Oregon"),
    ("us-west2", "Los Angeles"),
    ("us-west3", "Salt Lake City"),
    ("us-west4", "Las Vegas"),
    ("us-central1", "Iowa"),
    ("us-east1", "South Carolina"),
    ("us-east4", "Northern Virginia"),
    ("northamerica-northeast1", "Montreal"),
    ("northamerica-northeast2", "Toronto"),
    ("southamerica-east1", "Sao Paulo"),
    ("europe-west1", "Belgium"),
    ("europe-west2", "London"),
    ("europe-west3", "Frankfurt"),
    ("europe-west4", "Netherlands"),
    ("europe-north1", "Finland"),
    ("asia-south1", "Mumbai"),
    ("asia-southeast1", "Singapore"),
    ("asia-east1", "Taiwan"),
    ("asia-northeast1", "Tokyo"),
    ("australia-southeast1", "Sydney"),
]

# Suggested location by the PC's UTC offset (hours). Only a suggestion: the
# user confirms or picks another.
GCS_LOCATION_BY_UTC_OFFSET = {
    -10: "us-west1",
    -9: "us-west1",
    -8: "us-west1",
    -7: "us-west3",
    -6: "us-central1",
    -5: "us-east1",
    -4: "us-east4",
    -3: "southamerica-east1",
    0: "europe-west2",
    1: "europe-west1",
    2: "europe-north1",
    5: "asia-south1",
    6: "asia-south1",
    7: "asia-southeast1",
    8: "asia-southeast1",
    9: "asia-northeast1",
    10: "australia-southeast1",
    11: "australia-southeast1",
}


def validate_bucket_name(name: str) -> Optional[str]:
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]", name)
        or name.startswith("goog")
        or "google" in name
    ):
        return (
            f"Invalid bucket name: {name}\n"
            f"Use 3-63 lowercase letters, digits, '-' and '_'; start and end with a "
            f"letter or digit; no 'goog' prefix or 'google'."
        )
    return None


def validate_service_account_id(account_id: str) -> Optional[str]:
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", account_id):
        return (
            f"Invalid service account name: {account_id}\n"
            f"Use 6-30 lowercase letters, digits and hyphens; start with a letter, "
            f"end with a letter or digit."
        )
    return None


def service_account_id_from_storage_def_name(storage_def_name: str) -> str:
    name = re.sub(r"[^a-z0-9-]", "-", storage_def_name.lower())
    name = re.sub(r"-{2,}", "-", name).strip("-")
    return f"{GCS_NAME_PREFIX}-{name}"[:30].strip("-").ljust(6, "0")


def suggest_location(utc_offset_seconds: int) -> str:
    hours = round(utc_offset_seconds / 3600)
    return GCS_LOCATION_BY_UTC_OFFSET.get(hours, GCS_LOCATIONS[0][0])


def _google_error_text(ex) -> str:
    """Google's own text from a google.api_core exception, without the
    request line (e.g., "POST https://...: ") its message starts with."""
    for error in ex.errors:
        if isinstance(error, dict) and error.get("message"):
            return error["message"]
    return ex.message


def _error_text(response) -> str:
    try:
        return response.json()["error"]["message"]
    except Exception:  # pylint: disable=broad-except
        return response.text[:300]


class _PropagationWaiter:
    """Waits between retries of a call that fails until something new (a
    service account, role or key) takes effect across Google. Retries every
    GCS_PROPAGATION_RETRY_SECONDS, prints waiting_message at most every
    GCS_PROPAGATION_MESSAGE_SECONDS, and times out after
    GCS_PROPAGATION_TIMEOUT_SECONDS."""

    def __init__(self, waiting_message: str):
        self.waiting_message = waiting_message
        self.start_time = time.monotonic()
        self.last_message_time = None

    def is_timed_out(self) -> bool:
        return time.monotonic() - self.start_time > GCS_PROPAGATION_TIMEOUT_SECONDS

    def wait(self):
        now = time.monotonic()
        if (
            self.last_message_time is None
            or now - self.last_message_time >= GCS_PROPAGATION_MESSAGE_SECONDS
        ):
            elapsed_seconds = int(now - self.start_time)
            elapsed_text = f" ({elapsed_seconds} seconds)" if elapsed_seconds > 0 else ""
            print(f"{self.waiting_message}{elapsed_text}")
            self.last_message_time = now
        time.sleep(GCS_PROPAGATION_RETRY_SECONDS)


@dataclass
class GcsProject:
    project_id: str
    name: str


@dataclass
class GcsBucket:
    name: str
    location: str


@dataclass
class GcsServiceAccount:
    email: str
    display_name: str

    @property
    def account_id(self) -> str:
        return self.email.split("@")[0]


class GcsApi:
    """The Google calls used by setup. Create, read and list only."""

    def __init__(self, oauth_client_file: str):
        self.oauth_client_file = oauth_client_file
        self._credentials = None
        self._session = None
        self._storage_client = None
        self._project_id = None

    def sign_in(self) -> str:
        # Google's consent page lets the user uncheck a permission. Accept a
        # grant with fewer scopes than requested (instead of oauthlib raising
        # "Scope has changed"), then check what was granted.
        os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
        # The sign-in logs its prompt at INFO, which would print it twice.
        logging.getLogger("google_auth_oauthlib.flow").setLevel(logging.WARNING)
        # pylint: disable=import-outside-toplevel
        from google.auth.transport.requests import AuthorizedSession
        from google_auth_oauthlib.flow import InstalledAppFlow
        from oauthlib.oauth2.rfc6749.errors import AccessDeniedError

        flow = InstalledAppFlow.from_client_secrets_file(
            self.oauth_client_file, scopes=GCS_SIGN_IN_SCOPES
        )
        try:
            self._credentials = flow.run_local_server(
                port=0,
                # Always show the account chooser: never sign in silently.
                prompt="select_account",
                authorization_prompt_message=(
                    "If the browser did not open, open this address to sign in:\n{url}"
                ),
                success_message="Signed in. You can close this tab and return to atbu.",
            )
        except AccessDeniedError as ex:
            # Sent when the user clicks Cancel on Google's page, and possibly
            # when access is blocked (e.g., by an administrator), so the
            # message does not claim which.
            description = f" {ex.description}" if ex.description else ""
            raise InvalidCommandLineArgument(
                f"Google sign-in was canceled, or access was denied "
                f"({ex.error}).{description} Nothing was created."
            ) from ex
        granted = self._credentials.granted_scopes or []
        if isinstance(granted, str):
            granted = granted.split()
        missing = [text for scope, text in GCS_REQUIRED_SCOPES.items() if scope not in granted]
        if missing:
            missing_lines = "".join(f"\n    {text}" for text in missing)
            raise InvalidCommandLineArgument(
                f"Setup needs every permission on Google's consent page. Not granted "
                f"(left unchecked):{missing_lines}\n"
                f"Run setup again and check all of them (or 'Select all')."
            )
        self._session = AuthorizedSession(self._credentials)
        return self._get_json(GCS_USERINFO_URL, "get the signed-in account").get("email")

    def sign_out(self):
        """Revoke the sign-in's token, which removes atbu's access to the
        account (atbu is no longer listed in the account's third-party
        connections). Does nothing if not signed in. Never raises: a failure
        is reported with how to remove the access by hand."""
        if self._credentials is None:
            return
        # pylint: disable=import-outside-toplevel
        import requests

        # Revoking either token removes the whole grant; the refresh token is
        # the long-lived one.
        token = self._credentials.refresh_token or self._credentials.token
        self._credentials = None
        self._session = None
        self._storage_client = None
        try:
            # The token is sent in the body, not the URL, to keep it out of logs.
            response = requests.post(GCS_REVOKE_URL, data={"token": token}, timeout=30)
            if response.status_code != 200:
                raise RuntimeError(f"{response.status_code}: {_error_text(response)}")
        except Exception as ex:  # pylint: disable=broad-except
            logging.debug(f"Revoking the Google sign-in failed: {ex}")
            print(f"Could not remove atbu's access to your Google account ({ex}).")
            print(f"To remove it, go to {GCS_CONNECTIONS_URL}, choose atbu, and delete")
            print(f"its connection.")
            return
        print(f"Signed out: atbu's access to your Google account was removed.")

    def _get_json(self, url: str, what: str, params: dict = None) -> dict:
        response = self._session.get(url, params=params)
        if response.status_code != 200:
            raise InvalidCommandLineArgument(
                f"Could not {what} ({response.status_code}): {_error_text(response)}"
            )
        return response.json()

    def _get_all_pages(self, url: str, what: str, list_name: str) -> list[dict]:
        result: list[dict] = []
        params = {}
        while True:
            page = self._get_json(url, what, params=params)
            result.extend(page.get(list_name, []))
            next_page_token = page.get("nextPageToken")
            if not next_page_token:
                return result
            params = {"pageToken": next_page_token}

    def list_projects(self) -> list[GcsProject]:
        return [
            GcsProject(project_id=p["projectId"], name=p.get("name", p["projectId"]))
            for p in self._get_all_pages(GCS_PROJECTS_URL, "list projects", "projects")
            if p.get("lifecycleState") == "ACTIVE"
        ]

    def select_project(self, project_id: str):
        # pylint: disable=import-outside-toplevel
        from google.cloud import storage

        self._project_id = project_id
        self._storage_client = storage.Client(project=project_id, credentials=self._credentials)

    def list_buckets(self) -> list[GcsBucket]:
        return [
            GcsBucket(name=b.name, location=str(b.location).lower())
            for b in self._storage_client.list_buckets()
        ]

    def is_bucket_name_available(self, name: str) -> bool:
        """Bucket names are unique across all of Google Cloud."""
        response = self._session.get(GCS_BUCKET_URL.format(bucket_name=name))
        # 404: no such bucket. 200: one of the user's. 403: someone else's.
        return response.status_code == 404

    def create_bucket(self, name: str, location: str):
        # pylint: disable=import-outside-toplevel
        from google.api_core.exceptions import Conflict, Forbidden
        from google.cloud import storage

        bucket = storage.Bucket(self._storage_client, name=name)
        bucket.storage_class = "STANDARD"
        # Access only through IAM (no per-object ACLs), and never public.
        bucket.iam_configuration.uniform_bucket_level_access_enabled = True
        bucket.iam_configuration.public_access_prevention = "enforced"
        try:
            self._storage_client.create_bucket(bucket, location=location)
        except Conflict as ex:
            raise InvalidCommandLineArgument(f"The bucket already exists: {name}") from ex
        except Forbidden as ex:
            # Billing is not checked before setup (it would need one more
            # consent checkbox), so a project without billing fails here. The
            # bucket is the first thing created, so nothing was created.
            if "billing" not in str(ex).lower():
                raise
            raise InvalidCommandLineArgument(
                f"Google requires a billing account to create a bucket, and project "
                f"{self._project_id} does not have one ({_google_error_text(ex)}). Nothing was "
                f"created.\n"
                f"Link a billing account to the project in the Google Cloud console "
                f"(Billing), or run setup again and choose another project."
            ) from ex

    def is_key_creation_blocked(self) -> Optional[bool]:
        """True if an organization policy blocks service account key creation
        in the project, False if not, None if it could not be checked."""
        response = self._session.post(
            f"{GCS_PROJECTS_URL}/{self._project_id}:getEffectiveOrgPolicy",
            json={"constraint": GCS_KEY_CREATION_CONSTRAINT},
        )
        if response.status_code != 200:
            logging.debug(
                f"Could not check the key creation policy ({response.status_code}): "
                f"{_error_text(response)}"
            )
            return None
        return bool(response.json().get("booleanPolicy", {}).get("enforced", False))

    def list_service_accounts(self) -> list[GcsServiceAccount]:
        return [
            GcsServiceAccount(email=a["email"], display_name=a.get("displayName", ""))
            for a in self._get_all_pages(
                GCS_SERVICE_ACCOUNTS_URL.format(project_id=self._project_id),
                "list service accounts",
                "accounts",
            )
        ]

    def count_service_account_keys(self, email: str) -> int:
        keys = self._get_json(
            f"{GCS_SERVICE_ACCOUNTS_URL.format(project_id=self._project_id)}/{email}/keys",
            "list the service account's keys",
            params={"keyTypes": "USER_MANAGED"},
        )
        return len(keys.get("keys", []))

    def create_service_account(self, account_id: str, display_name: str) -> str:
        """Returns the new service account's email."""
        response = self._session.post(
            GCS_SERVICE_ACCOUNTS_URL.format(project_id=self._project_id),
            json={
                "accountId": account_id,
                "serviceAccount": {
                    "displayName": display_name,
                    "description": "atbu backup credential, created by 'atbu cloud setup'",
                },
            },
        )
        if response.status_code == 409:
            raise InvalidCommandLineArgument(
                f"The service account already exists: {account_id}"
            )
        if response.status_code != 200:
            raise InvalidCommandLineArgument(
                f"Could not create the service account ({response.status_code}): "
                f"{_error_text(response)}"
            )
        return response.json()["email"]

    def add_bucket_roles(self, bucket_name: str, member: str, roles: list[str]):
        """Add member to each role in the bucket's IAM policy. Existing members
        and roles are kept."""
        # pylint: disable=import-outside-toplevel
        from google.api_core.exceptions import BadRequest

        bucket = self._storage_client.bucket(bucket_name)
        waiter = _PropagationWaiter("Waiting for the new service account to be ready...")
        while True:
            policy = bucket.get_iam_policy(requested_policy_version=3)
            for role in roles:
                binding = next((b for b in policy.bindings if b["role"] == role), None)
                if binding is None:
                    policy.bindings.append({"role": role, "members": {member}})
                else:
                    binding["members"] = set(binding["members"]) | {member}
            try:
                bucket.set_iam_policy(policy)
                return
            except BadRequest as ex:
                # A new service account can take a little while to be known
                # to IAM ("does not exist").
                if waiter.is_timed_out():
                    raise
                logging.debug(f"Waiting for the service account to be known: {ex}")
                waiter.wait()

    def create_service_account_key(self, email: str) -> tuple[str, str]:
        """Returns the new key's (client_email, private_key). No key file is
        written."""
        # pylint: disable=import-outside-toplevel
        import base64
        import json

        url = f"{GCS_SERVICE_ACCOUNTS_URL.format(project_id=self._project_id)}/{email}/keys"
        waiter = _PropagationWaiter("Waiting for the new service account to be ready...")
        while True:
            response = self._session.post(url, json={})
            # 404: a new service account can take a little while to be known
            # here, even after its bucket roles were added. No key was
            # created, so retrying cannot create a second key.
            if response.status_code != 404 or waiter.is_timed_out():
                break
            logging.debug(f"Waiting for the service account to be known: {_error_text(response)}")
            waiter.wait()
        if response.status_code != 200:
            error_text = _error_text(response)
            if "disableServiceAccountKeyCreation" in error_text:
                raise InvalidCommandLineArgument(
                    f"An organization policy blocks creating service account keys "
                    f"(iam.disableServiceAccountKeyCreation). An organization "
                    f"administrator can allow it for this project."
                )
            raise InvalidCommandLineArgument(
                f"Could not create the service account key ({response.status_code}): "
                f"{error_text}"
            )
        key_info = json.loads(base64.b64decode(response.json()["privateKeyData"]))
        return key_info["client_email"], key_info["private_key"]

    def wait_for_key(self, client_email: str, private_key: str, bucket_name: str):
        """Wait until the service account can list the bucket with the new
        key, so the first backup does not fail while the key and roles take
        effect. Only lists: nothing is uploaded."""
        # pylint: disable=import-outside-toplevel
        from google.api_core.exceptions import Forbidden
        from google.auth.exceptions import RefreshError
        from google.cloud import storage
        from google.oauth2 import service_account

        sa_credentials = service_account.Credentials.from_service_account_info(
            {
                "client_email": client_email,
                "private_key": private_key,
                "token_uri": GOOGLE_SERVICE_ACCOUNT_TOKEN_URI,
            },
            scopes=[GCS_READ_ONLY_SCOPE],
        )
        sa_client = storage.Client(project=self._project_id, credentials=sa_credentials)
        waiter = _PropagationWaiter("Waiting for the backup credential to be ready...")
        while True:
            try:
                list(sa_client.list_blobs(bucket_name, max_results=1))
                return
            except (RefreshError, Forbidden) as ex:
                # RefreshError ("Invalid JWT Signature"): the new key is not
                # known yet. Forbidden: the new roles are not in effect yet.
                if waiter.is_timed_out():
                    raise InvalidCommandLineArgument(
                        f"The backup credential did not take effect within "
                        f"{GCS_PROPAGATION_TIMEOUT_SECONDS} seconds: {ex}"
                    ) from ex
                logging.debug(f"Waiting for the backup credential: {ex}")
                waiter.wait()


class GcsCloudSetupProvider(CloudSetupProvider):
    def __init__(
        self,
        storage_def_name: str,
        api: GcsApi,
        utc_offset_seconds: int = None,
    ):
        self.storage_def_name = storage_def_name
        self.api = api
        if utc_offset_seconds is None:
            utc_offset_seconds = time.localtime().tm_gmtoff
        self.utc_offset_seconds = utc_offset_seconds

        self._projects: list[GcsProject] = None
        self._buckets: list[GcsBucket] = None
        self._service_accounts: list[GcsServiceAccount] = None
        self._all_service_account_ids: list[str] = None

        self.project: GcsProject = None
        self.bucket: str = None
        self.is_new_bucket = False
        self.location: str = None
        self.service_account_id: str = None
        self.service_account_email: str = None
        self.is_new_service_account = False

    @property
    def display_name(self) -> str:
        return "Google Cloud"

    def sign_in(self) -> str:
        return self.api.sign_in()

    def sign_out(self):
        self.api.sign_out()

    def _generate_bucket_name(self) -> str:
        for _ in range(20):
            name = f"{GCS_NAME_PREFIX}-{secrets.token_hex(GCS_BUCKET_NAME_RANDOM_BYTES)}"
            if self.api.is_bucket_name_available(name):
                return name
        raise InvalidCommandLineArgument("Could not find an available bucket name.")

    def _validate_new_bucket_name(self, name: str) -> Optional[str]:
        error_message = validate_bucket_name(name)
        if error_message is not None:
            return error_message
        if not self.api.is_bucket_name_available(name):
            return (
                f"The bucket name is not available: {name}\n"
                f"Names are unique across all of Google Cloud. Choose another."
            )
        return None

    def _validate_new_service_account_id(self, account_id: str) -> Optional[str]:
        error_message = validate_service_account_id(account_id)
        if error_message is not None:
            return error_message
        if account_id in self._all_service_account_ids:
            return (
                f"A service account named {account_id} already exists and is not "
                f"one of atbu's. Choose another name."
            )
        return None

    def next_choice(self) -> Optional[SetupChoice]:
        if self.project is None:
            if self._projects is None:
                self._projects = self.api.list_projects()
            # No default: billing is not checked (see GCS_REQUIRED_SCOPES), so
            # the user chooses. A lone project is chosen without asking.
            return SetupChoice(
                key="project",
                title="Project",
                items=[
                    SetupChoiceItem(value=p.project_id, description=f"{p.project_id} ({p.name})")
                    for p in self._projects
                ],
            )

        if self.bucket is None:
            if self._buckets is None:
                self._buckets = self.api.list_buckets()
            # A bucket holds one backup destination, so the default is a new one.
            return SetupChoice(
                key="bucket",
                title="Bucket",
                items=[
                    SetupChoiceItem(value=b.name, description=f"{b.name} ({b.location})")
                    for b in self._buckets
                ],
                default_value=self._generate_bucket_name(),
                allow_new=True,
                new_name_hint=(
                    "Names: 3-63 lowercase letters, digits and hyphens, unique across "
                    "Google Cloud."
                ),
                validate_new=self._validate_new_bucket_name,
            )

        if self.location is None:
            return SetupChoice(
                key="location",
                title=f"Location for the new bucket '{self.bucket}'",
                items=[
                    SetupChoiceItem(value=name, description=f"{display_name} ({name})")
                    for name, display_name in GCS_LOCATIONS
                ],
                default_value=suggest_location(self.utc_offset_seconds),
            )

        if self.service_account_id is None:
            if self._service_accounts is None:
                all_service_accounts = self.api.list_service_accounts()
                self._all_service_account_ids = [a.account_id for a in all_service_accounts]
                # Only atbu's own service accounts are offered, never others
                # (e.g., a project's default service accounts).
                self._service_accounts = [
                    a
                    for a in all_service_accounts
                    if a.account_id.startswith(GCS_NAME_PREFIX)
                ]
            default_value = service_account_id_from_storage_def_name(self.storage_def_name)
            if default_value in self._all_service_account_ids:
                default_value = f"{default_value[:25]}-{secrets.token_hex(2)}"
            return SetupChoice(
                key="service_account",
                title="Service account (the backup credential's identity)",
                items=[
                    SetupChoiceItem(value=a.account_id, description=a.email)
                    for a in self._service_accounts
                ],
                default_value=default_value,
                allow_new=True,
                new_name_hint="Names: 6-30 lowercase letters, digits and hyphens.",
                validate_new=self._validate_new_service_account_id,
            )

        return None

    def set_answer(self, choice: SetupChoice, answer: SetupAnswer):
        if choice.key == "project":
            self.project = next(p for p in self._projects if p.project_id == answer.value)
            self.api.select_project(self.project.project_id)
        elif choice.key == "bucket":
            self.bucket = answer.value
            self.is_new_bucket = answer.is_new
            if not answer.is_new:
                # An existing bucket keeps its own location.
                self.location = next(b.location for b in self._buckets if b.name == answer.value)
        elif choice.key == "location":
            self.location = answer.value
        elif choice.key == "service_account":
            self.service_account_id = answer.value
            self.is_new_service_account = answer.is_new
            if not answer.is_new:
                self.service_account_email = next(
                    a.email for a in self._service_accounts if a.account_id == answer.value
                )
        else:
            raise ValueError(f"Unexpected setup choice: {choice.key}")

    def check_plan(self):
        if self.api.is_key_creation_blocked():
            raise InvalidCommandLineArgument(
                f"An organization policy blocks creating service account keys in the "
                f"project (iam.disableServiceAccountKeyCreation): {self.project.project_id}\n"
                f"An organization administrator can allow it for this project, or "
                f"choose another project."
            )
        if not self.is_new_service_account:
            key_count = self.api.count_service_account_keys(self.service_account_email)
            if key_count >= GCS_MAX_SERVICE_ACCOUNT_KEYS:
                raise InvalidCommandLineArgument(
                    f"The service account already has {key_count} keys, the most Google "
                    f"allows: {self.service_account_email}\n"
                    f"Choose another service account, or a new one."
                )

    def describe_plan(self) -> list[str]:
        lines = [f"Use project '{self.project.project_id}' ({self.project.name})."]
        if self.is_new_bucket:
            lines.append(
                f"Create bucket '{self.bucket}' in {self.location}:\n"
                f"{GCS_BUCKET_SETTINGS_DESCRIPTION}."
            )
        else:
            lines.append(f"Use existing bucket '{self.bucket}' ({self.location}).")
        if self.is_new_service_account:
            lines.append(f"Create service account '{self.service_account_id}'.")
        else:
            lines.append(f"Use existing service account '{self.service_account_email}'.")
        lines.append(
            f"Give the service account access to this bucket only:\n"
            f"{GCS_SERVICE_ACCOUNT_ROLES_DESCRIPTION}\n"
            f"({', '.join(GCS_SERVICE_ACCOUNT_ROLES)}). Existing access is kept."
        )
        lines.append(
            f"Create a key for the service account: the credential backups will use.\n"
            f"No key file is written."
        )
        return lines

    def apply(self) -> CloudSetupResult:
        if self.is_new_bucket:
            print(f"Creating bucket '{self.bucket}'...")
            self.api.create_bucket(self.bucket, self.location)
        if self.is_new_service_account:
            print(f"Creating service account '{self.service_account_id}'...")
            self.service_account_email = self.api.create_service_account(
                self.service_account_id,
                display_name=f"atbu backup to {self.bucket}",
            )
        print(f"Giving the service account access to bucket '{self.bucket}'...")
        self.api.add_bucket_roles(
            self.bucket,
            member=f"serviceAccount:{self.service_account_email}",
            roles=GCS_SERVICE_ACCOUNT_ROLES,
        )
        print(f"Creating the service account key...")
        client_email, private_key = self.api.create_service_account_key(
            self.service_account_email
        )
        print(f"Checking the backup credential (can take a minute or two)...")
        self.api.wait_for_key(client_email, private_key, self.bucket)
        print(f"Backup credential created: {GCS_SERVICE_ACCOUNT_ROLES_DESCRIPTION}.")
        print(f"To revoke it, delete the key of this service account in the Google Cloud")
        print(f"console (IAM & Admin > Service Accounts > Keys):")
        print(f"    {self.service_account_email}")
        return CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_GOOGLE,
            provider="google_storage",
            container=self.bucket,
            storage_key=client_email,
            storage_secret=private_key,
            other_driver_kv_pairs={
                CONFIG_VALUE_NAME_DRIVER_STORAGE_PROJECT: self.project.project_id,
            },
        )
