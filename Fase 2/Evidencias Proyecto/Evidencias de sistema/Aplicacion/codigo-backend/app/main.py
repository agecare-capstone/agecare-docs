"""AgeCare Core API — implementa la Especificación de Endpoints Backend v1 (Alloxentric)."""

import asyncio
import contextlib
import logging
import secrets

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app import jobs
from app.api.routes import (
    alerts,
    assistant,
    auth,
    caregiver,
    chat,
    elder,
    files,
    journal,
    marketplace,
    medications,
    nutrition,
    patients,
    plans,
    users,
    vitals,
)
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.db.session import engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

VERSION = "1.0.0"

# OpenAPI no describe WebSockets, así que el socket del chat se documenta en
# la sección "Chat de coordinación" de /docs.
CHAT_WS_DOC = """Mensajes del grupo de cuidado de cada paciente. Para recibirlos en tiempo real:

**WebSocket** `wss://<host>/ws/patients/{patient_id}/chat?token=<access_token>`
(alias: `/api/v1/ws/patients/{patient_id}/chat`)

- `token`: el mismo access token JWT de la API. Solo entran miembros del grupo del paciente.
- Cierres: `4401` token inválido o vencido · `4403` el usuario no pertenece al grupo.
- Eventos del servidor, como `{"event": ..., "data": {...}}`:
  `message.new` (mensaje nuevo, mismo formato que `GET /chat/messages`),
  `message.read` (`user_id`, `last_read_message_id`) y `typing` (`user_id`).
- Eventos del cliente: `{"event": "typing"}` y `{"event": "ping"}` (responde `pong`).

Los mensajes se envían con `POST /chat/messages`; quien no está conectado al socket recibe un push.
"""


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    task = None
    if get_settings().background_jobs_enabled:
        task = asyncio.create_task(jobs.loop())
    yield
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await engine.dispose()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="AgeCare Core API",
        version=VERSION,
        description="Backend de AgeCare según la Especificación de Endpoints Backend v1. "
        "Todos los errores responden {error: {code, message, details, request_id}}.",
        openapi_tags=[{"name": "Chat de coordinación", "description": CHAT_WS_DOC}],
        openapi_url=f"{s.api_prefix}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware, allow_origins=s.cors_origins, allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Request-ID"]
    )

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID") or f"req_{secrets.token_hex(6)}"
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    install_error_handlers(app)

    for module in (
        auth, users, patients, vitals, medications, journal, files, alerts, assistant, chat,
        elder, caregiver, marketplace, nutrition, plans,
    ):
        app.include_router(module.router, prefix=s.api_prefix)
    app.include_router(chat.ws_router)

    @app.get("/", include_in_schema=False)
    async def root():
        return {"status": "online", "service": "AgeCare Core API", "version": VERSION, "docs": "/docs"}

    @app.get("/health", tags=["Operación"], summary="Estado del servicio y de la base de datos")
    async def health():
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok", "database": "ok", "version": VERSION}

    return app


app = create_app()
