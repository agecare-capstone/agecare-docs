"""Fechas: todo se guarda y transmite en UTC (sufijo Z); los horarios de medicación
se interpretan en la zona horaria del paciente (sección 2.3)."""

import uuid
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo


def now_utc() -> datetime:
    return datetime.now(UTC)


def dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def d(value: date | None) -> str | None:
    return value.isoformat() if value else None


def uid(value: uuid.UUID | None) -> str | None:
    return str(value) if value else None


def tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "America/Santiago")
    except Exception:
        return ZoneInfo("America/Santiago")


def local_today(tz_name: str) -> date:
    return now_utc().astimezone(tz(tz_name)).date()


def local_day_bounds(day: date, tz_name: str) -> tuple[datetime, datetime]:
    """Inicio y fin (UTC) de un día calendario en la zona del paciente."""
    zone = tz(tz_name)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day, time.max, tzinfo=zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def parse_hhmm(value: str) -> time:
    hh, mm = value.strip().split(":")[:2]
    return time(int(hh), int(mm))
