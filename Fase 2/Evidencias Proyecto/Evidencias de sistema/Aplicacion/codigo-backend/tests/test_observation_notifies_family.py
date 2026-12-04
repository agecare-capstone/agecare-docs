"""Una observación nueva de la cuidadora avisa a la familia (DAC05-22)."""

import pytest

from app.services import push
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_family_is_notified_of_a_new_observation(client, monkeypatch):
    fam, cg, pid = await setup_family_and_caregiver(client)
    sent: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        sent.append({"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)

    res = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"category": "Lesión/Piel", "severity": "high", "text": "Enrojecimiento en el talón"},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 201, res.text

    family_id = (await client.get(f"{API}/users/me", headers=auth(fam["access_token"]))).json()["user_id"]
    caregiver_id = (await client.get(f"{API}/users/me", headers=auth(cg["access_token"]))).json()["user_id"]
    obs = [s for s in sent if s["data"]["type"] == "observation"]
    assert len(obs) == 1
    assert obs[0]["user_ids"] == {family_id}
    assert caregiver_id not in obs[0]["user_ids"]
    assert obs[0]["title"] == "Nueva observación (gravedad alta): Lesión/Piel"
    assert obs[0]["body"] == "Rosa Pérez: Enrojecimiento en el talón"
    assert obs[0]["data"]["observation_id"] == res.json()["observation_id"]
