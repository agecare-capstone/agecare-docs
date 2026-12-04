"""Sección 12 — Vista del adulto mayor: fotos, entretenimiento y voz."""

import hashlib
import logging
import uuid
from typing import Literal
from xml.sax.saxutils import escape

import httpx
from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from app.api.deps import ELDER, FAMILY, CurrentUser, DbSession, load_member, page_params
from app.api.routes.files import require_upload
from app.core.config import get_settings
from app.core.errors import ApiError, not_found
from app.core.timeutil import dt, now_utc, uid
from app.models import ContentItem, PatientMember, Photo, PhotoReaction, Upload, User
from app.services import news, push, storage
from app.services.alerts import patient_names

router = APIRouter(tags=["Vista del adulto mayor"])
log = logging.getLogger("agecare.elder")


class PhotoIn(BaseModel):
    upload_id: uuid.UUID
    caption: str | None = Field(default=None, max_length=300)


class ReactionIn(BaseModel):
    kind: Literal["heart", "voice"]
    upload_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _voice(self):
        if self.kind == "voice" and self.upload_id is None:
            raise ValueError("upload_id es obligatorio para una reacción de voz")
        return self


class TtsIn(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    voice: str = "es-MX-DaliaNeural"
    speed: float = Field(default=0.9, ge=0.5, le=1.5)


class SttIn(BaseModel):
    upload_id: uuid.UUID
    locale: str = "es-MX"


async def photo_out(session, p: Photo) -> dict:
    upload = await session.get(Upload, p.upload_id)
    sharer = await session.get(User, p.shared_by) if p.shared_by else None
    reactions = (await session.scalars(select(PhotoReaction).where(PhotoReaction.photo_id == p.id))).all()
    return {
        "photo_id": uid(p.id),
        "photo_url": storage.download_url(upload.blob_path) if upload else None,
        "caption": p.caption,
        "shared_by": {"user_id": uid(sharer.id), "full_name": sharer.full_name} if sharer else None,
        "reactions": [
            {"reaction_id": uid(r.id), "user_id": uid(r.user_id), "kind": r.kind, "created_at": dt(r.created_at)}
            for r in reactions
        ],
        "created_at": dt(p.created_at),
    }


@router.post("/patients/{patient_id}/photos", status_code=201, summary="Compartir foto a la galería")
async def share_photo(patient_id: uuid.UUID, body: PhotoIn, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id, {FAMILY})
    await require_upload(session, body.upload_id, user, {"gallery_photo"})
    photo = Photo(patient_id=patient_id, upload_id=body.upload_id, shared_by=user.id, caption=body.caption, created_at=now_utc())
    session.add(photo)
    await session.flush()
    elders = (
        await session.scalars(
            select(PatientMember.user_id).where(PatientMember.patient_id == patient_id, PatientMember.role == ELDER)
        )
    ).all()
    await push.send_to_users(
        session, list(elders), title="Nueva foto de la familia", body=body.caption or f"{user.full_name} compartió una foto",
        data={"type": "photo", "photo_id": str(photo.id), "patient_id": str(patient_id)},
    )
    return {"photo_id": uid(photo.id), "created_at": dt(photo.created_at)}


@router.get("/patients/{patient_id}/photos", summary="Galería de fotos")
async def gallery(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, page: int = 1, page_size: int = 30) -> dict:
    await load_member(session, user, patient_id)
    page, page_size, offset = page_params(page, page_size)
    filters = [Photo.patient_id == patient_id, Photo.deleted_at.is_(None)]
    total = await session.scalar(select(func.count()).select_from(Photo).where(*filters))
    rows = (
        await session.scalars(select(Photo).where(*filters).order_by(Photo.created_at.desc()).offset(offset).limit(page_size))
    ).all()
    return {"items": [await photo_out(session, p) for p in rows], "total": total}


async def _photo(session, photo_id: uuid.UUID) -> Photo:
    photo = await session.get(Photo, photo_id)
    if photo is None or photo.deleted_at is not None:
        raise not_found()
    return photo


@router.post("/photos/{photo_id}/reactions", status_code=201, summary="Reaccionar a una foto")
async def react(photo_id: uuid.UUID, body: ReactionIn, user: CurrentUser, session: DbSession) -> dict:
    photo = await _photo(session, photo_id)
    patient, _ = await load_member(session, user, photo.patient_id)
    if body.kind == "heart":
        dup = await session.scalar(
            select(PhotoReaction.id).where(
                PhotoReaction.photo_id == photo_id, PhotoReaction.user_id == user.id, PhotoReaction.kind == "heart"
            )
        )
        if dup:
            raise ApiError(409, "ALREADY_REACTED", "Ya reaccionaste con un corazón a esta foto.")
    else:
        await require_upload(session, body.upload_id, user, {"voice_note"})
    reaction = PhotoReaction(photo_id=photo_id, user_id=user.id, kind=body.kind, upload_id=body.upload_id, created_at=now_utc())
    session.add(reaction)
    await session.flush()
    if photo.shared_by and photo.shared_by != user.id:
        text = "le encantó tu foto" if body.kind == "heart" else "te dejó una nota de voz en tu foto"
        await push.send_to_users(
            session, [photo.shared_by], title=patient.full_name, body=f"{user.full_name} {text}",
            data={"type": "photo_reaction", "photo_id": str(photo_id)},
        )
    return {"reaction_id": uid(reaction.id)}


@router.delete("/photos/{photo_id}", status_code=204, summary="Eliminar foto de la galería")
async def delete_photo(photo_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Response:
    photo = await _photo(session, photo_id)
    _, member = await load_member(session, user, photo.patient_id, {FAMILY})
    if photo.shared_by != user.id and not member.is_owner:
        raise ApiError(403, "FORBIDDEN", "No tienes permisos para realizar esta acción sobre este paciente.")
    photo.deleted_at = now_utc()
    return Response(status_code=204)


@router.get(
    "/content/feed",
    summary="Contenido de entretenimiento (chistes y noticias)",
    description="Noticias: titulares de actualidad (Google Noticias Chile) con `url` a la nota original; si no se "
    "pueden obtener, las noticias guardadas. Chistes: al azar de la base de datos, distintos en cada consulta. "
    "`kind=all` intercala ambos.",
)
async def content_feed(
    user: CurrentUser,
    session: DbSession,
    kind: Literal["joke", "news", "all"] = "all",
    limit: int = 20,
    locale: str = "es",
    category: Literal["joke", "news"] | None = None,
) -> dict:
    roles = set((await session.scalars(select(PatientMember.role).where(PatientMember.user_id == user.id))).all())
    if roles and not roles & {ELDER, FAMILY}:
        raise ApiError(403, "FORBIDDEN", "No tienes permisos para realizar esta acción sobre este paciente.")
    limit = max(1, min(limit, 50))
    kind = category or kind  # la app antigua manda "category"
    base = select(ContentItem).where(ContentItem.is_active.is_(True), ContentItem.locale == locale)

    news_items: list[dict] = []
    if kind in ("news", "all"):
        news_items = [
            {
                "content_id": "news-" + hashlib.sha1(h["url"].encode()).hexdigest()[:16],
                "kind": "news",
                "title": h["title"],
                "body": h["source"] or "",
                "source": h["source"],
                "url": h["url"],
                "audio_url": None,
                "published_at": dt(h["published_at"]),
            }
            for h in await news.headlines(limit)
        ]
        if not news_items:
            stored = await session.scalars(
                base.where(ContentItem.kind == "news").order_by(ContentItem.published_at.desc()).limit(limit)
            )
            news_items = [_content_out(c) for c in stored]

    jokes: list[dict] = []
    if kind in ("joke", "all"):
        rows = await session.scalars(base.where(ContentItem.kind == "joke").order_by(func.random()).limit(limit))
        jokes = [_content_out(c) for c in rows]

    if kind == "all":
        # Intercala: noticia, chiste, noticia, chiste...
        mixed: list[dict] = []
        for i in range(max(len(news_items), len(jokes))):
            mixed += news_items[i : i + 1] + jokes[i : i + 1]
        return {"items": mixed[:limit]}
    return {"items": news_items if kind == "news" else jokes}


def _content_out(c: ContentItem) -> dict:
    return {
        "content_id": uid(c.id),
        "kind": c.kind,
        "title": c.title,
        "body": c.body,
        "source": c.source,
        "url": None,
        "audio_url": c.audio_url,
        "published_at": dt(c.published_at),
    }


def _speech_ready() -> bool:
    s = get_settings()
    return bool(s.azure_speech_key and s.azure_speech_region)


@router.post("/tts", summary="Sintetizar voz (leer en voz alta)")
async def tts(body: TtsIn, user: CurrentUser) -> dict:
    if not _speech_ready():
        raise ApiError(503, "TTS_UNAVAILABLE", "La lectura en voz alta no está disponible en este momento.")
    s = get_settings()
    key = hashlib.sha256(f"{body.voice}|{body.speed}|{body.text}".encode()).hexdigest()
    blob_path = f"tts/{key}.mp3"
    if not await storage.blob_exists(blob_path):
        rate = f"{round((body.speed - 1) * 100):+d}%"
        ssml = (
            f"<speak version='1.0' xml:lang='es-MX'><voice name='{escape(body.voice)}'>"
            f"<prosody rate='{rate}'>{escape(body.text)}</prosody></voice></speak>"
        )
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                res = await client.post(
                    f"https://{s.azure_speech_region}.tts.speech.microsoft.com/cognitiveservices/v1",
                    content=ssml.encode(),
                    headers={
                        "Ocp-Apim-Subscription-Key": s.azure_speech_key,
                        "Content-Type": "application/ssml+xml",
                        "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
                    },
                )
            res.raise_for_status()
        except httpx.HTTPError:
            log.exception("Error de Azure Speech (TTS)")
            raise ApiError(503, "TTS_UNAVAILABLE", "La lectura en voz alta no está disponible en este momento.") from None
        await storage.put_bytes(blob_path, res.content, "audio/mpeg")
    words = len(body.text.split())
    duration = max(1, round(words / (2.5 * body.speed)))
    from datetime import timedelta

    return {"audio_url": storage.download_url(blob_path, timedelta(hours=1)), "duration_sec": duration}


@router.post("/stt", summary="Transcribir voz a texto (dictado)")
async def stt(body: SttIn, user: CurrentUser, session: DbSession) -> dict:
    upload = await require_upload(session, body.upload_id, user)
    if not upload.content_type.startswith("audio/"):
        raise ApiError(400, "UNSUPPORTED_FILE_TYPE", "Tipo de archivo no permitido para este uso.")
    if not _speech_ready():
        raise ApiError(503, "STT_UNAVAILABLE", "El dictado por voz no está disponible en este momento.")
    s = get_settings()
    audio = await storage.get_bytes(upload.blob_path)
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            res = await client.post(
                f"https://{s.azure_speech_region}.stt.speech.microsoft.com/speech/recognition/conversation/cognitiveservices/v1",
                params={"language": body.locale, "format": "detailed"},
                content=audio,
                headers={"Ocp-Apim-Subscription-Key": s.azure_speech_key, "Content-Type": upload.content_type},
            )
        res.raise_for_status()
        data = res.json()
    except (httpx.HTTPError, ValueError):
        log.exception("Error de Azure Speech (STT)")
        raise ApiError(422, "STT_FAILED", "No pudimos entender el audio. Intenta de nuevo.") from None
    best = (data.get("NBest") or [{}])[0]
    text = best.get("Display") or data.get("DisplayText")
    if data.get("RecognitionStatus") != "Success" or not text:
        raise ApiError(422, "STT_FAILED", "No pudimos entender el audio. Intenta de nuevo.")
    return {"text": text, "confidence": float(best.get("Confidence", 0.0))}


__all__ = ["patient_names", "router"]
