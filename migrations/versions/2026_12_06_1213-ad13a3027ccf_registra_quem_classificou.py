"""registra quem classificou

Revision ID: ad13a3027ccf
Revises: d68a193bc3d0
Create Date: 2026-12-06 12:13:34.344409

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identificadores usados pelo Alembic para montar a fila de migrations.
revision: str = "ad13a3027ccf"
down_revision: str | Sequence[str] | None = "d68a193bc3d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Aplica a mudança no banco.

    Colunas novas e nulas: no Postgres, isso só altera o catálogo, sem reescrever a
    tabela. Mensagens que já existem ficam com NULL (ainda não classificadas).
    """
    op.add_column("messages", sa.Column("model", sa.String(length=80), nullable=True))
    op.add_column("messages", sa.Column("prompt_version", sa.String(length=20), nullable=True))


def downgrade() -> None:
    """Desfaz a mudança (o caminho de volta do upgrade)."""
    op.drop_column("messages", "prompt_version")
    op.drop_column("messages", "model")
