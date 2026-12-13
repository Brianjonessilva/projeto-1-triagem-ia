"""Fixtures dos testes de integração: preparam o Postgres de teste de verdade.

Fluxo:
1. Uma vez por rodada: confere se o banco responde, cria o banco "triagem_test" se
   ainda não existir e aplica as migrations do Alembic (`upgrade head`).
2. A cada teste: apaga as linhas (TRUNCATE) antes e depois, para um teste nunca
   enxergar os dados de outro.

A marca "integration" é colocada sozinha em todo teste desta pasta pelo hook em
tests/conftest.py.
"""

import json
import os
import time
import uuid
from base64 import b64encode
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Message, User
from tests.conftest import TEST_DATABASE_URL

ROOT = Path(__file__).resolve().parents[2]


def _create_database_if_missing(url: str) -> None:
    """Cria o banco de teste no mesmo servidor, se ele ainda não existir.

    No seu computador, o docker-compose só cria o banco "triagem". No CI, o banco
    de teste já nasce pronto, e esta função não faz nada.
    """
    target = make_url(url)
    # Conecta no banco "postgres" (que sempre existe) para poder criar o outro.
    # AUTOCOMMIT porque o Postgres não deixa rodar CREATE DATABASE dentro de transação.
    admin = create_engine(
        target.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 3},
    )
    try:
        with admin.connect() as connection:
            exists = connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": target.database},
            )
            if not exists:
                # Nome do banco vem da nossa própria configuração, não do usuário.
                connection.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def migrated_engine() -> Iterator[Engine]:
    try:
        _create_database_if_missing(TEST_DATABASE_URL)
    except OperationalError as error:
        message = (
            "Postgres de teste indisponível. Suba o banco com "
            "`docker compose up -d --wait db` e rode de novo."
        )
        # No CI (o GitHub define CI=true), banco fora do ar é falha, não "pulado":
        # senão o CI ficaria verde sem ter testado nada com o banco.
        if os.environ.get("CI"):
            pytest.fail(f"{message}\n{error}")
        pytest.skip(message)

    # Mesmo caminho da produção: as tabelas nascem das migrations, não de create_all().
    config = Config(ROOT / "alembic.ini")
    # "%" tem significado especial no arquivo .ini; "%%" é o "%" literal.
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"))
    command.upgrade(config, "head")

    engine = create_engine(TEST_DATABASE_URL)
    yield engine
    engine.dispose()


@pytest.fixture
def db(migrated_engine: Engine) -> Iterator[Engine]:
    """Banco de teste pronto e vazio. Use em todo teste que grava ou lê do Postgres."""
    # Antes: se uma rodada anterior foi interrompida (Ctrl+C, travamento), sobraram
    # linhas, e o teste falharia de um jeito confuso (ex.: total 3 em vez de 1).
    _truncate(migrated_engine)
    yield migrated_engine
    # Depois: não deixa lixo para quem rodar em seguida.
    _truncate(migrated_engine)


def _truncate(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE messages, users"))


@pytest.fixture
def db_session(db: Engine) -> Iterator[Session]:
    """Sessão para preparar dados que a API não deixa gravar (ex.: categoria da IA)."""
    with Session(db) as session:
        yield session


@pytest.fixture
def session_factory(db: Engine) -> sessionmaker[Session]:
    """Fábrica de sessões do banco de teste, para chamar os serviços sem passar pela API."""
    return sessionmaker(bind=db, expire_on_commit=False)


def save_message(session_factory: sessionmaker[Session], **fields: Any) -> uuid.UUID:
    """Grava uma mensagem direto no banco (status, datas...) e devolve o id."""
    with session_factory() as session:
        defaults: dict[str, Any] = {
            "customer_name": "Ana Souza",
            "customer_email": "ana@example.com",
            "content": "Fui cobrada duas vezes.",
        }
        message = Message(**{**defaults, **fields})
        session.add(message)
        session.commit()
        return message.id


def load_message(session_factory: sessionmaker[Session], message_id: uuid.UUID) -> Message:
    with session_factory() as session:
        message = session.get(Message, message_id)
        assert message is not None
        return message


def signed_session_cookie(test_settings: Settings, data: Mapping[str, object]) -> str:
    """Monta um cookie de sessão com a assinatura certa, como o SessionMiddleware faria."""
    assert test_settings.session_secret_key is not None
    signer = TimestampSigner(test_settings.session_secret_key.get_secret_value())
    return signer.sign(b64encode(json.dumps(data).encode())).decode()


@pytest.fixture
def staff_user(session_factory: sessionmaker[Session]) -> User:
    """Pessoa da equipe gravada no banco, para os testes das rotas que exigem login.

    O hash da senha é falso de propósito: estes testes não passam pelo formulário de login
    (testado em test_login.py), e calcular um Argon2 por teste deixaria a suíte lenta.
    """
    with session_factory() as session:
        user = User(name="Equipe Teste", email="equipe@example.com", password_hash="sem-senha")
        session.add(user)
        session.commit()
        return user


@pytest.fixture
def logged_in(client: TestClient, staff_user: User, test_settings: Settings) -> User:
    """Deixa o `client` logado como `staff_user`, com um cookie de sessão de verdade.

    O cookie passa pelas mesmas conferências de um login feito pela tela (assinatura,
    prazos, conta ativa). Use com `pytestmark = pytest.mark.usefixtures("db", "logged_in")`.
    """
    session_data = {"user_id": str(staff_user.id), "login_at": int(time.time())}
    client.cookies.set("triagem_sessao", signed_session_cookie(test_settings, session_data))
    return staff_user
