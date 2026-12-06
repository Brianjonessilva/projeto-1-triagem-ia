"""trava de processamento e encaminhamento manual

Revision ID: db18476cfb3a
Revises: ad13a3027ccf
Create Date: 2026-12-06 17:11:45.139897

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identificadores usados pelo Alembic para montar a fila de migrations.
revision: str = "db18476cfb3a"
down_revision: str | Sequence[str] | None = "ad13a3027ccf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Aplica a mudança no banco.

    - `processing_started_at`: horário da trava de processamento (etapa 4).
    - `routed_at`: quando uma pessoa encaminhou a mensagem.
    - Índice composto (status, updated_at) para o reprocessamento achar as candidatas. Ele
      também atende o filtro só por status, então substitui o índice simples.

    Colunas novas e nulas não reescrevem a tabela. O status novo `processing` cabe na
    coluna VARCHAR(20) que já existe e não precisa de migration.
    """
    op.add_column(
        "messages", sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("messages", sa.Column("routed_at", sa.DateTime(timezone=True), nullable=True))
    # Cria o novo antes de apagar o antigo: as consultas por status nunca ficam sem índice.
    op.create_index(
        "ix_messages_status_updated_at", "messages", ["status", "updated_at"], unique=False
    )
    op.drop_index(op.f("ix_messages_status"), table_name="messages")


def downgrade() -> None:
    """Desfaz a mudança (o caminho de volta do upgrade)."""
    op.create_index(op.f("ix_messages_status"), "messages", ["status"], unique=False)
    op.drop_index("ix_messages_status_updated_at", table_name="messages")
    op.drop_column("messages", "routed_at")
    op.drop_column("messages", "processing_started_at")
