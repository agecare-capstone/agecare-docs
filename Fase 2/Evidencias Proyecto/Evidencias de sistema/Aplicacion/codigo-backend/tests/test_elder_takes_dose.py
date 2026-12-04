"""El adulto mayor marca su remedio como tomado y la familia y la cuidadora se enteran."""

import uuid
from datetime import date, timedelta

import pytest

from app.core.timeutil import now_utc
from app.db.session import SessionLocal
from app.models import ScheduledDose
from app.services import push
from tests.conftest import API, auth
from tests.test_elder_agenda import SANTIAGO, _elder
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio
TOMORROW = (date.today() + timedelta(days=1)).isoformat()


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        if user_ids:
            calls.append({"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)
    return calls


async def _me(client, user) -> str:
    return (await client.get(f"{API}/users/me", headers=auth(user["access_token"]))).json()["user_id"]


async def _setup(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    C = auth(cg["access_token"])
    med = {"name": "Losartán", "dose": "50 mg", "times": ["08:00"]}
    assert (await client.post(f"{API}/patients/{pid}/medications", json=med, headers=C)).status_code == 201
    doses = (await client.get(f"{API}/patients/{pid}/doses", params={"date": TOMORROW}, headers=C)).json()["items"]
    ids = {k: await _me(client, u) for k, u in {"fam": fam, "cg": cg, "elder": elder}.items()}
    return elder, cg, doses[0]["dose_id"], ids


async def _make_due(dose_id: str) -> str:
    """Mueve la toma a hace 5 minutos y devuelve su hora local (HH:MM)."""
    async with SessionLocal() as session:
        dose = await session.get(ScheduledDose, uuid.UUID(dose_id))
        dose.scheduled_at = (now_utc() - timedelta(minutes=5)).replace(second=0, microsecond=0)
        hour = dose.scheduled_at.astimezone(SANTIAGO).strftime("%H:%M")
        await session.commit()
        return hour


def _to(sent, user_id):
    return [s for s in sent if user_id in s["user_ids"]]


async def test_elder_marks_dose_as_taken_and_family_and_caregiver_are_told(client, sent):
    elder, _cg, dose_id, ids = await _setup(client)
    hour = await _make_due(dose_id)
    sent.clear()

    res = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=auth(elder["access_token"]))
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "taken"

    for who in ("fam", "cg"):
        msgs = _to(sent, ids[who])
        assert len(msgs) == 1
        assert msgs[0]["title"] == "Remedio tomado · Elena Ramírez"
        assert msgs[0]["body"] == f"Elena Ramírez: tomó Losartán (50 mg) de las {hour}."
        assert msgs[0]["data"]["type"] == "dose_logged"
        assert "dose_id" not in msgs[0]["data"]
    assert _to(sent, ids["elder"]) == []  # a quien lo marcó no le llega su propio aviso

    # Ya registrada: no se marca dos veces.
    again = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=auth(elder["access_token"]))
    assert again.status_code == 409


async def test_elder_only_marks_taken_and_only_doses_that_are_due(client, sent):
    elder, _cg, dose_id, _ids = await _setup(client)
    E = auth(elder["access_token"])

    # La de mañana todavía no le toca.
    early = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=E)
    assert early.status_code == 400 and early.json()["error"]["code"] == "DOSE_NOT_DUE"

    # Posponer u omitir sigue siendo de la cuidadora.
    await _make_due(dose_id)
    skipped = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "skipped", "note": "No quise"}, headers=E)
    assert skipped.status_code == 403
    assert (await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=E)).status_code == 200


async def test_caregiver_marking_still_tells_only_the_family(client, sent):
    _elder_user, cg, dose_id, ids = await _setup(client)
    await _make_due(dose_id)
    sent.clear()

    res = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=auth(cg["access_token"]))
    assert res.status_code == 200, res.text
    family = _to(sent, ids["fam"])
    assert len(family) == 1 and family[0]["title"] == "Remedio administrado · Elena Ramírez"
    assert _to(sent, ids["cg"]) == [] and _to(sent, ids["elder"]) == []
