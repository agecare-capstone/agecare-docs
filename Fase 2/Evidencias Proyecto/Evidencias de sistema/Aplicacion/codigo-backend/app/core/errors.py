"""Formato estándar de error (sección 2.4) y errores comunes (sección 2.5).

Todos los errores responden:
    {"error": {"code": str, "message": str, "details": list | null, "request_id": str}}
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("agecare")


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: list | None = None):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


COMMON_MESSAGES = {
    400: ("BAD_REQUEST", "La solicitud no es válida."),
    401: ("UNAUTHORIZED", "Tu sesión expiró. Vuelve a iniciar sesión."),
    403: ("FORBIDDEN", "No tienes permisos para realizar esta acción sobre este paciente."),
    404: ("NOT_FOUND", "El recurso solicitado no existe o no está disponible."),
    405: ("METHOD_NOT_ALLOWED", "Método no permitido para este recurso."),
    422: ("VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados."),
    429: ("RATE_LIMITED", "Demasiadas solicitudes. Intenta de nuevo en unos segundos."),
    500: ("INTERNAL_ERROR", "Algo salió mal de nuestro lado. Intenta más tarde."),
}


def unauthorized() -> ApiError:
    return ApiError(401, *COMMON_MESSAGES[401])


def forbidden() -> ApiError:
    return ApiError(403, *COMMON_MESSAGES[403])


def not_found() -> ApiError:
    return ApiError(404, *COMMON_MESSAGES[404])


def _body(request: Request, code: str, message: str, details: list | None = None) -> dict:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": getattr(request.state, "request_id", None),
        }
    }


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return JSONResponse(
            status_code=exc.status_code, content=_body(request, exc.code, exc.message, exc.details)
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        details = [
            {
                "field": ".".join(str(p) for p in err.get("loc", []) if p != "body"),
                "message": err.get("msg"),
                "type": err.get("type"),
            }
            for err in exc.errors()
        ]
        code, message = COMMON_MESSAGES[422]
        return JSONResponse(status_code=422, content=_body(request, code, message, details))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code, message = COMMON_MESSAGES.get(exc.status_code, ("ERROR", str(exc.detail)))
        return JSONResponse(status_code=exc.status_code, content=_body(request, code, message))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("Error no controlado en %s %s", request.method, request.url.path)
        code, message = COMMON_MESSAGES[500]
        return JSONResponse(status_code=500, content=_body(request, code, message))
