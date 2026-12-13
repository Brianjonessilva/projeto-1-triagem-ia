"""cria tabela users

Revision ID: ac956ea61d85
Revises: db18476cfb3a
Create Date: 2026-12-13 15:59:09.011128

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identificadores usados pelo Alembic para montar a fila de migrations.
revision: str = "ac956ea61d85"
down_revision: str | Sequence[str] | None = "db18476cfb3a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Aplica a mudança no banco.

    - Tabela `users`: as pessoas da equipe que entram no painel (etapa 6).
    - `email` único: uma conta por e-mail (gravado sempre em minúsculas pelo app/users.py).
    - `password_hash`: o hash Argon2 da senha, nunca a senha.
    """
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )


def downgrade() -> None:
    """Desfaz a mudança (o caminho de volta do upgrade)."""
    op.drop_table("users")
