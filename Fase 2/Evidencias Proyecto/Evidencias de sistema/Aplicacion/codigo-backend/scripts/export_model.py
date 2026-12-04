"""Exporta el modelo de datos desde los modelos SQLAlchemy (fuente de verdad):

  docs/modelo-datos.sql   DDL PostgreSQL (CREATE TABLE / INDEX)
  docs/modelo-datos.md    diagramas entidad-relación (Mermaid) por módulo + diccionario de datos

Uso:  python scripts/export_model.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateIndex, CreateTable  # noqa: E402

import app.models  # noqa: E402,F401
from app.db.base import Base  # noqa: E402

MODULES: list[tuple[str, list[str]]] = [
    ("Cuentas y acceso", ["users", "user_preferences", "refresh_tokens", "password_reset_tokens", "push_devices",
                          "notification_settings", "access_logs"]),
    ("Pacientes y círculo de cuidado", ["patients", "patient_conditions", "patient_members", "invitations", "wearables"]),
    ("Vitals y medicamentos", ["vital_readings", "alert_thresholds", "medications", "medication_times",
                               "medication_days", "scheduled_doses"]),
    ("Bitácora, archivos y alertas", ["observations", "incidents", "handover_notes", "elder_checkins",
                                      "uploads", "documents", "alerts", "sos_events"]),
    ("Comunicación y adulto mayor", ["assistant_conversations", "assistant_messages", "assistant_message_sources",
                                     "chat_messages", "chat_read_pointers", "photos", "photo_reactions", "content_items"]),
    ("Cuidadora y marketplace", ["daily_tasks", "care_task_completions", "caregiver_checkins", "caregiver_profiles", "caregiver_specialties",
                                 "caregiver_languages", "caregiver_zones", "caregiver_certifications",
                                 "caregiver_subscriptions", "job_offers", "marketplace_products", "product_photos",
                                 "caregiver_reviews", "contact_requests"]),
]


def pg_type(col) -> str:
    return col.type.compile(dialect=postgresql.dialect()).replace(" ", "_")


def unique_cols(table) -> set[str]:
    cols = {c.name for c in table.columns if c.unique}
    for cons in table.constraints:
        if cons.__class__.__name__ == "UniqueConstraint" and len(cons.columns) == 1:
            cols |= {c.name for c in cons.columns}
    return cols


def mermaid_for(names: list[str]) -> str:
    tables = Base.metadata.tables
    in_module = set(names)
    external: set[str] = set()
    rels: list[str] = []
    for name in names:
        t = tables[name]
        for fk in t.foreign_keys:
            parent = fk.column.table.name
            child_col = fk.parent
            label = child_col.name
            card = "|o--o{" if child_col.nullable else "||--o{"
            if parent == name:
                card = "|o--o{"
            rels.append(f'    {parent} {card} {name} : "{label}"')
            if parent not in in_module:
                external.add(parent)

    lines = ["erDiagram"]
    for name in names:
        t = tables[name]
        uq = unique_cols(t)
        lines.append(f"    {name} {{")
        for c in t.columns:
            keys = []
            if c.primary_key:
                keys.append("PK")
            if c.foreign_keys:
                keys.append("FK")
            if c.name in uq and not c.primary_key:
                keys.append("UK")
            key = " " + ",".join(keys) if keys else ""
            note = ' "NOT NULL"' if not c.nullable and not c.primary_key else ""
            lines.append(f"        {pg_type(c)} {c.name}{key}{note}")
        lines.append("    }")
    for name in sorted(external):
        lines.append(f"    {name} {{")
        lines.append("        UUID id PK")
        lines.append("    }")
    lines.extend(sorted(set(rels)))
    return "\n".join(lines)


def dictionary_for(names: list[str]) -> str:
    out = []
    for name in names:
        t = Base.metadata.tables[name]
        uq = unique_cols(t)
        out.append(f"#### `{name}`\n")
        out.append("| Columna | Tipo | Clave | Nulo | Referencia |")
        out.append("|---|---|---|---|---|")
        for c in t.columns:
            keys = [k for k, ok in (("PK", c.primary_key), ("FK", bool(c.foreign_keys)),
                                    ("UK", c.name in uq and not c.primary_key)) if ok]
            ref = ", ".join(f"{fk.column.table.name}.{fk.column.name}" for fk in c.foreign_keys)
            out.append(f"| {c.name} | {pg_type(c)} | {' '.join(keys)} | {'Sí' if c.nullable else 'No'} | {ref} |")
        multi = [
            "(" + ", ".join(col.name for col in cons.columns) + ")"
            for cons in t.constraints
            if cons.__class__.__name__ == "UniqueConstraint" and len(cons.columns) > 1
        ]
        if multi:
            out.append(f"\nÚnicas compuestas: {'; '.join(multi)}")
        out.append("")
    return "\n".join(out)


def main() -> None:
    covered = {n for _, names in MODULES for n in names}
    missing = set(Base.metadata.tables) - covered
    if missing:
        raise SystemExit(f"Tablas sin módulo asignado: {sorted(missing)}")

    docs = ROOT / "docs"
    docs.mkdir(exist_ok=True)

    dialect = postgresql.dialect()
    ddl = ["-- Modelo de datos AgeCare (PostgreSQL 16). Generado desde app/models.", ""]
    for table in Base.metadata.sorted_tables:
        ddl.append(str(CreateTable(table).compile(dialect=dialect)).strip() + ";\n")
        for idx in table.indexes:
            ddl.append(str(CreateIndex(idx).compile(dialect=dialect)).strip() + ";")
        ddl.append("")
    (docs / "modelo-datos.sql").write_text("\n".join(ddl), encoding="utf-8")

    md = [
        "# Modelo de datos AgeCare",
        "",
        f"{len(Base.metadata.tables)} tablas en PostgreSQL 16 (Azure Database for PostgreSQL Flexible Server). "
        "Generado desde `app/models` con `python scripts/export_model.py`.",
        "",
    ]
    for title, names in MODULES:
        md += [f"## {title}", "", "```mermaid", mermaid_for(names), "```", "", dictionary_for(names)]
    (docs / "modelo-datos.md").write_text("\n".join(md), encoding="utf-8")
    print(f"OK: {len(Base.metadata.tables)} tablas -> docs/modelo-datos.sql, docs/modelo-datos.md")


if __name__ == "__main__":
    main()
