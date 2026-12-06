"""Classificador real: pede a classificação ao Claude com saída estruturada.

Usa `messages.parse(output_format=Classification)`: a API restringe a resposta ao schema e
o SDK devolve `parsed_output` já validado. É o caminho atual para obter JSON confiável; o
briefing falava em "tool use com schema JSON", que era a forma antiga de chegar nisso.
"""

from typing import Final

from anthropic import (
    Anthropic,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    RateLimitError,
)
from pydantic import ValidationError

from app.classification import (
    PROMPT_VERSION,
    Classification,
    ClassificationError,
    Classifier,
    FailureKind,
    UnavailableClassifier,
    build_user_message,
    load_prompt,
)
from app.config import Settings

# O SDK já repete sozinho até 2 vezes em timeout, 429 e erros 5xx (o padrão dele).
# A etapa 4 (resiliência) NÃO deve criar outra camada de tentativas por cima desta, senão
# cada falha vira até 9 chamadas. Pior caso de espera: timeout × 3.
MAX_RETRIES = 2

# Folga para o pensamento do modelo, que conta nos tokens de saída. A resposta em si é
# pequena (assunto de 80 caracteres e resposta de até 1000).
MAX_TOKENS = 2048

# Classificação é tarefa simples: esforço baixo é mais rápido e mais barato. A etapa 5
# compara low, medium e high no dataset (incluindo os casos de prompt injection).
EFFORT: Final = "low"


class ClaudeClassifier:
    """Recebe o cliente pronto (injeção de dependência): nos testes entra um dublê, sem rede."""

    prompt_version = PROMPT_VERSION

    def __init__(self, client: Anthropic, model: str) -> None:
        self._client = client
        self.model = model
        self._system = load_prompt()

    def classify(self, content: str, first_name: str | None) -> Classification:
        try:
            response = self._client.messages.parse(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=self._system,
                messages=[{"role": "user", "content": build_user_message(content, first_name)}],
                output_format=Classification,
                output_config={"effort": EFFORT},
            )
        except ValidationError as exc:
            # A resposta veio, mas fora dos limites (ex.: assunto com mais de 80 caracteres).
            # `from None`: a exceção original carrega o texto recusado, que pode ter o nome
            # do cliente. Assim ele não aparece no last_error nem no traceback dos logs.
            raise ClassificationError(
                f"resposta fora do formato: {describe_validation_error(exc)}",
                kind=FailureKind.INVALID,
            ) from None
        # Do mais específico para o mais geral: APITimeoutError é um tipo de
        # APIConnectionError, e RateLimitError/AuthenticationError são APIStatusError.
        except APITimeoutError as exc:
            raise ClassificationError(
                "tempo limite esgotado ao chamar a IA", kind=FailureKind.TRANSIENT
            ) from exc
        except APIConnectionError as exc:
            raise ClassificationError(
                "falha de conexão com a IA", kind=FailureKind.TRANSIENT
            ) from exc
        except RateLimitError as exc:
            raise ClassificationError(
                "limite de uso da IA atingido (429)", kind=FailureKind.TRANSIENT
            ) from exc
        except AuthenticationError as exc:
            raise ClassificationError(
                "chave da API recusada (401)", kind=FailureKind.CONFIG
            ) from exc
        except APIStatusError as exc:
            raise ClassificationError(
                describe_api_status_error(exc), kind=failure_kind_for_status(exc.status_code)
            ) from exc

        # Confere por que a resposta terminou antes de ler o conteúdo.
        if response.stop_reason == "refusal":
            raise ClassificationError(
                "a IA recusou classificar a mensagem", kind=FailureKind.INVALID
            )
        if response.stop_reason == "max_tokens":
            raise ClassificationError(
                "resposta cortada pelo limite de tokens", kind=FailureKind.INVALID
            )
        if response.parsed_output is None:
            raise ClassificationError(
                "resposta sem a classificação estruturada", kind=FailureKind.INVALID
            )
        return response.parsed_output


# Os mesmos status que o SDK já repete sozinho (conferido no código do SDK 2.17):
# 408 (tempo esgotado), 409 (conflito/trava), 429 (limite de uso) e todo 5xx (inclui 529,
# sobrecarga). Se ainda falharam depois das 3 tentativas do SDK, a IA está indisponível agora.
TRANSIENT_STATUSES: Final = frozenset({408, 409, 429})


def failure_kind_for_status(status: int) -> FailureKind:
    """Tipo da falha a partir do status HTTP que a API devolveu.

    - 408, 409, 429 e 5xx: temporária (a IA pode voltar sozinha).
    - 413: texto grande demais, problema desta mensagem.
    - Os demais 4xx (400, 401, 402, 403, 404, 422...): configuração. Em geral valem para
      todas as mensagens: chave, créditos (veio como 400 no teste manual), modelo, pedido
      mal montado. A etapa 4 protege contra uma mensagem que cause 400 sozinha
      ("mensagem envenenada"): o reprocessamento testa outra antes de concluir que é o sistema.
    """
    if status in TRANSIENT_STATUSES or status >= 500:
        return FailureKind.TRANSIENT
    if status == 413:
        return FailureKind.INVALID
    return FailureKind.CONFIG


def describe_validation_error(exc: ValidationError) -> str:
    """Campo e tipo de cada erro (ex.: "subject: string_too_long"), sem o valor recusado."""
    parts = [
        f"{'.'.join(str(loc) for loc in error['loc']) or 'resposta'}: {error['type']}"
        for error in exc.errors(include_input=False, include_url=False)
    ]
    return "; ".join(parts)


# A mensagem da API pode ser longa; o last_error guarda só o começo dela.
MAX_API_MESSAGE_CHARS = 200


def describe_api_status_error(exc: APIStatusError) -> str:
    """Status, tipo e mensagem que a API devolveu (ex.: "400 invalid_request_error: ...").

    Só o número do status não ajuda: um 400 tanto pode ser pedido mal formado quanto falta
    de créditos na conta. O corpo do erro da API tem a forma
    `{"type": "error", "error": {"type": ..., "message": ...}}`; se vier diferente disso,
    fica só o status.
    """
    detail = ""
    body = exc.body
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        error_type = error.get("type")
        message = error.get("message")
        if isinstance(error_type, str) and error_type:
            detail += f" {error_type}"
        if isinstance(message, str) and message:
            if len(message) > MAX_API_MESSAGE_CHARS:
                message = message[:MAX_API_MESSAGE_CHARS] + "..."
            detail += f": {message}" if detail else f" {message}"
    return f"erro da API da IA ({exc.status_code}{detail})"


def build_claude_classifier(settings: Settings) -> ClaudeClassifier:
    """Monta o classificador a partir do Settings. A credencial vem SÓ daqui.

    Passar a chave explicitamente impede o SDK de procurar outra credencial na máquina
    (como um login do `ant auth login`): a aplicação se comporta igual em qualquer lugar.
    """
    if settings.anthropic_api_key is None:
        raise ClassificationError("chave da API não configurada", kind=FailureKind.CONFIG)
    client = Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout=settings.anthropic_timeout_seconds,
        max_retries=MAX_RETRIES,
    )
    return ClaudeClassifier(client, model=settings.anthropic_model)


def build_classifier(settings: Settings) -> Classifier:
    """Classificador da aplicação: o real ou, se não der para montá-lo, o indisponível."""
    try:
        return build_claude_classifier(settings)
    except ClassificationError as exc:
        return UnavailableClassifier(str(exc), model=settings.anthropic_model)
