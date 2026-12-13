"""Testes do classificador real SEM rede: um cliente dublê registra o pedido e responde."""

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from anthropic import (
    Anthropic,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    ContentTooLargeError,
    DefaultHttpxClient,
    InternalServerError,
    NotFoundError,
    OverloadedError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
)
from pydantic import SecretStr, ValidationError

from app.classification import (
    CLOSE_TAG,
    OPEN_TAG,
    PROMPT_VERSION,
    Classification,
    ClassificationError,
    FailureKind,
    ResponseProblem,
    UnavailableClassifier,
    UnusableResponseError,
    load_prompt,
)
from app.claude_classifier import (
    EFFORT,
    EFFORTS,
    MAX_API_MESSAGE_CHARS,
    MAX_RETRIES,
    MAX_TOKENS,
    CallRecorder,
    ClaudeClassifier,
    Effort,
    build_classifier,
    build_claude_classifier,
    describe_api_status_error,
    failure_kind_for_status,
)
from app.config import Settings
from tests.fakes import default_classification

REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


class FakeMessages:
    """Faz o papel de `client.messages`: guarda os argumentos e devolve ou lança o combinado."""

    def __init__(self, response: object = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> object:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def ok_response(**overrides: object) -> SimpleNamespace:
    data: dict[str, object] = {
        "stop_reason": "end_turn",
        "parsed_output": default_classification(),
        "model": "claude-haiku-5-5",
        "usage": SimpleNamespace(
            input_tokens=900,
            output_tokens=150,
            cache_read_input_tokens=None,
            cache_creation_input_tokens=None,
        ),
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def make_classifier(messages: FakeMessages) -> ClaudeClassifier:
    client = cast(Anthropic, SimpleNamespace(messages=messages))
    return ClaudeClassifier(client, model="claude-haiku-5-5")


# --- Pedido enviado -------------------------------------------------------------------


def test_request_uses_model_prompt_schema_and_low_effort() -> None:
    messages = FakeMessages(response=ok_response())
    classifier = make_classifier(messages)

    result = classifier.classify("Fui cobrado duas vezes.", "Ana")

    assert result == default_classification()
    (call,) = messages.calls
    assert call["model"] == "claude-haiku-5-5"
    assert call["max_tokens"] == MAX_TOKENS
    assert call["system"] == load_prompt()
    assert call["output_format"] is Classification
    assert call["output_config"] == {"effort": EFFORT} == {"effort": "low"}


def test_request_sends_the_customer_text_delimited() -> None:
    messages = FakeMessages(response=ok_response())
    make_classifier(messages).classify("Fui cobrado duas vezes.", "Ana")

    (message,) = messages.calls[0]["messages"]
    assert message["role"] == "user"
    assert message["content"].startswith(OPEN_TAG)
    assert message["content"].endswith(CLOSE_TAG)
    assert "Primeiro nome: Ana" in message["content"]


def test_classifier_records_who_classified() -> None:
    classifier = make_classifier(FakeMessages(response=ok_response()))
    assert classifier.model == "claude-haiku-5-5"
    assert classifier.prompt_version == PROMPT_VERSION


# --- Respostas que não servem ---------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (ok_response(stop_reason="refusal"), "a IA recusou classificar a mensagem"),
        (ok_response(stop_reason="max_tokens"), "resposta cortada pelo limite de tokens"),
        (ok_response(parsed_output=None), "resposta sem a classificação estruturada"),
    ],
)
def test_unusable_responses_become_classification_error(
    response: SimpleNamespace, expected: str
) -> None:
    with pytest.raises(ClassificationError) as info:
        make_classifier(FakeMessages(response=response)).classify("texto", None)
    assert str(info.value) == expected
    # Problema desta mensagem: repetir não muda a resposta.
    assert info.value.kind is FailureKind.INVALID


def test_validation_error_keeps_field_and_type_but_not_the_rejected_text() -> None:
    # Texto recusado com o nome do cliente: não pode vazar para o last_error nem para os logs.
    secret = "Ana Souza " * 20  # 200 caracteres: passa do limite de 80 do assunto
    with pytest.raises(ValidationError) as original:
        Classification.model_validate(
            {"category": "billing", "priority": "high", "subject": secret, "suggested_reply": "ok"}
        )
    assert "Ana Souza" in str(original.value)  # prova que o erro do Pydantic traz o valor

    classifier = make_classifier(FakeMessages(error=original.value))
    with pytest.raises(ClassificationError) as info:
        classifier.classify("texto", "Ana")

    assert str(info.value) == "resposta fora do formato: subject: string_too_long"
    assert info.value.kind is FailureKind.INVALID
    assert "Ana Souza" not in str(info.value)
    # `from None`: o erro original (com o texto) não fica encadeado no traceback.
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


# --- Erros do SDK ---------------------------------------------------------------------


def status_error(cls: type[APIStatusError], status: int) -> APIStatusError:
    return cls("erro", response=httpx2.Response(status, request=REQUEST), body=None)


TRANSIENT, INVALID, CONFIG = FailureKind.TRANSIENT, FailureKind.INVALID, FailureKind.CONFIG


@pytest.mark.parametrize(
    ("error", "expected", "kind"),
    [
        (APITimeoutError(request=REQUEST), "tempo limite esgotado ao chamar a IA", TRANSIENT),
        (APIConnectionError(request=REQUEST), "falha de conexão com a IA", TRANSIENT),
        (status_error(RateLimitError, 429), "limite de uso da IA atingido (429)", TRANSIENT),
        (status_error(InternalServerError, 500), "erro da API da IA (500)", TRANSIENT),
        (status_error(OverloadedError, 529), "erro da API da IA (529)", TRANSIENT),
        (status_error(ContentTooLargeError, 413), "erro da API da IA (413)", INVALID),
        (status_error(AuthenticationError, 401), "chave da API recusada (401)", CONFIG),
        (status_error(BadRequestError, 400), "erro da API da IA (400)", CONFIG),
        (status_error(PaymentRequiredError, 402), "erro da API da IA (402)", CONFIG),
        (status_error(PermissionDeniedError, 403), "erro da API da IA (403)", CONFIG),
        (status_error(NotFoundError, 404), "erro da API da IA (404)", CONFIG),
    ],
)
def test_sdk_errors_become_classification_error(
    error: Exception, expected: str, kind: FailureKind
) -> None:
    with pytest.raises(ClassificationError) as info:
        make_classifier(FakeMessages(error=error)).classify("texto", None)
    assert str(info.value) == expected
    assert info.value.kind is kind
    assert info.value.__cause__ is error  # a causa fica guardada para o log


def test_credit_balance_400_is_config() -> None:
    # O caso real do teste manual da T4: sem créditos veio como 400, não 402. É problema da
    # conta (vale para todas as mensagens), não desta mensagem.
    error = BadRequestError(
        "erro",
        response=httpx2.Response(400, request=REQUEST),
        body=api_error_body("invalid_request_error", "Your credit balance is too low"),
    )
    with pytest.raises(ClassificationError) as info:
        make_classifier(FakeMessages(error=error)).classify("texto", None)
    assert info.value.kind is FailureKind.CONFIG


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        # Os mesmos que o SDK repete sozinho: se ainda falharam, a IA está fora agora.
        (408, TRANSIENT),
        (409, TRANSIENT),
        (429, TRANSIENT),
        (500, TRANSIENT),
        (502, TRANSIENT),
        (503, TRANSIENT),
        (504, TRANSIENT),
        (529, TRANSIENT),
        # Desta mensagem.
        (413, INVALID),
        # Do sistema: chave, créditos, permissão, modelo, pedido mal montado.
        (400, CONFIG),
        (401, CONFIG),
        (402, CONFIG),
        (403, CONFIG),
        (404, CONFIG),
        (422, CONFIG),
    ],
)
def test_failure_kind_for_status(status: int, kind: FailureKind) -> None:
    assert failure_kind_for_status(status) is kind


def api_error_body(error_type: str, message: str) -> dict[str, object]:
    """Corpo de erro no formato que a API da Anthropic devolve."""
    return {"type": "error", "error": {"type": error_type, "message": message}}


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        # O caso real do teste manual: um 400 que era falta de créditos, não pedido errado.
        (
            400,
            api_error_body("invalid_request_error", "Your credit balance is too low"),
            "erro da API da IA (400 invalid_request_error: Your credit balance is too low)",
        ),
        (
            529,
            api_error_body("overloaded_error", "Overloaded"),
            "erro da API da IA (529 overloaded_error: Overloaded)",
        ),
        # Corpo fora do formato esperado: fica só o status, sem quebrar.
        (500, None, "erro da API da IA (500)"),
        (502, "<html>Bad Gateway</html>", "erro da API da IA (502)"),
        (500, {"error": "texto solto"}, "erro da API da IA (500)"),
        (500, {"error": {"message": "sem tipo"}}, "erro da API da IA (500 sem tipo)"),
        (500, {"error": {"type": "api_error"}}, "erro da API da IA (500 api_error)"),
    ],
)
def test_api_status_error_includes_type_and_message(
    status: int, body: object, expected: str
) -> None:
    error = APIStatusError("erro", response=httpx2.Response(status, request=REQUEST), body=body)
    with pytest.raises(ClassificationError) as info:
        make_classifier(FakeMessages(error=error)).classify("texto", None)
    assert str(info.value) == expected
    assert info.value.__cause__ is error


def test_long_api_message_is_truncated() -> None:
    error = APIStatusError(
        "erro",
        response=httpx2.Response(400, request=REQUEST),
        body=api_error_body("invalid_request_error", "x" * 500),
    )
    message = describe_api_status_error(error)
    assert (
        message
        == f"erro da API da IA (400 invalid_request_error: {'x' * MAX_API_MESSAGE_CHARS}...)"
    )


# --- Montagem a partir do Settings ----------------------------------------------------


def test_build_without_api_key_fails_with_clear_message() -> None:
    settings = Settings(anthropic_api_key=None, _env_file=None)
    with pytest.raises(ClassificationError, match="chave da API não configurada") as info:
        build_claude_classifier(settings)
    assert info.value.kind is FailureKind.CONFIG


def test_build_uses_key_timeout_and_retries_from_settings() -> None:
    settings = Settings(
        anthropic_api_key=SecretStr("chave-de-teste"),
        anthropic_model="claude-haiku-5-5",
        anthropic_timeout_seconds=7.5,
        _env_file=None,
    )
    classifier = build_claude_classifier(settings)

    client = classifier._client
    assert client.api_key == "chave-de-teste"
    assert client.timeout == 7.5
    assert client.max_retries == MAX_RETRIES == 2
    assert classifier.model == "claude-haiku-5-5"


def test_timeout_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(anthropic_timeout_seconds=0, _env_file=None)


def test_build_classifier_without_key_returns_unavailable_instead_of_failing() -> None:
    # A aplicação sobe sem chave; a falha aparece só na classificação, com o motivo.
    settings = Settings(anthropic_api_key=None, anthropic_model="modelo-x", _env_file=None)

    classifier = build_classifier(settings)

    assert isinstance(classifier, UnavailableClassifier)
    assert classifier.model == "modelo-x"
    with pytest.raises(ClassificationError, match="chave da API não configurada"):
        classifier.classify("texto", None)


def test_build_classifier_with_key_returns_the_real_one() -> None:
    settings = Settings(anthropic_api_key=SecretStr("chave-de-teste"), _env_file=None)

    assert isinstance(build_classifier(settings), ClaudeClassifier)


# --- Versão do prompt e esforço (avaliação) -------------------------------------------


@pytest.mark.parametrize("effort", EFFORTS)
def test_chosen_effort_goes_in_the_request(effort: Effort) -> None:
    messages = FakeMessages(response=ok_response())
    client = cast(Anthropic, SimpleNamespace(messages=messages))

    ClaudeClassifier(client, model="m", effort=effort).classify("texto", None)

    assert messages.calls[0]["output_config"] == {"effort": effort}


def test_chosen_prompt_version_is_sent_and_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "classify_v1.md").write_text("um", encoding="utf-8")
    (tmp_path / "classify_v2.md").write_text("dois", encoding="utf-8")
    monkeypatch.setattr("app.classification.PROMPTS_DIR", tmp_path)
    messages = FakeMessages(response=ok_response())
    client = cast(Anthropic, SimpleNamespace(messages=messages))

    classifier = ClaudeClassifier(client, model="m", prompt_version="v2")
    classifier.classify("texto", None)

    assert classifier.prompt_version == "v2"
    assert messages.calls[0]["system"] == "dois"


def test_invalid_effort_or_version_fails_when_building() -> None:
    settings = Settings(anthropic_api_key=SecretStr("chave-de-teste"), _env_file=None)
    with pytest.raises(ValueError, match="esforço inválido: 'turbo'"):
        build_claude_classifier(settings, effort=cast(Effort, "turbo"))
    with pytest.raises(ValueError, match="versão de prompt inexistente: 'v999'"):
        build_claude_classifier(settings, prompt_version="v999")


# --- Medidas da chamada: SDK de verdade, com o transporte HTTP trocado (sem rede) -------


def api_message(text: str | None = None, **overrides: object) -> dict[str, object]:
    """Corpo de uma resposta 200 da API, como ele vem pela rede."""
    if text is None:
        text = default_classification().model_dump_json()
    body: dict[str, object] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 900,
            "output_tokens": 150,
            "cache_read_input_tokens": 30,
            "cache_creation_input_tokens": 20,
        },
    }
    body.update(overrides)
    return body


def sdk_classifier(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx2.Request], httpx2.Response]
) -> ClaudeClassifier:
    """O classificador montado como na produção; só a rede é trocada pelo `handler`."""

    def fake_send(self: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        return handler(request)

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", fake_send)
    settings = Settings(anthropic_api_key=SecretStr("chave-de-teste"), _env_file=None)
    return build_claude_classifier(settings)


def test_production_http_client_keeps_the_sdk_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json=api_message())

    classifier = sdk_classifier(monkeypatch, handler)
    classifier.classify("texto", None)

    # Cliente padrão do SDK (limites, keepalive), não um httpx2.Client comum.
    assert isinstance(classifier._client._client, DefaultHttpxClient)
    # O tempo limite que vale é o de cada requisição, e ele vem do Settings.
    timeout = Settings(_env_file=None).anthropic_timeout_seconds
    assert set(sent[0].extensions["timeout"].values()) == {timeout}


@pytest.mark.parametrize("body", [{}, {"usage": None}, [1]])
def test_measuring_never_raises(body: object) -> None:
    recorder = CallRecorder()
    ok = httpx2.Response(200, json=api_message(), request=REQUEST)
    recorder.on_response(ok)  # sem on_request antes
    assert recorder.last is None
    recorder.on_request(REQUEST)
    recorder.on_response(httpx2.Response(200, json=body, request=REQUEST))
    assert recorder.last is None


def test_detailed_run_has_tokens_model_and_stop_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    # Modelo servido diferente do pedido: aparece como a API informou, para a avaliação barrar.
    body = api_message(model="outro-modelo")
    classifier = sdk_classifier(monkeypatch, lambda _: httpx2.Response(200, json=body))

    run = classifier.classify_detailed("texto", "Ana")

    assert run.classification == default_classification()
    metrics = run.metrics
    assert (metrics.input_tokens, metrics.output_tokens) == (900, 150)
    assert (metrics.cache_read_tokens, metrics.cache_write_tokens) == (30, 20)
    assert metrics.served_model == "outro-modelo" != classifier.model
    assert metrics.stop_reason == "end_turn"
    assert metrics.latency_ms > 0


@pytest.mark.parametrize(
    ("text", "stop_reason", "problem", "expected"),
    [
        # JSON pela metade: o SDK lança ValidationError antes de devolver o stop_reason.
        (
            '{"category": "billing", "subj',
            "max_tokens",
            ResponseProblem.TRUNCATED,
            "resposta cortada pelo limite de tokens",
        ),
        (
            "Não posso ajudar Ana",
            "refusal",
            ResponseProblem.REFUSAL,
            "a IA recusou classificar a mensagem",
        ),
        (
            json.dumps({"category": "billing"}),
            "end_turn",
            ResponseProblem.INVALID_OUTPUT,
            "resposta fora do formato: priority: missing; subject: missing; "
            "suggested_reply: missing",
        ),
    ],
)
def test_unusable_response_keeps_the_reason_and_the_cost(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    stop_reason: str,
    problem: ResponseProblem,
    expected: str,
) -> None:
    body = api_message(text, stop_reason=stop_reason)
    classifier = sdk_classifier(monkeypatch, lambda _: httpx2.Response(200, json=body))

    with pytest.raises(UnusableResponseError) as info:
        classifier.classify("texto", "Ana")

    assert str(info.value) == expected
    assert info.value.kind is FailureKind.INVALID
    assert info.value.problem is problem
    assert info.value.metrics is not None
    assert info.value.metrics.output_tokens == 150  # cobrados mesmo sem resposta útil
    # O erro original traz o texto da IA: não pode aparecer no traceback.
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


class FakeClock:
    """Relógio que só anda quando o teste manda: nada depende da velocidade da máquina."""

    def __init__(self) -> None:
        self.now = 100.0

    def perf_counter(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """Troca o `time` só nos dois módulos envolvidos: o nosso e o do SDK, que espera nele."""
    fake = FakeClock()
    monkeypatch.setattr("app.claude_classifier.time", fake)
    sdk_time = SimpleNamespace(time=time.time, time_ns=time.time_ns, sleep=fake.sleep)
    monkeypatch.setattr("anthropic._base_client.time", sdk_time)
    return fake


def test_latency_ignores_the_wait_between_sdk_retries(
    monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    responses = [
        httpx2.Response(529, headers={"retry-after-ms": "600"}, json={}),
        httpx2.Response(200, json=api_message()),
    ]

    def handler(_: httpx2.Request) -> httpx2.Response:
        clock.sleep(0.25)  # cada tentativa leva 250 ms
        return responses.pop(0)

    classifier = sdk_classifier(monkeypatch, handler)
    start = clock.now
    run = classifier.classify_detailed("texto", None)

    assert responses == []  # foram mesmo duas tentativas
    # 250 (recusada) + 600 (espera pedida pela API) + 250 (a que deu certo)
    assert (clock.now - start) * 1000 == pytest.approx(1100)
    assert run.metrics.latency_ms == pytest.approx(250)


def test_failed_call_does_not_reuse_the_previous_metrics() -> None:
    recorder = CallRecorder()
    recorder.on_request(REQUEST)
    recorder.on_response(httpx2.Response(200, json=api_message(), request=REQUEST))
    assert recorder.last is not None
    with pytest.raises(ValidationError) as original:
        Classification.model_validate({})
    client = cast(Anthropic, SimpleNamespace(messages=FakeMessages(error=original.value)))

    with pytest.raises(UnusableResponseError) as info:
        ClaudeClassifier(client, model="m", recorder=recorder).classify("texto", None)

    assert info.value.metrics is None


def test_parallel_calls_do_not_mix_metrics(
    monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    # A segunda chamada começa e termina inteira enquanto a primeira espera a resposta.
    # Com uma anotação única para todas as threads, o início da primeira seria trocado.
    first_started, second_done = threading.Event(), threading.Event()

    def handler(request: httpx2.Request) -> httpx2.Response:
        is_first = b"primeira" in request.content
        if is_first:
            first_started.set()
            assert second_done.wait(timeout=10)
        clock.sleep(0.2)
        usage = {"input_tokens": 111 if is_first else 222, "output_tokens": 1}
        return httpx2.Response(200, json=api_message(usage=usage))

    classifier = sdk_classifier(monkeypatch, handler)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(classifier.classify_detailed, "primeira", None)
        try:
            assert first_started.wait(timeout=10)
            clock.sleep(0.3)
            second = classifier.classify_detailed("segunda", None)
        finally:
            second_done.set()
        first_run = first.result(timeout=10)

    assert (first_run.metrics.input_tokens, second.metrics.input_tokens) == (111, 222)
    assert second.metrics.latency_ms == pytest.approx(200)
    # Do início da primeira: 300 de espera + 200 da segunda + 200 dela mesma.
    assert first_run.metrics.latency_ms == pytest.approx(700)
    assert classifier._recorder.last == second.metrics  # a primeira não tocou nesta thread
