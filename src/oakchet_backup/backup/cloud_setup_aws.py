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
r"""Amazon Web Services (AWS) S3 part of 'atbu cloud setup'.

The user signs in once in the browser, the way 'aws login' (AWS CLI 2.32+)
does: AWS's sign-in client for developer tools, OAuth 2.0 with PKCE, and a
DPoP proof (built here with 'cryptography', so neither the AWS CLI nor awscrt
is needed). The sign-in gives temporary credentials (refreshed as needed) that
are kept in memory only.

Using that sign-in, setup picks or creates a bucket (versioning on, public
access blocked), picks or creates an IAM user, gives the user an inline policy
for that bucket only (list, upload, read), and creates an access key for it.
The access key's ID and secret are saved (the secret in the OS keyring), for
backups through libcloud's S3 driver. When setup ends, the sign-in session is
revoked.

S3 lets an upload replace an object of the same name, and atbu's S3 uploads
(libcloud) cannot yet ask S3 to refuse that (If-None-Match), so versioning is
what protects backups: an overwritten object's old version is kept, and the
IAM user can neither delete versions nor change versioning. (A native boto3
interface could refuse overwrites outright: backlog F24.)

The signed-in identity needs to create buckets and IAM users: the account's
root user can. An IAM user also needs the SignInLocalDevelopmentAccess policy
to sign in this way.

AwsApi holds the AWS calls. AwsCloudSetupProvider holds the logic and uses
AwsApi only through its methods, so tests can use a fake.

No method here deletes or overwrites anything.
"""

import base64
import hashlib
import http.server
import json
import logging
import re
import secrets
import string
import threading
import time
import urllib.parse
import uuid
import webbrowser
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Optional

from atbu.common.exception import InvalidCommandLineArgument

from .constants import *
from .cloud_setup import (
    CLOUD_PROPAGATION_TIMEOUT_SECONDS,
    CloudSetupProvider,
    CloudSetupResult,
    PropagationWaiter,
    SetupAnswer,
    SetupChoice,
    SetupChoiceItem,
)

# AWS's sign-in client for developer tools, used by 'aws login'.
AWS_SIGN_IN_CLIENT_ID = "arn:aws:signin:::devtools/same-device"
# The region of the sign-in service used (not of the bucket). The sign-in
# session is listed and revoked in this region too. Tested 2026-12-12.
AWS_SIGN_IN_REGION = "us-west-2"
AWS_SIGN_IN_REDIRECT_PATH = "/oauth/callback"
AWS_SIGN_IN_TIMEOUT_SECONDS = 300
# PKCE code verifier, as the AWS CLI makes it.
AWS_CODE_VERIFIER_LENGTH = 64
AWS_CODE_VERIFIER_CHARACTERS = string.ascii_letters + string.digits + "-._~"
# The sign-in's temporary credentials last about 15 minutes; new ones are
# requested when fewer than this many seconds are left.
AWS_CREDENTIALS_REFRESH_SECONDS = 300

# New buckets, IAM users and policies get AWS_NAME_PREFIX_CURRENT. Those made
# before the rename to OakChet Backup have AWS_NAME_PREFIX, and are still
# recognized.
AWS_NAME_PREFIX = "atbu"
AWS_NAME_PREFIX_CURRENT = "oakchet"
AWS_NAME_PREFIXES = (AWS_NAME_PREFIX_CURRENT, AWS_NAME_PREFIX)
AWS_BUCKET_NAME_RANDOM_BYTES = 6
AWS_BUCKET_SETTINGS_DESCRIPTION = (
    "versioning on (an overwritten file's old version is kept),\npublic access blocked"
)
AWS_USER_ACCESS_DESCRIPTION = "list, upload and read only (no delete, no old versions)"
# AWS allows at most 2 access keys per IAM user.
AWS_MAX_ACCESS_KEYS = 2
# The new access key can take a few seconds to work (seen: about 10).
AWS_NEW_KEY_ERROR_CODES = ("InvalidAccessKeyId", "AccessDenied")

# Bucket regions offered: those enabled in every account by default that
# libcloud's S3 driver (used by backups) supports. Any other region libcloud
# supports can be used by creating the bucket in the console first and
# choosing it here.
AWS_REGIONS = [
    ("us-west-2", "US West (Oregon)"),
    ("us-west-1", "US West (N. California)"),
    ("us-east-2", "US East (Ohio)"),
    ("us-east-1", "US East (N. Virginia)"),
    ("ca-central-1", "Canada (Central)"),
    ("sa-east-1", "South America (Sao Paulo)"),
    ("eu-west-1", "Europe (Ireland)"),
    ("eu-west-2", "Europe (London)"),
    ("eu-west-3", "Europe (Paris)"),
    ("eu-central-1", "Europe (Frankfurt)"),
    ("eu-north-1", "Europe (Stockholm)"),
    ("ap-south-1", "Asia Pacific (Mumbai)"),
    ("ap-southeast-1", "Asia Pacific (Singapore)"),
    ("ap-southeast-2", "Asia Pacific (Sydney)"),
    ("ap-northeast-1", "Asia Pacific (Tokyo)"),
    ("ap-northeast-2", "Asia Pacific (Seoul)"),
    ("ap-northeast-3", "Asia Pacific (Osaka)"),
]

# Suggested region by the PC's UTC offset (hours). Only a suggestion: the
# user confirms or picks another.
AWS_REGION_BY_UTC_OFFSET = {
    -10: "us-west-2",
    -9: "us-west-2",
    -8: "us-west-2",
    -7: "us-west-2",
    -6: "us-east-2",
    -5: "us-east-1",
    -4: "us-east-1",
    -3: "sa-east-1",
    0: "eu-west-2",
    1: "eu-central-1",
    2: "eu-north-1",
    5: "ap-south-1",
    6: "ap-south-1",
    7: "ap-southeast-1",
    8: "ap-southeast-1",
    9: "ap-northeast-1",
    10: "ap-southeast-2",
    11: "ap-southeast-2",
}


def validate_bucket_name(name: str) -> Optional[str]:
    # S3's rules, without dots (they break HTTPS to the bucket's host name).
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", name)
        or name.startswith(("xn--", "sthree-", "amzn-s3-demo-"))
        or name.endswith(("-s3alias", "--ol-s3", "--x-s3", "--table-s3"))
    ):
        return (
            f"Invalid bucket name: {name}\n"
            f"Use 3-63 lowercase letters, digits and hyphens; start and end with a "
            f"letter or digit."
        )
    return None


def validate_user_name(name: str) -> Optional[str]:
    if not re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,64}", name):
        return (
            f"Invalid IAM user name: {name}\n"
            f"Use 1-64 letters, digits and + = , . @ _ -"
        )
    return None


def user_name_from_storage_def_name(storage_def_name: str) -> str:
    name = re.sub(r"[^a-z0-9-]", "-", storage_def_name.lower())
    name = re.sub(r"-{2,}", "-", name).strip("-")
    return f"{AWS_NAME_PREFIX_CURRENT}-{name}"[:64].strip("-")


def user_policy_name(bucket_name: str, prefix: str = AWS_NAME_PREFIX_CURRENT) -> str:
    return f"{prefix}-{bucket_name}"


def user_policy_document(bucket_name: str) -> str:
    """The IAM user's inline policy: list the bucket, and upload and read its
    objects. No delete (of objects or versions), no reading old versions, no
    bucket changes. AbortMultipartUpload lets a failed upload be canceled; it
    cannot remove a finished object."""
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "ListTheBucket",
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket"],
                    "Resource": f"arn:aws:s3:::{bucket_name}",
                },
                {
                    "Sid": "UploadAndReadObjects",
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"],
                    "Resource": f"arn:aws:s3:::{bucket_name}/*",
                },
            ],
        }
    )


def suggest_region(utc_offset_seconds: int) -> str:
    hours = round(utc_offset_seconds / 3600)
    return AWS_REGION_BY_UTC_OFFSET.get(hours, AWS_REGIONS[0][0])


def is_region_supported_by_backups(region: str) -> bool:
    """True if libcloud's S3 driver, used by backups, supports the region."""
    # pylint: disable=import-outside-toplevel
    from libcloud.storage.drivers.s3 import REGION_TO_HOST_MAP

    return region in REGION_TO_HOST_MAP


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_code_verifier() -> str:
    return "".join(
        secrets.choice(AWS_CODE_VERIFIER_CHARACTERS) for _ in range(AWS_CODE_VERIFIER_LENGTH)
    )


def code_challenge_from_verifier(code_verifier: str) -> str:
    return _b64url(hashlib.sha256(code_verifier.encode("ascii")).digest())


def build_dpop_header(private_key, url: str) -> str:
    """A DPoP proof (RFC 9449) for a POST to url, signed with private_key (an
    EC P-256 key from 'cryptography'), as AWS's sign-in token endpoint
    requires. botocore has the same code, but private and needing awscrt."""
    # pylint: disable=import-outside-toplevel
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    public_numbers = private_key.public_key().public_numbers()
    header = {
        "typ": "dpop+jwt",
        "alg": "ES256",
        "jwk": {
            "kty": "EC",
            "crv": "P-256",
            "x": _b64url(public_numbers.x.to_bytes(32, "big")),
            "y": _b64url(public_numbers.y.to_bytes(32, "big")),
        },
    }
    payload = {"jti": str(uuid.uuid4()), "htm": "POST", "htu": url, "iat": int(time.time())}
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )
    der_signature = private_key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    # JWS ES256 wants the raw r || s, 32 bytes each, not DER.
    r, s = decode_dss_signature(der_signature)
    return f"{signing_input}.{_b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def _aws_error_code(ex: Exception) -> str:
    response = getattr(ex, "response", None) or {}
    return response.get("Error", {}).get("Code", "")


def _aws_error_text(ex: Exception) -> str:
    """AWS's error code and message, without the request details."""
    response = getattr(ex, "response", None)
    if not response:
        return str(ex)
    error = response.get("Error", {})
    return f"{error.get('Code')}: {error.get('Message')}"


@contextmanager
def _aws_errors(what: str):
    """Report an AWS error as 'Could not <what>: <code>: <message>'."""
    # pylint: disable=import-outside-toplevel
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        yield
    except (ClientError, BotoCoreError) as ex:
        raise InvalidCommandLineArgument(f"Could not {what}: {_aws_error_text(ex)}") from ex


class _SignInReplyReceiver:
    """A local web page (http://127.0.0.1:<port>/oauth/callback) that receives
    the sign-in's reply from the browser. Replies for another sign-in (a wrong
    state) are refused and ignored."""

    def __init__(self, expected_state: str):
        self.reply: dict = {}
        self.done = threading.Event()
        receiver = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # pylint: disable=invalid-name
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != AWS_SIGN_IN_REDIRECT_PATH:
                    self._send_text(404, "Not found.")
                    return
                query = urllib.parse.parse_qs(parsed.query)
                if query.get("state", [None])[0] != expected_state:
                    self._send_text(400, "This reply is not for the sign-in in progress.")
                    return
                receiver.reply = {name: values[0] for name, values in query.items()}
                result_text = "Signed in" if "code" in receiver.reply else "Sign-in failed"
                self._send_text(
                    200, f"{result_text}. You can close this tab and return to {PRODUCT_NAME}."
                )
                receiver.done.set()

            def _send_text(self, status: int, text: str):
                body = text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):  # pylint: disable=redefined-builtin
                # Keep the reply (it has the sign-in code) out of the console.
                pass

        self._server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.redirect_uri = (
            f"http://127.0.0.1:{self._server.server_port}{AWS_SIGN_IN_REDIRECT_PATH}"
        )
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def wait(self, timeout_seconds: float) -> Optional[dict]:
        """Returns the reply's query values, or None if none came in time."""
        if not self.done.wait(timeout_seconds):
            return None
        return self.reply

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def check_sign_in_reply(reply: Optional[dict]) -> str:
    """Returns the reply's authorization code, or raises if the sign-in did
    not succeed."""
    if reply is None:
        raise InvalidCommandLineArgument(
            f"No reply from the AWS sign-in within {AWS_SIGN_IN_TIMEOUT_SECONDS} seconds. "
            f"Nothing was created."
        )
    if "code" not in reply:
        description = f" {reply['error_description']}" if reply.get("error_description") else ""
        raise InvalidCommandLineArgument(
            f"AWS sign-in was canceled, or access was denied "
            f"({reply.get('error', 'no code')}).{description} Nothing was created."
        )
    return reply["code"]


@dataclass
class AwsBucket:
    name: str
    region: str


@dataclass
class AwsUser:
    name: str


class AwsApi:
    """The AWS calls used by setup. Create, read and list only."""

    def __init__(self):
        self._signin_client = None
        self._dpop_key = None
        self._access_token: dict = None
        self._refresh_token: str = None
        self._credentials_expire_time: float = None
        self._session_arn: str = None

    def _add_dpop_header(self, params, **kwargs):  # pylint: disable=unused-argument
        params["headers"]["DPoP"] = build_dpop_header(self._dpop_key, params["url"])

    def _get_base_sign_in_uri(self) -> str:
        """The sign-in host (e.g., https://us-west-2.signin.aws.amazon.com), as
        the AWS CLI finds it: resolve the token endpoint without sending."""
        # pylint: disable=import-outside-toplevel
        import botocore.awsrequest

        result = {}

        def _capture(params, **kwargs):  # pylint: disable=unused-argument
            parsed = urllib.parse.urlparse(params["url"])
            result["uri"] = f"{parsed.scheme}://{parsed.netloc}"
            return botocore.awsrequest.AWSResponse(None, 200, {}, None), {}

        self._signin_client.meta.events.register("before-call", _capture)
        try:
            self._signin_client.create_o_auth2_token(tokenInput={"clientId": " ", "grantType": " "})
        finally:
            self._signin_client.meta.events.unregister("before-call", _capture)
        return result["uri"]

    def sign_in(self) -> str:
        # pylint: disable=import-outside-toplevel
        import boto3
        import botocore
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError
        from cryptography.hazmat.primitives.asymmetric import ec

        # No credentials yet: the sign-in calls are unsigned.
        self._signin_client = boto3.session.Session().client(
            "signin",
            config=Config(region_name=AWS_SIGN_IN_REGION, signature_version=botocore.UNSIGNED),
        )
        self._dpop_key = ec.generate_private_key(ec.SECP256R1())
        self._signin_client.meta.events.register(
            "before-call.signin.CreateOAuth2Token", self._add_dpop_header
        )

        code_verifier = make_code_verifier()
        state = str(uuid.uuid4())
        receiver = _SignInReplyReceiver(expected_state=state)
        try:
            query = urllib.parse.urlencode(
                {
                    "response_type": "code",
                    "client_id": AWS_SIGN_IN_CLIENT_ID,
                    "state": state,
                    "code_challenge_method": "SHA-256",
                    "scope": "openid",
                    "redirect_uri": receiver.redirect_uri,
                },
                quote_via=urllib.parse.quote,
            )
            authorize_url = (
                f"{self._get_base_sign_in_uri()}/v1/authorize?{query}"
                f"&code_challenge={code_challenge_from_verifier(code_verifier)}"
            )
            print(f"If the browser did not open, open this address to sign in:\n{authorize_url}")
            sign_in_start_time = int(time.time())
            webbrowser.open(authorize_url)
            code = check_sign_in_reply(receiver.wait(AWS_SIGN_IN_TIMEOUT_SECONDS))
        finally:
            receiver.close()

        try:
            response = self._signin_client.create_o_auth2_token(
                tokenInput={
                    "clientId": AWS_SIGN_IN_CLIENT_ID,
                    "grantType": "authorization_code",
                    "code": code,
                    "codeVerifier": code_verifier,
                    "redirectUri": receiver.redirect_uri,
                }
            )
        except (ClientError, BotoCoreError) as ex:
            raise InvalidCommandLineArgument(
                f"AWS sign-in failed: {_aws_error_text(ex)} Nothing was created.\n"
                f"If you signed in as an IAM user, it needs the "
                f"SignInLocalDevelopmentAccess policy."
            ) from ex
        self._set_tokens(response["tokenOutput"])

        with _aws_errors("get the signed-in identity"):
            identity = self._client("sts").get_caller_identity()
        self._session_arn = self._find_session_arn(sign_in_start_time)
        return identity["Arn"]

    def _set_tokens(self, token_output: dict):
        self._access_token = token_output["accessToken"]
        self._refresh_token = token_output["refreshToken"]
        self._credentials_expire_time = time.monotonic() + token_output["expiresIn"]

    def _find_session_arn(self, sign_in_start_time: int) -> Optional[str]:
        """This sign-in's session (to revoke it when setup ends): the one
        session from atbu's sign-in client issued since the sign-in started.
        (The ID token's session_arn claim is the user's ARN, not the
        session's.)"""
        try:
            sessions = self._client("signin", AWS_SIGN_IN_REGION).list_sessions(
                clientId=AWS_SIGN_IN_CLIENT_ID, issuedAfter=sign_in_start_time, status="ACTIVE"
            )["items"]
        except Exception as ex:  # pylint: disable=broad-except
            logging.debug(f"Could not list the AWS sign-in sessions: {_aws_error_text(ex)}")
            return None
        if len(sessions) != 1:
            # Another sign-in at the same moment: do not guess which is ours.
            logging.debug(f"Found {len(sessions)} new AWS sign-in sessions, expected 1.")
            return None
        return sessions[0]["sessionArn"]

    def _refresh_credentials(self):
        response = self._signin_client.create_o_auth2_token(
            tokenInput={
                "clientId": AWS_SIGN_IN_CLIENT_ID,
                "refreshToken": self._refresh_token,
                "grantType": "refresh_token",
            }
        )
        self._set_tokens(response["tokenOutput"])

    def _client(self, service_name: str, region: str = AWS_SIGN_IN_REGION):
        """A client using the sign-in's credentials, refreshed if they expire
        soon."""
        # pylint: disable=import-outside-toplevel
        import boto3

        if time.monotonic() > self._credentials_expire_time - AWS_CREDENTIALS_REFRESH_SECONDS:
            with _aws_errors("refresh the AWS sign-in"):
                self._refresh_credentials()
        return boto3.session.Session(
            aws_access_key_id=self._access_token["accessKeyId"],
            aws_secret_access_key=self._access_token["secretAccessKey"],
            aws_session_token=self._access_token["sessionToken"],
            region_name=region,
        ).client(service_name)

    def sign_out(self):
        """Revoke the sign-in session, so it cannot get new credentials, and
        forget the sign-in. Does nothing if not signed in. Never raises: a
        failure is reported."""
        if self._access_token is None:
            return
        session_arn = self._session_arn
        try:
            if session_arn is None:
                raise RuntimeError("the sign-in session could not be identified")
            result = self._client("signin", AWS_SIGN_IN_REGION).batch_revoke_sessions(
                sessionArns=[session_arn], reason=f"{PRODUCT_NAME} cloud setup finished"
            )
            errors = result.get("errors", [])
            if errors:
                raise RuntimeError(f"{errors[0].get('code')}: {errors[0].get('message')}")
        except Exception as ex:  # pylint: disable=broad-except
            logging.debug(f"Revoking the AWS sign-in session failed: {_aws_error_text(ex)}")
            print(f"Could not revoke the AWS sign-in session ({_aws_error_text(ex)}).")
            print(f"{PRODUCT_NAME} does not keep the sign-in, and its temporary credentials expire")
            print(f"within 15 minutes.")
            return
        finally:
            self._access_token = None
            self._refresh_token = None
            self._session_arn = None
            self._dpop_key = None
        print(f"Signed out: the AWS sign-in session of {PRODUCT_NAME} was revoked.")

    def list_buckets(self) -> list[AwsBucket]:
        buckets: list[AwsBucket] = []
        with _aws_errors("list buckets"):
            s3 = self._client("s3")
            for page in s3.get_paginator("list_buckets").paginate():
                for b in page.get("Buckets", []):
                    region = b.get("BucketRegion")
                    if not region:
                        # No location constraint means us-east-1.
                        location = s3.get_bucket_location(Bucket=b["Name"])
                        region = location.get("LocationConstraint") or "us-east-1"
                    buckets.append(AwsBucket(name=b["Name"], region=region))
        return buckets

    def is_bucket_name_available(self, name: str) -> bool:
        """Bucket names are unique across all of AWS."""
        # pylint: disable=import-outside-toplevel
        from botocore.exceptions import ClientError

        try:
            self._client("s3").head_bucket(Bucket=name)
        except ClientError as ex:
            # 404: no such bucket. 403: someone else's. 301: in another region.
            return _aws_error_code(ex) in ("404", "NoSuchBucket")
        # One of the user's.
        return False

    def get_bucket_versioning(self, name: str, region: str) -> Optional[str]:
        """'Enabled', 'Suspended', or None (never turned on)."""
        with _aws_errors(f"get the versioning of bucket {name}"):
            return self._client("s3", region).get_bucket_versioning(Bucket=name).get("Status")

    def create_bucket(self, name: str, region: str):
        """Create the bucket, block public access, and turn on versioning."""
        # pylint: disable=import-outside-toplevel
        from botocore.exceptions import ClientError

        s3 = self._client("s3", region)
        create_args = {"Bucket": name}
        if region != "us-east-1":
            # us-east-1 is the default and must not be given.
            create_args["CreateBucketConfiguration"] = {"LocationConstraint": region}
        try:
            s3.create_bucket(**create_args)
        except ClientError as ex:
            if _aws_error_code(ex) in ("BucketAlreadyExists", "BucketAlreadyOwnedByYou"):
                raise InvalidCommandLineArgument(f"The bucket already exists: {name}") from ex
            raise InvalidCommandLineArgument(
                f"Could not create bucket {name}: {_aws_error_text(ex)}"
            ) from ex
        with _aws_errors(f"block public access to bucket {name}"):
            s3.put_public_access_block(
                Bucket=name,
                PublicAccessBlockConfiguration={
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
            )
        with _aws_errors(f"turn on versioning for bucket {name}"):
            s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})

    def list_users(self) -> list[AwsUser]:
        users: list[AwsUser] = []
        with _aws_errors("list IAM users"):
            for page in self._client("iam").get_paginator("list_users").paginate():
                users.extend(AwsUser(name=u["UserName"]) for u in page.get("Users", []))
        return users

    def count_access_keys(self, user_name: str) -> int:
        with _aws_errors(f"list the access keys of IAM user {user_name}"):
            keys = self._client("iam").list_access_keys(UserName=user_name)
        return len(keys.get("AccessKeyMetadata", []))

    def has_user_policy(self, user_name: str, policy_name: str) -> bool:
        # pylint: disable=import-outside-toplevel
        from botocore.exceptions import ClientError

        try:
            self._client("iam").get_user_policy(UserName=user_name, PolicyName=policy_name)
        except ClientError as ex:
            if _aws_error_code(ex) == "NoSuchEntity":
                return False
            raise InvalidCommandLineArgument(
                f"Could not check the policies of IAM user {user_name}: {_aws_error_text(ex)}"
            ) from ex
        return True

    def create_user(self, user_name: str, bucket_name: str):
        # pylint: disable=import-outside-toplevel
        from botocore.exceptions import ClientError

        try:
            self._client("iam").create_user(
                UserName=user_name,
                # Tag values allow letters, digits, spaces and _ . : / = + - @
                # only (no commas).
                Tags=[{"Key": "created-by", "Value": f"{PRODUCT_NAME} cloud setup for bucket {bucket_name}"}],
            )
        except ClientError as ex:
            if _aws_error_code(ex) == "EntityAlreadyExists":
                raise InvalidCommandLineArgument(
                    f"The IAM user already exists: {user_name}"
                ) from ex
            raise InvalidCommandLineArgument(
                f"Could not create IAM user {user_name}: {_aws_error_text(ex)}"
            ) from ex

    def add_user_policy(self, user_name: str, policy_name: str, policy_document: str):
        """Add an inline policy to the user. Refuses to replace one of the
        same name (IAM's PutUserPolicy would)."""
        if self.has_user_policy(user_name, policy_name):
            raise InvalidCommandLineArgument(
                f"IAM user {user_name} already has a policy named {policy_name}."
            )
        with _aws_errors(f"add policy {policy_name} to IAM user {user_name}"):
            self._client("iam").put_user_policy(
                UserName=user_name, PolicyName=policy_name, PolicyDocument=policy_document
            )

    def create_access_key(self, user_name: str) -> tuple[str, str]:
        """Returns the new access key's (ID, secret)."""
        with _aws_errors(f"create an access key for IAM user {user_name}"):
            key = self._client("iam").create_access_key(UserName=user_name)["AccessKey"]
        return key["AccessKeyId"], key["SecretAccessKey"]

    def _limited_s3_client(self, access_key_id: str, secret_access_key: str, region: str):
        # pylint: disable=import-outside-toplevel
        import boto3

        return boto3.session.Session(
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region,
        ).client("s3")

    def wait_for_key(
        self, access_key_id: str, secret_access_key: str, bucket_name: str, region: str
    ):
        """Wait until the new access key can list the bucket, so the first
        backup does not fail while the key and policy take effect. Only lists:
        nothing is uploaded."""
        # pylint: disable=import-outside-toplevel
        from botocore.exceptions import ClientError

        s3 = self._limited_s3_client(access_key_id, secret_access_key, region)
        waiter = PropagationWaiter("Waiting for the backup credential to be ready...")
        while True:
            try:
                s3.list_objects_v2(Bucket=bucket_name, MaxKeys=1)
                return
            except ClientError as ex:
                # InvalidAccessKeyId: the new key is not known yet.
                # AccessDenied: the new policy is not in effect yet.
                if _aws_error_code(ex) not in AWS_NEW_KEY_ERROR_CODES:
                    raise InvalidCommandLineArgument(
                        f"The backup credential could not list the bucket: "
                        f"{_aws_error_text(ex)}"
                    ) from ex
                if waiter.is_timed_out():
                    raise InvalidCommandLineArgument(
                        f"The backup credential did not take effect within "
                        f"{CLOUD_PROPAGATION_TIMEOUT_SECONDS} seconds: {_aws_error_text(ex)}"
                    ) from ex
                logging.debug(f"Waiting for the backup credential: {_aws_error_text(ex)}")
                waiter.wait()


class AwsCloudSetupProvider(CloudSetupProvider):
    def __init__(
        self,
        storage_def_name: str,
        api: AwsApi,
        utc_offset_seconds: int = None,
    ):
        self.storage_def_name = storage_def_name
        self.api = api
        if utc_offset_seconds is None:
            utc_offset_seconds = time.localtime().tm_gmtoff
        self.utc_offset_seconds = utc_offset_seconds

        self._buckets: list[AwsBucket] = None
        self._users: list[AwsUser] = None
        self._all_user_names: list[str] = None

        self.bucket: str = None
        self.is_new_bucket = False
        self.region: str = None
        self.user_name: str = None
        self.is_new_user = False
        self.has_policy = False
        # The name of the user's existing policy for the bucket, if it has one.
        self.existing_policy_name: str = None

    @property
    def display_name(self) -> str:
        return "AWS"

    def sign_in(self) -> str:
        return self.api.sign_in()

    def sign_out(self):
        self.api.sign_out()

    def _generate_bucket_name(self) -> str:
        for _ in range(20):
            name = f"{AWS_NAME_PREFIX_CURRENT}-{secrets.token_hex(AWS_BUCKET_NAME_RANDOM_BYTES)}"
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
                f"Names are unique across all of AWS. Choose another."
            )
        return None

    def _validate_new_user_name(self, name: str) -> Optional[str]:
        error_message = validate_user_name(name)
        if error_message is not None:
            return error_message
        if name.lower() in [n.lower() for n in self._all_user_names]:
            return (
                f"An IAM user named {name} already exists and was not made by {PRODUCT_NAME}. "
                f"Choose another name."
            )
        return None

    def next_choice(self) -> Optional[SetupChoice]:
        if self.bucket is None:
            if self._buckets is None:
                self._buckets = self.api.list_buckets()
            # A bucket holds one backup destination, so the default is a new one.
            return SetupChoice(
                key="bucket",
                title="Bucket",
                items=[
                    SetupChoiceItem(value=b.name, description=f"{b.name} ({b.region})")
                    for b in self._buckets
                ],
                default_value=self._generate_bucket_name(),
                allow_new=True,
                new_name_hint=(
                    "Names: 3-63 lowercase letters, digits and hyphens, unique across AWS."
                ),
                validate_new=self._validate_new_bucket_name,
            )

        if self.region is None:
            return SetupChoice(
                key="region",
                title=f"Region for the new bucket '{self.bucket}'",
                items=[
                    SetupChoiceItem(value=name, description=f"{display_name} ({name})")
                    for name, display_name in AWS_REGIONS
                ],
                default_value=suggest_region(self.utc_offset_seconds),
            )

        if self.user_name is None:
            if self._users is None:
                all_users = self.api.list_users()
                self._all_user_names = [u.name for u in all_users]
                # Only atbu's own IAM users are offered, never others.
                self._users = [u for u in all_users if u.name.startswith(AWS_NAME_PREFIXES)]
            default_value = user_name_from_storage_def_name(self.storage_def_name)
            if default_value.lower() in [n.lower() for n in self._all_user_names]:
                default_value = f"{default_value[:59]}-{secrets.token_hex(2)}"
            return SetupChoice(
                key="user",
                title="IAM user (the backup credential's identity)",
                items=[SetupChoiceItem(value=u.name, description=u.name) for u in self._users],
                default_value=default_value,
                allow_new=True,
                new_name_hint="Names: 1-64 letters, digits and + = , . @ _ -",
                validate_new=self._validate_new_user_name,
            )

        return None

    def set_answer(self, choice: SetupChoice, answer: SetupAnswer):
        if choice.key == "bucket":
            self.bucket = answer.value
            self.is_new_bucket = answer.is_new
            if not answer.is_new:
                # An existing bucket keeps its own region.
                self.region = next(b.region for b in self._buckets if b.name == answer.value)
        elif choice.key == "region":
            self.region = answer.value
        elif choice.key == "user":
            self.user_name = answer.value
            self.is_new_user = answer.is_new
        else:
            raise ValueError(f"Unexpected setup choice: {choice.key}")

    def check_plan(self):
        if not self.is_new_bucket:
            # An existing bucket is used as it is: setup does not change it.
            if not is_region_supported_by_backups(self.region):
                raise InvalidCommandLineArgument(
                    f"Bucket {self.bucket} is in region {self.region}, which {PRODUCT_NAME} S3 "
                    f"backups do not support yet. Choose another bucket, or a new one."
                )
            versioning = self.api.get_bucket_versioning(self.bucket, self.region)
            if versioning != "Enabled":
                raise InvalidCommandLineArgument(
                    f"Bucket {self.bucket} does not have versioning on, which protects "
                    f"backups from being overwritten. Setup does not change an existing "
                    f"bucket: turn on versioning in the AWS console (bucket > Properties "
                    f"> Bucket Versioning), or choose another bucket, or a new one."
                )
        if not self.is_new_user:
            key_count = self.api.count_access_keys(self.user_name)
            if key_count >= AWS_MAX_ACCESS_KEYS:
                raise InvalidCommandLineArgument(
                    f"IAM user {self.user_name} already has {key_count} access keys, the "
                    f"most AWS allows.\n"
                    f"Choose another IAM user, or a new one."
                )
            # A policy made before the rename keeps its name.
            for prefix in AWS_NAME_PREFIXES:
                policy_name = user_policy_name(self.bucket, prefix)
                if self.api.has_user_policy(self.user_name, policy_name):
                    self.has_policy = True
                    self.existing_policy_name = policy_name
                    break

    @property
    def policy_name(self) -> str:
        if self.existing_policy_name is not None:
            return self.existing_policy_name
        return user_policy_name(self.bucket)

    def describe_plan(self) -> list[str]:
        lines = []
        if self.is_new_bucket:
            lines.append(
                f"Create bucket '{self.bucket}' in {self.region}:\n"
                f"{AWS_BUCKET_SETTINGS_DESCRIPTION}."
            )
        else:
            lines.append(f"Use existing bucket '{self.bucket}' ({self.region}, versioning on).")
        if self.is_new_user:
            lines.append(f"Create IAM user '{self.user_name}'.")
        else:
            lines.append(f"Use existing IAM user '{self.user_name}'.")
        if self.has_policy:
            lines.append(
                f"Keep the IAM user's existing policy '{self.policy_name}'\n"
                f"for this bucket as it is."
            )
        else:
            lines.append(
                f"Give the IAM user access to this bucket only:\n"
                f"{AWS_USER_ACCESS_DESCRIPTION}\n"
                f"(inline policy '{self.policy_name}')."
            )
        lines.append("Create an access key for the IAM user: the credential backups will use.")
        return lines

    def apply(self) -> CloudSetupResult:
        if self.is_new_bucket:
            print(f"Creating bucket '{self.bucket}'...")
            self.api.create_bucket(self.bucket, self.region)
        if self.is_new_user:
            print(f"Creating IAM user '{self.user_name}'...")
            self.api.create_user(self.user_name, self.bucket)
        if not self.has_policy:
            print(f"Giving the IAM user access to bucket '{self.bucket}'...")
            self.api.add_user_policy(
                self.user_name, self.policy_name, user_policy_document(self.bucket)
            )
        print(f"Creating the access key...")
        access_key_id, secret_access_key = self.api.create_access_key(self.user_name)
        print(f"Checking the backup credential (can take a minute)...")
        self.api.wait_for_key(access_key_id, secret_access_key, self.bucket, self.region)
        print(f"Backup credential created: {AWS_USER_ACCESS_DESCRIPTION}.")
        print(f"To revoke it, delete the access key {access_key_id} of this IAM user in")
        print(f"the AWS console (IAM > Users > the user > Security credentials):")
        print(f"    {self.user_name}")
        return CloudSetupResult(
            interface=CONFIG_INTERFACE_TYPE_LIBCLOUD,
            provider="s3",
            container=self.bucket,
            storage_key=access_key_id,
            storage_secret=secret_access_key,
            other_driver_kv_pairs={CONFIG_VALUE_NAME_DRIVER_STORAGE_REGION: self.region},
        )
