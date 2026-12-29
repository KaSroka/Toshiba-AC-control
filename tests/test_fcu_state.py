import asyncio
import json
import logging
import typing as t
from unittest import mock

import pytest

from toshiba_ac.device import ToshibaAcDevice
from toshiba_ac.device.fcu_state import ToshibaAcFcuState, _warn_unknown_raw
from toshiba_ac.device.properties import ToshibaAcMeritA, ToshibaAcMode, ToshibaAcStatus, ToshibaAcSwingMode

# Reported by a RAS-B16N4KVRG-E: off, cool, 23 degrees, swing code 0x31 in the fifth byte
STATE = "31421741316400101a7ffe0b00001002000000"

ENUM_CONVERTERS = [
    ToshibaAcFcuState.AcStatus,
    ToshibaAcFcuState.AcMode,
    ToshibaAcFcuState.AcFanMode,
    ToshibaAcFcuState.AcSwingMode,
    ToshibaAcFcuState.AcPowerSelection,
    ToshibaAcFcuState.AcMeritA,
    ToshibaAcFcuState.AcMeritB,
    ToshibaAcFcuState.AcAirPureIon,
    ToshibaAcFcuState.AcSelfCleaning,
]


def make_device(state: str, merit_feature: str = "7c03") -> ToshibaAcDevice:
    amqp_api = mock.AsyncMock()
    return ToshibaAcDevice("AC", "device", "id", "unique", state, "5.0.00", merit_feature, "3", amqp_api, mock.Mock())


def sent_state(device: ToshibaAcDevice) -> str:
    message = t.cast(mock.AsyncMock, device.amqp_api.send_message).call_args.args[0]
    return str(json.loads(message.replace("'", '"'))["payload"]["data"])


@pytest.mark.parametrize(
    "raw, mode",
    [
        (0x31, ToshibaAcSwingMode.OFF),
        (0x54, ToshibaAcSwingMode.FIXED_5),
        (0x60, ToshibaAcSwingMode.HADA_CARE_FLOW),
        (0x80, ToshibaAcSwingMode.LOUVER_OFF),
        (0x81, ToshibaAcSwingMode.LOUVER_UD_TOP),
        (0x98, ToshibaAcSwingMode.LOUVER_LR_CENTER),
        (0x89, ToshibaAcSwingMode.LOUVER_TOP_LEFT_MAX),
        (0xAD, ToshibaAcSwingMode.LOUVER_BOTTOM_RIGHT_MAX),
        (0x9E, ToshibaAcSwingMode.LOUVER_SWING_UD),
        (0xB1, ToshibaAcSwingMode.LOUVER_SWING_LR),
        (0xB6, ToshibaAcSwingMode.LOUVER_SWING_BOTH),
    ],
)
def test_swing_codes(raw: int, mode: ToshibaAcSwingMode) -> None:
    assert ToshibaAcFcuState.AcSwingMode.from_raw(raw) == mode
    assert ToshibaAcFcuState.AcSwingMode.to_raw(mode) == raw


def test_every_swing_mode_round_trips() -> None:
    for mode in ToshibaAcSwingMode:
        assert ToshibaAcFcuState.AcSwingMode.from_raw(ToshibaAcFcuState.AcSwingMode.to_raw(mode)) == mode


@pytest.mark.parametrize("converter", ENUM_CONVERTERS)
def test_unknown_code_is_none(converter: t.Any) -> None:
    assert converter.from_raw(0xEE).name == "NONE"


def test_unknown_code_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    _warn_unknown_raw.cache_clear()
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            ToshibaAcFcuState.AcSwingMode.from_raw(0xEE)
    assert [r.getMessage() for r in caplog.records] == ["Unknown ToshibaAcSwingMode code 0xee, treating it as NONE"]


def test_state_with_unknown_codes_can_be_printed() -> None:
    assert "AcStatus: NONE" in str(ToshibaAcFcuState.from_hex_state("ee" * 19))


def test_command_leaves_unknown_codes_untouched() -> None:
    # Mode, swing and merit A are all unknown here
    device = make_device("30ee1741ee64" + "0e" + STATE[14:])
    asyncio.run(device.set_ac_status(ToshibaAcStatus.OFF))

    sent = ToshibaAcFcuState.from_hex_state(sent_state(device))
    assert sent.ac_status == ToshibaAcStatus.OFF
    assert sent.ac_mode == ToshibaAcMode.NONE
    assert sent.ac_swing_mode == ToshibaAcSwingMode.NONE
    assert sent.ac_merit_a == ToshibaAcMeritA.NONE


@pytest.mark.parametrize("merit_feature, supported", [("7c03", False), ("7c0f", True), ("7c1f", True)])
def test_hada_is_offered_only_with_its_merit_bits(merit_feature: str, supported: bool) -> None:
    device = make_device(STATE, merit_feature)
    assert (ToshibaAcSwingMode.HADA_CARE_FLOW in device.supported.ac_swing_mode) == supported

    asyncio.run(device.set_ac_swing_mode(ToshibaAcSwingMode.HADA_CARE_FLOW))
    assert sent_state(device)[8:10] == ("60" if supported else "ff")


def test_louver_mode_is_reported_but_not_sent(caplog: pytest.LogCaptureFixture) -> None:
    device = make_device(STATE[:8] + "81" + STATE[10:])
    assert device.ac_swing_mode == ToshibaAcSwingMode.LOUVER_UD_TOP

    asyncio.run(device.set_ac_temperature(22))
    assert not caplog.records

    asyncio.run(device.set_ac_swing_mode(ToshibaAcSwingMode.LOUVER_UD_BOTTOM))
    assert sent_state(device)[8:10] == "ff"
