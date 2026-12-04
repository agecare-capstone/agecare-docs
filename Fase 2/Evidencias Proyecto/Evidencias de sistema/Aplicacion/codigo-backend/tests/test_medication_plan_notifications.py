"""Crear, cambiar o eliminar un remedio avisa a la familia y a la cuidadora (menos a quien lo hizo)."""

import pytest

from app.services import push
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        calls.append({"user_ids": {str(u) for u in user_ids}, "title": title, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)
    return calls


async def _ids(client, *tokens):
    return [(await client.get(f"{API}/users/me", headers=auth(t))).json()["user_id"] for t in tokens]


def _plan(sent):
    return [s for s in sent if s["data"].get("type") == "medication"]


async def test_family_changes_reach_the_caregiver(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    family_id, caregiver_id = await _ids(client, fam["access_token"], cg["access_token"])
    F = auth(fam["access_token"])

    med = await client.post(
        f"{API}/patients/{pid}/medications", json={"name": "Losartán", "dose": "50 mg", "times": ["09:00"]}, headers=F
    )
    assert med.status_code == 201, med.text
    deleted = await client.delete(f"{API}/patients/{pid}/medications/{med.json()['medication_id']}", headers=F)
    assert deleted.status_code == 204

    got = _plan(sent)
    assert [s["title"].split(" · ")[0] for s in got] == ["Nuevo remedio en el plan", "Remedio suspendido"]
    assert all(s["user_ids"] == {caregiver_id} for s in got), "llega a la cuidadora, no a quien lo hizo"
    assert all(family_id not in s["user_ids"] for s in got)


async def test_caregiver_changes_reach_the_family(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    family_id, _ = await _ids(client, fam["access_token"], cg["access_token"])
    C = auth(cg["access_token"])

    med = await client.post(
        f"{API}/patients/{pid}/medications", json={"name": "Metformina", "dose": "850 mg", "times": ["08:00"]}, headers=C
    )
    assert med.status_code == 201, med.text
    await client.delete(f"{API}/patients/{pid}/medications/{med.json()['medication_id']}", headers=C)

    got = _plan(sent)
    assert len(got) == 2
    assert all(s["user_ids"] == {family_id} for s in got)
