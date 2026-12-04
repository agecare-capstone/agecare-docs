"""Dependencias comunes: sesión de BD, usuario autenticado y autorización por membresía.

La autorización por recurso se valida contra patient_members (sección 2.2) mediante
`load_member`, equivalente a la dependencia get_patient_member(role_required) del Anexo B.
"""

import uuid
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import forbidden, not_found, unauthorized
from app.core.security import decode_access_token
from app.core.timeutil import now_utc
from app.db.session import get_session
from app.models import AccessLog, Patient, PatientMember, User

DbSession = Annotated[AsyncSession, Depends(get_session)]

_bearer = HTTPBearer(auto_error=False, description="Access token JWT (Authorization: Bearer <token>)")

FAMILY, CAREGIVER, DOCTOR, ELDER = "family", "caregiver", "doctor", "elder"
ALL_ROLES = {FAMILY, CAREGIVER, DOCTOR, ELDER}


async def get_current_user(
    session: DbSession,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if creds is None:
        raise unauthorized()
    payload = decode_access_token(creds.credentials)
    if payload is None:
        raise unauthorized()
    try:
        user_id = uuid.UUID(payload["sub"])
    except (KeyError, ValueError):
        raise unauthorized() from None
    user = await session.get(User, user_id)
    if user is None:
        raise unauthorized()
    return user


async def get_optional_user(
    session: DbSession,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User | None:
    if creds is None:
        return None
    payload = decode_access_token(creds.credentials)
    if payload is None:
        return None
    try:
        return await session.get(User, uuid.UUID(payload["sub"]))
    except (KeyError, ValueError):
        return None


CurrentUser = Annotated[User, Depends(get_current_user)]


async def load_member(
    session: AsyncSession,
    user: User,
    patient_id: uuid.UUID,
    roles: set[str] | None = None,
    *,
    owner: bool = False,
    demo_family: bool = False,
    request: Request | None = None,
) -> tuple[Patient, PatientMember]:
    """Devuelve (paciente, membresía) o lanza 404/403.

    roles: roles autorizados; None = cualquier miembro.
    owner: exige ser el familiar administrador.
    demo_family: con DEMO_PERMISSIVE_ROLES=true, el familiar también queda autorizado.
    """
    patient = await session.get(Patient, patient_id)
    if patient is None or patient.deleted_at is not None:
        raise not_found()
    member = await session.scalar(
        select(PatientMember).where(
            PatientMember.patient_id == patient_id, PatientMember.user_id == user.id
        )
    )
    if member is None:
        raise forbidden()
    allowed = set(roles) if roles is not None else set(ALL_ROLES)
    if demo_family and get_settings().demo_permissive_roles:
        allowed.add(FAMILY)
    if member.role not in allowed:
        raise forbidden()
    if owner and not member.is_owner:
        raise forbidden()
    if request is not None:
        session.add(
            AccessLog(
                user_id=user.id,
                patient_id=patient_id,
                method=request.method,
                path=request.url.path[:500],
                created_at=now_utc(),
            )
        )
    return patient, member


async def user_roles(session: AsyncSession, user_id: uuid.UUID) -> dict[str, str]:
    rows = await session.execute(
        select(PatientMember.patient_id, PatientMember.role).where(PatientMember.user_id == user_id)
    )
    return {str(pid): role for pid, role in rows.all()}


def page_params(page: int, page_size: int, max_size: int = 100) -> tuple[int, int, int]:
    page = max(1, page)
    page_size = max(1, min(page_size, max_size))
    return page, page_size, (page - 1) * page_size
