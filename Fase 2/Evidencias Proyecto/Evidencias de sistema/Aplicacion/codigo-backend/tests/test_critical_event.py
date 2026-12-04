"""Evento crítico del wearable: POST /alerts/critical-event (DAC05-192), push de máxima
prioridad (DAC05-193) y flujo E2E caída -> alerta -> FCM (DAC05-194)."""

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.api.routes import alerts as alerts_route
from app.db.session import SessionLocal
from app.models import Alert
from app.services import push
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

URL = f"{API}/alerts/critical-event"


def _event(pid: str, **extra) -> dict:
    return {
        "patient_id": pid,
        "event_type": "fall_detected",
        "timestamp": "2026-11-05T03:15:00Z",
        "confidence_level": 0.92,
        "telemetry_snapshot": {"accelerometer": {"x": 0.1, "y": 9.6, "z": 24.3}, "lat": -33.45, "lng": -70.66},
        **extra,
    }


@pytest.fixture
def fcm(monkeypatch):
    """Cliente FCM falso: guarda cada mensaje que la API habría enviado a Firebase."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer fcm-token"
        sent.append({"url": str(request.url), "body": json.loads(request.content)})
        return httpx.Response(200, json={"name": "projects/agecare-test/messages/1"})

    real_client = httpx.AsyncClient

    async def access_token():
        return "fcm-token"

    monkeypatch.setattr(push, "_access_token", access_token)
    monkeypatch.setattr(push, "get_settings", lambda: SimpleNamespace(fcm_project_id="agecare-test"))
    monkeypatch.setattr(push.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return sent


async def test_fall_reaches_the_family_phone_with_max_priority(client, fcm):
    """E2E: el reloj reporta una caída, queda la alerta en la base y FCM recibe el push crítico."""
    fam, cg, pid = await setup_family_and_caregiver(client)
    device = await client.post(
        f"{API}/users/me/devices", json={"push_token": "tok-familia", "platform": "android"}, headers=auth(fam["access_token"])
    )
    assert device.status_code == 201

    res = await client.post(URL, json=_event(pid), headers=auth(cg["access_token"]))
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "active" and body["duplicate"] is False

    async with SessionLocal() as session:
        alert = await session.get(Alert, uuid.UUID(body["alert_id"]))
    assert (alert.type, alert.severity) == ("fall", "critical")
    assert alert.payload["confidence_level"] == 0.92
    assert (alert.payload["lat"], alert.payload["lng"]) == (-33.45, -70.66)
    assert alert.payload["source"] == "app"

    to_family = [m for m in fcm if m["body"]["message"]["token"] == "tok-familia"]
    assert len(to_family) == 1
    assert to_family[0]["url"].endswith("/projects/agecare-test/messages:send")
    message = to_family[0]["body"]["message"]
    assert message["data"] == {
        "type": "alert",
        "alert_id": body["alert_id"],
        "patient_id": pid,
        "alert_type": "fall",
    }
    assert message["android"]["ttl"] == "0s"
    assert message["android"]["notification"]["channel_id"] == push.CRITICAL_CHANNEL
    assert message["apns"]["headers"]["apns-priority"] == "10"


async def test_the_same_event_twice_creates_one_alert(client, fcm):
    _, cg, pid = await setup_family_and_caregiver(client)
    H = auth(cg["access_token"])
    first = (await client.post(URL, json=_event(pid), headers=H)).json()
    again = await client.post(URL, json=_event(pid), headers=H)
    assert again.status_code == 201
    assert again.json() == {"alert_id": first["alert_id"], "status": "active", "duplicate": True}
    async with SessionLocal() as session:
        count = len((await session.scalars(select(Alert).where(Alert.patient_id == uuid.UUID(pid)))).all())
    assert count == 1


async def test_sos_from_the_watch_is_a_critical_sos_alert(client, fcm):
    fam, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(URL, json=_event(pid, event_type="sos_manual"), headers=auth(cg["access_token"]))
    assert res.status_code == 201
    alerts = (await client.get(f"{API}/users/me/alerts", headers=auth(fam["access_token"]))).json()["items"]
    assert [(a["type"], a["severity"]) for a in alerts] == [("sos", "critical")]


async def test_device_key_authenticates_the_watch(client, monkeypatch):
    _, _, pid = await setup_family_and_caregiver(client)
    monkeypatch.setattr(alerts_route, "get_settings", lambda: SimpleNamespace(device_api_key="clave-reloj"))

    ok = await client.post(URL, json=_event(pid), headers={"X-Device-Key": "clave-reloj"})
    assert ok.status_code == 201, ok.text
    async with SessionLocal() as session:
        alert = await session.get(Alert, uuid.UUID(ok.json()["alert_id"]))
    assert alert.payload["source"] == "device"

    assert (await client.post(URL, json=_event(pid), headers={"X-Device-Key": "otra"})).status_code == 401
    missing = await client.post(URL, json=_event(str(uuid.uuid4())), headers={"X-Device-Key": "clave-reloj"})
    assert missing.status_code == 404


async def test_device_key_is_rejected_when_not_configured(client, monkeypatch):
    _, _, pid = await setup_family_and_caregiver(client)
    monkeypatch.setattr(alerts_route, "get_settings", lambda: SimpleNamespace(device_api_key=None))
    assert (await client.post(URL, json=_event(pid), headers={"X-Device-Key": "cualquiera"})).status_code == 401


async def test_access_and_validation_errors(client):
    _, _, pid = await setup_family_and_caregiver(client)
    assert (await client.post(URL, json=_event(pid))).status_code == 401
    stranger = await register(client, "otro@agecare.cl")
    assert (await client.post(URL, json=_event(pid), headers=auth(stranger["access_token"]))).status_code == 403
    bad = await client.post(URL, json=_event(pid, confidence_level=1.5), headers=auth(stranger["access_token"]))
    assert bad.status_code == 422


def test_critical_push_uses_the_highest_priority():
    message = push.build_message("tok", "Caída", "Detalle", {"alert_type": "fall"}, "fall")["message"]
    assert message["android"]["priority"] == "HIGH"
    assert message["android"]["ttl"] == "0s"
    assert message["android"]["notification"]["sound"] == "default"
    assert message["apns"]["payload"]["aps"]["interruption-level"] == "time-sensitive"


def test_regular_push_keeps_the_normal_payload():
    message = push.build_message("tok", "Dosis", "Detalle", {}, "missed_dose")["message"]
    assert message["android"] == {"priority": "HIGH"}
    assert "apns" not in message


async def test_critical_event_answers_in_less_than_200_ms(client, fcm):
    """DAC05-192: la API responde 201 con el alert_id en menos de 200 ms.

    El push sale en segundo plano, así que no suma al tiempo de respuesta. Se mide la
    mediana de 5 eventos distintos (la primera llamada calienta conexiones y caché)."""
    import statistics
    import time

    fam, cg, pid = await setup_family_and_caregiver(client)
    await client.post(
        f"{API}/users/me/devices", json={"push_token": "tok-familia", "platform": "android"}, headers=auth(fam["access_token"])
    )
    C = auth(cg["access_token"])
    await client.post(URL, json=_event(pid, timestamp="2026-11-05T03:00:00Z"), headers=C)

    times = []
    for second in range(1, 6):
        start = time.perf_counter()
        res = await client.post(URL, json=_event(pid, timestamp=f"2026-11-05T03:10:0{second}Z"), headers=C)
        times.append(time.perf_counter() - start)
        assert res.status_code == 201 and res.json()["alert_id"]
    assert statistics.median(times) < 0.2, f"mediana {statistics.median(times) * 1000:.0f} ms"
