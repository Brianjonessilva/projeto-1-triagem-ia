"""Fixtures compartilhadas pelos testes (o pytest carrega este arquivo sozinho)."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.messages import get_classifier
from app.auth import get_api_user
from app.config import Settings, get_settings
from app.main import create_app
from app.models import User
from tests.fakes import FakeClassifier

# Banco SÓ dos testes: "triagem_test", e não o "triagem" que você usa no dia a dia.
# Os testes de integração apagam os dados, então nunca podem apontar para o banco
# de desenvolvimento. No CI, o endereço vem da variável TEST_DATABASE_URL.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://triagem:triagem@127.0.0.1:5432/triagem_test",
)

INTEGRATION_DIR = Path(__file__).resolve().parent / "integration"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Marca como "integration" todo teste dentro de tests/integration/.

    Fica aqui, e não em cada arquivo, para um arquivo novo nessa pasta nunca escapar
    da marca (e rodar sem querer no `pytest -m "not integration"`).
    """
    for item in items:
        if item.path.is_relative_to(INTEGRATION_DIR):
            item.add_marker(pytest.mark.integration)


@pytest.fixture
def test_settings() -> Settings:
    # _env_file=None: os testes ignoram o seu .env local e sempre rodam iguais,
    # no seu computador ou no GitHub Actions.
    return Settings(
        _env_file=None,
        environment="test",
        database_url=SecretStr(TEST_DATABASE_URL),
        # Explícito: mesmo que ANTHROPIC_API_KEY exista no ambiente, os testes não usam.
        anthropic_api_key=None,
        # Chave fixa: sem ela, a aplicação sorteia uma e avisa no log a cada teste.
        session_secret_key=SecretStr("chave-de-teste-para-assinar-o-cookie"),
    )


@pytest.fixture
def fake_classifier() -> FakeClassifier:
    return FakeClassifier()


@pytest.fixture
def client(test_settings: Settings, fake_classifier: FakeClassifier) -> Iterator[TestClient]:
    # A configuração de teste vale para a montagem da aplicação (engine do banco)...
    app = create_app(test_settings)
    # ...e para todas as rotas que usam Depends(get_settings).
    app.dependency_overrides[get_settings] = lambda: test_settings
    # A classificação em segundo plano usa o classificador falso: nenhum teste chama a IA.
    # O teste pega o mesmo objeto pela fixture `fake_classifier` para configurar ou conferir.
    app.dependency_overrides[get_classifier] = lambda: fake_classifier
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def api_login_bypass(client: TestClient) -> User:
    """Para testes SEM banco de rotas que exigem login: troca o login por um usuário falso.

    Serve para testar o que vem depois do login (ex.: a validação dos parâmetros). O login
    de verdade, com o banco, é testado em tests/integration/test_api_auth.py.
    """
    user = User(name="Equipe Teste", email="equipe@example.com", password_hash="sem-senha")
    client.app.dependency_overrides[get_api_user] = lambda: user  # type: ignore[attr-defined]
    return user
