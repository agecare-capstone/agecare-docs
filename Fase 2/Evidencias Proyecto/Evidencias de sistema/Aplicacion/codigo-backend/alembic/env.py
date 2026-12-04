"""Migraciones con Alembic sobre el motor async (asyncpg)."""

import asyncio

from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401  registra todas las tablas
from alembic import context
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import _connect_args

target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to):
    """Las particiones mensuales de vital_readings se gestionan con SQL, no con el ORM."""
    table = obj.table.name if type_ == "index" else name
    return not (table or "").startswith("vital_readings_")


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url, target_metadata=target_metadata, literal_binds=True, compare_type=True, include_object=include_object
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(get_settings().database_url, connect_args=_connect_args())
    async with engine.connect() as conn:
        await conn.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
