"""Motor async de SQLAlchemy 2 + asyncpg."""

import ssl
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings


def _connect_args() -> dict:
    if get_settings().database_ssl:
        # Azure Database for PostgreSQL exige TLS.
        return {"ssl": ssl.create_default_context()}
    return {}


_pool = {"poolclass": NullPool} if get_settings().app_env == "test" else {"pool_pre_ping": True}
engine = create_async_engine(get_settings().database_url, connect_args=_connect_args(), **_pool)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
