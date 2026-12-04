"""Turnos de 8 horas de la cuidadora: mañana 08-16 y tarde 16-24, con cierre automático."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import CaregiverCheckin
from app.services.checkins import close_finished_shifts, shift_for
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver


def LOCAL(hour: int, minute: int = 0) -> datetime:
    """Hora local de Santiago del 15-01-2030 (UTC-3), expresada en UTC."""
    return datetime(2030, 1, 15, hour, minute, tzinfo=ZoneInfo("America/Santiago")).astimezone(UTC)


def test_morning_and_afternoon_shifts():
    assert shift_for(LOCAL(10))["name"] == "Mañana"
    assert shift_for(LOCAL(10))["start"] == "08:00" and shift_for(LOCAL(10))["end"] == "16:00"
    assert shift_for(LOCAL(6))["name"] == "Mañana"  # llegó temprano
    assert shift_for(LOCAL(16))["name"] == "Tarde"
    assert shift_for(LOCAL(23, 30))["end"] == "24:00"
    # El turno tarde termina a medianoche local (03:00 UTC del día siguiente).
    assert shift_for(LOCAL(20))["ends_at"] == "2030-01-16T03:00:00Z"


@pytest.mark.asyncio
async def test_today_shows_the_current_shift(client):
    _, cg, _ = await setup_family_and_caregiver(client)
    today = (await client.get(f"{API}/caregiver/today", headers=auth(cg["access_token"]))).json()
    assert today["current_shift"]["name"] in ("Mañana", "Tarde")
    assert {"start", "end", "ends_at"} <= today["current_shift"].keys()


@pytest.mark.asyncio
async def test_forgotten_check_out_is_closed_after_the_shift(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    entry = await client.post(f"{API}/patients/{pid}/checkin", json={"type": "in"}, headers=C)
    assert entry.status_code == 201, entry.text
    assert entry.json()["checkin"]["shift"]["name"] in ("Mañana", "Tarde")

    async with SessionLocal() as session:
        checkin = (await session.scalars(select(CaregiverCheckin))).one()
        # El turno empezó a las 10:00 de un día pasado (turno mañana, termina a las 16:00).
        checkin.check_in_at = LOCAL(10)
        await session.commit()

        assert await close_finished_shifts(session, now=LOCAL(16, 10)) == 0  # todavía dentro del margen
        assert await close_finished_shifts(session, now=LOCAL(16, 31)) == 1
        await session.commit()
        await session.refresh(checkin)
        assert checkin.check_out_at == LOCAL(16)
        assert "Cierre automático al terminar el turno (16:00)" in checkin.notes

    today = (await client.get(f"{API}/caregiver/today", headers=C)).json()
    assert today["shift_status"] == "checked_out"
