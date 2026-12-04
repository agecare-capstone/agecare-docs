"""Sección 3 — Autenticación y cuenta de usuario."""

import logging
import uuid
from datetime import timedelta

from fastapi import APIRouter, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select, update

from app.api.deps import CurrentUser, DbSession, user_roles
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    is_strong_password,
    new_opaque_token,
    verify_password,
)
from app.core.timeutil import now_utc, uid
from app.models import Invitation, PasswordResetToken, PatientMember, PushDevice, RefreshToken, User
from app.services.patients import accept_invitation, find_invitation, memberships_out

router = APIRouter(tags=["Autenticación y cuenta"])
log = logging.getLogger("agecare.auth")

WEAK = ApiError(400, "WEAK_PASSWORD", "La contraseña no cumple los requisitos mínimos de seguridad.")
INVALID_INVITATION = ApiError(400, "INVALID_INVITATION", "La invitación no existe, ya fue usada o está vencida.")


class RegisterIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str
    phone: str | None = Field(default=None, max_length=20)
    invitation_token: str | None = None
    locale: str = "es"


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class LogoutIn(BaseModel):
    refresh_token: str
    device_id: uuid.UUID | None = None


class RecoveryIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    reset_token: str
    new_password: str


async def issue_tokens(session: DbSession, user: User) -> tuple[str, str]:
    s = get_settings()
    refresh = new_opaque_token()
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_token(refresh),
            expires_at=now_utc() + timedelta(days=s.refresh_token_days),
            created_at=now_utc(),
        )
    )
    access = create_access_token(user.id, await user_roles(session, user.id))
    return access, refresh


@router.post("/auth/register", status_code=201, summary="Registrar cuenta")
async def register(body: RegisterIn, session: DbSession) -> dict:
    email = body.email.lower()
    if not is_strong_password(body.password):
        raise WEAK
    if await session.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise ApiError(409, "EMAIL_ALREADY_EXISTS", "Ya existe una cuenta con este correo electrónico.")

    invitation: Invitation | None = None
    if body.invitation_token:
        invitation = await find_invitation(session, body.invitation_token)
        if invitation is None:
            raise INVALID_INVITATION

    user = User(
        email=email,
        password_hash=hash_password(body.password),
        full_name=body.full_name.strip(),
        phone=body.phone,
        locale=body.locale or "es",
    )
    session.add(user)
    await session.flush()

    role = None
    if invitation is not None:
        await accept_invitation(session, invitation, user)
        role = invitation.role

    access, refresh = await issue_tokens(session, user)
    return {
        "user_id": uid(user.id),
        "email": user.email,
        "role": role,
        "access_token": access,
        "refresh_token": refresh,
    }


@router.post("/auth/login", summary="Iniciar sesión")
async def login(body: LoginIn, session: DbSession) -> dict:
    s = get_settings()
    user = await session.scalar(select(User).where(func.lower(User.email) == body.email.lower()))
    invalid = ApiError(401, "INVALID_CREDENTIALS", "Correo o contraseña incorrectos.")
    if user is None:
        raise invalid
    now = now_utc()
    if user.locked_until and user.locked_until > now:
        raise ApiError(
            423, "ACCOUNT_LOCKED", "Cuenta bloqueada temporalmente por intentos fallidos. Intenta en 15 minutos."
        )
    if not verify_password(body.password, user.password_hash):
        user.failed_login_count += 1
        if user.failed_login_count >= s.login_max_attempts:
            user.locked_until = now + timedelta(minutes=s.login_lock_minutes)
            user.failed_login_count = 0
        await session.commit()
        raise invalid
    user.failed_login_count = 0
    user.locked_until = None

    access, refresh = await issue_tokens(session, user)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "user": {
            "user_id": uid(user.id),
            "full_name": user.full_name,
            "email": user.email,
            "locale": user.locale,
            "phone": user.phone,
            "avatar_url": user.avatar_url,
        },
        "memberships": await memberships_out(session, user.id),
    }


@router.post("/auth/refresh", summary="Refrescar token")
async def refresh(body: RefreshIn, session: DbSession) -> dict:
    token = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(body.refresh_token))
    )
    if token is None or token.revoked_at is not None or token.expires_at < now_utc():
        raise ApiError(401, "INVALID_REFRESH_TOKEN", "El token de refresco es inválido, expiró o ya fue utilizado.")
    token.revoked_at = now_utc()  # rotación
    user = await session.get(User, token.user_id)
    access, new_refresh = await issue_tokens(session, user)
    return {"access_token": access, "refresh_token": new_refresh}


@router.post("/auth/logout", status_code=204, summary="Cerrar sesión")
async def logout(body: LogoutIn, session: DbSession) -> Response:
    # La app envía el logout sin access token; basta con el refresh token para revocarlo.
    token = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(body.refresh_token))
    )
    if token is not None and token.revoked_at is None:
        token.revoked_at = now_utc()
        if body.device_id:
            await session.execute(
                update(PushDevice)
                .where(PushDevice.id == body.device_id, PushDevice.user_id == token.user_id)
                .values(is_active=False)
            )
    return Response(status_code=204)


@router.post("/auth/password/recovery", status_code=202, summary="Solicitar recuperación de contraseña")
async def password_recovery(body: RecoveryIn, session: DbSession) -> Response:
    user = await session.scalar(select(User).where(func.lower(User.email) == body.email.lower()))
    if user is not None:
        token = new_opaque_token()
        session.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash=hash_token(token),
                expires_at=now_utc() + timedelta(minutes=get_settings().password_reset_minutes),
            )
        )
        # Envío de correo pendiente de proveedor (Azure Communication Services).
        log.info("Recuperación de contraseña para %s: token=%s", user.email, token)
    return Response(status_code=202)


@router.post("/auth/password/reset", status_code=204, summary="Restablecer contraseña")
async def password_reset(body: ResetIn, session: DbSession) -> Response:
    token = await session.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == hash_token(body.reset_token))
    )
    if token is None or token.used_at is not None or token.expires_at < now_utc():
        raise ApiError(400, "INVALID_RESET_TOKEN", "El enlace de recuperación es inválido o expiró. Solicita uno nuevo.")
    if not is_strong_password(body.new_password):
        raise WEAK
    user = await session.get(User, token.user_id)
    user.password_hash = hash_password(body.new_password)
    token.used_at = now_utc()
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now_utc())
    )
    return Response(status_code=204)


# Re-export para otros módulos
__all__ = ["CurrentUser", "PatientMember", "issue_tokens", "router"]
