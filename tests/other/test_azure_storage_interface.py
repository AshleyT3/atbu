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
r"""Azure storage interface tests. These tests do not use the network: a
stand-in transport answers each request.
"""

import functools
import logging

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.core.pipeline.transport import HttpTransport

# Not public, used to create a response without the network.
from azure.core.rest._http_response_impl import HttpResponseImpl

import oakchet_backup.backup.storage_interface.azure as azure_interface
from oakchet_backup.backup.constants import (
    CONFIG_PASSWORD_KIND_ACTUAL,
    CONFIG_PASSWORD_TYPE,
    CONFIG_SECTION_DRIVER,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY,
    CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET,
)

AZURE_HTTP_LOGGER_NAME = "azure.core.pipeline.policies.http_logging_policy"


class _NotFoundTransport(HttpTransport):
    """Answers each request with 404 Not Found."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def open(self):
        pass

    def close(self):
        pass

    def send(self, request, **kwargs):
        response = HttpResponseImpl(
            request=request,
            internal_response=None,
            status_code=404,
            reason="Not Found",
            content_type="application/xml",
            headers={"x-ms-error-code": "BlobNotFound"},
            stream_download_generator=None,
        )
        response._content = b""  # pylint: disable=protected-access
        response._is_closed = True  # pylint: disable=protected-access
        return response


@pytest.mark.parametrize("log_level", [logging.INFO, logging.DEBUG])
def test_azure_http_logging_is_debug(monkeypatch, caplog, log_level):
    monkeypatch.setattr(
        azure_interface,
        "BlobServiceClient",
        functools.partial(
            azure_interface.BlobServiceClient,
            transport=_NotFoundTransport(),
            retry_total=0,
        ),
    )
    caplog.set_level(log_level)
    # Test data only.
    storage_interface = azure_interface.AzureStorageInterface(
        storage_def={
            CONFIG_SECTION_DRIVER: {
                CONFIG_VALUE_NAME_DRIVER_STORAGE_KEY: "testaccount",
                CONFIG_VALUE_NAME_DRIVER_STORAGE_SECRET: "dGVzdA==",
                CONFIG_PASSWORD_TYPE: CONFIG_PASSWORD_KIND_ACTUAL,
            }
        }
    )

    with pytest.raises(ResourceNotFoundError):
        storage_interface.blob_service_client.get_container_client(
            "test-container"
        ).get_blob_client("test-blob").get_blob_properties()

    # Each HTTP request and response is logged at DEBUG, not at INFO, which
    # would be console output.
    http_records = [r for r in caplog.records if r.name == AZURE_HTTP_LOGGER_NAME]
    assert all(r.levelno == logging.DEBUG for r in http_records)
    assert any("Request URL:" in r.getMessage() for r in http_records) == (
        log_level == logging.DEBUG
    )
