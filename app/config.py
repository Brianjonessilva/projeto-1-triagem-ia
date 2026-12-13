"""Configuração da aplicação, lida de variáveis de ambiente (ou do arquivo .env)."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Folga do prazo da trava para as esperas do SDK entre as tentativas (veja o validador).
LEASE_MARGIN_SECONDS = 60
# Tamanho mínimo da chave que assina o cookie de sessão em produção.
MIN_SESSION_KEY_LENGTH = 32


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

    # Login do painel (etapa 6).
    # Chave que assina o cookie da sessão: quem a conhece consegue forjar um login, então
    # ela é segredo, como a senha do banco. Obrigatória em produção. Fora dela, se faltar,
    # a aplicação sorteia uma ao ligar (e todo mundo precisa entrar de novo a cada reinício).
    session_secret_key: SecretStr | None = None
    # Depois de quanto tempo sem usar o painel a pessoa precisa entrar de novo.
    session_max_age_hours: int = Field(default=8, ge=1)
    # Depois de quanto tempo do login a pessoa precisa entrar de novo, mesmo usando o painel
    # sem parar. Sem este teto, um cookie copiado e usado de tempos em tempos valeria para
    # sempre (cada uso renova o prazo acima).
    session_absolute_max_hours: int = Field(default=12, ge=1)

    @field_validator("session_secret_key", mode="before")
    @classmethod
    def blank_session_key_is_missing(cls, value: object) -> object:
        """`SESSION_SECRET_KEY=` vazia no .env vale como "sem chave", e não como chave vazia.

        Uma chave vazia assinaria o cookie com um segredo que todo mundo conhece.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def absolute_limit_covers_idle_limit(self) -> Self:
        """O teto desde o login não pode ser menor que o prazo sem uso: não faria sentido."""
        if self.session_absolute_max_hours < self.session_max_age_hours:
            raise ValueError(
                "SESSION_ABSOLUTE_MAX_HOURS precisa ser maior ou igual a SESSION_MAX_AGE_HOURS"
            )
        return self

    @model_validator(mode="after")
    def production_has_a_session_key(self) -> Self:
        """Em produção, a chave da sessão precisa existir e ser longa (difícil de adivinhar).

        Uma chave sorteada a cada início não serve ali: com dois servidores, cada um teria a
        sua, e o login feito num não valeria no outro.
        """
        if self.environment != "production":
            return self
        key = self.session_secret_key
        if key is None or len(key.get_secret_value()) < MIN_SESSION_KEY_LENGTH:
            raise ValueError(
                f"Em produção, SESSION_SECRET_KEY é obrigatória e precisa de pelo menos "
                f"{MIN_SESSION_KEY_LENGTH} caracteres. Gere uma com: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        return self

    @model_validator(mode="after")
    def lease_outlasts_one_call(self) -> Self:
        """O prazo da trava precisa passar de uma chamada completa: 3 × timeout + folga.

        As 3 tentativas do SDK somam até 3 × timeout, mais as esperas entre elas (0,5 s,
        1 s... com teto de 8 s cada). A folga de 60 s cobre essas esperas com sobra. Sem
        isso, uma chamada normal perderia a trava no meio, e outro processo chamaria a IA
        de novo para a mesma mensagem. Esperas pedidas pela API (retry-after) podem passar
        da folga; aí a cerca descarta a gravação atrasada.
        """
        needed = self.anthropic_timeout_seconds * 3 + LEASE_MARGIN_SECONDS
        if self.processing_lease_minutes * 60 <= needed:
            raise ValueError(
                "PROCESSING_LEASE_MINUTES precisa ser maior que "
                "3 × ANTHROPIC_TIMEOUT_SECONDS + 60 s de folga"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Lê a configuração uma vez e reaproveita nas próximas chamadas."""
    return Settings()
