"""Sección 8 — Archivos y documentos médicos (subida en dos pasos con URL firmada)."""

import uuid
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from app.api.deps import CAREGIVER, DOCTOR, FAMILY, CurrentUser, DbSession, load_member, page_params
from app.core.errors import ApiError, not_found
from app.core.timeutil import dt, now_utc, uid
from app.models import Document, PatientMember, Upload, User
from app.services import storage
from app.services.family import notify_family

router = APIRouter(tags=["Archivos y documentos"])

Purpose = Literal["document", "observation_photo", "gallery_photo", "voice_note", "avatar", "chat_media"]
DocCategory = Literal["prescription", "lab_result", "medical_report", "instruction", "other"]


# La app actual envía kind/filename/size; se traducen a los campos del contrato.
APP_KIND_TO_PURPOSE = {"observation_photo": "observation_photo", "photo": "chat_media", "document": "document", "prescription": "document", "audio": "voice_note"}


class UploadIn(BaseModel):
    purpose: Purpose | None = None
    file_name: str | None = Field(default=None, min_length=1, max_length=255)
    content_type: str = Field(min_length=3, max_length=100)
    size_bytes: int | None = Field(default=None, gt=0)
    # Compatibilidad con la app actual
    kind: str | None = None
    filename: str | None = None
    size: int | None = None

    @model_validator(mode="after")
    def _compat(self):
        self.purpose = self.purpose or APP_KIND_TO_PURPOSE.get(self.kind or "")
        self.file_name = self.file_name or self.filename
        self.size_bytes = self.size_bytes or self.size
        if not (self.purpose and self.file_name and self.size_bytes):
            raise ValueError("Debes indicar purpose, file_name y size_bytes")
        return self


class DocumentIn(BaseModel):
    upload_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=150)
    category: str = "other"
    doc_date: date | None = None
    file_url: str | None = Field(default=None, description="Alias usado por la app: URL devuelta al subir")

    @model_validator(mode="after")
    def _check(self):
        if self.category not in ("prescription", "lab_result", "medical_report", "instruction", "other"):
            self.category = "other"
        if not (self.upload_id or self.file_url):
            raise ValueError("Debes indicar upload_id")
        return self


def _safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return keep[-120:] or "archivo"


@router.post("/uploads", status_code=201, summary="Solicitar URL de subida")
async def request_upload(body: UploadIn, user: CurrentUser, session: DbSession) -> dict:
    if body.content_type not in storage.ALLOWED_TYPES[body.purpose]:
        raise ApiError(400, "UNSUPPORTED_FILE_TYPE", "Tipo de archivo no permitido para este uso.")
    if body.size_bytes > storage.max_size_for(body.content_type, body.purpose):
        raise ApiError(413, "FILE_TOO_LARGE", "El archivo excede el tamaño máximo permitido.")
    upload_id = uuid.uuid4()
    blob_path = f"{body.purpose}/{user.id}/{upload_id}/{_safe_name(body.file_name)}"
    session.add(
        Upload(
            id=upload_id, user_id=user.id, purpose=body.purpose, file_name=body.file_name, blob_path=blob_path,
            content_type=body.content_type, size_bytes=body.size_bytes, status="pending", created_at=now_utc(),
        )
    )
    url, expires = storage.upload_url(str(upload_id), blob_path)
    return {
        "upload_id": uid(upload_id),
        "upload_url": url,
        "expires_at": dt(expires),
        # Compatibilidad con la app actual: URL de lectura del archivo una vez subido
        "file_url": storage.download_url(blob_path, timedelta(days=7)),
    }


@router.put("/uploads/{upload_id}/content", include_in_schema=False)
async def local_upload_content(upload_id: uuid.UUID, request: Request, session: DbSession, exp: int, sig: str) -> Response:
    """Solo almacenamiento local de desarrollo: recibe el PUT del binario (equivale a la SAS de Blob)."""
    if not storage.verify_local_signature(f"upload:{upload_id}", exp, sig):
        raise ApiError(403, "FORBIDDEN", "La URL de subida es inválida o expiró.")
    upload = await session.get(Upload, upload_id)
    if upload is None:
        raise not_found()
    data = await request.body()
    if len(data) > storage.max_size_for(upload.content_type):
        raise ApiError(413, "FILE_TOO_LARGE", "El archivo excede el tamaño máximo permitido.")
    await storage.put_bytes(upload.blob_path, data, upload.content_type)
    upload.status = "uploaded"
    upload.size_bytes = len(data)
    return Response(status_code=201)


@router.get("/files/{blob_path:path}", include_in_schema=False)
async def local_file(blob_path: str, exp: int, sig: str, session: DbSession) -> Response:
    """Solo almacenamiento local de desarrollo: descarga firmada (equivale a la SAS de lectura)."""
    if not storage.verify_local_signature("file:" + blob_path, exp, sig):
        raise ApiError(403, "FORBIDDEN", "El enlace es inválido o expiró.")
    upload = await session.scalar(select(Upload).where(Upload.blob_path == blob_path))
    try:
        data = await storage.get_bytes(blob_path)
    except (FileNotFoundError, ValueError):
        raise not_found() from None
    return Response(content=data, media_type=upload.content_type if upload else "application/octet-stream")


async def upload_from_url(session, url: str | None, user) -> Upload:
    """Encuentra la subida a partir de la URL que devolvimos (compatibilidad con la app actual)."""
    path = (url or "").split("?", 1)[0]
    rows = (
        await session.scalars(select(Upload).where(Upload.user_id == user.id).order_by(Upload.created_at.desc()).limit(200))
    ).all()
    for upload in rows:
        if path.endswith(upload.blob_path):
            return upload
    raise ApiError(400, "UPLOAD_NOT_FOUND", "El archivo referenciado no existe o no se completó la subida.")


async def require_upload(session, upload_id: uuid.UUID, user, purposes: set[str] | None = None) -> Upload:
    upload = await session.get(Upload, upload_id)
    if upload is None or upload.user_id != user.id or (purposes and upload.purpose not in purposes):
        raise ApiError(400, "UPLOAD_NOT_FOUND", "El archivo referenciado no existe o no se completó la subida.")
    if upload.status != "uploaded":
        if not await storage.blob_exists(upload.blob_path):
            raise ApiError(400, "UPLOAD_NOT_FOUND", "El archivo referenciado no existe o no se completó la subida.")
        upload.status = "uploaded"
    return upload


DOC_EXAMPLE = {
    "document_id": "3f0b6a2e-0000-4000-8000-000000000010",
    "title": "Receta Losartán",
    "category": "prescription",
    "doc_date": "2026-11-04",
    "content_type": "application/pdf",
    "size_bytes": 182344,
    "uploaded_by": "6b1f8a2e-0000-4000-8000-000000000001",
    "created_at": "2026-11-05T14:02:11Z",
    "file_url": "https://<cuenta>.blob.core.windows.net/medical-documents/document/...?<sas>",
}
DOC_ERRORS = {
    400: {"description": "Tipo de archivo no permitido (solo PDF, JPG o PNG) o subida incompleta."},
    401: {"description": "Falta el token Bearer o no es válido."},
    403: {"description": "El usuario no pertenece al círculo de cuidado del paciente."},
    404: {"description": "El paciente o el documento no existe."},
}


@router.post(
    "/patients/{patient_id}/documents",
    status_code=201,
    summary="Registrar documento médico",
    description="Registra en el expediente un archivo ya subido con `POST /uploads` (purpose=document). "
    "Solo se aceptan PDF, JPG y PNG. Pueden registrar documentos el familiar, la cuidadora y el médico.",
    responses={201: {"content": {"application/json": {"example": DOC_EXAMPLE}}}, **DOC_ERRORS},
)
async def create_document(patient_id: uuid.UUID, body: DocumentIn, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {FAMILY, CAREGIVER, DOCTOR})
    upload_id = body.upload_id or (await upload_from_url(session, body.file_url, user)).id
    upload = await require_upload(session, upload_id, user)
    # Validación del tipo de archivo (DAC05-212): el expediente solo guarda PDF o imágenes.
    if upload.content_type not in storage.ALLOWED_TYPES["document"]:
        raise ApiError(400, "UNSUPPORTED_FILE_TYPE", "Solo se aceptan documentos PDF, JPG o PNG.")
    doc = Document(
        patient_id=patient_id, upload_id=upload_id, title=body.title, category=body.category,
        doc_date=body.doc_date, uploaded_by=user.id, created_at=now_utc(),
    )
    session.add(doc)
    await session.flush()
    await notify_family(
        session, patient, user, kind="document", title="Nuevo documento",
        detail=f"agregó \"{doc.title}\" al expediente.", data={"document_id": doc.id},
    )
    return {**_doc_out(doc, upload, user.full_name), "document_id": uid(doc.id), "created_at": dt(doc.created_at)}


def _doc_out(d: Document, u: Upload, uploader_name: str | None) -> dict:
    return {
        "document_id": uid(d.id),
        "title": d.title,
        "category": d.category,
        "doc_date": d.doc_date.isoformat() if d.doc_date else None,
        "content_type": u.content_type,
        "size_bytes": u.size_bytes,
        "uploaded_by": uid(d.uploaded_by),
        "created_at": dt(d.created_at),
        # Compatibilidad con la app actual
        "id": uid(d.id),
        "file_url": storage.download_url(u.blob_path),
        "uploader_name": uploader_name,
    }


@router.get("/patients/{patient_id}/documents", summary="Listar documentos")
async def list_documents(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    request: Request,
    category: DocCategory | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    await load_member(session, user, patient_id, request=request)
    page, page_size, offset = page_params(page, page_size)
    filters = [Document.patient_id == patient_id, Document.deleted_at.is_(None)]
    if category:
        filters.append(Document.category == category)
    total = await session.scalar(select(func.count()).select_from(Document).where(*filters))
    rows = await session.execute(
        select(Document, Upload, User.full_name)
        .join(Upload, Upload.id == Document.upload_id)
        .join(User, User.id == Document.uploaded_by, isouter=True)
        .where(*filters)
        .order_by(Document.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    items = [_doc_out(d, u, name) for d, u, name in rows.all()]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


async def _document(session, document_id: uuid.UUID) -> Document:
    doc = await session.get(Document, document_id)
    if doc is None or doc.deleted_at is not None:
        raise not_found()
    return doc


DOWNLOAD_DOC = {
    "summary": "Descargar documento",
    "description": "Devuelve una URL firmada (SAS) de solo lectura, válida por 15 minutos, para abrir, "
    "descargar o compartir el documento. Puede pedirla cualquier miembro del círculo de cuidado.",
    "responses": {
        200: {"content": {"application/json": {"example": {"download_url": "https://...?<sas>", "url": "https://..."}}}},
        **{k: v for k, v in DOC_ERRORS.items() if k != 400},
    },
}


async def _download(doc: Document, user, session, request: Request) -> dict:
    await load_member(session, user, doc.patient_id, request=request)
    upload = await session.get(Upload, doc.upload_id)
    url = storage.download_url(upload.blob_path)
    return {"download_url": url, "url": url}


@router.get("/patients/{patient_id}/documents/{document_id}/download", **DOWNLOAD_DOC)
async def download_patient_document(
    patient_id: uuid.UUID, document_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request
) -> dict:
    doc = await _document(session, document_id)
    if doc.patient_id != patient_id:
        raise not_found()
    return await _download(doc, user, session, request)


@router.get("/documents/{document_id}/download", **DOWNLOAD_DOC)
async def download_document(document_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request) -> dict:
    return await _download(await _document(session, document_id), user, session, request)


@router.delete("/documents/{document_id}", status_code=204, summary="Eliminar documento")
async def delete_document(document_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Response:
    doc = await _document(session, document_id)
    _, member = await load_member(session, user, doc.patient_id)
    if not (doc.uploaded_by == user.id or (member.role == FAMILY and member.is_owner)):
        raise ApiError(403, "FORBIDDEN", "No tienes permisos para realizar esta acción sobre este paciente.")
    doc.deleted_at = now_utc()
    return Response(status_code=204)


__all__ = ["PatientMember", "require_upload", "router"]
