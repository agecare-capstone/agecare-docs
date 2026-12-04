"""El backend debe exponer todos los endpoints de la Especificación de Endpoints Backend v1.

Si alguien renombra una ruta, este test falla: así cualquier app que respete el contrato
(la nuestra o la de otro equipo) puede conectarse sin cambios.
"""

import re
from pathlib import Path

from app.main import app

CONTRACT = Path(__file__).resolve().parents[1] / "contract" / "endpoints_v1.txt"


def _norm(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


def test_every_contract_endpoint_exists():
    expected = set()
    for line in CONTRACT.read_text(encoding="utf-8").splitlines():
        method, path = line.split()
        expected.add((method, _norm(path)))

    exposed = set()
    for route in app.routes:
        path = _norm(getattr(route, "path", ""))
        for method in getattr(route, "methods", None) or []:
            exposed.add((method, path))
        if route.__class__.__name__ == "APIWebSocketRoute":
            exposed.add(("GET", path))

    missing = sorted(expected - exposed)
    assert not missing, f"Endpoints del contrato sin implementar: {missing}"
    assert len(expected) == 82
