"""Fotos de observaciones en su propio contenedor con SAS de lectura de 60 minutos (DAC05-208)."""

import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import get_settings
from app.services import storage
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

FAKE_KEY = base64.b64encode(b"k" * 64).decode()
FAKE_CONN = f"DefaultEndpointsProtocol=https;AccountName=agecaretest;AccountKey={FAKE_KEY};EndpointSuffix=core.windows.net"
LOCAL = "http://localhost:8000"


@pytest.fixture
def azure(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "azure_storage_connection_string", FAKE_CONN)
    monkeypatch.setattr(s, "azure_storage_container", "agecare")
    monkeypatch.setattr(s, "azure_storage_observations_container", "care-observations")
    return s


def _expiry(url: str) -> datetime:
    return datetime.fromisoformat(parse_qs(urlparse(url).query)["se"][0].replace("Z", "+00:00"))


def test_observation_photos_use_their_own_private_container(azure):
    path = "observation_photo/u1/up1/herida.jpg"
    assert storage.container_for(path) == "care-observations"
    assert storage.container_for("gallery_photo/u1/up1/nietos.jpg") == "agecare"
    upload, _ = storage.upload_url("up1", path)
    assert urlparse(upload).path == f"/care-observations/{path}"
    assert parse_qs(urlparse(upload).query)["sp"] == ["cw"]


def test_read_links_for_observation_photos_last_at_most_60_minutes(azure):
    path = "observation_photo/u1/up1/herida.jpg"
    # Aunque se pida un enlace de 7 días (como hacía la respuesta de /uploads), dura 60 min.
    url = storage.download_url(path, timedelta(days=7))
    assert parse_qs(urlparse(url).query)["sp"] == ["r"]
    assert _expiry(url) - datetime.now(UTC) <= timedelta(minutes=60)
    # Otros archivos mantienen su vigencia.
    other = storage.download_url("gallery_photo/u1/up1/nietos.jpg", timedelta(days=7))
    assert _expiry(other) - datetime.now(UTC) > timedelta(days=6)


async def test_observation_list_returns_the_photo_link(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    data = b"\xff\xd8\xff foto"
    up = await client.post(
        f"{API}/uploads",
        json={"purpose": "observation_photo", "file_name": "piel.jpg", "content_type": "image/jpeg", "size_bytes": len(data)},
        headers=C,
    )
    assert up.status_code == 201, up.text
    assert (await client.put(up.json()["upload_url"].replace(LOCAL, ""), content=data)).status_code == 201

    obs = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"category": "hygiene", "text": "Enrojecimiento en el talón", "photo_upload_id": up.json()["upload_id"]},
        headers=C,
    )
    assert obs.status_code == 201, obs.text
    await client.post(f"{API}/patients/{pid}/observations", json={"text": "Sin novedades"}, headers=C)

    items = (await client.get(f"{API}/patients/{pid}/observations", headers=C)).json()["items"]
    by_text = {i["text"]: i for i in items}
    photo = by_text["Enrojecimiento en el talón"]["photo_url"]
    assert photo and (await client.get(photo.replace(LOCAL, ""))).content == data
    assert by_text["Sin novedades"]["photo_url"] is None


async def test_only_images_are_accepted_for_observations(client):
    _, cg, _ = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/uploads",
        json={"purpose": "observation_photo", "file_name": "x.pdf", "content_type": "application/pdf", "size_bytes": 10},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 400 and res.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"


async def test_app_flow_photo_visible_to_family_and_in_today_summary(client):
    """Como lo hace la app: sube con kind=observation_photo y envía media_url (file_url)."""
    fam, cg, pid = await setup_family_and_caregiver(client)
    C, F = auth(cg["access_token"]), auth(fam["access_token"])
    data = b"jpeg herida"
    up = await client.post(
        f"{API}/uploads",
        json={"kind": "observation_photo", "filename": "herida.jpg", "content_type": "image/jpeg", "size": len(data)},
        headers=C,
    )
    assert up.status_code == 201, up.text
    assert (await client.put(up.json()["upload_url"].replace(LOCAL, ""), content=data)).status_code == 201
    obs = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"text": "Herida en el codo", "media_url": up.json()["file_url"]},
        headers=C,
    )
    assert obs.status_code == 201, obs.text

    # La familia ve la bitácora completa con la foto.
    items = (await client.get(f"{API}/patients/{pid}/observations", headers=F)).json()["items"]
    photo = next(i for i in items if i["text"] == "Herida en el codo")["photo_url"]
    assert photo and (await client.get(photo.replace(LOCAL, ""))).content == data

    # El resumen de Inicio trae la foto de la última observación (antes siempre era null).
    summary = (await client.get(f"{API}/patients/{pid}/summary/today", headers=F)).json()
    last = summary["last_observation"]
    assert last["text"] == "Herida en el codo"
    assert last["photo_url"] and (await client.get(last["photo_url"].replace(LOCAL, ""))).content == data
