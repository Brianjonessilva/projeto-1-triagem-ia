"""Configuração da aplicação, lida de variáveis de ambiente (ou do arquivo .env)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Cada campo vira uma variável de ambiente: `anthropic_model` lê `ANTHROPIC_MODEL`."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Triagem IA"
    environment: Literal["development", "test", "production"] = "development"

    # SecretStr esconde o valor em logs e prints: aparece como '**********'.
    # Opcional por enquanto; passa a ser usada na etapa 3.
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-haiku-5-5"


@lru_cache
def get_settings() -> Settings:
    """Lê a configuração uma vez e reaproveita nas próximas chamadas."""
    return Settings()
