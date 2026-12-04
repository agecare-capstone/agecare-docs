"""Las funciones de Blob funcionan con Azure sin aiohttp (el cliente .aio fallaba con 500)."""

import base64
from typing import ClassVar

import pytest

from app.core.config import get_settings
from app.services import storage

FAKE_KEY = base64.b64encode(b"k" * 64).decode()
FAKE_CONN = f"DefaultEndpointsProtocol=https;AccountName=agecaretest;AccountKey={FAKE_KEY};EndpointSuffix=core.windows.net"


class FakeBlob:
    store: ClassVar[dict[tuple[str, str], bytes]] = {}

    def __init__(self, container: str, path: str):
        self.key = (container, path)

    def exists(self) -> bool:
        return self.key in self.store

    def upload_blob(self, data, overwrite=False, content_settings=None):
        self.store[self.key] = data

    def download_blob(self):
        data = self.store[self.key]
        return type("Stream", (), {"readall": lambda _self: data})()


class FakeService:
    def get_blob_client(self, container, path):
        return FakeBlob(container, path)


@pytest.fixture
def azure(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "azure_storage_connection_string", FAKE_CONN)
    monkeypatch.setattr(s, "azure_storage_documents_container", "medical-documents")
    import azure.storage.blob as blob_module

    monkeypatch.setattr(blob_module.BlobServiceClient, "from_connection_string", lambda conn: FakeService())
    FakeBlob.store = {}
    return s


@pytest.mark.asyncio
async def test_blob_round_trip_with_azure_uses_the_sync_client(azure):
    path = "document/u1/up1/expediente.pdf"
    assert await storage.blob_exists(path) is False
    await storage.put_bytes(path, b"%PDF-1.4 demo", "application/pdf")
    assert await storage.blob_exists(path) is True
    assert await storage.get_bytes(path) == b"%PDF-1.4 demo"
    # Los documentos médicos van a su propio contenedor privado.
    assert ("medical-documents", path) in FakeBlob.store
