"""Pipeline da classificação pela API, com Postgres de verdade e o classificador falso.

A trava e as transições de status, chamando o serviço direto, ficam em
test_classification_states.py.

O TestClient roda as tarefas do BackgroundTasks antes de devolver a resposta do POST,
então o GET logo em seguida já enxerga o resultado da classificação.
"""

import uuid
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.messages import get_classifier
from app.classification import Classification, ClassificationError, FailureKind
from app.models import Category, Message, Priority
from tests.fakes import FakeClassifier

# "logged_in": listar, ver e encaminhar exigem login desde a etapa 6 (T3).
pytestmark = pytest.mark.usefixtures("db", "logged_in")


def post_message(client: TestClient, **overrides: Any) -> str:
    body = {
        "customer_name": "Ana Souza",
        "customer_email": "ana@example.com",
        "content": "Fui cobrada duas vezes.",
        **overrides,
    }
    response = client.post("/messages", json=body)
    assert response.status_code == 201, response.text
    # O POST responde antes da classificação: o cliente sempre recebe "received".
    assert response.json()["status"] == "received"
    message_id: str = response.json()["id"]
    return message_id


def stored(session: Session, message_id: str) -> Message:
    message = session.get(Message, uuid.UUID(message_id))
    assert message is not None
    return message


# --- Pela API -------------------------------------------------------------------------


def test_post_then_get_shows_classified_with_department(client: TestClient) -> None:
    # Critério de aceite da sprint: POST → GET mostra a mensagem classificada e encaminhada.
    message_id = post_message(client)

    detail = client.get(f"/messages/{message_id}").json()

    assert detail["status"] == "classified"
    assert detail["category"] == "billing"
    assert detail["priority"] == "high"
    assert detail["department"] == "finance"  # regra do código, não da IA
    assert detail["model"] == "fake-model"  # quem classificou, visível no GET
    assert detail["prompt_version"] == "v-test"
    assert detail["subject"] == "Cobrança em duplicidade"
    assert detail["suggested_reply"] == "Olá! Vamos verificar a sua fatura."
    assert detail["attempts"] == 0
    assert detail["last_error"] is None


@pytest.mark.parametrize(
    ("category", "department"),
    [(Category.OTHER, "manual_triage"), (Category.CANCELLATION, "retention")],
)
def test_department_follows_the_category(
    client: TestClient, fake_classifier: FakeClassifier, category: Category, department: str
) -> None:
    fake_classifier.result = Classification(
        category=category, priority=Priority.LOW, subject="Assunto", suggested_reply="Olá!"
    )
    message_id = post_message(client)

    assert client.get(f"/messages/{message_id}").json()["department"] == department


def test_records_who_classified(client: TestClient, db_session: Session) -> None:
    message_id = post_message(client)

    message = stored(db_session, message_id)
    assert message.model == "fake-model"
    assert message.prompt_version == "v-test"


def test_only_content_and_first_name_reach_the_classifier(
    client: TestClient, fake_classifier: FakeClassifier
) -> None:
    # LGPD: e-mail e sobrenome nunca chegam à IA.
    post_message(client, customer_name="Ana Maria Souza", content="Fui cobrada duas vezes.")

    assert fake_classifier.calls == [("Fui cobrada duas vezes.", "Ana")]


def test_transient_error_goes_to_retry_pending_with_attempt_and_cause(
    client: TestClient, fake_classifier: FakeClassifier
) -> None:
    fake_classifier.error = ClassificationError(
        "tempo limite esgotado ao chamar a IA", kind=FailureKind.TRANSIENT
    )
    message_id = post_message(client)

    detail = client.get(f"/messages/{message_id}").json()

    assert detail["status"] == "retry_pending"  # o reprocessamento tenta de novo
    assert detail["attempts"] == 1
    assert detail["last_error"] == "tempo limite esgotado ao chamar a IA"
    assert detail["category"] is None
    assert detail["department"] is None


def test_without_api_key_post_still_saves_and_failure_is_recorded(
    client: TestClient,
) -> None:
    # Sem o classificador falso: entra o da aplicação, montado sem ANTHROPIC_API_KEY.
    app = cast(FastAPI, client.app)
    app.dependency_overrides.pop(get_classifier)

    message_id = post_message(client)  # 201, mesmo sem chave

    detail = client.get(f"/messages/{message_id}").json()
    # Erro de configuração: espera a chave ser arrumada, sem gastar tentativas da mensagem.
    assert detail["status"] == "retry_pending"
    assert detail["attempts"] == 0
    assert detail["last_error"] == "chave da API não configurada"
