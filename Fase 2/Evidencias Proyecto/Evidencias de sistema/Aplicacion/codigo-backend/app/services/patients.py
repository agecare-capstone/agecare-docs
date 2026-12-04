"""Lógica compartida de pacientes, membresías e invitaciones (sección 4)."""

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.core.security import hash_token
from app.core.timeutil import dt, now_utc, uid
from app.models import Invitation, Patient, PatientMember, User, Wearable


async def memberships_out(session: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    rows = await session.execute(
        select(PatientMember.patient_id, Patient.full_name, PatientMember.role, PatientMember.is_owner)
        .join(Patient, Patient.id == PatientMember.patient_id)
        .where(PatientMember.user_id == user_id, Patient.deleted_at.is_(None))
        .order_by(PatientMember.joined_at)
    )
    return [
        {"patient_id": uid(pid), "patient_name": name, "role": role, "is_owner": owner}
        for pid, name, role, owner in rows.all()
    ]


async def user_out(session: AsyncSession, user: User) -> dict:
    return {
        "user_id": uid(user.id),
        "full_name": user.full_name,
        "email": user.email,
        "phone": user.phone,
        "avatar_url": user.avatar_url,
        "locale": user.locale,
        "memberships": await memberships_out(session, user.id),
    }


async def find_invitation(session: AsyncSession, token_or_code: str) -> Invitation | None:
    """Acepta el token largo del contrato o el código de 6 dígitos que usa la app."""
    value = token_or_code.strip()
    inv = await session.scalar(
        select(Invitation)
        .where(
            or_(Invitation.token_hash == hash_token(value), Invitation.code == value),
            Invitation.accepted_at.is_(None),
            Invitation.expires_at > now_utc(),
        )
        .order_by(Invitation.created_at.desc())
        .limit(1)
    )
    return inv


async def accept_invitation(session: AsyncSession, inv: Invitation, user: User) -> PatientMember:
    existing = await session.scalar(
        select(PatientMember).where(PatientMember.patient_id == inv.patient_id, PatientMember.user_id == user.id)
    )
    if existing is not None:
        raise ApiError(409, "MEMBER_ALREADY_EXISTS", "Esta persona ya forma parte del círculo de cuidado del paciente.")
    if inv.role == "elder":
        elder = await session.scalar(
            select(PatientMember.id).where(PatientMember.patient_id == inv.patient_id, PatientMember.role == "elder")
        )
        if elder is not None:
            raise ApiError(409, "ELDER_ALREADY_LINKED", "El paciente ya tiene una cuenta de adulto mayor vinculada.")
    member = PatientMember(
        patient_id=inv.patient_id, user_id=user.id, role=inv.role, is_owner=False, joined_at=now_utc()
    )
    session.add(member)
    inv.accepted_by = user.id
    inv.accepted_at = now_utc()
    await session.flush()
    return member


async def wearable_out(session: AsyncSession, patient_id: uuid.UUID) -> dict | None:
    w = await session.scalar(
        select(Wearable).where(Wearable.patient_id == patient_id, Wearable.is_active.is_(True))
    )
    if w is None:
        return None
    return {
        "wearable_id": uid(w.id),
        "model": w.model,
        "serial_number": w.serial_number,
        "last_sync_at": dt(w.last_sync_at),
        "battery_pct": w.battery_pct,
    }


async def patient_out(session: AsyncSession, p: Patient) -> dict:
    return {
        "patient_id": uid(p.id),
        "full_name": p.full_name,
        "birth_date": p.birth_date.isoformat(),
        "sex": p.sex,
        "photo_url": p.photo_url,
        "conditions": p.conditions or [],
        "notes": p.notes,
        "address": p.address,
        "timezone": p.timezone,
        "wearable": await wearable_out(session, p.id),
        "created_at": dt(p.created_at),
    }
