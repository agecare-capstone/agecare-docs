"""Semáforo de bienestar del día (AGE-305 / DAC05-11)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_green_without_alerts_or_out_of_range_vitals(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    summary = (await client.get(f"{API}/patients/{pid}/summary/today", headers=auth(fam["access_token"]))).json()
    assert summary["wellbeing_status"] == "ok"
    assert summary["status_reasons"] == []


async def test_out_of_range_reading_turns_yellow_with_reason(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    reading = {"type": "spo2", "value": 90, "measured_at": datetime.now(UTC).isoformat()}
    await client.post(f"{API}/patients/{pid}/vitals/batch", json={"readings": [reading]}, headers=auth(cg["access_token"]))

    summary = (await client.get(f"{API}/patients/{pid}/summary/today", headers=auth(fam["access_token"]))).json()
    assert summary["wellbeing_status"] in ("warning", "attention")
    assert any("Oxígeno" in r for r in summary["status_reasons"])


async def test_postponed_dose_turns_yellow_with_reason(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    local_now = datetime.now(ZoneInfo("America/Santiago"))
    dose_time = local_now + timedelta(minutes=30)
    if dose_time.date() != local_now.date():
        pytest.skip("La toma caería mañana: la prueba necesita una dosis de hoy.")

    med = {"name": "Losartán", "dose": "50 mg", "times": [dose_time.strftime("%H:%M")]}
    assert (await client.post(f"{API}/patients/{pid}/medications", json=med, headers=C)).status_code == 201
    dose = (await client.get(f"{API}/patients/{pid}/doses", headers=C)).json()["items"][0]

    until = datetime.fromisoformat(dose["scheduled_at"]) + timedelta(hours=1)
    res = await client.post(
        f"{API}/doses/{dose['dose_id']}/log", json={"status": "postponed", "postponed_until": until.isoformat()}, headers=C
    )
    assert res.status_code == 200, res.text

    summary = (await client.get(f"{API}/patients/{pid}/summary/today", headers=auth(fam["access_token"]))).json()
    assert summary["wellbeing_status"] == "warning"
    assert "1 dosis pospuesta hoy" in summary["status_reasons"]
