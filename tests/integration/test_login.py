"""Login do painel com usuários de verdade no Postgres (etapa 6, T2)."""

import json
import time
from base64 import b64encode
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app import auth
from app.config import Settings
from app.create_user import main as create_user_command
from app.models import User
from app.users import EmailAlreadyUsed, create_user

pytestmark = pytest.mark.usefixtures("db")

EMAIL = "ana@example.com"
PASSWORD = "senha-forte-da-ana"


@pytest.fixture
def user(session_factory: sessionmaker[Session]) -> User:
    with session_factory() as session:
        return create_user(session, "Ana Souza", EMAIL, PASSWORD)


def login(client: TestClient, email: str, password: str, next_path: str = "") -> Any:
    return client.post(
        "/login",
        data={"email": email, "password": password, "next": next_path},
        follow_redirects=False,
    )


def test_login_opens_the_panel(client: TestClient, user: User) -> None:
    response = login(client, EMAIL, PASSWORD)

    assert response.status_code == 303
    assert response.headers["location"] == "/painel"
    panel = client.get("/painel")
    assert panel.status_code == 200
    assert "Ana Souza" in panel.text
    assert 'action="/logout"' in panel.text
    # Mesma conferência do tests/test_panel.py, na página com o menu completo.
    assert panel.text.startswith("<!DOCTYPE html>")
    assert "#}" not in panel.text


def test_session_cookie_is_protected(client: TestClient, user: User) -> None:
    response = login(client, EMAIL, PASSWORD)

    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("triagem_sessao=")
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    # O cookie não carrega o e-mail nem nada da senha: só o id, assinado.
    assert EMAIL not in cookie
    assert PASSWORD not in cookie


def test_login_returns_to_the_page_asked_before(client: TestClient, user: User) -> None:
    response = login(client, EMAIL, PASSWORD, next_path="/painel?status=needs_review")

    assert response.headers["location"] == "/painel?status=needs_review"


def test_login_ignores_a_next_to_another_site(client: TestClient, user: User) -> None:
    response = login(client, EMAIL, PASSWORD, next_path="https://site-falso.com")

    assert response.headers["location"] == "/painel"


def test_email_is_case_insensitive(client: TestClient, user: User) -> None:
    response = login(client, "  ANA@Example.com ", PASSWORD)

    assert response.status_code == 303


def test_wrong_password_and_unknown_email_look_the_same(client: TestClient, user: User) -> None:
    wrong_password = login(client, EMAIL, "senha-errada")
    unknown_email = login(client, "ninguem@example.com", PASSWORD)

    # Mesma resposta nos dois casos: a tela não revela quais e-mails têm conta.
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert "E-mail ou senha incorretos." in wrong_password.text
    assert "E-mail ou senha incorretos." in unknown_email.text
    assert "set-cookie" not in wrong_password.headers
    assert client.get("/painel", follow_redirects=False).status_code == 303


def test_failed_login_keeps_the_email_but_never_the_password(
    client: TestClient, user: User
) -> None:
    response = login(client, EMAIL, "senha-errada-secreta")

    assert f'value="{EMAIL}"' in response.text
    assert "senha-errada-secreta" not in response.text


def test_typed_email_is_escaped_in_the_page(client: TestClient) -> None:
    # O Jinja2 escapa o que a pessoa digitou: não vira HTML executável.
    response = login(client, '"><script>alert(1)</script>', "qualquer-senha")

    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;" in response.text


def test_empty_fields_show_the_same_error(client: TestClient) -> None:
    response = login(client, "", "")

    assert response.status_code == 401
    assert "E-mail ou senha incorretos." in response.text


def test_inactive_user_cannot_login(
    client: TestClient, user: User, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as session:
        session.execute(update(User).where(User.id == user.id).values(is_active=False))
        session.commit()

    response = login(client, EMAIL, PASSWORD)

    assert response.status_code == 401
    assert "E-mail ou senha incorretos." in response.text


def test_deactivating_logs_out_who_is_already_in(
    client: TestClient, user: User, session_factory: sessionmaker[Session]
) -> None:
    login(client, EMAIL, PASSWORD)
    assert client.get("/painel").status_code == 200

    with session_factory() as session:
        session.execute(update(User).where(User.id == user.id).values(is_active=False))
        session.commit()

    assert client.get("/painel", follow_redirects=False).status_code == 303


def test_logout_ends_the_session(client: TestClient, user: User) -> None:
    login(client, EMAIL, PASSWORD)

    response = client.post("/logout", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/painel", follow_redirects=False).status_code == 303


def test_logged_in_user_skips_the_login_form(client: TestClient, user: User) -> None:
    login(client, EMAIL, PASSWORD)

    response = client.get("/login", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/painel"


def test_password_is_stored_only_as_hash(
    user: User, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as session:
        stored = session.scalars(select(User.password_hash)).one()

    assert PASSWORD not in stored
    assert stored.startswith("$argon2id$")


def test_same_email_twice_is_refused(user: User, session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, pytest.raises(EmailAlreadyUsed):
        create_user(session, "Outra Ana", "ANA@example.com", "outra-senha-123")


# --- Comando app.create_user ---------------------------------------------------------


@pytest.fixture
def secrets_typed() -> Iterator[Callable[[str], str]]:
    """Faz o papel do getpass: a mesma senha nas duas perguntas."""
    yield lambda _prompt: PASSWORD


def test_command_creates_a_user_who_can_login(
    client: TestClient,
    test_settings: Settings,
    secrets_typed: Callable[[str], str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = create_user_command(
        ["--name", "Bia Lima", "--email", "Bia@Example.com"],
        settings=test_settings,
        read_secret=secrets_typed,
    )

    assert code == 0
    output = capsys.readouterr().out
    assert "Usuário criado: Bia Lima <bia@example.com>" in output
    assert PASSWORD not in output
    assert login(client, "bia@example.com", PASSWORD).status_code == 303


def test_command_refuses_an_email_already_used(
    user: User,
    test_settings: Settings,
    secrets_typed: Callable[[str], str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = create_user_command(
        ["--name", "Ana de novo", "--email", EMAIL],
        settings=test_settings,
        read_secret=secrets_typed,
    )

    assert code == 1
    assert "Já existe um usuário com este e-mail." in capsys.readouterr().out


# --- Teto da sessão desde o login (SESSION_ABSOLUTE_MAX_HOURS, padrão 12 h) ---------------


def test_session_ends_after_the_absolute_limit(
    client: TestClient, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(client, EMAIL, PASSWORD)
    logged_in_at = time.time()

    # 11 horas depois, usando o painel: ainda dentro.
    monkeypatch.setattr(auth, "_now", lambda: logged_in_at + 11 * 3600)
    assert client.get("/painel").status_code == 200

    # Passou de 12 horas desde o login: precisa entrar de novo, mesmo usando sem parar.
    monkeypatch.setattr(auth, "_now", lambda: logged_in_at + 12 * 3600 + 60)
    assert client.get("/painel", follow_redirects=False).status_code == 303


def signed_session_cookie(test_settings: Settings, data: Mapping[str, object]) -> str:
    """Monta um cookie de sessão com a assinatura certa, como o SessionMiddleware faria."""
    assert test_settings.session_secret_key is not None
    signer = TimestampSigner(test_settings.session_secret_key.get_secret_value())
    return signer.sign(b64encode(json.dumps(data).encode())).decode()


def test_signed_cookie_needs_the_login_time(
    client: TestClient, user: User, test_settings: Settings
) -> None:
    # O cookie montado aqui é aceito quando tem o horário do login...
    with_time = {"user_id": str(user.id), "login_at": int(time.time())}
    client.cookies.set("triagem_sessao", signed_session_cookie(test_settings, with_time))
    assert client.get("/painel").status_code == 200

    # ...e recusado sem ele, mesmo com a assinatura certa: sem horário, não há como
    # conferir o teto, então o cookie não vale (ex.: um cookie de antes desta regra).
    client.cookies.clear()
    without_time = {"user_id": str(user.id)}
    client.cookies.set("triagem_sessao", signed_session_cookie(test_settings, without_time))
    assert client.get("/painel", follow_redirects=False).status_code == 303


def test_login_time_in_the_future_is_refused(
    client: TestClient, user: User, test_settings: Settings
) -> None:
    future = {"user_id": str(user.id), "login_at": int(time.time()) + 3600}
    client.cookies.set("triagem_sessao", signed_session_cookie(test_settings, future))

    assert client.get("/painel", follow_redirects=False).status_code == 303
