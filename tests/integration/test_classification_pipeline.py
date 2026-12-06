"""Pipeline da classificação com Postgres de verdade e o classificador falso (sem rede).

O TestClient roda as tarefas do BackgroundTasks antes de devolver a resposta do POST,
então o GET logo em seguida já enxerga o resultado da classificação.
"""

import logging
import uuid
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.api.messages import get_classifier
from app.classification import Classification, ClassificationError, FailureKind
from app.models import Category, Message, MessageStatus, Priority
from app.services.classification import classify_message
from tests.fakes import FakeClassifier

pytestmark = pytest.mark.usefixtures("db")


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


def test_classifier_error_keeps_received_with_attempt_and_cause(
    client: TestClient, fake_classifier: FakeClassifier
) -> None:
    fake_classifier.error = ClassificationError(
        "tempo limite esgotado ao chamar a IA", kind=FailureKind.TRANSIENT
    )
    message_id = post_message(client)

    detail = client.get(f"/messages/{message_id}").json()

    assert detail["status"] == "received"  # a etapa 4 decide o próximo status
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
    assert detail["status"] == "received"
    assert detail["attempts"] == 1
    assert detail["last_error"] == "chave da API não configurada"


# --- Direto no serviço ----------------------------------------------------------------


@pytest.fixture
def session_factory(db: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=db, expire_on_commit=False)


def saved_message(session_factory: sessionmaker[Session], **fields: Any) -> uuid.UUID:
    with session_factory() as session:
        message = Message(
            customer_name="Ana Souza",
            customer_email="ana@example.com",
            content="Fui cobrada duas vezes.",
            **fields,
        )
        session.add(message)
        session.commit()
        return message.id


class ExplodingClassifier(FakeClassifier):
    """Erro que ninguém previu, com o texto do cliente na mensagem da exceção."""

    def classify(self, content: str, first_name: str | None) -> Classification:
        raise RuntimeError(f"falhou ao processar: {content}")


def test_unexpected_error_is_recorded_without_customer_text(
    session_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    message_id = saved_message(session_factory)

    with caplog.at_level(logging.ERROR):
        classify_message(session_factory, ExplodingClassifier(), message_id)

    with session_factory() as session:
        message = session.get(Message, message_id)
        assert message is not None
        assert message.status is MessageStatus.RECEIVED
        assert message.attempts == 1
        assert message.last_error == "erro inesperado na classificação (RuntimeError)"
    assert "erro inesperado ao classificar (RuntimeError)" in caplog.text
    assert "Traceback" in caplog.text  # onde o erro aconteceu continua no log...
    assert "Fui cobrada" not in caplog.text  # ...mas o texto do cliente, não (LGPD)


def test_save_failure_is_recorded_and_never_escapes(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    message_id = saved_message(session_factory)

    # Como um erro do SQLAlchemy, que mostra os parâmetros gravados. O texto vem de uma
    # variável: o traceback mostra a linha de código do raise, e ela não pode ter o dado.
    subject = "Fui cobrada duas vezes"

    def failing_save(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(f"UPDATE messages SET subject={subject!r}")

    monkeypatch.setattr(repository, "save_classification", failing_save)

    classify_message(session_factory, FakeClassifier(), message_id)

    with session_factory() as session:
        message = session.get(Message, message_id)
        assert message is not None
        assert message.status is MessageStatus.RECEIVED
        assert message.attempts == 1
        assert message.last_error == "erro ao gravar a classificação (RuntimeError)"
    assert "Fui cobrada" not in caplog.text


def test_failures_accumulate_and_success_clears_last_error(
    session_factory: sessionmaker[Session],
) -> None:
    message_id = saved_message(session_factory)
    failing = FakeClassifier(
        error=ClassificationError("falha de conexão com a IA", kind=FailureKind.TRANSIENT)
    )

    classify_message(session_factory, failing, message_id)
    classify_message(session_factory, failing, message_id)
    classify_message(session_factory, FakeClassifier(), message_id)

    with session_factory() as session:
        message = session.get(Message, message_id)
        assert message is not None
        assert message.status is MessageStatus.CLASSIFIED
        assert message.attempts == 2  # conta só as tentativas que falharam
        assert message.last_error is None


def test_already_classified_message_is_not_sent_again(
    session_factory: sessionmaker[Session],
) -> None:
    message_id = saved_message(session_factory, status=MessageStatus.CLASSIFIED)
    classifier = FakeClassifier()

    classify_message(session_factory, classifier, message_id)

    assert classifier.calls == []


def test_missing_message_only_logs(
    session_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    classifier = FakeClassifier()

    classify_message(session_factory, classifier, uuid.uuid4())

    assert classifier.calls == []
    assert "mensagem não encontrada" in caplog.text


def test_database_failure_never_escapes(caplog: pytest.LogCaptureFixture) -> None:
    def broken_factory() -> Session:
        raise ConnectionError("banco fora do ar")

    # Não lança: no BackgroundTasks, uma exceção deixaria a mensagem parada sem registro.
    classify_message(broken_factory, FakeClassifier(), uuid.uuid4())  # type: ignore[arg-type]

    assert "não foi possível classificar nem registrar a falha" in caplog.text
