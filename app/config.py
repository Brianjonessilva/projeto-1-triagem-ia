"""Configuração da aplicação, lida de variáveis de ambiente (ou do arquivo .env)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Cada campo vira uma variável de ambiente: `anthropic_model` lê `ANTHROPIC_MODEL`."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Triagem IA"
    environment: Literal["development", "test", "production"] = "development"

    # Endereço do banco. O padrão aponta para o Postgres do docker-compose.yml.
    # O "+psycopg" diz ao SQLAlchemy qual driver usar para falar com o Postgres.
    # SecretStr porque a URL carrega a senha do banco (em produção, a senha real).
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://triagem:triagem@127.0.0.1:5432/triagem"
    )

    # SecretStr esconde o valor em logs e prints: aparece como '**********'.
    # Opcional: sem ela a API funciona, mas a classificação falha (e registra o motivo).
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-haiku-5-5"
    # Tempo máximo de cada tentativa de chamada à IA. O padrão do SDK é de 10 minutos,
    # longo demais para uma classificação.
    anthropic_timeout_seconds: float = Field(default=15.0, gt=0)


@lru_cache
def get_settings() -> Settings:
    """Lê a configuração uma vez e reaproveita nas próximas chamadas."""
    return Settings()
