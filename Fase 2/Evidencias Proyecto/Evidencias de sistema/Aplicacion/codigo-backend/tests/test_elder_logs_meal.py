"""El adulto mayor confirma sus comidas: la familia y la cuidadora se enteran y la familia lo ve en el día."""

import pytest

from app.services import push
from tests.conftest import API, auth
from tests.test_elder_agenda import _elder
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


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


def _to(sent, user_id):
    return [s for s in sent if user_id in s["user_ids"]]


async def test_elder_confirms_a_meal_and_family_and_caregiver_are_told(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    ids = {k: await _me(client, u) for k, u in {"fam": fam, "cg": cg, "elder": elder}.items()}
    sent.clear()

    res = await client.post(
        f"{API}/patients/{pid}/meals", json={"meal_type": "lunch", "percent_eaten": 50}, headers=auth(elder["access_token"])
    )
    assert res.status_code == 201, res.text

    for who in ("fam", "cg"):
        msgs = _to(sent, ids[who])
        assert len(msgs) == 1
        assert msgs[0]["title"] == "Comida registrada · Elena Ramírez"
        assert msgs[0]["body"] == "Elena Ramírez: comió el almuerzo (la mitad)."
        assert msgs[0]["data"]["type"] == "meal"
    assert _to(sent, ids["elder"]) == []

    # La familia lo ve en el resumen del día ("1 de 4 comidas").
    day = (await client.get(f"{API}/patients/{pid}/nutrition", headers=auth(fam["access_token"]))).json()
    summary = {m["meal_type"]: m["percent_eaten"] for m in day["meals_summary"]}
    assert summary == {"breakfast": None, "lunch": 50, "snack": None, "dinner": None}
    assert day["meals"][0]["author_name"] == "Elena Ramírez"


async def test_caregiver_meal_still_tells_only_the_family(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    ids = {k: await _me(client, u) for k, u in {"fam": fam, "cg": cg, "elder": elder}.items()}
    sent.clear()

    meal = {"meal_type": "breakfast", "percent_eaten": 100}
    assert (await client.post(f"{API}/patients/{pid}/meals", json=meal, headers=auth(cg["access_token"]))).status_code == 201
    family = _to(sent, ids["fam"])
    assert len(family) == 1 and family[0]["body"].endswith("Desayuno: comió el 100 %.")
    assert _to(sent, ids["cg"]) == [] and _to(sent, ids["elder"]) == []
