"""Sección 4 — Pacientes, roles y onboarding."""

import uuid
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, EmailStr, Field, model_validator
from sqlalchemy import select

from app.api.deps import CAREGIVER, DOCTOR, FAMILY, CurrentUser, DbSession, load_member
from app.core.config import get_settings
from app.core.errors import ApiError, not_found
from app.core.security import hash_token, new_numeric_code, new_opaque_token
from app.core.timeutil import dt, now_utc, uid
from app.models import Invitation, Patient, PatientMember, User, Wearable
from app.services.patients import accept_invitation, find_invitation, patient_out
from app.services.vitals import create_default_thresholds
from app.services.wellbeing import quick_status

router = APIRouter(tags=["Pacientes y círculo de cuidado"])

Sex = Literal["female", "male", "other"]
Role = Literal["family", "caregiver", "doctor", "elder"]


class PatientIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    birth_date: date
    sex: Sex | None = None
    photo_url: str | None = Field(default=None, max_length=1024)
    conditions: list[str] = Field(default_factory=list)
    notes: str | None = None
    address: str | None = Field(default=None, max_length=255)
    timezone: str | None = None


class PatientPatch(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    birth_date: date | None = None
    sex: Sex | None = None
    photo_url: str | None = Field(default=None, max_length=1024)
    conditions: list[str] | None = None
    notes: str | None = None
    address: str | None = Field(default=None, max_length=255)
    timezone: str | None = None


class InviteIn(BaseModel):
    role: Role
    email: EmailStr | None = None


class AcceptIn(BaseModel):
    token: str | None = None
    code: str | None = Field(default=None, description="Código de 6 dígitos (usado por la app actual)")

    @model_validator(mode="after")
    def _one(self):
        if not (self.token or self.code):
            raise ValueError("Debes enviar token o code")
        return self


class WearableIn(BaseModel):
    serial_number: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=100)


@router.post("/patients", status_code=201, summary="Crear paciente")
async def create_patient(body: PatientIn, user: CurrentUser, session: DbSession) -> dict:
    # Rol Familiar: quien crea el paciente queda como familiar administrador.
    patient = Patient(
        full_name=body.full_name.strip(),
        birth_date=body.birth_date,
        sex=body.sex,
        photo_url=body.photo_url,
        conditions=body.conditions,
        notes=body.notes,
        address=body.address.strip() if body.address and body.address.strip() else None,
        timezone=body.timezone or get_settings().default_timezone,
    )
    session.add(patient)
    await session.flush()
    session.add(PatientMember(patient_id=patient.id, user_id=user.id, role=FAMILY, is_owner=True, joined_at=now_utc()))
    await create_default_thresholds(session, patient.id, user.id)
    await session.flush()
    await session.refresh(patient)
    return {**await patient_out(session, patient), "patient_id": uid(patient.id), "created_at": dt(patient.created_at)}


@router.get("/patients", summary="Listar mis pacientes")
async def list_patients(user: CurrentUser, session: DbSession) -> dict:
    rows = await session.execute(
        select(Patient, PatientMember.role, PatientMember.is_owner)
        .join(PatientMember, PatientMember.patient_id == Patient.id)
        .where(PatientMember.user_id == user.id, Patient.deleted_at.is_(None))
        .order_by(PatientMember.joined_at)
    )
    items = []
    for patient, role, is_owner in rows.all():
        status, count, reason = await quick_status(session, patient)
        items.append(
            {
                "patient_id": uid(patient.id),
                "full_name": patient.full_name,
                "photo_url": patient.photo_url,
                "role": role,
                # Familiar administrador: puede editar umbrales (DAC05-197).
                "is_owner": is_owner,
                "wellbeing_status": status,
                "active_alerts_count": count,
                "top_reason": reason,
            }
        )
    return {"items": items}


@router.get("/patients/{patient_id}", summary="Detalle de paciente")
async def get_patient(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request) -> dict:
    patient, _ = await load_member(session, user, patient_id, request=request)
    return await patient_out(session, patient)


@router.patch("/patients/{patient_id}", summary="Actualizar paciente")
async def patch_patient(patient_id: uuid.UUID, body: PatientPatch, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {FAMILY}, owner=True)
    for field, value in body.model_dump(exclude_unset=True).items():
        if value is None and field in ("full_name", "birth_date", "conditions", "timezone"):
            continue
        setattr(patient, field, value)
    patient.updated_at = now_utc()
    await session.flush()
    return await patient_out(session, patient)


@router.post("/patients/{patient_id}/invitations", status_code=201, summary="Invitar miembro al círculo de cuidado")
async def invite(patient_id: uuid.UUID, body: InviteIn, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id, {FAMILY}, owner=True)
    if body.email:
        existing = await session.scalar(
            select(PatientMember.id)
            .join(User, User.id == PatientMember.user_id)
            .where(PatientMember.patient_id == patient_id, User.email == body.email.lower())
        )
        if existing:
            raise ApiError(409, "MEMBER_ALREADY_EXISTS", "Esta persona ya forma parte del círculo de cuidado del paciente.")
    if body.role == "elder":
        elder = await session.scalar(
            select(PatientMember.id).where(PatientMember.patient_id == patient_id, PatientMember.role == "elder")
        )
        if elder:
            raise ApiError(409, "ELDER_ALREADY_LINKED", "El paciente ya tiene una cuenta de adulto mayor vinculada.")

    token = new_opaque_token()
    # Código de 6 dígitos que no colisione con otra invitación vigente.
    for _ in range(10):
        code = new_numeric_code()
        clash = await session.scalar(
            select(Invitation.id).where(
                Invitation.code == code, Invitation.accepted_at.is_(None), Invitation.expires_at > now_utc()
            )
        )
        if not clash:
            break
    inv = Invitation(
        patient_id=patient_id,
        email=body.email.lower() if body.email else None,
        role=body.role,
        token_hash=hash_token(token),
        code=code,
        expires_at=now_utc() + timedelta(days=get_settings().invitation_days),
        created_by=user.id,
        created_at=now_utc(),
    )
    session.add(inv)
    await session.flush()
    return {
        "invitation_id": uid(inv.id),
        "token": token,
        "invite_url": f"{get_settings().invite_base_url}?token={token}",
        "expires_at": dt(inv.expires_at),
        # Compatibilidad con la app actual (código numérico)
        "code": code,
        "role": inv.role,
    }


@router.post("/invitations/accept", summary="Aceptar invitación")
async def accept(body: AcceptIn, user: CurrentUser, session: DbSession) -> dict:
    inv = await find_invitation(session, body.token or body.code or "")
    if inv is None:
        raise ApiError(400, "INVALID_INVITATION", "La invitación no existe, ya fue usada o está vencida.")
    await accept_invitation(session, inv, user)
    patient = await session.get(Patient, inv.patient_id)
    status, count, reason = await quick_status(session, patient)
    return {
        "patient_id": uid(patient.id),
        "role": inv.role,
        # Compatibilidad con la app actual (tarjeta de paciente)
        "full_name": patient.full_name,
        "photo_url": patient.photo_url,
        "wellbeing_status": status,
        "active_alerts_count": count,
        "top_reason": reason,
    }


@router.get("/patients/{patient_id}/members", summary="Listar círculo de cuidado")
async def list_members(patient_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id, {FAMILY, DOCTOR})
    rows = await session.execute(
        select(PatientMember, User)
        .join(User, User.id == PatientMember.user_id)
        .where(PatientMember.patient_id == patient_id)
        .order_by(PatientMember.joined_at)
    )
    members = [
        {
            "user_id": uid(u.id),
            "full_name": u.full_name,
            "email": u.email,
            "phone": u.phone,  # AGE-505: "Llamar a Cuidadora" en la pantalla de caída
            "role": m.role,
            "is_owner": m.is_owner,
            "joined_at": dt(m.joined_at),
        }
        for m, u in rows.all()
    ]
    invs = await session.scalars(
        select(Invitation)
        .where(Invitation.patient_id == patient_id, Invitation.accepted_at.is_(None), Invitation.expires_at > now_utc())
        .order_by(Invitation.created_at.desc())
    )
    pending = [
        {"invitation_id": uid(i.id), "email": i.email, "role": i.role, "expires_at": dt(i.expires_at)}
        for i in invs.all()
    ]
    return {"members": members, "pending_invitations": pending}


@router.delete("/patients/{patient_id}/members/{user_id}", status_code=204, summary="Quitar miembro")
async def remove_member(patient_id: uuid.UUID, user_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Response:
    await load_member(session, user, patient_id, {FAMILY}, owner=True)
    member = await session.scalar(
        select(PatientMember).where(PatientMember.patient_id == patient_id, PatientMember.user_id == user_id)
    )
    if member is None:
        raise not_found()
    if member.is_owner:
        raise ApiError(400, "CANNOT_REMOVE_OWNER", "No puedes quitar al administrador del paciente.")
    await session.delete(member)
    return Response(status_code=204)


@router.post("/patients/{patient_id}/wearable", status_code=201, summary="Vincular wearable")
async def bind_wearable(patient_id: uuid.UUID, body: WearableIn, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id, {FAMILY, CAREGIVER})
    existing = await session.scalar(select(Wearable).where(Wearable.serial_number == body.serial_number))
    if existing is not None and existing.patient_id != patient_id and existing.is_active:
        raise ApiError(409, "WEARABLE_IN_USE", "Este dispositivo ya está vinculado a otro paciente.")
    current = await session.scalars(
        select(Wearable).where(Wearable.patient_id == patient_id, Wearable.is_active.is_(True))
    )
    for w in current.all():
        w.is_active = False
    if existing is not None:
        existing.patient_id = patient_id
        existing.model = body.model
        existing.is_active = True
        existing.linked_at = now_utc()
        wearable = existing
    else:
        wearable = Wearable(
            patient_id=patient_id, serial_number=body.serial_number, model=body.model, linked_at=now_utc()
        )
        session.add(wearable)
    await session.flush()
    return {"wearable_id": uid(wearable.id), "linked_at": dt(wearable.linked_at)}


@router.get("/patients/{patient_id}/wearable/status", summary="Estado de sincronización del wearable")
async def wearable_status(patient_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id)
    w = await session.scalar(
        select(Wearable).where(Wearable.patient_id == patient_id, Wearable.is_active.is_(True))
    )
    if w is None:
        return {"wearable_id": None, "last_sync_at": None, "battery_pct": None, "is_stale": False}
    stale = w.last_sync_at is None or w.last_sync_at < now_utc() - timedelta(hours=2)
    return {
        "wearable_id": uid(w.id),
        "last_sync_at": dt(w.last_sync_at),
        "battery_pct": w.battery_pct,
        "is_stale": stale,
    }
