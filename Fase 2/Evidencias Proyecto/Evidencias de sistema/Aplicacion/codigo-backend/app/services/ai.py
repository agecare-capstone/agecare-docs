"""Integración con Claude (Anthropic API): asistente sobre el expediente (sección 10)
y lectura de recetas por imagen (sección 6.8).

Se activa con ANTHROPIC_API_KEY. Sin clave, el asistente responde 503 ASSISTANT_UNAVAILABLE
como indica el contrato.
"""

import base64
import json
import logging
import re

import anthropic

from app.core.config import get_settings

log = logging.getLogger("agecare.ai")

_client: anthropic.AsyncAnthropic | None = None

ASSISTANT_SYSTEM = """Eres el asistente de AgeCare, una app de cuidado de adultos mayores.
Respondes preguntas de la familia, la cuidadora, el médico o el propio adulto mayor
usando SOLO los datos del expediente que se entregan en el mensaje del usuario.

Reglas:
- Responde en español, con frases cortas y claras.
- Si el expediente no contiene el dato, dilo y sugiere a quién preguntar.
- No diagnostiques ni cambies indicaciones médicas; ante algo preocupante, recomienda
  contactar al médico o a emergencias.
- Cita entre corchetes las fuentes que usaste con su etiqueta, por ejemplo [Vital: SpO2 08:30].
- Escribe en texto simple: la app muestra el texto tal cual, así que no uses Markdown
  (sin títulos con #, sin negritas con ** ni tablas). Para listas usa líneas que empiecen
  con "- " y, si necesitas un título, escríbelo como una línea normal terminada en dos puntos."""

PRESCRIPTION_SCHEMA = {
    "type": "object",
    "properties": {
        "medications": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "dose": {"type": "string"},
                    "times": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                },
                "required": ["name", "dose", "times", "confidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["medications"],
    "additionalProperties": False,
}


def enabled() -> bool:
    return bool(get_settings().anthropic_api_key)


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key, timeout=60.0)
    return _client


async def _create(**kwargs):
    """Llamada con fallback del lado del servidor ante rechazos (server-side fallback)."""
    return await _get_client().beta.messages.create(
        model=get_settings().assistant_model,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        **kwargs,
    )


def _text_of(response) -> str:
    return "".join(block.text for block in response.content if block.type == "text").strip()


async def answer(question: str, record_context: str, history: list[dict]) -> str | None:
    """Devuelve la respuesta del asistente o None si el servicio no está disponible."""
    if not enabled():
        return None
    messages = [*history, {"role": "user", "content": f"<expediente>\n{record_context}\n</expediente>\n\nPregunta: {question}"}]
    try:
        response = await _create(
            max_tokens=4000,
            system=ASSISTANT_SYSTEM,
            output_config={"effort": "medium"},
            messages=messages,
        )
    except anthropic.RateLimitError:
        raise
    except (anthropic.APIStatusError, anthropic.APIConnectionError):
        log.exception("Error llamando al asistente")
        return None
    if response.stop_reason == "refusal":
        return "No puedo responder esa pregunta. Si es una urgencia, contacta al médico o a emergencias."
    return plain_text(_text_of(response)) or None


_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")


def plain_text(text: str) -> str:
    """Quita el Markdown que se escape (títulos #, negritas **): la app lo mostraría literal."""
    text = _HEADING.sub("", text)
    text = _BOLD.sub(lambda m: m.group(1) or m.group(2), text)
    return text.replace("**", "").strip()


async def read_prescription(data: bytes, content_type: str) -> list[dict] | None:
    """Extrae medicamentos de la foto o PDF de una receta. None si no se pudo leer."""
    if not enabled():
        return None
    b64 = base64.standard_b64encode(data).decode()
    if content_type == "application/pdf":
        source_block = {"type": "document", "source": {"type": "base64", "media_type": content_type, "data": b64}}
    else:
        source_block = {"type": "image", "source": {"type": "base64", "media_type": content_type, "data": b64}}
    try:
        response = await _create(
            max_tokens=4000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": PRESCRIPTION_SCHEMA}},
            messages=[
                {
                    "role": "user",
                    "content": [
                        source_block,
                        {
                            "type": "text",
                            "text": (
                                "Esta es una receta médica. Lista cada medicamento con su nombre, la dosis "
                                "(por ejemplo '50 mg' o '10 gotas') y los horarios de toma en formato HH:MM "
                                "(si dice 'cada 12 horas' usa 08:00 y 20:00; 'cada 8 horas', 08:00, 16:00 y 24:00 "
                                "como 00:00). confidence entre 0 y 1 según qué tan legible es. Si no es una receta "
                                "o no se lee, devuelve la lista vacía."
                            ),
                        },
                    ],
                }
            ],
        )
    except (anthropic.APIStatusError, anthropic.APIConnectionError):
        log.exception("Error leyendo la receta")
        return None
    if response.stop_reason != "end_turn":
        return None
    try:
        meds = json.loads(_text_of(response))["medications"]
    except (ValueError, KeyError):
        return None
    return meds or None
