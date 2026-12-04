"""Tabla vital_readings según el modelo acordado: vital_type, NUMERIC y unit (DAC05-179)."""

from datetime import UTC, datetime

from sqlalchemy import select, text

from app.db.session import SessionLocal
from app.models import VitalReading
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver


async def test_columns_match_the_agreed_model(client):
    async with SessionLocal() as session:
        rows = await session.execute(
            text(
                "SELECT column_name, data_type, character_maximum_length, numeric_precision, numeric_scale, "
                "is_nullable FROM information_schema.columns WHERE table_name = 'vital_readings'"
            )
        )
        cols = {r[0]: r[1:] for r in rows.all()}
        indexes = (
            (await session.execute(text("SELECT indexdef FROM pg_indexes WHERE tablename = 'vital_readings'"))).scalars().all()
        )
    assert "type" not in cols
    assert cols["vital_type"][:2] == ("character varying", 50)
    assert cols["source"][:2] == ("character varying", 50)
    assert cols["unit"] == ("character varying", 20, None, None, "NO")
    assert cols["value"][0] == "numeric" and cols["value"][2:4] == (8, 2)
    assert cols["measured_at"][0] == "timestamp with time zone"
    assert any("(patient_id, measured_at DESC)" in d for d in indexes)
    assert any("(patient_id, vital_type, measured_at DESC)" in d for d in indexes)


async def test_readings_store_their_unit_and_large_step_counts(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    now = datetime.now(UTC).isoformat()
    batch = await client.post(
        f"{API}/patients/{pid}/vitals/batch",
        json={"readings": [{"type": "steps", "value": 12450, "measured_at": now}]},
        headers=C,
    )
    assert batch.status_code == 200 and batch.json()["accepted"] == 1, batch.text
    manual = await client.post(f"{API}/patients/{pid}/vitals/manual", json={"type": "temperature", "value": 36.75}, headers=C)
    assert manual.status_code == 201, manual.text

    async with SessionLocal() as session:
        readings = {r.type: r for r in (await session.scalars(select(VitalReading))).all()}
    assert (readings["steps"].value, readings["steps"].unit) == (12450, "pasos")
    assert (readings["temperature"].value, readings["temperature"].unit) == (36.75, "°C")
    assert isinstance(readings["temperature"].value, float)

    latest = await client.get(f"{API}/patients/{pid}/vitals/latest", headers=C)
    assert latest.status_code == 200
    assert {r["type"] for r in latest.json()["items"]} >= {"steps", "temperature"}


async def test_orm_fills_the_unit_from_the_vital_type(client):
    _, _, pid = await setup_family_and_caregiver(client)
    async with SessionLocal() as session:
        session.add(VitalReading(patient_id=pid, type="heart_rate", value=72, measured_at=datetime.now(UTC), source="manual"))
        await session.commit()
        unit = await session.scalar(select(VitalReading.unit))
    assert unit == "bpm"


async def test_value_too_large_for_the_column_is_rejected(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/patients/{pid}/vitals/batch",
        json={"readings": [{"type": "steps", "value": 1_000_000, "measured_at": datetime.now(UTC).isoformat()}]},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 422
