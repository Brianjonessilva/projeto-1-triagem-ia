import pytest

from app.config import Settings


def test_reads_values_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "modelo-de-teste")
    monkeypatch.setenv("ENVIRONMENT", "production")

    settings = Settings(_env_file=None)

    assert settings.anthropic_model == "modelo-de-teste"
    assert settings.environment == "production"


def test_database_url_comes_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql+psycopg://usuario:senha@servidor:5432/banco"
    monkeypatch.setenv("DATABASE_URL", url)

    settings = Settings(_env_file=None)

    assert settings.database_url.get_secret_value() == url
    # A senha do banco também não pode vazar em logs.
    assert "senha" not in repr(settings)


def test_api_key_is_hidden_when_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-segredo-123")

    settings = Settings(_env_file=None)

    # A chave não pode vazar em logs ou mensagens de erro...
    assert "sk-segredo-123" not in repr(settings)
    assert "sk-segredo-123" not in str(settings.anthropic_api_key)
    # ...mas o código ainda consegue usá-la quando precisa.
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "sk-segredo-123"


def test_rejects_unknown_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "homologacao")

    with pytest.raises(ValueError):
        Settings(_env_file=None)
