"""OCR de recetas (sección 6.8).

Orden de preferencia: Azure AI Document Intelligence (stack del contrato) y, si no está
configurado, lectura directa de la imagen con Claude. Devuelve sugerencias
{name, dose, times, confidence} o None si no se pudo leer.
"""

import asyncio
import logging
import re

import httpx

from app.core.config import get_settings
from app.core.errors import ApiError
from app.services import ai

log = logging.getLogger("agecare.ocr")

_DOSE = re.compile(r"(\d+[.,]?\d*\s*(mg|mcg|g|ml|gotas|comprimidos?|c[aá]psulas?|ui))", re.I)
_EVERY = re.compile(r"cada\s+(\d{1,2})\s*(h|horas)", re.I)


def _times_for(text: str) -> list[str]:
    m = _EVERY.search(text)
    if not m:
        return ["08:00"]
    every = int(m.group(1))
    if every <= 0 or 24 % every:
        return ["08:00"]
    return [f"{(8 + i * every) % 24:02d}:00" for i in range(24 // every)]


def _parse_lines(lines: list[str]) -> list[dict]:
    meds = []
    for line in lines:
        dose = _DOSE.search(line)
        if not dose:
            continue
        name = line[: dose.start()].strip(" -:•*").strip()
        if len(name) < 3:
            continue
        meds.append({"name": name[:120], "dose": dose.group(1), "times": _times_for(line), "confidence": 0.6})
    return meds


async def _azure_read(data: bytes, content_type: str) -> list[dict] | None:
    s = get_settings()
    url = f"{s.azure_doc_intelligence_endpoint.rstrip('/')}/documentintelligence/documentModels/prebuilt-read:analyze?api-version=2024-11-30"
    headers = {"Ocp-Apim-Subscription-Key": s.azure_doc_intelligence_key, "Content-Type": content_type}
    async with httpx.AsyncClient(timeout=30) as client:
        res = await client.post(url, content=data, headers=headers)
        if res.status_code >= 400:
            log.warning("Document Intelligence %s: %s", res.status_code, res.text[:300])
            return None
        op = res.headers.get("operation-location")
        for _ in range(30):
            await asyncio.sleep(1)
            poll = await client.get(op, headers={"Ocp-Apim-Subscription-Key": s.azure_doc_intelligence_key})
            body = poll.json()
            if body.get("status") == "succeeded":
                lines = [ln["content"] for page in body["analyzeResult"].get("pages", []) for ln in page.get("lines", [])]
                return _parse_lines(lines) or None
            if body.get("status") == "failed":
                return None
    return None


async def extract_medications(data: bytes, content_type: str) -> list[dict] | None:
    s = get_settings()
    if s.azure_doc_intelligence_endpoint and s.azure_doc_intelligence_key:
        return await _azure_read(data, content_type)
    if ai.enabled():
        return await ai.read_prescription(data, content_type)
    raise ApiError(503, "OCR_UNAVAILABLE", "La lectura de recetas no está disponible en este momento.")
