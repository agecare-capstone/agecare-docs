"""Aviso de comida al adulto mayor (5 min antes) y 20 chistes para "Para ti"

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-04 12:00:00
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOKES_SOURCE = "AgeCare · chistes"

# Chistes blancos y cortos, para leer en voz alta.
JOKES = [
    ("El colmo de un jardinero", "¿Cuál es el colmo de un jardinero? Que su hija se llame Rosa y la dejen plantada."),
    ("En el doctor", "-Doctor, doctor, cada vez que tomo café me duele el ojo. -Pruebe sacando la cucharita de la taza."),
    ("El pez", "¿Qué le dice un pez a otro pez? ¡Nada, nada!"),
    ("La impresora", "¿Por qué la impresora siempre está triste? Porque tiene muchos problemas de papel."),
    ("El café", "¿Qué le dijo el café al azúcar? Sin ti, mi vida es amarga."),
    ("El astronauta", "¿Cómo se despiden los astronautas? ¡Nos vemos en el espacio!"),
    ("Los anteojos", "¿Qué le dijo un anteojo al otro? ¡Qué bien te ves desde aquí!"),
    ("El elefante", "¿Por qué los elefantes no usan computador? Porque le tienen miedo al ratón."),
    ("La escoba", "¿Qué hace una escoba corriendo? ¡Barre-ra!"),
    ("El reloj", "¿Qué le dijo un reloj a otro reloj? ¡Tic tac, nos vemos a la hora de once!"),
    ("La vaca", "¿Por qué la vaca fue al espacio? Para ver la Vía Láctea."),
    ("El semáforo", "¿Qué le dijo el semáforo al auto? No me mires, que me estoy cambiando."),
    ("El abuelo y el celular", "Mi nieto me dijo que activara la nube. Llevo dos horas mirando el cielo y nada."),
    ("El caracol", "¿Qué hace un caracol en una carrera? Llega lento, pero con su casa propia."),
    ("La sopa", "-Garzón, hay una mosca en mi sopa. -No se preocupe, señor, no se va a tomar mucho."),
    ("El tomate", "¿Por qué el tomate no toma té? Porque es tomate."),
    ("El perro", "-¿Tu perro muerde? -No. -(Lo muerde) -¡Oye, me dijiste que no mordía! -Es que ese no es mi perro."),
    ("El gato y el pez", "¿Qué le dijo un gato a un pez? Me caes muy bien... ¡para el almuerzo!"),
    ("La gallina", "¿Por qué la gallina cruzó la calle? Para llegar al otro lado, ¡obvio!"),
    ("El matemático", "¿Por qué el libro de matemáticas estaba triste? Porque tenía demasiados problemas."),
]


def upgrade() -> None:
    op.add_column("daily_tasks", sa.Column("reminder_sent_on", sa.Date(), nullable=True))

    content = sa.table(
        "content_items",
        sa.column("content_id", UUID(as_uuid=True)),
        sa.column("kind", sa.String),
        sa.column("title", sa.String),
        sa.column("body", sa.Text),
        sa.column("source", sa.String),
        sa.column("locale", sa.String),
        sa.column("published_at", sa.DateTime(timezone=True)),
        sa.column("is_active", sa.Boolean),
    )
    now = datetime.now(UTC)
    op.bulk_insert(
        content,
        [
            {
                "content_id": uuid.uuid4(),
                "kind": "joke",
                "title": title,
                "body": body,
                "source": JOKES_SOURCE,
                "locale": "es",
                "published_at": now - timedelta(minutes=i),
                "is_active": True,
            }
            for i, (title, body) in enumerate(JOKES)
        ],
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM content_items WHERE source = :source").bindparams(source=JOKES_SOURCE))
    op.drop_column("daily_tasks", "reminder_sent_on")
