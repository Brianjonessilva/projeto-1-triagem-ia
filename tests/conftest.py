"""Fixtures compartilhadas pelos testes (o pytest carrega este arquivo sozinho)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import create_app


@pytest.fixture
def test_settings() -> Settings:
    # _env_file=None: os testes ignoram o seu .env local e sempre rodam iguais,
    # no seu computador ou no GitHub Actions.
    return Settings(_env_file=None, environment="test")


@pytest.fixture
def client(test_settings: Settings) -> Iterator[TestClient]:
    app = create_app()
    # Troca a configuração real pela de teste em todas as rotas que usam Depends(get_settings).
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app) as test_client:
        yield test_client
