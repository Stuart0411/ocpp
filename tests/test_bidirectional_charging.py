"""Negative limits discharge the vehicle on bidirectional (V2X) chargers."""

from types import SimpleNamespace

from homeassistant.exceptions import HomeAssistantError
import pytest
from ocpp.v16.enums import ChargingProfileStatus
from ocpp.v201.enums import ChargingProfileStatusEnumType

from custom_components.ocpp.enums import OcppMisc as om
from custom_components.ocpp.ocppv16 import ChargePoint as ChargePointv16
from custom_components.ocpp.ocppv201 import ChargePoint as ChargePointv201

from .test_set_charge_rate_v16 import (  # noqa: F401
    _accept_first_profile,
    _schedule_limit,
    cp_v16,
)


@pytest.mark.asyncio
async def test_negative_limit_refused_unless_bidirectional(cp_v16, monkeypatch):
    """A negative limit must not reach a charger the user did not mark V2X."""
    captured = await _accept_first_profile(cp_v16, monkeypatch, "Current")
    with pytest.raises(HomeAssistantError, match="bidirectional"):
        await cp_v16.set_charge_rate(limit_amps=-10)
    assert captured == []


@pytest.mark.asyncio
async def test_negative_limit_is_sent_as_a_negative_schedule_limit(cp_v16, monkeypatch):
    """OCPP 1.6 has no discharge field, so the limit itself goes negative."""
    cp_v16.settings.bidirectional_charging = True
    captured = await _accept_first_profile(cp_v16, monkeypatch, "Current")
    assert await cp_v16.set_charge_rate(limit_amps=-10) is True
    unit, limit = _schedule_limit(captured[0])
    assert (unit, limit) == ("A", -10.0)


@pytest.mark.asyncio
async def test_refused_negative_ceiling_falls_back_to_a_default_profile(
    cp_v16, monkeypatch
):
    """Wallbox Quasar refuses a negative ChargePointMaxProfile; a default profile works."""
    cp_v16.settings.bidirectional_charging = True
    sent = []

    async def fake_get_conf(key):
        return "1" if "StackLevel" in key else "Current"

    async def fake_call(req, **_kwargs):
        sent.append(req)
        status = (
            ChargingProfileStatus.rejected
            if len(sent) == 1
            else ChargingProfileStatus.accepted
        )
        return SimpleNamespace(status=status)

    monkeypatch.setattr(cp_v16, "get_configuration", fake_get_conf)
    monkeypatch.setattr(cp_v16, "call", fake_call)

    assert await cp_v16.set_charge_rate(limit_amps=-6) is True
    assert len(sent) == 2
    fallback = sent[1].cs_charging_profiles
    assert fallback[om.charging_profile_purpose] == "TxDefaultProfile"
    period = fallback[om.charging_schedule][om.charging_schedule_period][0]
    assert period[om.limit] == -6


@pytest.mark.asyncio
async def test_a_positive_limit_clears_the_discharge_profile(cp_v16, monkeypatch):
    """A charge limit must not leave a discharge profile active beside it."""
    cp_v16.settings.bidirectional_charging = True
    captured = await _accept_first_profile(cp_v16, monkeypatch, "Current")
    assert await cp_v16.set_charge_rate(limit_amps=10) is True
    assert len(captured) == 2
    assert captured[1].id == 1001


def _cp_v2x(version: str, bidirectional: bool = True) -> ChargePointv201:
    cp = object.__new__(ChargePointv201)
    cp._ocpp_version = version
    cp.settings = SimpleNamespace(bidirectional_charging=bidirectional)
    return cp


def test_v21_negative_limit_uses_the_v2x_setpoint_fields():
    """OCPP 2.1 discharges with CentralSetpoint, setpoint and dischargeLimit."""
    assert _cp_v2x("2.1")._schedule_period(-16) == {
        "start_period": 0,
        "operation_mode": "CentralSetpoint",
        "setpoint": -16,
        "discharge_limit": -16,
        "limit": 0,
    }


def test_v201_negative_limit_is_a_plain_negative_limit():
    """2.0.1 has no V2X fields, so it matches the 1.6 convention."""
    assert _cp_v2x("2.0.1")._schedule_period(-16) == {"start_period": 0, "limit": -16}


@pytest.mark.parametrize("version", ["2.0.1", "2.1"])
def test_a_positive_limit_is_unchanged(version):
    """Charging limits keep their existing shape."""
    assert _cp_v2x(version)._schedule_period(16) == {"start_period": 0, "limit": 16}


@pytest.mark.asyncio
async def test_v21_negative_limit_is_a_default_profile_on_every_evse(monkeypatch):
    """The 2.1 setpoint goes in a TxDefaultProfile on evse 0, not the station max."""
    cp = _cp_v2x("2.1")
    cp.settings.max_current = 32
    cp.settings.charge_point_max_profile_absolute = False
    sent = []

    async def fake_inventory():
        return None

    async def fake_call(req, **_kwargs):
        sent.append(req)
        return SimpleNamespace(
            status=ChargingProfileStatusEnumType.accepted, status_info=None
        )

    cp._inventory = None
    monkeypatch.setattr(cp, "_get_inventory", fake_inventory)
    monkeypatch.setattr(cp, "call", fake_call)

    assert await cp.set_charge_rate(limit_amps=-16) is True
    assert sent[0].evse_id == 0
    profile = sent[0].charging_profile
    assert profile["charging_profile_purpose"] == "TxDefaultProfile"
    assert profile["id"] == 1001
    period = profile["charging_schedule"][0]["charging_schedule_period"][0]
    assert period["setpoint"] == -16


@pytest.mark.asyncio
async def test_v2x_negative_limit_refused_unless_bidirectional():
    """The 2.x path refuses a discharge on a charger not marked V2X."""
    cp = _cp_v2x("2.1", bidirectional=False)
    with pytest.raises(HomeAssistantError, match="bidirectional"):
        await cp.set_charge_rate(limit_amps=-16)


def test_v16_class_exposes_the_guard():
    """The guard lives on the shared base so both protocols use it."""
    assert hasattr(ChargePointv16, "check_discharge_allowed")


@pytest.mark.asyncio
async def test_duplicate_profile_is_cleared_and_resent(monkeypatch):
    """Starcharge answers DuplicateProfile to a resent station profile."""
    cp = _cp_v2x("2.1", bidirectional=False)
    cp.settings.max_current = 32
    cp.settings.charge_point_max_profile_absolute = False
    sent = []

    async def fake_inventory():
        return None

    async def fake_call(req, **_kwargs):
        sent.append(req)
        if len(sent) == 1:
            return SimpleNamespace(
                status=ChargingProfileStatusEnumType.rejected,
                status_info={"reason_code": "DuplicateProfile"},
            )
        return SimpleNamespace(
            status=ChargingProfileStatusEnumType.accepted, status_info=None
        )

    cp._inventory = None
    monkeypatch.setattr(cp, "_get_inventory", fake_inventory)
    monkeypatch.setattr(cp, "call", fake_call)

    assert await cp.set_charge_rate(limit_amps=16) is True
    assert [type(r).__name__ for r in sent] == [
        "SetChargingProfile",
        "ClearChargingProfile",
        "SetChargingProfile",
    ]


@pytest.mark.asyncio
async def test_duplicate_profile_that_survives_a_clear_gets_a_new_id(monkeypatch):
    """The Halo can keep refusing id 1; another id is tried and remembered."""
    cp = _cp_v2x("2.1", bidirectional=False)
    cp.settings.max_current = 32
    cp.settings.charge_point_max_profile_absolute = False
    sent = []

    async def fake_inventory():
        return None

    async def fake_call(req, **_kwargs):
        sent.append(req)
        profile = getattr(req, "charging_profile", None)
        if profile is not None and profile["id"] == 1:
            return SimpleNamespace(
                status=ChargingProfileStatusEnumType.rejected,
                status_info={"reason_code": "DuplicateProfile"},
            )
        return SimpleNamespace(
            status=ChargingProfileStatusEnumType.accepted, status_info=None
        )

    cp._inventory = None
    monkeypatch.setattr(cp, "_get_inventory", fake_inventory)
    monkeypatch.setattr(cp, "call", fake_call)

    assert await cp.set_charge_rate(limit_amps=16) is True
    assert cp._station_profile_id == 1000
    sent.clear()
    assert await cp.set_charge_rate(limit_amps=12) is True
    assert [r.charging_profile["id"] for r in sent] == [1000]
