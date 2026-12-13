"""Validação da API de mensagens. Nenhum destes testes precisa de banco.

Dados inválidos são barrados pelo Pydantic/FastAPI antes de a rota rodar, então a
resposta 422 chega sem nenhuma consulta. Os testes que gravam e leem no Postgres
ficam nos testes de integração.
"""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.schemas import MessageCreate

VALID: dict[str, Any] = {
    "customer_name": "Ana Souza",
    "customer_email": "ana@example.com",
    "content": "Meu pedido chegou com defeito.",
}


# --- Regras do esquema (direto no Pydantic) ---


def test_content_accepts_from_1_to_5000_characters() -> None:
    assert MessageCreate(**{**VALID, "content": "a"}).content == "a"
    assert len(MessageCreate(**{**VALID, "content": "a" * 5000}).content) == 5000


def test_spaces_around_text_are_removed() -> None:
    message = MessageCreate(**{**VALID, "customer_name": "  Ana  ", "content": "\n oi \n"})

    assert message.customer_name == "Ana"
    assert message.content == "oi"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("content", ""),
        ("content", "    "),  # só espaços vira texto vazio
        ("content", "a" * 5001),
        ("customer_name", ""),
        ("customer_name", "a" * 121),
        ("customer_email", "ana"),
        ("customer_email", "ana@"),
        ("customer_email", "ana @example.com"),
    ],
)
def test_invalid_values_are_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        MessageCreate(**{**VALID, field: value})


# --- Respostas HTTP 422 (pela API) ---


@pytest.mark.parametrize(
    "body",
    [
        {**VALID, "content": ""},
        {**VALID, "content": "a" * 5001},
        {**VALID, "customer_email": "não é e-mail"},
        {key: value for key, value in VALID.items() if key != "content"},  # campo faltando
        {**VALID, "status": "routed"},  # o cliente não escolhe o status
        {},
    ],
    ids=["vazio", "longo", "email", "faltando", "campo_extra", "corpo_vazio"],
)
def test_post_with_invalid_data_returns_422(client: TestClient, body: dict[str, Any]) -> None:
    response = client.post("/messages", json=body)

    assert response.status_code == 422


def test_422_says_which_field_is_wrong(client: TestClient) -> None:
    response = client.post("/messages", json={**VALID, "customer_email": "ana"})

    # O FastAPI devolve a lista de erros com o caminho do campo: ["body", "customer_email"].
    fields = [error["loc"][-1] for error in response.json()["detail"]]
    assert fields == ["customer_email"]


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=101",
        "offset=-1",
        "status=inexistente",
        # Só valores conhecidos: um filtro digitado errado ("financeiro") avisa com 422,
        # em vez de devolver uma lista vazia que parece "não tem nenhuma".
        "category=financeiro",
        "priority=alta",
    ],
)
@pytest.mark.usefixtures("api_login_bypass")
def test_list_with_invalid_query_returns_422(client: TestClient, query: str) -> None:
    assert client.get(f"/messages?{query}").status_code == 422


@pytest.mark.usefixtures("api_login_bypass")
def test_detail_with_invalid_id_returns_422(client: TestClient) -> None:
    assert client.get("/messages/123").status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/messages?limit=0"),
        ("GET", "/messages/123"),
        ("PATCH", "/messages/nao-e-uuid/route"),
    ],
)
def test_without_login_the_answer_is_401_before_validation(
    client: TestClient, method: str, path: str
) -> None:
    # Sem login, nem a validação responde: um 422 já contaria algo sobre a rota a quem
    # não tem acesso.
    response = client.request(method, path)

    assert response.status_code == 401
    assert "Login necessário" in response.json()["detail"]
