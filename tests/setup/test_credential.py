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

# pylint: disable=unused-argument
# pylint: disable=unused-variable
# pylint: disable=unused-import
# pylint: disable=wrong-import-position

import base64
import os
from pathlib import Path
import logging
from pytest import (
    LogCaptureFixture,
    CaptureFixture,
    fail,
    raises,
    Pytester,
    FixtureRequest,
    Config,
    RunResult,
    ExitCode,
)
import pytest
from oakchet_backup.backup.constants import (
    DEFAULT_AES_KEY_BIT_LENGTH,
    CONFIG_PASSWORD_KIND_ACTUAL,
)

from oakchet_backup.backup.exception import (
    PasswordAuthenticationFailure,
    CredentialInvalid,
)
from oakchet_backup.backup.credentials import (
    CredentialByteArray,
    Credential,
    CredentialAesKey,
    DescribedCredential,
)

LOGGER = logging.getLogger(__name__)

# import pdb; pdb.set_trace()
# import pdb; pdb.set_trace()

SIMPLE_SECRET = "secret-1234567890!"
SIMPLE_PASSWORD = "1234567890abcdefghij$"


def setup_module(module):  # pylint: disable=unused-argument
    pass


def teardown_module(module):  # pylint: disable=unused-argument
    pass


def test_credential():
    cred1 = Credential(
        the_key=CredentialByteArray.create_from_string(SIMPLE_SECRET),
        password=CredentialByteArray.create_from_string(SIMPLE_PASSWORD),
    )
    cred1.encrypt_key()
    enc_key_bytes = cred1.get_enc_key_material_as_bytes()

    cred2 = Credential.create_credential_from_bytes(enc_key_bytes)
    assert isinstance(cred2, Credential)
    assert cred1.the_key != cred2.the_key
    cred2.set(password=SIMPLE_PASSWORD)
    cred2.decrypt_key()
    assert cred1.the_key == cred2.the_key

    cred2b = Credential.create_credential_from_bytes(
        cred2.get_unenc_key_material_as_bytes()
    )
    assert isinstance(cred2b, Credential)
    assert cred2.the_key == cred2b.the_key

    cred3 = Credential.create_credential_from_bytes(enc_key_bytes)
    assert isinstance(cred3, Credential)
    assert cred1.the_key != cred3.the_key
    cred3.set(password=SIMPLE_PASSWORD + "-incorrect")
    with pytest.raises(PasswordAuthenticationFailure):
        cred3.decrypt_key()
    assert cred1.the_key != cred3.the_key

    cred4 = Credential(
        password=CredentialByteArray.create_from_string(SIMPLE_PASSWORD),
        iv=cred1.iv,
        password_auth_hash=cred1.password_auth_hash,
        salt=cred1.salt,
        encrypted_key=cred1.encrypted_key,
    )
    assert cred1.the_key != cred4.the_key
    cred4.decrypt_key()
    assert cred1.the_key == cred4.the_key


def test_credential_AES():
    the_key = CredentialByteArray(os.urandom(DEFAULT_AES_KEY_BIT_LENGTH // 8))
    cred1 = CredentialAesKey(
        the_key=the_key,
        password=CredentialByteArray.create_from_string(SIMPLE_PASSWORD),
    )
    cred1.encrypt_key()
    enc_key_bytes = cred1.get_enc_key_material_as_bytes()

    cred2 = CredentialAesKey.create_credential_from_bytes(enc_key_bytes)
    assert isinstance(cred2, CredentialAesKey)
    assert cred1.the_key != cred2.the_key
    cred2.set(password=SIMPLE_PASSWORD)
    cred2.decrypt_key()
    assert cred1.the_key == cred2.the_key

    cred2b = CredentialAesKey.create_credential_from_bytes(
        cred2.get_unenc_key_material_as_bytes()
    )
    assert isinstance(cred2b, CredentialAesKey)
    assert cred2.the_key == cred2b.the_key

    cred3 = CredentialAesKey.create_credential_from_bytes(enc_key_bytes)
    assert isinstance(cred3, CredentialAesKey)
    assert cred1.the_key != cred3.the_key
    cred3.set(password=SIMPLE_PASSWORD + "-incorrect")
    with pytest.raises(PasswordAuthenticationFailure):
        cred3.decrypt_key()
    assert cred1.the_key != cred3.the_key

    cred4 = Credential(
        password=CredentialByteArray.create_from_string(SIMPLE_PASSWORD),
        iv=cred1.iv,
        password_auth_hash=cred1.password_auth_hash,
        salt=cred1.salt,
        encrypted_key=cred1.encrypted_key,
    )
    assert cred1.the_key != cred4.the_key
    cred4.decrypt_key()
    assert cred1.the_key == cred4.the_key


def test_credential_AES_create_key():
    cred1 = CredentialAesKey()
    cred1.create_key()
    cred1.set(password=SIMPLE_PASSWORD)
    cred1.encrypt_key()
    enc_key_bytes = cred1.get_enc_key_material_as_bytes()

    cred2 = CredentialAesKey.create_credential_from_bytes(enc_key_bytes)
    assert isinstance(cred2, CredentialAesKey)
    assert cred1.the_key != cred2.the_key
    cred2.set(password=SIMPLE_PASSWORD)
    cred2.decrypt_key()
    assert cred1.the_key == cred2.the_key

    cred3 = CredentialAesKey()
    cred3b = CredentialAesKey()
    cred3.create_key()
    cred3b.create_key()
    assert cred1.the_key != cred3.the_key
    assert cred3.the_key != cred3b.the_key


def test_credential_AES_init_keeps_values():
    key_bytes = os.urandom(DEFAULT_AES_KEY_BIT_LENGTH // 8)
    cred = CredentialAesKey(
        the_key=CredentialByteArray(key_bytes),
        password=CredentialByteArray.create_from_string(SIMPLE_PASSWORD),
    )
    assert cred.the_key == key_bytes
    assert cred.password == SIMPLE_PASSWORD.encode("utf-8")
    assert cred.key_bit_size == DEFAULT_AES_KEY_BIT_LENGTH
    assert cred.key_byte_size == DEFAULT_AES_KEY_BIT_LENGTH // 8

    cred128 = CredentialAesKey(key_bit_size=128)
    assert cred128.key_bit_size == 128
    assert cred128.key_byte_size == 16


def test_credential_clear():
    cred = CredentialAesKey()
    cred.create_key()
    cred.set(password=SIMPLE_PASSWORD)
    cred.encrypt_key()

    arrays = [getattr(cred, name) for name in Credential.attr_name_list]
    for a in arrays:
        assert isinstance(a, CredentialByteArray)
        assert len(a) > 0
        assert a != bytearray(len(a))

    cred.clear()

    for name in Credential.attr_name_list:
        assert getattr(cred, name) is None
    for a in arrays:
        assert a == bytearray(len(a))


def test_described_credential_unknown_name():
    cred = Credential(the_key=CredentialByteArray.create_from_string(SIMPLE_SECRET))
    cba_base64 = CredentialByteArray(
        base64.b64encode(cred.get_unenc_key_material_as_bytes())
    )
    with pytest.raises(CredentialInvalid):
        DescribedCredential.create_from_base64(
            config_name="test-storage-def",
            credential_name="test-unknown-credential-name",
            password_type_code=CONFIG_PASSWORD_KIND_ACTUAL[0],
            cba_password_base64=cba_base64,
        )
