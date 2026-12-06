"""Testes do modelo Message sem banco: conferem a estrutura da tabela.

Os testes que gravam e leem do Postgres de verdade chegam junto com as rotas.
"""

from enum import StrEnum

import pytest
from sqlalchemy import String

from app.db import Base
from app.models import (  # importar app.models registra a tabela no Base.metadata
    Category,
    Department,
    MessageStatus,
    Priority,
)

# A tabela vista pelo SQLAlchemy, com colunas, índices e valores padrão.
table = Base.metadata.tables["messages"]


def test_message_table_has_all_columns() -> None:
    columns = {column.name for column in table.columns}

    assert columns == {
        "id",
        "customer_name",
        "customer_email",
        "content",
        "status",
        "category",
        "priority",
        "subject",
        "suggested_reply",
        "department",
        "model",
        "prompt_version",
        "attempts",
        "last_error",
        "created_at",
        "updated_at",
    }


def test_customer_data_is_required_and_classification_is_optional() -> None:
    for required in ("customer_name", "customer_email", "content", "status", "attempts"):
        assert not table.c[required].nullable, required

    # A IA só preenche estes campos depois; a mensagem precisa ser salva antes disso.
    optional_columns = (
        "category",
        "priority",
        "subject",
        "suggested_reply",
        "department",
        "model",
        "prompt_version",
    )
    for optional in optional_columns:
        assert table.c[optional].nullable, optional


def test_who_classified_columns_have_fixed_sizes() -> None:
    # O tamanho também está na migration; se um mudar sem o outro, o `alembic check` acusa.
    for column, length in (("model", 80), ("prompt_version", 20)):
        column_type = table.c[column].type
        assert isinstance(column_type, String), column
        assert column_type.length == length, column


def test_new_message_starts_as_received_with_zero_attempts() -> None:
    # server_default: o banco preenche sozinho, mesmo se alguém inserir sem passar pelo Python.
    status_default = table.c.status.server_default
    attempts_default = table.c.attempts.server_default

    assert status_default is not None and attempts_default is not None
    assert str(status_default.arg) == MessageStatus.RECEIVED  # type: ignore[attr-defined]
    assert str(attempts_default.arg) == "0"  # type: ignore[attr-defined]


def test_filter_columns_are_indexed() -> None:
    # Os filtros da listagem (status, categoria, prioridade) e a ordenação por data
    # precisam de índice para continuar rápidos com milhares de mensagens.
    indexed = {column.name for index in table.indexes for column in index.columns}

    assert {"status", "category", "priority", "created_at"} <= indexed


@pytest.mark.parametrize(
    ("column", "enum_class", "length"),
    [
        ("status", MessageStatus, 20),
        ("category", Category, 40),
        ("priority", Priority, 20),
        ("department", Department, 40),
    ],
)
def test_enum_columns_are_stored_as_text_not_postgres_enum(
    column: str, enum_class: type[StrEnum], length: int
) -> None:
    column_type = table.c[column].type

    # VARCHAR no banco: um valor novo no enum não exige migration para alterar o tipo.
    assert column_type.native_enum is False  # type: ignore[attr-defined]
    # Mesmo tamanho da primeira migration: tipar com enum não mudou nada no banco.
    assert column_type.length == length  # type: ignore[attr-defined]
    # O banco guarda o valor ("billing"), e não o nome do membro ("BILLING").
    assert column_type.enums == [member.value for member in enum_class]  # type: ignore[attr-defined]
