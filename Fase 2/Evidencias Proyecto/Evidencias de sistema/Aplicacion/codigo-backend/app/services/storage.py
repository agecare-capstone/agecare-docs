"""Archivos (sección 8): Azure Blob Storage con URLs SAS.

Sin AZURE_STORAGE_CONNECTION_STRING se usa un almacenamiento local de desarrollo:
las URLs apuntan a /api/v1/uploads/{id}/content y /api/v1/files/... de este mismo servidor,
firmadas con HMAC y con la misma vigencia que una SAS.
"""

import asyncio
import hashlib
import hmac
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.core.config import get_settings

UPLOAD_TTL = timedelta(minutes=15)
DOWNLOAD_TTL = timedelta(minutes=15)
# Las fotos de observaciones se leen con enlaces de 60 minutos como máximo (DAC05-208).
OBSERVATION_MAX_TTL = timedelta(minutes=60)

# Fotos de observaciones: 5 MB como máximo (DAC05-207).
OBSERVATION_MAX_BYTES = 5 * 1024 * 1024
MAX_BYTES = {"image": 10 * 1024 * 1024, "audio": 5 * 1024 * 1024, "other": 25 * 1024 * 1024}
ALLOWED_TYPES = {
    "document": {"application/pdf", "image/jpeg", "image/png"},
    # DAC05-207: solo formatos de imagen seguros para la evidencia de observaciones.
    "observation_photo": {"image/jpeg", "image/png", "image/webp"},
    "gallery_photo": {"image/jpeg", "image/png", "image/heic", "image/webp"},
    "avatar": {"image/jpeg", "image/png", "image/webp"},
    "chat_media": {"image/jpeg", "image/png", "image/webp", "audio/m4a", "audio/mp4", "audio/aac", "audio/ogg", "audio/mpeg"},
    "voice_note": {"audio/m4a", "audio/mp4", "audio/aac", "audio/ogg", "audio/wav", "audio/x-wav", "audio/mpeg"},
}


def max_size_for(content_type: str, purpose: str | None = None) -> int:
    if purpose == "observation_photo":
        return OBSERVATION_MAX_BYTES
    if content_type.startswith("image/"):
        return MAX_BYTES["image"]
    if content_type.startswith("audio/"):
        return MAX_BYTES["audio"]
    return MAX_BYTES["other"]


def _use_azure() -> bool:
    return bool(get_settings().azure_storage_connection_string)


def _sign(path: str, exp: int) -> str:
    key = get_settings().jwt_secret.encode()
    return hmac.new(key, f"{path}:{exp}".encode(), hashlib.sha256).hexdigest()


def verify_local_signature(path: str, exp: int, sig: str) -> bool:
    return exp >= int(time.time()) and hmac.compare_digest(_sign(path, exp), sig)


def local_path(blob_path: str) -> Path:
    base = Path(get_settings().local_storage_dir).resolve()
    target = (base / blob_path).resolve()
    if base not in target.parents and target != base:
        raise ValueError("ruta inválida")
    return target


def container_for(blob_path: str) -> str:
    """Contenedor de Azure de un archivo: los documentos médicos (DAC05-213) y las fotos de
    observaciones (DAC05-208) van en sus propios contenedores privados; el resto (galería,
    chat, notas de voz) en el contenedor general."""
    s = get_settings()
    if blob_path.startswith("document/"):
        return s.azure_storage_documents_container
    if blob_path.startswith("observation_photo/"):
        return s.azure_storage_observations_container
    return s.azure_storage_container


def _azure_sas(blob_path: str, write: bool, ttl: timedelta) -> str:
    from azure.storage.blob import BlobSasPermissions, BlobServiceClient, generate_blob_sas

    s = get_settings()
    service = BlobServiceClient.from_connection_string(s.azure_storage_connection_string)
    sas = generate_blob_sas(
        account_name=service.account_name,
        container_name=container_for(blob_path),
        blob_name=blob_path,
        account_key=service.credential.account_key,
        permission=BlobSasPermissions(create=True, write=True) if write else BlobSasPermissions(read=True),
        expiry=datetime.now(UTC) + ttl,
    )
    return f"{service.url}{container_for(blob_path)}/{blob_path}?{sas}"


def upload_url(upload_id: str, blob_path: str) -> tuple[str, datetime]:
    expires = datetime.now(UTC) + UPLOAD_TTL
    if _use_azure():
        return _azure_sas(blob_path, True, UPLOAD_TTL), expires
    exp = int(expires.timestamp())
    s = get_settings()
    path = f"upload:{upload_id}"
    return f"{s.public_base_url}{s.api_prefix}/uploads/{upload_id}/content?exp={exp}&sig={_sign(path, exp)}", expires


def download_url(blob_path: str, ttl: timedelta = DOWNLOAD_TTL) -> str:
    if blob_path.startswith("observation_photo/"):
        ttl = min(ttl, OBSERVATION_MAX_TTL)
    if _use_azure():
        return _azure_sas(blob_path, False, ttl)
    exp = int((datetime.now(UTC) + ttl).timestamp())
    s = get_settings()
    return f"{s.public_base_url}{s.api_prefix}/files/{blob_path}?exp={exp}&sig={_sign('file:' + blob_path, exp)}"


def _blob_client(blob_path: str):
    """Cliente síncrono de Azure Blob. El cliente asíncrono (azure.storage.blob.aio) necesita
    aiohttp, que no es dependencia del proyecto: en Azure fallaba con 500 al registrar documentos,
    leer en voz alta y subir recetas. Se usa el síncrono dentro de un hilo (asyncio.to_thread)."""
    from azure.storage.blob import BlobServiceClient

    s = get_settings()
    svc = BlobServiceClient.from_connection_string(s.azure_storage_connection_string)
    return svc.get_blob_client(container_for(blob_path), blob_path)


async def blob_exists(blob_path: str) -> bool:
    if _use_azure():
        return await asyncio.to_thread(lambda: _blob_client(blob_path).exists())
    return local_path(blob_path).exists()


async def put_bytes(blob_path: str, data: bytes, content_type: str) -> None:
    if _use_azure():
        from azure.storage.blob import ContentSettings

        await asyncio.to_thread(
            lambda: _blob_client(blob_path).upload_blob(
                data, overwrite=True, content_settings=ContentSettings(content_type=content_type)
            )
        )
        return
    target = local_path(blob_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


async def get_bytes(blob_path: str) -> bytes:
    if _use_azure():
        return await asyncio.to_thread(lambda: _blob_client(blob_path).download_blob().readall())
    return local_path(blob_path).read_bytes()
