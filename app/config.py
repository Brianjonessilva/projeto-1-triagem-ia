"""Configuração da aplicação, lida de variáveis de ambiente (ou do arquivo .env)."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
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

    # Resiliência (etapa 4).
    # Falhas temporárias seguidas antes de a mensagem ir para revisão humana (needs_review).
    # Cada falha já inclui as 3 tentativas do SDK: o padrão 3 = até 9 chamadas à IA.
    max_classification_failures: int = Field(default=3, ge=1)
    # Mensagem `received` parada há mais que isto é órfã (a aplicação reiniciou antes de
    # classificar) e entra no reprocessamento.
    orphan_after_minutes: int = Field(default=10, ge=1)
    # Mensagem `processing` há mais que isto é de um processo que morreu: outro pode retomar.
    processing_lease_minutes: int = Field(default=10, ge=1)

    @model_validator(mode="after")
    def lease_outlasts_one_call(self) -> Self:
        """O prazo da trava precisa passar das 3 tentativas do SDK (3 × timeout).

        Senão, uma chamada normal perderia a trava no meio, e outro processo chamaria a IA
        de novo para a mesma mensagem. Esperas pedidas pela API (retry-after) podem passar
        disso; aí a cerca descarta a gravação atrasada.
        """
        if self.processing_lease_minutes * 60 <= self.anthropic_timeout_seconds * 3:
            raise ValueError(
                "PROCESSING_LEASE_MINUTES precisa ser maior que 3 × ANTHROPIC_TIMEOUT_SECONDS"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Lê a configuração uma vez e reaproveita nas próximas chamadas."""
    return Settings()
