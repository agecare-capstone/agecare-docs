"""Subida y descarga de documentos del expediente (DAC05-212)."""

from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

LOCAL = "http://localhost:8000"


async def _upload(client, headers, *, purpose="document", name="receta.pdf", content_type="application/pdf"):
    data = b"%PDF-1.4 receta"
    up = await client.post(
        f"{API}/uploads",
        json={"purpose": purpose, "file_name": name, "content_type": content_type, "size_bytes": len(data)},
        headers=headers,
    )
    assert up.status_code == 201, up.text
    body = up.json()
    put = await client.put(body["upload_url"].replace(LOCAL, ""), content=data)
    assert put.status_code == 201
    return body["upload_id"], data


async def test_document_is_registered_and_downloaded_from_the_patient(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])
    upload_id, data = await _upload(client, F)

    doc = await client.post(
        f"{API}/patients/{pid}/documents",
        json={"upload_id": upload_id, "title": "Receta Losartán", "category": "prescription", "doc_date": "2026-11-04"},
        headers=F,
    )
    assert doc.status_code == 201, doc.text
    body = doc.json()
    assert (body["title"], body["category"], body["content_type"]) == ("Receta Losartán", "prescription", "application/pdf")

    listed = (await client.get(f"{API}/patients/{pid}/documents", headers=C)).json()
    assert [d["document_id"] for d in listed["items"]] == [body["document_id"]]

    res = await client.get(f"{API}/patients/{pid}/documents/{body['document_id']}/download", headers=C)
    assert res.status_code == 200, res.text
    url = res.json()["download_url"]
    assert (await client.get(url.replace(LOCAL, ""))).content == data


async def test_download_checks_patient_and_membership(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    upload_id, _ = await _upload(client, F)
    doc_id = (
        await client.post(f"{API}/patients/{pid}/documents", json={"upload_id": upload_id, "title": "Examen"}, headers=F)
    ).json()["document_id"]

    other = await client.post(
        f"{API}/patients", json={"full_name": "José Ramírez", "birth_date": "1945-07-01", "sex": "male"}, headers=F
    )
    wrong_patient = await client.get(f"{API}/patients/{other.json()['patient_id']}/documents/{doc_id}/download", headers=F)
    assert wrong_patient.status_code == 404

    stranger = await register(client, "extrano@agecare.cl", "Persona Ajena")
    denied = await client.get(f"{API}/patients/{pid}/documents/{doc_id}/download", headers=auth(stranger["access_token"]))
    assert denied.status_code == 403

    unauthenticated = await client.get(f"{API}/patients/{pid}/documents/{doc_id}/download")
    assert unauthenticated.status_code == 401


async def test_only_pdf_or_images_can_be_registered_as_documents(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    # Una foto WebP del chat no es un tipo válido para el expediente.
    upload_id, _ = await _upload(client, F, purpose="chat_media", name="foto.webp", content_type="image/webp")
    res = await client.post(f"{API}/patients/{pid}/documents", json={"upload_id": upload_id, "title": "Foto"}, headers=F)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"


async def test_openapi_documents_the_document_endpoints(client):
    paths = (await client.get(f"{API}/openapi.json")).json()["paths"]
    post = paths[f"{API}/patients/{{patient_id}}/documents"]["post"]
    download = paths[f"{API}/patients/{{patient_id}}/documents/{{document_id}}/download"]["get"]
    assert {"201", "400", "403", "404"} <= post["responses"].keys()
    assert {"200", "401", "403", "404"} <= download["responses"].keys()
    assert "SAS" in download["description"]
