"""API de observaciones (DAC05-207): gravedad, categorías de la app, foto y validaciones."""

import pytest

from app.services import storage
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio

LOCAL = "http://localhost:8000"


async def _upload(client, headers, *, purpose="observation_photo", content_type="image/jpeg", size=None, kind=None):
    data = b"\xff\xd8\xff foto"
    body = {"file_name": "piel.jpg", "content_type": content_type, "size_bytes": size or len(data)}
    if kind:
        body = {"kind": kind, "filename": "piel.jpg", "content_type": content_type, "size": size or len(data)}
    else:
        body["purpose"] = purpose
    res = await client.post(f"{API}/uploads", json=body, headers=headers)
    return res, data


async def test_severity_is_saved_and_returned(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    res = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"category": "skin", "severity": "high", "text": "Herida en el talón"},
        headers=C,
    )
    assert res.status_code == 201, res.text
    assert res.json()["severity"] == "high"
    assert res.json()["category_label"] == "Lesión/Piel"

    items = (await client.get(f"{API}/patients/{pid}/observations", headers=C)).json()["items"]
    item = next(i for i in items if i["text"] == "Herida en el talón")
    assert item["severity"] == "high" and item["category"] == "skin"


async def test_severity_is_optional_and_validated(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    ok = await client.post(f"{API}/patients/{pid}/observations", json={"text": "Sin novedades"}, headers=C)
    assert ok.status_code == 201 and ok.json()["severity"] is None
    bad = await client.post(f"{API}/patients/{pid}/observations", json={"text": "x", "severity": "urgente"}, headers=C)
    assert bad.status_code == 422


@pytest.mark.parametrize(
    ("label", "code"),
    [
        ("Alimentación", "appetite"),
        ("Ánimo", "mood"),
        ("Estado de Ánimo", "mood"),
        ("Sueño", "sleep"),
        ("Movilidad", "activity"),
        ("Higiene", "hygiene"),
        ("Lesión/Piel", "skin"),
        ("General", "general"),
        ("Otro", "general"),
    ],
)
async def test_app_category_names_in_spanish_are_accepted(client, label, code):
    _, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"category": label, "severity": "Media", "text": "Registro"},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 201, res.text
    assert res.json()["category"] == code
    assert res.json()["severity"] == "medium"


async def test_photo_sent_as_media_url_is_attached(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    up, data = await _upload(client, C, kind="observation_photo")
    assert up.status_code == 201, up.text
    assert (await client.put(up.json()["upload_url"].replace(LOCAL, ""), content=data)).status_code == 201

    res = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"category": "Higiene", "text": "Enrojecimiento", "media_url": up.json()["file_url"]},
        headers=C,
    )
    assert res.status_code == 201, res.text
    assert res.json()["photo_url"]
    items = (await client.get(f"{API}/patients/{pid}/observations", headers=C)).json()["items"]
    assert next(i for i in items if i["text"] == "Enrojecimiento")["photo_url"]


async def test_observation_photos_are_limited_to_5_mb_and_safe_formats(client):
    _, cg, _ = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    big, _ = await _upload(client, C, size=storage.OBSERVATION_MAX_BYTES + 1)
    assert big.status_code == 413
    heic, _ = await _upload(client, C, content_type="image/heic")
    assert heic.status_code == 400
    ok, _ = await _upload(client, C, content_type="image/webp")
    assert ok.status_code == 201


async def test_a_photo_with_invalid_format_is_rejected_on_create(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    # Un PDF subido como documento no sirve como foto de la observación.
    up, _ = await _upload(client, C, purpose="document", content_type="application/pdf")
    assert up.status_code == 201, up.text
    res = await client.post(
        f"{API}/patients/{pid}/observations",
        json={"text": "Foto", "photo_upload_id": up.json()["upload_id"]},
        headers=C,
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"


async def test_list_is_paginated_newest_first(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    for n in range(3):
        await client.post(f"{API}/patients/{pid}/observations", json={"text": f"Nota {n}"}, headers=C)
    page = (await client.get(f"{API}/patients/{pid}/observations?page=1&page_size=2", headers=C)).json()
    assert page["page_size"] == 2 and len(page["items"]) == 2 and page["total"] >= 3
    assert page["items"][0]["text"] == "Nota 2"


async def test_non_member_cannot_create_or_read(client):
    _, _, pid = await setup_family_and_caregiver(client)
    stranger = await register(client, "otra@agecare.cl", "Otra Persona")
    S = auth(stranger["access_token"])
    assert (await client.post(f"{API}/patients/{pid}/observations", json={"text": "x"}, headers=S)).status_code == 403
    assert (await client.get(f"{API}/patients/{pid}/observations", headers=S)).status_code == 403
