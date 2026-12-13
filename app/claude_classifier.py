"""Classificador real: pede a classificação ao Claude com saída estruturada.

Usa `messages.parse(output_format=Classification)`: a API restringe a resposta ao schema e
o SDK devolve `parsed_output` já validado. É o caminho atual para obter JSON confiável; o
briefing falava em "tool use com schema JSON", que era a forma antiga de chegar nisso.
"""

import threading
import time
from typing import Final, Literal, get_args

import httpx2
from anthropic import (
    Anthropic,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    DefaultHttpxClient,
    RateLimitError,
)
from anthropic.types import Message
from pydantic import ValidationError

from app.classification import (
    PROMPT_VERSION,
    CallMetrics,
    Classification,
    ClassificationError,
    ClassificationRun,
    Classifier,
    FailureKind,
    ResponseProblem,
    UnavailableClassifier,
    UnusableResponseError,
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
# Este é o esforço da PRODUÇÃO; a avaliação pode pedir outro, sem mexer aqui.
Effort = Literal["low", "medium", "high", "xhigh", "max"]
EFFORTS: Final[tuple[Effort, ...]] = get_args(Effort)
EFFORT: Final = "low"


class CallRecorder:
    """Anota o tempo e o consumo da última requisição HTTP, por dentro do cliente do SDK.

    Existe por dois motivos que o retorno do `messages.parse` não resolve:
    - resposta cortada: o SDK valida o JSON incompleto e lança ValidationError, sem devolver
      o `stop_reason` nem os tokens, que foram cobrados;
    - tempo: o SDK repete sozinho, e medir por fora somaria a espera entre as tentativas.

    Guarda só as medidas (`CallMetrics`), nunca o texto da resposta. É separado por thread,
    porque a avaliação faz chamadas em paralelo com o mesmo classificador.
    """

    def __init__(self) -> None:
        self._local = threading.local()

    @property
    def last(self) -> CallMetrics | None:
        metrics: CallMetrics | None = getattr(self._local, "metrics", None)
        return metrics

    def reset(self) -> None:
        self._local.metrics = None

    def on_request(self, request: httpx2.Request) -> None:
        # Roda a cada tentativa do SDK: só a última fica valendo.
        self._local.started = time.perf_counter()

    def on_response(self, response: httpx2.Response) -> None:
        if not response.is_success:
            return
        response.read()  # o tempo vai até o corpo chegar inteiro, não só os cabeçalhos
        finished = time.perf_counter()
        try:
            latency_ms = (finished - self._local.started) * 1000
            self._local.metrics = metrics_of(Message.construct(**response.json()), latency_ms)
        except (ValueError, TypeError, AttributeError):
            # Corpo fora do esperado: medir nunca pode derrubar a classificação.
            self._local.metrics = None


def metrics_of(message: Message, latency_ms: float) -> CallMetrics:
    usage = message.usage
    return CallMetrics(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
        latency_ms=latency_ms,
        served_model=message.model,
        stop_reason=message.stop_reason,
    )


class ClaudeClassifier:
    """Recebe o cliente pronto (injeção de dependência): nos testes entra um dublê, sem rede.

    Sem `recorder`, o tempo é medido por fora (inclui as novas tentativas do SDK) e uma
    resposta cortada no meio do JSON aparece como fora do formato.
    """

    def __init__(
        self,
        client: Anthropic,
        model: str,
        prompt_version: str = PROMPT_VERSION,
        effort: Effort = EFFORT,
        recorder: CallRecorder | None = None,
    ) -> None:
        if effort not in EFFORTS:  # o valor pode vir da linha de comando, fora do mypy
            raise ValueError(f"esforço inválido: {effort!r} (use {', '.join(EFFORTS)})")
        self._client = client
        self._recorder = recorder or CallRecorder()
        self._system = load_prompt(prompt_version)
        self.model = model
        self.prompt_version = prompt_version
        self.effort: Effort = effort

    def classify(self, content: str, first_name: str | None) -> Classification:
        return self.classify_detailed(content, first_name).classification

    def classify_detailed(self, content: str, first_name: str | None) -> ClassificationRun:
        """A mesma chamada do `classify`, com tokens, tempo, modelo servido e `stop_reason`."""
        self._recorder.reset()
        start = time.perf_counter()
        try:
            response = self._client.messages.parse(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=self._system,
                messages=[{"role": "user", "content": build_user_message(content, first_name)}],
                output_format=Classification,
                output_config={"effort": self.effort},
            )
        except ValidationError as exc:
            # A resposta veio, mas o SDK não conseguiu validá-la. Se ela foi cortada ou
            # recusada, o JSON incompleto é só consequência: o motivo é o `stop_reason`.
            metrics = self._recorder.last
            _raise_if_stopped_early(metrics.stop_reason if metrics else None, metrics)
            # Fora dos limites (ex.: assunto com mais de 80 caracteres).
            # `from None`: a exceção original carrega o texto recusado, que pode ter o nome
            # do cliente. Assim ele não aparece no last_error nem no traceback dos logs.
            raise UnusableResponseError(
                f"resposta fora do formato: {describe_validation_error(exc)}",
                problem=ResponseProblem.INVALID_OUTPUT,
                metrics=metrics,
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

        metrics = self._recorder.last or metrics_of(response, (time.perf_counter() - start) * 1000)
        # Confere por que a resposta terminou antes de ler o conteúdo.
        _raise_if_stopped_early(response.stop_reason, metrics)
        if response.parsed_output is None:
            raise UnusableResponseError(
                "resposta sem a classificação estruturada",
                problem=ResponseProblem.INVALID_OUTPUT,
                metrics=metrics,
            )
        return ClassificationRun(classification=response.parsed_output, metrics=metrics)


def _raise_if_stopped_early(stop_reason: str | None, metrics: CallMetrics | None) -> None:
    """Recusa e resposta cortada. `from None` pelo mesmo motivo da validação: não vazar texto."""
    if stop_reason == "refusal":
        raise UnusableResponseError(
            "a IA recusou classificar a mensagem",
            problem=ResponseProblem.REFUSAL,
            metrics=metrics,
        ) from None
    if stop_reason == "max_tokens":
        raise UnusableResponseError(
            "resposta cortada pelo limite de tokens",
            problem=ResponseProblem.TRUNCATED,
            metrics=metrics,
        ) from None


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


def build_claude_classifier(
    settings: Settings, prompt_version: str = PROMPT_VERSION, effort: Effort = EFFORT
) -> ClaudeClassifier:
    """Monta o classificador a partir do Settings. A credencial vem SÓ daqui.

    Passar a chave explicitamente impede o SDK de procurar outra credencial na máquina
    (como um login do `ant auth login`): a aplicação se comporta igual em qualquer lugar.
    """
    if settings.anthropic_api_key is None:
        raise ClassificationError("chave da API não configurada", kind=FailureKind.CONFIG)
    recorder = CallRecorder()
    client = Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout=settings.anthropic_timeout_seconds,
        max_retries=MAX_RETRIES,
        # O cliente HTTP padrão do SDK, só com o gravador de medidas a mais.
        http_client=DefaultHttpxClient(
            event_hooks={"request": [recorder.on_request], "response": [recorder.on_response]}
        ),
    )
    return ClaudeClassifier(
        client,
        model=settings.anthropic_model,
        prompt_version=prompt_version,
        effort=effort,
        recorder=recorder,
    )


def build_classifier(settings: Settings) -> Classifier:
    """Classificador da aplicação: o real ou, se não der para montá-lo, o indisponível."""
    try:
        return build_claude_classifier(settings)
    except ClassificationError as exc:
        return UnavailableClassifier(str(exc), model=settings.anthropic_model)
