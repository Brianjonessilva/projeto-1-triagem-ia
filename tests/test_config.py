import pytest
from pydantic import SecretStr, ValidationError

from app.config import Settings


def test_reads_values_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "modelo-de-teste")
    monkeypatch.setenv("ENVIRONMENT", "production")
    # Em produção a chave da sessão é obrigatória (testada abaixo).
    monkeypatch.setenv("SESSION_SECRET_KEY", "k" * 32)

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


@pytest.mark.parametrize(
    ("timeout", "lease"),
    [
        # 3 × 30 s + 60 s = 150 s; uma trava de 1 minuto venceria no meio de uma chamada.
        ("30", "1"),
        # Limite exato: 3 × 40 s + 60 s = 180 s, igual à trava de 3 minutos. Recusado:
        # sem as esperas entre as tentativas, a trava vence junto com a chamada.
        ("40", "3"),
        # Sem a folga, 3 × 19,9 s = 59,7 s passaria numa trava de 1 minuto.
        ("19.9", "1"),
    ],
)
def test_lease_must_outlast_one_full_call(
    monkeypatch: pytest.MonkeyPatch, timeout: str, lease: str
) -> None:
    monkeypatch.setenv("ANTHROPIC_TIMEOUT_SECONDS", timeout)
    monkeypatch.setenv("PROCESSING_LEASE_MINUTES", lease)

    with pytest.raises(ValidationError, match="PROCESSING_LEASE_MINUTES precisa ser maior"):
        Settings(_env_file=None)


def test_lease_just_above_one_full_call_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_TIMEOUT_SECONDS", "39.9")  # 3 × 39,9 + 60 = 179,7 s < 180 s
    monkeypatch.setenv("PROCESSING_LEASE_MINUTES", "3")

    assert Settings(_env_file=None).processing_lease_minutes == 3


def test_production_requires_a_session_key() -> None:
    # Sem chave fixa, cada servidor sortearia a sua, e o login valeria só num deles.
    with pytest.raises(ValidationError, match="SESSION_SECRET_KEY"):
        Settings(_env_file=None, environment="production")


def test_production_refuses_a_short_session_key() -> None:
    with pytest.raises(ValidationError, match="SESSION_SECRET_KEY"):
        Settings(_env_file=None, environment="production", session_secret_key=SecretStr("curta"))


def test_session_key_is_optional_outside_production() -> None:
    settings = Settings(_env_file=None, environment="development")

    assert settings.session_secret_key is None


def test_session_key_is_hidden_when_printed() -> None:
    settings = Settings(_env_file=None, session_secret_key=SecretStr("segredo-da-sessao"))

    assert "segredo-da-sessao" not in repr(settings)


def test_blank_session_key_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    # "SESSION_SECRET_KEY=" vazia, como no .env.example: não pode virar uma chave vazia.
    monkeypatch.setenv("SESSION_SECRET_KEY", "")

    assert Settings(_env_file=None).session_secret_key is None
    with pytest.raises(ValidationError, match="SESSION_SECRET_KEY"):
        Settings(_env_file=None, environment="production")


def test_absolute_session_limit_cannot_be_shorter_than_the_idle_limit() -> None:
    with pytest.raises(ValidationError, match="SESSION_ABSOLUTE_MAX_HOURS"):
        Settings(_env_file=None, session_max_age_hours=8, session_absolute_max_hours=4)
