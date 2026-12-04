"""Tests de integración contra PostgreSQL real (base agecare_test, ya migrada con Alembic)."""

import os

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://agecare:agecare@localhost:5432/agecare_test")
os.environ["BACKGROUND_JOBS_ENABLED"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["LOCAL_STORAGE_DIR"] = os.path.join(os.path.dirname(__file__), ".storage")

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.db.base import Base
from app.db.session import engine
from app.main import app

API = "/api/v1"


@pytest_asyncio.fixture(autouse=True)
async def clean_db():
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def register(client, email: str, name: str = "Usuario Prueba", invitation_token: str | None = None) -> dict:
    body = {"full_name": name, "email": email, "password": "Agecare123"}
    if invitation_token:
        body["invitation_token"] = invitation_token
    res = await client.post(f"{API}/auth/register", json=body)
    assert res.status_code == 201, res.text
    return res.json()


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def api():
    return API
