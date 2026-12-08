"""Reprocessamento (T4) com o Postgres de verdade e classificadores falsos (sem rede).

Inclui o cenário do vídeo: a IA cai, as mensagens ficam guardadas e são classificadas
quando ela volta.
"""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, update
from sqlalchemy.orm import Session, sessionmaker

from app.classification import ClassificationError, FailureKind
from app.config import Settings
from app.models import Message, MessageStatus
from app.services.reprocess import ReprocessSummary, reprocess_pending
from tests.fakes import FakeClassifier
from tests.integration.conftest import load_message, save_message

CONFIG_ERROR = ClassificationError("chave recusada pela IA", kind=FailureKind.CONFIG)
TRANSIENT_ERROR = ClassificationError("IA fora do ar", kind=FailureKind.TRANSIENT)


def retry_pending_message(
    session_factory: sessionmaker[Session], index: int, **fields: Any
) -> uuid.UUID:
    """Mensagem `retry_pending` com conteúdo único e `created_at` crescente com o índice."""
    return save_message(
        session_factory,
        status=MessageStatus.RETRY_PENDING,
        content=f"mensagem {index}",
        created_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
        **fields,
    )


def status_of(session_factory: sessionmaker[Session], message_id: uuid.UUID) -> MessageStatus:
    return load_message(session_factory, message_id).status


# --- Aceite: o cenário do vídeo ----------------------------------------------------------


def test_video_scenario_ai_down_then_back(
    client: TestClient,
    fake_classifier: FakeClassifier,
    session_factory: sessionmaker[Session],
    test_settings: Settings,
) -> None:
    fake_classifier.error = TRANSIENT_ERROR
    ids = []
    for index in range(5):
        response = client.post(
            "/messages",
            json={
                "customer_name": "Ana Souza",
                "customer_email": "ana@example.com",
                "content": f"Fui cobrada duas vezes ({index}).",
            },
        )
        assert response.status_code == 201
        ids.append(uuid.UUID(response.json()["id"]))
    for message_id in ids:
        message = load_message(session_factory, message_id)
        assert message.status is MessageStatus.RETRY_PENDING
        assert message.attempts == 1

    # A IA "volta".
    fake_classifier.error = None
    fake_classifier.calls.clear()
    summary = reprocess_pending(session_factory, fake_classifier, test_settings)

    assert len(fake_classifier.calls) == 5
    assert summary == ReprocessSummary(processed=5, classified=5)
    for message_id in ids:
        message = load_message(session_factory, message_id)
        assert message.status is MessageStatus.CLASSIFIED
        assert message.department is not None
        assert message.attempts == 1  # a classificação não soma tentativa
        assert message.last_error is None  # o sucesso limpa a falha anterior


# --- Quem entra no reprocessamento --------------------------------------------------------


def age(
    session_factory: sessionmaker[Session], message_id: uuid.UUID, **columns: timedelta
) -> None:
    """Envelhece colunas de data da mensagem (updated_at, processing_started_at)."""
    with session_factory() as session:
        session.execute(
            update(Message)
            .where(Message.id == message_id)
            .values({name: func.now() - delta for name, delta in columns.items()})
        )
        session.commit()


def test_old_received_is_reprocessed_and_recent_is_not(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    old = save_message(session_factory, content="antiga")
    recent = save_message(session_factory, content="recente")
    age(session_factory, old, updated_at=timedelta(minutes=11))  # o limite do teste é 10
    classifier = FakeClassifier()

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert summary.classified == 1
    assert [content for content, _ in classifier.calls] == ["antiga"]
    assert status_of(session_factory, old) is MessageStatus.CLASSIFIED
    assert status_of(session_factory, recent) is MessageStatus.RECEIVED


def test_expired_processing_is_resumed_and_valid_lease_is_not(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    expired = save_message(session_factory, status=MessageStatus.PROCESSING, content="vencida")
    valid = save_message(session_factory, status=MessageStatus.PROCESSING, content="valida")
    age(session_factory, expired, processing_started_at=timedelta(minutes=11))
    age(session_factory, valid, processing_started_at=timedelta(minutes=1))
    classifier = FakeClassifier()

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert summary.classified == 1
    assert [content for content, _ in classifier.calls] == ["vencida"]
    assert load_message(session_factory, expired).attempts == 1  # a execução interrompida conta
    assert status_of(session_factory, valid) is MessageStatus.PROCESSING


def test_limit_is_respected_and_order_is_oldest_first(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    # Criadas fora de ordem: a ordem de criação (não a de inserção) é que manda.
    ids = {index: retry_pending_message(session_factory, index) for index in (3, 1, 4, 2, 0)}
    classifier = FakeClassifier()

    summary = reprocess_pending(session_factory, classifier, test_settings, limit=3)

    assert summary.processed == 3
    assert [content for content, _ in classifier.calls] == [
        "mensagem 0",
        "mensagem 1",
        "mensagem 2",
    ]
    assert status_of(session_factory, ids[3]) is MessageStatus.RETRY_PENDING
    assert status_of(session_factory, ids[4]) is MessageStatus.RETRY_PENDING


# --- Erro de configuração e mensagem envenenada -------------------------------------------


def test_stops_at_second_config_error_and_leaves_the_rest_untouched(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    ids = [retry_pending_message(session_factory, index, attempts=1) for index in range(5)]
    classifier = FakeClassifier(error=CONFIG_ERROR)

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert summary.stopped_by_config is True
    assert summary.processed == 2
    assert len(classifier.calls) == 2  # a IA não foi chamada para as outras três
    for message_id in ids:
        message = load_message(session_factory, message_id)
        assert message.status is MessageStatus.RETRY_PENDING
        assert message.attempts == 1  # erro de configuração não soma tentativa
    for message_id in ids[:2]:
        assert load_message(session_factory, message_id).last_error == "chave recusada pela IA"
    for message_id in ids[2:]:
        assert load_message(session_factory, message_id).last_error is None


def test_poisoned_message_goes_to_review_and_the_batch_continues(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    poisoned = retry_pending_message(session_factory, 0)
    good = [retry_pending_message(session_factory, index) for index in (1, 2, 3)]
    classifier = FakeClassifier(error_by_content={"mensagem 0": CONFIG_ERROR})

    summary = reprocess_pending(session_factory, classifier, test_settings)

    message = load_message(session_factory, poisoned)
    assert message.status is MessageStatus.NEEDS_REVIEW
    assert message.attempts == 0  # não soma tentativa
    assert message.last_error == (
        "erro de configuração só nesta mensagem; outra foi classificada em seguida: "
        "chave recusada pela IA"
    )
    for message_id in good:
        assert status_of(session_factory, message_id) is MessageStatus.CLASSIFIED
    assert summary == ReprocessSummary(processed=4, classified=3, needs_review=1)


def test_suspect_without_a_verdict_stays_in_retry_pending(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    # A é suspeita; a próxima falha de forma transitória (não decide); o lote acaba.
    first = retry_pending_message(session_factory, 0)
    second = retry_pending_message(session_factory, 1)
    classifier = FakeClassifier(
        error_by_content={"mensagem 0": CONFIG_ERROR, "mensagem 1": TRANSIENT_ERROR}
    )

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert status_of(session_factory, first) is MessageStatus.RETRY_PENDING
    assert status_of(session_factory, second) is MessageStatus.RETRY_PENDING
    assert summary.stopped_by_config is False
    assert summary == ReprocessSummary(processed=2, retry_pending=2, unresolved_suspect=True)


def test_suspect_waits_for_the_next_decisive_result(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    # A (config) -> B (transitória, não decide) -> C (classificada): A vai para revisão.
    suspect = retry_pending_message(session_factory, 0)
    transient = retry_pending_message(session_factory, 1)
    good = retry_pending_message(session_factory, 2)
    classifier = FakeClassifier(
        error_by_content={"mensagem 0": CONFIG_ERROR, "mensagem 1": TRANSIENT_ERROR}
    )

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert status_of(session_factory, suspect) is MessageStatus.NEEDS_REVIEW
    assert status_of(session_factory, transient) is MessageStatus.RETRY_PENDING
    assert status_of(session_factory, good) is MessageStatus.CLASSIFIED
    assert summary == ReprocessSummary(processed=3, classified=1, retry_pending=1, needs_review=1)


def test_config_classified_config_config_reviews_first_and_stops_at_fourth(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    ids = [retry_pending_message(session_factory, index) for index in range(5)]
    classifier = FakeClassifier(
        error_by_content={
            "mensagem 0": CONFIG_ERROR,
            "mensagem 2": CONFIG_ERROR,
            "mensagem 3": CONFIG_ERROR,
        }
    )

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert summary.stopped_by_config is True
    assert summary.processed == 4
    assert len(classifier.calls) == 4  # a quinta não foi tocada
    assert status_of(session_factory, ids[0]) is MessageStatus.NEEDS_REVIEW
    assert status_of(session_factory, ids[1]) is MessageStatus.CLASSIFIED
    assert status_of(session_factory, ids[2]) is MessageStatus.RETRY_PENDING
    assert status_of(session_factory, ids[3]) is MessageStatus.RETRY_PENDING
    assert status_of(session_factory, ids[4]) is MessageStatus.RETRY_PENDING
    assert summary.unresolved_suspect is False


def test_poisoned_message_at_the_end_of_the_batch_goes_to_review(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    good = [retry_pending_message(session_factory, index) for index in (0, 1)]
    poisoned = retry_pending_message(session_factory, 2)
    classifier = FakeClassifier(error_by_content={"mensagem 2": CONFIG_ERROR})

    summary = reprocess_pending(session_factory, classifier, test_settings)

    message = load_message(session_factory, poisoned)
    assert message.status is MessageStatus.NEEDS_REVIEW
    assert message.attempts == 0
    assert message.last_error is not None
    assert "outra foi classificada neste lote" in message.last_error
    assert "chave recusada pela IA" in message.last_error
    assert all(status_of(session_factory, i) is MessageStatus.CLASSIFIED for i in good)
    assert summary == ReprocessSummary(processed=3, classified=2, needs_review=1)


def test_lone_poisoned_message_with_recent_classification_goes_to_review(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    # Caso comum: as novas são classificadas pelo POST, então só a suspeita está na fila.
    save_message(session_factory, status=MessageStatus.CLASSIFIED, content="feita pelo POST")
    poisoned = retry_pending_message(session_factory, 0)
    classifier = FakeClassifier(error=CONFIG_ERROR)

    summary = reprocess_pending(session_factory, classifier, test_settings)

    message = load_message(session_factory, poisoned)
    assert message.status is MessageStatus.NEEDS_REVIEW
    assert message.last_error is not None
    assert "o sistema classificou outra mensagem recentemente" in message.last_error
    assert summary == ReprocessSummary(processed=1, needs_review=1)


def test_real_classification_counts_as_recent_proof(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    # Confere que o updated_at muda na classificação de verdade (onupdate do Core).
    old = save_message(session_factory, content="antiga")
    age(session_factory, old, updated_at=timedelta(hours=2))
    from app.services.classification import ClassificationPolicy, classify_message

    classify_message(
        session_factory,
        FakeClassifier(),
        old,
        ClassificationPolicy.from_settings(test_settings),
    )
    poisoned = retry_pending_message(session_factory, 0)

    summary = reprocess_pending(session_factory, FakeClassifier(error=CONFIG_ERROR), test_settings)

    assert status_of(session_factory, poisoned) is MessageStatus.NEEDS_REVIEW
    assert summary.unresolved_suspect is False


@pytest.mark.parametrize("old_classification", [False, True])
def test_lone_poisoned_message_without_recent_proof_stays_in_retry_pending(
    session_factory: sessionmaker[Session], test_settings: Settings, old_classification: bool
) -> None:
    if old_classification:
        old = save_message(session_factory, status=MessageStatus.CLASSIFIED, content="velha")
        age(session_factory, old, updated_at=timedelta(minutes=11))  # limite do teste: 10
    poisoned = retry_pending_message(session_factory, 0)

    summary = reprocess_pending(session_factory, FakeClassifier(error=CONFIG_ERROR), test_settings)

    assert status_of(session_factory, poisoned) is MessageStatus.RETRY_PENDING
    assert summary == ReprocessSummary(processed=1, retry_pending=1, unresolved_suspect=True)


def test_suspect_that_changed_meanwhile_is_not_overwritten(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    # O UPDATE da suspeita é condicional (status = retry_pending): se uma pessoa a
    # encaminhou no meio do lote, o status dela não é atropelado.
    suspect = retry_pending_message(session_factory, 0)
    retry_pending_message(session_factory, 1)

    class RoutingWhileRunning(FakeClassifier):
        def classify(self, content: str, first_name: str | None) -> Any:
            if content == "mensagem 1":
                with session_factory() as session:
                    session.execute(
                        update(Message)
                        .where(Message.id == suspect)
                        .values(status=MessageStatus.ROUTED)
                    )
                    session.commit()
            return super().classify(content, first_name)

    classifier = RoutingWhileRunning(error_by_content={"mensagem 0": CONFIG_ERROR})

    summary = reprocess_pending(session_factory, classifier, test_settings)

    assert status_of(session_factory, suspect) is MessageStatus.ROUTED
    # Continua contada em retry_pending: o resumo conta o que esta execução fez.
    assert summary == ReprocessSummary(processed=2, classified=1, retry_pending=1)


# --- Concorrência -------------------------------------------------------------------------


def test_two_concurrent_runs_call_the_ai_exactly_once_per_message(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    ids = [retry_pending_message(session_factory, index) for index in range(10)]
    classifier = FakeClassifier(delay=0.02)  # força a disputa pelas mesmas mensagens
    barrier = threading.Barrier(2, timeout=10)
    summaries: list[ReprocessSummary] = []

    def run() -> None:
        barrier.wait()
        summaries.append(reprocess_pending(session_factory, classifier, test_settings))

    threads = [threading.Thread(target=run, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads), "thread presa"

    assert len(classifier.calls) == 10
    assert all(status_of(session_factory, i) is MessageStatus.CLASSIFIED for i in ids)
    assert sum(summary.classified for summary in summaries) == 10
    # Disputa real: as duas classificaram algo, ou uma delas viu mensagens já reservadas.
    assert (
        all(summary.classified >= 1 for summary in summaries)
        or sum(summary.skipped for summary in summaries) > 0
    )


# --- Comando ------------------------------------------------------------------------------


@pytest.mark.parametrize(("stopped", "exit_code"), [(False, 0), (True, 1)])
def test_command_exit_code_and_output(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    test_settings: Settings,
    stopped: bool,
    exit_code: int,
) -> None:
    from app import reprocess

    summary = ReprocessSummary(
        processed=3, classified=2, retry_pending=1, stopped_by_config=stopped
    )
    monkeypatch.setattr(reprocess, "reprocess_pending", lambda *args, **kwargs: summary)
    monkeypatch.setattr(reprocess, "build_classifier", lambda settings: FakeClassifier())

    assert reprocess.main(test_settings) == exit_code

    output = capsys.readouterr().out
    assert "Processadas:    3" in output
    assert "Classificadas:  2" in output
    assert ("erro de configuração" in output) is stopped


def test_command_unresolved_suspect_warns_but_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], test_settings: Settings
) -> None:
    from app import reprocess

    summary = ReprocessSummary(processed=1, retry_pending=1, unresolved_suspect=True)
    monkeypatch.setattr(reprocess, "reprocess_pending", lambda *args, **kwargs: summary)
    monkeypatch.setattr(reprocess, "build_classifier", lambda settings: FakeClassifier())

    assert reprocess.main(test_settings) == 0
    assert "confira a chave e os créditos" in capsys.readouterr().out


def test_command_unexpected_failure_exits_2_without_leaking_the_error_message(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    test_settings: Settings,
) -> None:
    from sqlalchemy.exc import OperationalError

    from app import reprocess

    # Montado em tempo de execução: o traceback do log mostra linhas do código, e o literal
    # inteiro apareceria nelas.
    secret = "senha" + "-secreta-no-dsn"

    def database_down(*args: Any, **kwargs: Any) -> ReprocessSummary:
        raise OperationalError("SELECT 1", {}, Exception(secret))

    monkeypatch.setattr(reprocess, "reprocess_pending", database_down)
    monkeypatch.setattr(reprocess, "build_classifier", lambda settings: FakeClassifier())

    assert reprocess.main(test_settings) == 2

    out = capsys.readouterr().out
    assert "Falha inesperada" in out and "OperationalError" in out
    assert secret not in out
    assert secret not in caplog.text
