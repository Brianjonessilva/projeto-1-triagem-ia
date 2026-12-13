"""Testes de integração da API de mensagens: HTTP de verdade + Postgres de verdade.

Cobrem o caminho feliz que os testes de validação não alcançam: gravar, ler,
filtrar e paginar no banco.
"""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Category, Message, MessageStatus, Priority

# Todo teste deste arquivo usa o banco de teste limpo.
# "logged_in": listar, ver e encaminhar exigem login desde a etapa 6 (T3).
pytestmark = pytest.mark.usefixtures("db", "logged_in")


def post_message(client: TestClient, **overrides: Any) -> dict[str, Any]:
    body = {
        "customer_name": "Ana Souza",
        "customer_email": "ana@example.com",
        "content": "Meu pedido chegou com defeito.",
        **overrides,
    }
    response = client.post("/messages", json=body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


def test_sent_message_appears_in_the_list(client: TestClient) -> None:
    # Critério de aceite da sprint: "mensagem enviada aparece na listagem".
    created = post_message(client)

    page = client.get("/messages").json()

    assert created["status"] == "received"
    assert page["total"] == 1
    assert [item["id"] for item in page["items"]] == [created["id"]]


def test_detail_returns_what_was_saved_plus_what_the_database_filled(
    client: TestClient,
) -> None:
    created = post_message(client, customer_name="  Ana Souza  ")

    detail = client.get(f"/messages/{created['id']}").json()

    assert detail["customer_name"] == "Ana Souza"  # espaços removidos antes de salvar
    assert detail["customer_email"] == "ana@example.com"
    # Preenchidos pelo banco (server_default), não pelo cliente:
    assert detail["attempts"] == 0
    assert detail["created_at"] is not None
    # A classificação (testada em test_classification_pipeline.py) já rodou em segundo
    # plano com o classificador falso:
    assert detail["status"] == "classified"


def test_post_returns_location_of_the_new_message(client: TestClient) -> None:
    response = client.post(
        "/messages",
        json={"customer_name": "Ana", "customer_email": "ana@example.com", "content": "oi"},
    )
    location = response.headers["location"]

    assert location == f"/messages/{response.json()['id']}"
    assert client.get(location).status_code == 200


def test_unknown_id_returns_404(client: TestClient) -> None:
    response = client.get(f"/messages/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Mensagem não encontrada"}


def test_list_is_newest_first(client: TestClient) -> None:
    for number in range(3):
        post_message(client, content=f"mensagem {number}")

    dates = [item["created_at"] for item in client.get("/messages").json()["items"]]

    # Datas ISO 8601 no mesmo fuso podem ser comparadas como texto.
    assert dates == sorted(dates, reverse=True)


def test_pages_do_not_repeat_or_skip_messages(client: TestClient) -> None:
    created_ids = {post_message(client, content=f"mensagem {n}")["id"] for n in range(5)}

    seen: list[str] = []
    for offset in (0, 2, 4):
        page = client.get(f"/messages?limit=2&offset={offset}").json()
        assert page["total"] == 5
        assert page["limit"] == 2 and page["offset"] == offset
        seen += [item["id"] for item in page["items"]]

    assert len(seen) == 5  # páginas de 2 + 2 + 1
    assert set(seen) == created_ids  # nenhuma repetida, nenhuma faltando


def add_classified(session: Session, **fields: Any) -> None:
    """Grava direto no banco o que a IA preencheria (a API não deixa o cliente definir)."""
    session.add(
        Message(
            customer_name="Cliente",
            customer_email="cliente@example.com",
            content="texto",
            **fields,
        )
    )
    session.commit()


@pytest.fixture
def mixed_messages(db_session: Session) -> None:
    add_classified(db_session)  # received, sem classificação
    add_classified(
        db_session,
        status=MessageStatus.CLASSIFIED,
        category=Category.BILLING,
        priority=Priority.HIGH,
    )
    add_classified(
        db_session,
        status=MessageStatus.CLASSIFIED,
        category=Category.BILLING,
        priority=Priority.LOW,
    )
    add_classified(
        db_session,
        status=MessageStatus.NEEDS_REVIEW,
        category=Category.TECHNICAL_SUPPORT,
        priority=Priority.HIGH,
    )


@pytest.mark.usefixtures("mixed_messages")
@pytest.mark.parametrize(
    ("query", "expected_total"),
    [
        ("", 4),
        ("status=received", 1),
        ("status=classified", 2),
        ("category=billing", 2),
        ("priority=high", 2),
        ("category=billing&priority=high", 1),  # filtros se somam (E, não OU)
        ("category=sales", 0),  # valor válido, mas sem nenhuma mensagem,
    ],
)
def test_filters(client: TestClient, query: str, expected_total: int) -> None:
    page = client.get(f"/messages?{query}").json()

    assert page["total"] == expected_total
    assert len(page["items"]) == expected_total
