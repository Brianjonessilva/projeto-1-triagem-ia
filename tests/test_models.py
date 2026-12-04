"""Testes do modelo Message sem banco: conferem a estrutura da tabela.

Os testes que gravam e leem do Postgres de verdade chegam junto com as rotas.
"""

from app.db import Base
from app.models import MessageStatus  # importar app.models registra a tabela no Base.metadata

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
        "attempts",
        "last_error",
        "created_at",
        "updated_at",
    }


def test_customer_data_is_required_and_classification_is_optional() -> None:
    for required in ("customer_name", "customer_email", "content", "status", "attempts"):
        assert not table.c[required].nullable, required

    # A IA só preenche estes campos depois; a mensagem precisa ser salva antes disso.
    for optional in ("category", "priority", "subject", "suggested_reply", "department"):
        assert table.c[optional].nullable, optional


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


def test_status_is_stored_as_text_not_postgres_enum() -> None:
    status_type = table.c.status.type

    # VARCHAR(20) no banco: um status novo não exige migration para alterar o tipo.
    assert status_type.native_enum is False  # type: ignore[attr-defined]
    assert status_type.length == 20  # type: ignore[attr-defined]
    # O banco guarda o valor ("received"), e não o nome do membro ("RECEIVED").
    assert status_type.enums == [s.value for s in MessageStatus]  # type: ignore[attr-defined]
