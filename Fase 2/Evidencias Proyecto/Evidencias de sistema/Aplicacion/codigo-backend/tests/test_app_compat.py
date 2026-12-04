"""La app Flutter actual usa algunos nombres distintos al contrato. Estos tests verifican que el
backend acepte y devuelva ambos, para que la app funcione sin cambios contra este backend."""

import pytest

from tests.conftest import API, auth, register

pytestmark = pytest.mark.asyncio


async def _family(client):
    fam = await register(client, "fam@agecare.cl", "Carolina Ramírez")
    pid = (await client.post(
        f"{API}/patients", json={"full_name": "Elena Ramírez", "birth_date": "1948-03-12"}, headers=auth(fam["access_token"])
    )).json()["patient_id"]
    return auth(fam["access_token"]), pid


async def test_chat_with_app_fields(client):
    F, pid = await _family(client)
    sent = await client.post(f"{API}/patients/{pid}/chat/messages", json={"type": "text", "text": "Hola"}, headers=F)
    assert sent.status_code == 201
    body = sent.json()
    assert body["message_id"] == body["id"] and body["sender_name"] == "Carolina Ramírez" and body["type"] == "text"
    items = (await client.get(f"{API}/patients/{pid}/chat/messages", params={"limit": 20}, headers=F)).json()["items"]
    assert items[0]["sender_role"] == "family"
    assert (await client.post(f"{API}/patients/{pid}/chat/read", headers=F)).status_code == 204


async def test_upload_and_document_with_app_fields(client):
    F, pid = await _family(client)
    up = (await client.post(
        f"{API}/uploads", json={"filename": "receta.pdf", "content_type": "application/pdf", "kind": "document", "size": 9}, headers=F
    )).json()
    assert {"upload_id", "upload_url", "file_url"} <= up.keys()
    put = await client.put(up["upload_url"].replace("http://localhost:8000", ""), content=b"%PDF-1.4x")
    assert put.status_code == 201
    doc = await client.post(
        f"{API}/patients/{pid}/documents", json={"file_url": up["file_url"], "title": "Receta", "category": "general"}, headers=F
    )
    assert doc.status_code == 201, doc.text
    assert doc.json()["category"] == "other" and doc.json()["id"] == doc.json()["document_id"]
    listed = (await client.get(f"{API}/patients/{pid}/documents", headers=F)).json()["items"]
    assert listed[0]["file_url"] and listed[0]["uploader_name"] == "Carolina Ramírez"
    dl = (await client.get(f"{API}/documents/{doc.json()['id']}/download", headers=F)).json()
    assert dl["url"] == dl["download_url"]
