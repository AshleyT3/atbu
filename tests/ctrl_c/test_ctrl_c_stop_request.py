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
r"""The shared Ctrl+C handling used by backup, restore and verify: the first
Ctrl+C asks to stop, the second says what the stop is waiting for, the third
stops without waiting and puts back the prior handler. The Ctrl+C presses are
simulated by calling the handler, so no console signal is sent.
"""

import logging
import signal

import pytest

from oakchet_backup.backup.backup_core import CtrlCStopRequest


@pytest.mark.parametrize(
    "kwargs,expected_second_press",
    [
        (
            {"operation_name": "restore"},
            "Ctrl+C: still stopping, waiting for the files in progress to finish. "
            "Press Ctrl+C again to stop without waiting (files in progress may be "
            "left incomplete).",
        ),
        (
            {
                "operation_name": "backup",
                "waiting_for": "test waiting text",
                "no_wait_risk": "test risk text",
            },
            "Ctrl+C: still stopping, waiting for test waiting text. "
            "Press Ctrl+C again to stop without waiting (test risk text).",
        ),
    ],
)
def test_three_presses(caplog, kwargs, expected_second_press):
    prior_handler = signal.getsignal(signal.SIGINT)
    ctrl_c = CtrlCStopRequest(**kwargs)
    ctrl_c.install()
    try:
        assert signal.getsignal(signal.SIGINT) == ctrl_c._on_ctrl_c
        with caplog.at_level(logging.WARNING):
            ctrl_c._on_ctrl_c(signal.SIGINT, None)
            assert ctrl_c.is_stop_requested
            assert (
                f"Ctrl+C: stopping the {kwargs['operation_name']} after the files "
                f"in progress finish..." in caplog.text
            )
            ctrl_c._on_ctrl_c(signal.SIGINT, None)
            assert expected_second_press in caplog.text
            with pytest.raises(KeyboardInterrupt):
                ctrl_c._on_ctrl_c(signal.SIGINT, None)
        assert signal.getsignal(signal.SIGINT) == prior_handler
    finally:
        ctrl_c.uninstall()
    assert signal.getsignal(signal.SIGINT) == prior_handler
