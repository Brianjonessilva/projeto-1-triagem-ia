import pytest
from pydantic import ValidationError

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


# --- Resiliência (etapa 4) ------------------------------------------------------------


def test_resilience_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.max_classification_failures == 3
    assert settings.orphan_after_minutes == 10
    assert settings.processing_lease_minutes == 10


def test_resilience_values_come_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_CLASSIFICATION_FAILURES", "5")
    monkeypatch.setenv("ORPHAN_AFTER_MINUTES", "30")
    monkeypatch.setenv("PROCESSING_LEASE_MINUTES", "15")

    settings = Settings(_env_file=None)

    assert settings.max_classification_failures == 5
    assert settings.orphan_after_minutes == 30
    assert settings.processing_lease_minutes == 15


@pytest.mark.parametrize(
    "variable",
    ["MAX_CLASSIFICATION_FAILURES", "ORPHAN_AFTER_MINUTES", "PROCESSING_LEASE_MINUTES"],
)
def test_resilience_values_must_be_at_least_one(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "0")

    with pytest.raises(ValidationError, match=variable.lower()):
        Settings(_env_file=None)


def test_lease_must_outlast_the_three_sdk_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    # 3 tentativas de 30 s = 90 s; uma trava de 1 minuto venceria no meio de uma chamada
    # normal, e outro processo chamaria a IA de novo para a mesma mensagem.
    monkeypatch.setenv("ANTHROPIC_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("PROCESSING_LEASE_MINUTES", "1")

    with pytest.raises(ValidationError, match="PROCESSING_LEASE_MINUTES precisa ser maior"):
        Settings(_env_file=None)


def test_lease_just_above_three_attempts_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_TIMEOUT_SECONDS", "19.9")  # 3 × 19,9 = 59,7 s < 60 s
    monkeypatch.setenv("PROCESSING_LEASE_MINUTES", "1")

    assert Settings(_env_file=None).processing_lease_minutes == 1
