"""Titulares de actualidad para "Para ti": Google Noticias (Chile, en español), con enlace a la nota.

Se piden al RSS público y se guardan en memoria 30 minutos, así la app del adulto mayor siempre
muestra noticias del día sin depender de un proveedor de pago. Si el RSS no responde, se
devuelven los últimos titulares que se alcanzaron a obtener (o ninguno).
"""

import logging
import os
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

log = logging.getLogger("agecare.news")

FEED_URL = os.getenv("NEWS_FEED_URL", "https://news.google.com/rss?hl=es-419&gl=CL&ceid=CL:es-419")
CACHE_SECONDS = 30 * 60
TIMEOUT_SECONDS = 6

_cache: dict = {"at": 0.0, "items": []}


def parse_feed(xml_text: str) -> list[dict]:
    """Titulares del RSS: título (sin el medio al final), medio, enlace y fecha."""
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link.startswith("http"):
            continue
        source = (item.findtext("source") or "").strip()
        # Google Noticias termina el título con " - Medio".
        if source and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")].strip()
        elif not source and " - " in title:
            title, source = (part.strip() for part in title.rsplit(" - ", 1))
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "").astimezone(UTC)
        except (TypeError, ValueError):
            published = datetime.now(UTC)
        items.append({"title": title, "source": source or None, "url": link, "published_at": published})
    return items


async def fetch_headlines() -> list[dict]:
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True) as client:
        res = await client.get(FEED_URL, headers={"User-Agent": "AgeCare/1.0"})
        res.raise_for_status()
    return parse_feed(res.text)


async def headlines(limit: int = 20) -> list[dict]:
    """Titulares recientes (en caché 30 min)."""
    if time.monotonic() - _cache["at"] > CACHE_SECONDS or not _cache["items"]:
        try:
            items = await fetch_headlines()
            if items:
                _cache.update(at=time.monotonic(), items=items)
        except (httpx.HTTPError, ET.ParseError):
            log.warning("No se pudieron obtener las noticias", exc_info=True)
    return _cache["items"][:limit]
