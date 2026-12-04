"""Semáforo de bienestar de las últimas 24 horas: GET /patients/{id}/wellbeing (DAC05-178)."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.db.session import SessionLocal
from app.models import Medication, ScheduledDose
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver


async def _reading(client, pid, caregiver, type_: str, value: float, measured_at: datetime | None = None) -> None:
    body = {"type": type_, "value": value}
    if measured_at:
        body["measured_at"] = measured_at.isoformat()
    res = await client.post(f"{API}/patients/{pid}/vitals/manual", json=body, headers=auth(caregiver["access_token"]))
    assert res.status_code == 201, res.text


async def _wellbeing(client, pid, member) -> dict:
    res = await client.get(f"{API}/patients/{pid}/wellbeing", headers=auth(member["access_token"]))
    assert res.status_code == 200, res.text
    return res.json()


async def test_without_readings_the_status_is_no_data(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    body = await _wellbeing(client, pid, fam)
    assert body["status"] == "no_data" and body["score"] is None
    assert body["latest_readings"] == [] and body["reasons"] == []
    assert body["summary"] == "Sin datos de signos vitales en las últimas 24 horas."
    assert body["patient_id"] == pid


async def test_readings_in_range_are_green(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _reading(client, pid, cg, "heart_rate", 78)
    await _reading(client, pid, cg, "spo2", 97)
    body = await _wellbeing(client, pid, fam)
    assert body["status"] == "ok" and body["score"] == 100
    readings = {r["type"]: r for r in body["latest_readings"]}
    assert readings["heart_rate"]["status"] == "ok" and readings["heart_rate"]["unit"] == "bpm"
    assert readings["spo2"]["label"] == "Oxígeno (SpO2)"
    # Formato ISO-8601
    datetime.fromisoformat(readings["heart_rate"]["measured_at"].replace("Z", "+00:00"))


async def test_reading_outside_warning_range_is_yellow(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _reading(client, pid, cg, "heart_rate", 120)
    body = await _wellbeing(client, pid, fam)
    assert body["status"] == "warning"
    assert 0 <= body["score"] < 100
    assert "Ritmo cardíaco fuera de rango" in body["reasons"]
    assert body["latest_readings"][0]["status"] == "warning"


async def test_reading_outside_critical_range_is_red(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _reading(client, pid, cg, "spo2", 85)  # crítico por defecto: menor a 88
    body = await _wellbeing(client, pid, fam)
    assert body["status"] == "critical"
    assert "Oxígeno (SpO2) en nivel crítico" in body["reasons"]
    assert body["summary"].startswith("Requiere atención inmediata.")


async def test_readings_older_than_24_hours_are_ignored(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _reading(client, pid, cg, "heart_rate", 80, datetime.now(UTC) - timedelta(hours=30))
    body = await _wellbeing(client, pid, fam)
    assert body["status"] == "no_data" and body["latest_readings"] == []


async def test_postponed_or_missed_dose_turns_it_yellow(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _reading(client, pid, cg, "heart_rate", 78)
    med = await client.post(
        f"{API}/patients/{pid}/medications",
        json={"name": "Losartán", "dose": "50 mg", "times": ["08:00"]},
        headers=auth(cg["access_token"]),
    )
    assert med.status_code == 201, med.text
    async with SessionLocal() as session:
        dose_id = await session.scalar(
            select(ScheduledDose.id)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(Medication.patient_id == uuid.UUID(pid))
            .limit(1)
        )
        await session.execute(
            update(ScheduledDose)
            .where(ScheduledDose.id == dose_id)
            .values(status="postponed", scheduled_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await session.commit()

    body = await _wellbeing(client, pid, fam)
    assert body["status"] == "warning"
    assert any("dosis" in r for r in body["reasons"])


async def test_access_errors_follow_the_contract(client):
    _, _, pid = await setup_family_and_caregiver(client)
    assert (await client.get(f"{API}/patients/{pid}/wellbeing")).status_code == 401
    stranger = await register(client, "otro@agecare.cl")
    res = await client.get(f"{API}/patients/{pid}/wellbeing", headers=auth(stranger["access_token"]))
    assert res.status_code == 403
    res = await client.get(f"{API}/patients/{uuid.uuid4()}/wellbeing", headers=auth(stranger["access_token"]))
    assert res.status_code == 404


async def test_caregiver_can_read_the_traffic_light(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    assert (await _wellbeing(client, pid, cg))["status"] == "no_data"
