"""Base declarativa y convenciones del modelo.

- Cada tabla tiene una clave primaria UUID con nombre propio (users.user_id, patients.patient_id...),
  de modo que la clave foránea y la primaria se llaman igual. En Python se expone como `.id`.
- Fechas con zona horaria (timestamptz).
- Los dominios cerrados (roles, estados, tipos) se validan con restricciones CHECK en la base
  (independencia de integridad, regla 10 de Codd).
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, MetaData, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)

    def __init__(self, **kwargs):
        # Las colecciones hijas (tablas normalizadas) nacen vacías y cargadas: así un objeto
        # recién creado no intenta una carga diferida, que en modo async no está permitida.
        cls = type(self)
        for rel in cls.__mapper__.relationships:
            if rel.uselist and rel.key not in kwargs:
                setattr(self, rel.key, [])
        for key, value in kwargs.items():
            if not hasattr(cls, key):
                raise TypeError(f"{key!r} no es un atributo válido de {cls.__name__}")
            setattr(self, key, value)


def pk(column_name: str) -> Mapped[uuid.UUID]:
    """Clave primaria UUID con nombre de columna propio (p. ej. 'user_id')."""
    return mapped_column(
        column_name,
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )


def check_in(column: str, values: list[str] | tuple[str, ...], name: str | None = None) -> CheckConstraint:
    quoted = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({quoted})", name=name or column)


def sync_children(collection: list, wanted: list, key, factory) -> None:
    """Sincroniza una colección hija con una lista de valores sin borrar y reinsertar
    filas que no cambian (evita choques de clave en la misma transacción)."""
    wanted = list(dict.fromkeys(wanted))
    existing = {key(child): child for child in collection}
    for k, child in list(existing.items()):
        if k not in wanted:
            collection.remove(child)
    for value in wanted:
        if value not in existing:
            collection.append(factory(value))


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
