"""Reportar incidente desde la app: tipos en español, "Grave" y foto (antes respondía 422)."""

import pytest

from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio

LOCAL = "http://localhost:8000"


async def test_app_incident_with_spanish_type_is_saved(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    # Lo mismo que envía la pantalla "Reportar incidente".
    res = await client.post(
        f"{API}/patients/{pid}/incidents",
        json={"type": "Reacción adversa", "severity": "medium", "description": "Sarpullido después del almuerzo"},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 201, res.text
    assert res.json()["alert_triggered"] is False


@pytest.mark.parametrize(
    "label",
    ["Caída", "Reacción adversa", "Fuga / desorientación", "Golpe o lesión", "Emergencia médica", "Otro"],
)
async def test_every_type_of_the_app_is_accepted(client, label):
    _, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/patients/{pid}/incidents",
        json={"type": label, "severity": "low", "description": "Prueba"},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 201, res.text


async def test_grave_from_the_app_is_critical_and_creates_an_alert(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/patients/{pid}/incidents",
        json={"type": "Caída", "severity": "high", "description": "Se cayó en el baño"},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 201, res.text
    assert res.json()["alert_triggered"] is True
    alerts = (await client.get(f"{API}/users/me/alerts", headers=auth(fam["access_token"]))).json()["items"]
    assert any(a["type"] == "fall" and a["severity"] == "critical" for a in alerts)


async def test_photo_sent_as_media_url_is_attached(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    data = b"\xff\xd8\xff foto"
    up = await client.post(
        f"{API}/uploads",
        json={"kind": "photo", "filename": "golpe.jpg", "content_type": "image/jpeg", "size": len(data)},
        headers=C,
    )
    assert up.status_code == 201, up.text
    assert (await client.put(up.json()["upload_url"].replace(LOCAL, ""), content=data)).status_code == 201
    res = await client.post(
        f"{API}/patients/{pid}/incidents",
        json={
            "type": "Golpe o lesión",
            "severity": "medium",
            "description": "Golpe en la rodilla",
            "media_url": up.json()["file_url"],
        },
        headers=C,
    )
    assert res.status_code == 201, res.text


async def test_unknown_type_is_still_rejected(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/patients/{pid}/incidents",
        json={"type": "cualquier cosa", "severity": "low", "description": "x"},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 422
