"""Documentos médicos en su propio contenedor de Azure Blob Storage con SAS (DAC05-213)."""

import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import get_settings
from app.services import storage

FAKE_KEY = base64.b64encode(b"k" * 64).decode()
FAKE_CONN = f"DefaultEndpointsProtocol=https;AccountName=agecaretest;AccountKey={FAKE_KEY};EndpointSuffix=core.windows.net"


@pytest.fixture
def azure(monkeypatch):
    """Simula la configuración de Azure (la firma SAS se calcula localmente, sin red)."""
    s = get_settings()
    monkeypatch.setattr(s, "azure_storage_connection_string", FAKE_CONN)
    monkeypatch.setattr(s, "azure_storage_container", "agecare")
    monkeypatch.setattr(s, "azure_storage_documents_container", "medical-documents")
    return s


def test_medical_documents_use_their_own_container(azure):
    assert storage.container_for("document/u1/up1/receta.pdf") == "medical-documents"
    assert storage.container_for("chat_media/u1/up1/foto.jpg") == "agecare"
    assert storage.container_for("gallery_photo/u1/up1/foto.jpg") == "agecare"


def test_document_upload_and_download_use_short_lived_sas(azure):
    path = "document/u1/up1/receta.pdf"
    url, expires = storage.upload_url("up1", path)
    parsed = urlparse(url)
    assert parsed.netloc == "agecaretest.blob.core.windows.net"
    assert parsed.path == f"/medical-documents/{path}"
    upload_sas = parse_qs(parsed.query)
    assert upload_sas["sp"] == ["cw"]  # solo crear/escribir ese archivo
    assert expires - datetime.now(UTC) <= timedelta(minutes=15)

    download = urlparse(storage.download_url(path))
    assert download.path == f"/medical-documents/{path}"
    download_sas = parse_qs(download.query)
    assert download_sas["sp"] == ["r"]  # solo lectura
    expiry = datetime.fromisoformat(download_sas["se"][0].replace("Z", "+00:00"))
    assert expiry - datetime.now(UTC) <= timedelta(minutes=15)


def test_other_files_stay_in_the_general_container(azure):
    url, _ = storage.upload_url("up2", "chat_media/u1/up2/foto.jpg")
    assert urlparse(url).path == "/agecare/chat_media/u1/up2/foto.jpg"
