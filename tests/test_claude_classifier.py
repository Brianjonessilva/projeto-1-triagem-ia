"""Testes do classificador real SEM rede: um cliente dublê registra o pedido e responde."""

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
    RateLimitError,
)
from pydantic import SecretStr, ValidationError

from app.classification import (
    CLOSE_TAG,
    OPEN_TAG,
    PROMPT_VERSION,
    Classification,
    ClassificationError,
    UnavailableClassifier,
    load_prompt,
)
from app.claude_classifier import (
    EFFORT,
    MAX_API_MESSAGE_CHARS,
    MAX_RETRIES,
    MAX_TOKENS,
    ClaudeClassifier,
    build_classifier,
    build_claude_classifier,
    describe_api_status_error,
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
    data: dict[str, object] = {"stop_reason": "end_turn", "parsed_output": default_classification()}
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
    assert "Ana Souza" not in str(info.value)
    # `from None`: o erro original (com o texto) não fica encadeado no traceback.
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


# --- Erros do SDK ---------------------------------------------------------------------


def status_error(cls: type[APIStatusError], status: int) -> APIStatusError:
    return cls("erro", response=httpx2.Response(status, request=REQUEST), body=None)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (APITimeoutError(request=REQUEST), "tempo limite esgotado ao chamar a IA"),
        (APIConnectionError(request=REQUEST), "falha de conexão com a IA"),
        (status_error(RateLimitError, 429), "limite de uso da IA atingido (429)"),
        (status_error(AuthenticationError, 401), "chave da API recusada (401)"),
        (status_error(APIStatusError, 500), "erro da API da IA (500)"),
    ],
)
def test_sdk_errors_become_classification_error(error: Exception, expected: str) -> None:
    with pytest.raises(ClassificationError) as info:
        make_classifier(FakeMessages(error=error)).classify("texto", None)
    assert str(info.value) == expected
    assert info.value.__cause__ is error  # a causa fica guardada para o log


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
    with pytest.raises(ClassificationError, match="chave da API não configurada"):
        build_claude_classifier(settings)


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
