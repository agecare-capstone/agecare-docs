"""Flujo crítico de caída (AGE-505 / DAC05-18)."""

from datetime import UTC, datetime

import pytest

from app.services import push
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_members_include_phone_for_the_call_button(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    members = (await client.get(f"{API}/patients/{pid}/members", headers=auth(fam["access_token"]))).json()["members"]
    assert all("phone" in m for m in members)


async def test_resolving_a_fall_notifies_the_rest_of_the_group(client, monkeypatch):
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])

    # Un médico en el círculo: no recibe alertas, así que tampoco el aviso de cierre.
    inv = await client.post(f"{API}/patients/{pid}/invitations", json={"role": "doctor"}, headers=F)
    doc = await register(client, "medico@agecare.cl", "Dr. Soto", invitation_token=inv.json()["code"])

    sent: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        sent.append(
            {"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data, "alert_type": alert_type}
        )
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)

    fall = await client.post(
        f"{API}/patients/{pid}/vitals/batch",
        json={"readings": [{"type": "fall_event", "value": 1, "measured_at": datetime.now(UTC).isoformat()}]},
        headers=C,
    )
    assert fall.json()["alerts_triggered"] == 1
    alert = next(a for a in (await client.get(f"{API}/users/me/alerts", headers=F)).json()["items"] if a["type"] == "fall")

    res = await client.post(f"{API}/alerts/{alert['alert_id']}/resolve", json={"note": "Ya está en cama, sin golpes"}, headers=F)
    assert res.status_code == 200 and res.json()["status"] == "resolved"

    resolved = [s for s in sent if s["data"]["type"] == "alert_resolved"]
    assert len(resolved) == 1
    family_id = (await client.get(f"{API}/users/me", headers=F)).json()["user_id"]
    caregiver_id = (await client.get(f"{API}/users/me", headers=C)).json()["user_id"]
    assert caregiver_id in resolved[0]["user_ids"]
    assert family_id not in resolved[0]["user_ids"]  # quien resolvió no se notifica a sí mismo
    doctor_id = (await client.get(f"{API}/users/me", headers=auth(doc["access_token"]))).json()["user_id"]
    assert doctor_id not in resolved[0]["user_ids"]
    assert resolved[0]["alert_type"] == "fall"  # respeta las preferencias de notificación
    assert resolved[0]["body"] == "Carolina Ramírez: Ya está en cama, sin golpes"


async def test_false_alarm_requires_a_justification_and_is_recorded(client, monkeypatch):
    """DAC05-85: "Confirmar falsa alarma" exige justificación y queda registrada."""
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])

    sent: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        sent.append({"title": title, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)

    reading = {"type": "fall_event", "value": 1, "measured_at": datetime.now(UTC).isoformat()}
    await client.post(f"{API}/patients/{pid}/vitals/batch", json={"readings": [reading]}, headers=C)
    alert = next(a for a in (await client.get(f"{API}/users/me/alerts", headers=F)).json()["items"] if a["type"] == "fall")
    assert alert["false_alarm"] is False

    # Sin justificación no se puede descartar.
    url = f"{API}/alerts/{alert['alert_id']}/resolve"
    empty = await client.post(url, json={"false_alarm": True, "note": "  "}, headers=F)
    assert empty.status_code == 422 and empty.json()["error"]["details"][0]["field"] == "note"

    res = await client.post(url, json={"false_alarm": True, "note": "Se le cayó el reloj al velador"}, headers=F)
    assert res.status_code == 200 and res.json()["status"] == "resolved"

    items = (await client.get(f"{API}/users/me/alerts", headers=F, params={"status": "resolved"})).json()["items"]
    closed = next(a for a in items if a["alert_id"] == alert["alert_id"])
    assert closed["false_alarm"] is True
    assert closed["resolution_note"] == "Se le cayó el reloj al velador"

    resolved = [s for s in sent if s["data"]["type"] == "alert_resolved"]
    assert resolved[-1]["title"].startswith("Falsa alarma:")


async def test_doctor_can_acknowledge_and_resolve_alerts(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])
    inv = await client.post(f"{API}/patients/{pid}/invitations", json={"role": "doctor"}, headers=F)
    doc = await register(client, "medico@agecare.cl", "Dr. Soto", invitation_token=inv.json()["code"])
    D = auth(doc["access_token"])

    await client.post(
        f"{API}/patients/{pid}/vitals/batch",
        json={"readings": [{"type": "fall_event", "value": 1, "measured_at": datetime.now(UTC).isoformat()}]},
        headers=C,
    )
    alert = next(a for a in (await client.get(f"{API}/users/me/alerts", headers=F)).json()["items"] if a["type"] == "fall")

    assert (await client.post(f"{API}/alerts/{alert['alert_id']}/acknowledge", headers=D)).status_code == 200
    res = await client.post(f"{API}/alerts/{alert['alert_id']}/resolve", json={"note": "Revisado por el médico"}, headers=D)
    assert res.status_code == 200 and res.json()["status"] == "resolved"
