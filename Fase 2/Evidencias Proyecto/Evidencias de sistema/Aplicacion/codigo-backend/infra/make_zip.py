"""Empaqueta el código para zip deploy en App Service (rutas con '/', válidas en Linux)."""

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INCLUDE_DIRS = ["app", "alembic", "scripts", "contract"]
INCLUDE_FILES = ["requirements.txt", "alembic.ini", "startup.sh"]


def main(out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in INCLUDE_FILES:
            z.write(ROOT / name, name)
        for d in INCLUDE_DIRS:
            for path in (ROOT / d).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    z.write(path, path.relative_to(ROOT).as_posix())
    print(f"zip: {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
