"""Quem pode usar a API de mensagens (etapa 6, T3).

`POST /messages` é aberto (o cliente manda a mensagem). Listar, ver o detalhe e encaminhar
exigem o login do painel; sem ele, 401 em JSON, e nada muda no banco.
"""

import time
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app import auth
from app.auth import API_LOGIN_REQUIRED
from app.config import Settings
from app.models import Category, Message, MessageStatus, Priority, User
from app.users import create_user
from tests.integration.conftest import load_message, save_message, signed_session_cookie

pytestmark = pytest.mark.usefixtures("db")

NEW_MESSAGE = {
    "customer_name": "Ana Souza",
    "customer_email": "ana@example.com",
    "content": "Fui cobrada duas vezes.",
}
CLASSIFIED: dict[str, Any] = {
    "status": MessageStatus.CLASSIFIED,
    "category": Category.BILLING,
    "priority": Priority.HIGH,
}


def assert_401(response: Any) -> None:
    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": API_LOGIN_REQUIRED}
    # API não redireciona para a página de login: quem chama é um programa.
    assert "location" not in response.headers


# --- Sem login -------------------------------------------------------------------------


def test_customer_can_still_send_a_message_without_login(client: TestClient) -> None:
    response = client.post("/messages", json=NEW_MESSAGE)

    assert response.status_code == 201


def test_list_requires_login(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    save_message(session_factory)

    assert_401(client.get("/messages"))


def test_detail_requires_login(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)

    response = client.get(f"/messages/{message_id}")

    assert_401(response)
    # Nenhum dado do cliente vaza na resposta.
    assert "Ana Souza" not in response.text
    assert "ana@example.com" not in response.text


def test_route_requires_login_and_changes_nothing(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    assert_401(client.patch(f"/messages/{message_id}/route"))

    message = load_message(session_factory, message_id)
    assert message.status is MessageStatus.CLASSIFIED
    assert message.routed_at is None


def test_unknown_id_gives_401_not_404(client: TestClient) -> None:
    # Sem login, a resposta não conta se a mensagem existe ou não.
    assert_401(client.get(f"/messages/{uuid.uuid4()}"))


def test_posting_does_not_open_the_list(client: TestClient) -> None:
    # Mandar uma mensagem não dá sessão a ninguém: o cliente não vê as outras mensagens.
    client.post("/messages", json=NEW_MESSAGE)

    assert_401(client.get("/messages"))


# --- Com login -------------------------------------------------------------------------


@pytest.mark.usefixtures("logged_in")
def test_logged_in_staff_can_list_see_and_route(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    assert client.get("/messages").json()["total"] == 1
    assert client.get(f"/messages/{message_id}").status_code == 200
    assert client.patch(f"/messages/{message_id}/route").json()["status"] == "routed"


def test_login_through_the_panel_opens_the_api(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    # O caminho completo: entrar pelo formulário do painel e usar a API no mesmo navegador.
    with session_factory() as session:
        create_user(session, "Bia Lima", "bia@example.com", "senha-da-bia-123")
    client.post(
        "/login",
        data={"email": "bia@example.com", "password": "senha-da-bia-123"},
        follow_redirects=False,
    )

    assert client.get("/messages").status_code == 200

    client.post("/logout", follow_redirects=False)
    assert_401(client.get("/messages"))


# --- As regras da sessão valem também para a API ---------------------------------------


def test_deactivated_account_loses_the_api_at_once(
    client: TestClient, logged_in: User, session_factory: sessionmaker[Session]
) -> None:
    assert client.get("/messages").status_code == 200

    with session_factory() as session:
        session.execute(update(User).where(User.id == logged_in.id).values(is_active=False))
        session.commit()

    assert_401(client.get("/messages"))


@pytest.mark.usefixtures("logged_in")
def test_session_past_the_absolute_limit_loses_the_api(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/messages").status_code == 200

    # O mesmo cookie (login de agora), conferido como se fosse 13 horas depois.
    now = time.time()
    monkeypatch.setattr(auth, "_now", lambda: now + 13 * 3600)

    assert_401(client.get("/messages"))


@pytest.mark.usefixtures("logged_in")
def test_forged_cookie_does_not_open_the_api(client: TestClient) -> None:
    client.cookies.set("triagem_sessao", "eyJ1c2VyX2lkIjogIngifQ==.falso.falso")

    assert_401(client.get("/messages"))


def test_cookie_of_a_missing_user_does_not_open_the_api(
    client: TestClient, test_settings: Settings
) -> None:
    # Assinatura certa, mas o usuário não existe (apagado do banco, por exemplo).
    data = {"user_id": str(uuid.uuid4()), "login_at": int(time.time())}
    client.cookies.set("triagem_sessao", signed_session_cookie(test_settings, data))

    assert_401(client.get("/messages"))


# --- Documentação ----------------------------------------------------------------------


def test_docs_show_which_routes_need_login(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    assert "401" in paths["/messages"]["get"]["responses"]
    assert "401" in paths["/messages/{message_id}"]["get"]["responses"]
    assert "401" in paths["/messages/{message_id}/route"]["patch"]["responses"]
    assert "401" not in paths["/messages"]["post"]["responses"]


def test_messages_table_is_untouched_by_401(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    # Garantia extra do "nada muda": o 401 sai antes de qualquer consulta de escrita.
    message_id = save_message(session_factory, **CLASSIFIED)
    client.patch(f"/messages/{message_id}/route", json={"category": "sales", "priority": "low"})

    with session_factory() as session:
        message = session.get(Message, message_id)
        assert message is not None
        assert message.category is Category.BILLING
        assert message.priority is Priority.HIGH
