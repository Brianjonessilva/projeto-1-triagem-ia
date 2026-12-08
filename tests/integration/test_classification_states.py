"""Trava e transições de status do pipeline, chamando o serviço direto (Postgres de verdade).

Sem rede: os classificadores aqui são falsos. Os testes de trava usam threads de verdade,
cada uma com a própria sessão, como dois processos disputando a mesma mensagem.
"""

import logging
import queue
import threading
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, update
from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.classification import Classification, ClassificationError, FailureKind
from app.models import Category, Message, MessageStatus, Priority
from app.services.classification import ClassificationPolicy, Outcome, classify_message
from tests.fakes import FakeClassifier
from tests.integration.conftest import load_message, save_message

POLICY = ClassificationPolicy(max_failures=3, lease=timedelta(minutes=10))


def failing(kind: FailureKind, message: str = "falha de teste") -> FakeClassifier:
    return FakeClassifier(error=ClassificationError(message, kind=kind))


def classification(category: Category) -> Classification:
    return Classification(
        category=category, priority=Priority.LOW, subject="Assunto", suggested_reply="Olá!"
    )


# --- Transições -----------------------------------------------------------------------


def test_success_classifies_and_releases_the_lock(session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)

    outcome = classify_message(session_factory, FakeClassifier(), message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.CLASSIFIED
    assert message.status is MessageStatus.CLASSIFIED
    assert message.department is not None
    assert message.processing_started_at is None
    assert message.attempts == 0


def test_transient_failure_goes_to_retry_pending(session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)

    outcome = classify_message(
        session_factory,
        failing(FailureKind.TRANSIENT, "falha de conexão com a IA"),
        message_id,
        POLICY,
    )

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.RETRY_PENDING
    assert message.status is MessageStatus.RETRY_PENDING
    assert message.attempts == 1
    assert message.last_error == "falha de conexão com a IA"
    assert message.processing_started_at is None


def test_transient_failures_reach_the_configurable_limit(
    session_factory: sessionmaker[Session],
) -> None:
    policy = ClassificationPolicy(max_failures=2, lease=timedelta(minutes=10))
    message_id = save_message(session_factory)
    classifier = failing(FailureKind.TRANSIENT)

    first = classify_message(session_factory, classifier, message_id, policy)
    second = classify_message(session_factory, classifier, message_id, policy)

    message = load_message(session_factory, message_id)
    assert (first, second) == (Outcome.RETRY_PENDING, Outcome.NEEDS_REVIEW)
    assert message.status is MessageStatus.NEEDS_REVIEW
    assert message.attempts == 2


def test_invalid_answer_goes_straight_to_needs_review(
    session_factory: sessionmaker[Session],
) -> None:
    message_id = save_message(session_factory)

    outcome = classify_message(
        session_factory,
        failing(FailureKind.INVALID, "a IA recusou classificar a mensagem"),
        message_id,
        POLICY,
    )

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.NEEDS_REVIEW
    assert message.status is MessageStatus.NEEDS_REVIEW
    assert message.attempts == 1  # longe do limite (3): foi direto
    assert message.last_error == "a IA recusou classificar a mensagem"


def test_config_error_waits_in_retry_pending_without_counting(
    session_factory: sessionmaker[Session],
) -> None:
    message_id = save_message(session_factory, status=MessageStatus.RETRY_PENDING, attempts=1)

    outcome = classify_message(
        session_factory,
        failing(FailureKind.CONFIG, "chave da API recusada (401)"),
        message_id,
        POLICY,
    )

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.CONFIG_ERROR
    assert message.status is MessageStatus.RETRY_PENDING
    assert message.attempts == 1  # a falha anterior continua; esta não conta
    assert message.last_error == "chave da API recusada (401)"


def test_retry_pending_then_success_clears_the_error(
    session_factory: sessionmaker[Session],
) -> None:
    message_id = save_message(
        session_factory, status=MessageStatus.RETRY_PENDING, attempts=2, last_error="falha antiga"
    )

    outcome = classify_message(session_factory, FakeClassifier(), message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.CLASSIFIED
    assert message.attempts == 2  # conta só as falhas
    assert message.last_error is None


class ExplodingClassifier(FakeClassifier):
    """Erro que ninguém previu, com o texto do cliente na mensagem da exceção."""

    def classify(self, content: str, first_name: str | None) -> Classification:
        raise RuntimeError(f"falhou ao processar: {content}")


def test_unexpected_error_counts_as_transient_without_customer_text(
    session_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    message_id = save_message(session_factory)

    with caplog.at_level(logging.ERROR):
        outcome = classify_message(session_factory, ExplodingClassifier(), message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.RETRY_PENDING
    assert message.attempts == 1
    assert message.last_error == "erro inesperado na classificação (RuntimeError)"
    assert "erro inesperado ao classificar (RuntimeError)" in caplog.text
    assert "Traceback" in caplog.text  # onde o erro aconteceu continua no log...
    assert "Fui cobrada" not in caplog.text  # ...mas o texto do cliente, não (LGPD)


def test_save_failure_is_recorded_without_customer_text(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    message_id = save_message(session_factory)
    # Como um erro do SQLAlchemy, que mostra os parâmetros gravados. O texto vem de uma
    # variável: o traceback mostra a linha de código do raise, e ela não pode ter o dado.
    subject = "Fui cobrada duas vezes"

    def failing_save(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError(f"UPDATE messages SET subject={subject!r}")

    monkeypatch.setattr(repository, "save_classification", failing_save)

    outcome = classify_message(session_factory, FakeClassifier(), message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.RETRY_PENDING
    assert message.attempts == 1
    assert message.last_error == "erro ao gravar a classificação (RuntimeError)"
    assert message.processing_started_at is None  # não fica preso em processing
    assert "Fui cobrada" not in caplog.text


@pytest.mark.parametrize(
    "status",
    [
        MessageStatus.CLASSIFIED,
        MessageStatus.NEEDS_REVIEW,
        MessageStatus.ROUTED,
    ],
)
def test_finished_messages_are_not_sent_to_the_ai(
    session_factory: sessionmaker[Session], status: MessageStatus
) -> None:
    message_id = save_message(session_factory, status=status)
    classifier = FakeClassifier()

    outcome = classify_message(session_factory, classifier, message_id, POLICY)

    assert outcome is Outcome.SKIPPED
    assert classifier.calls == []
    assert load_message(session_factory, message_id).status is status


def test_missing_message_is_skipped(session_factory: sessionmaker[Session]) -> None:
    classifier = FakeClassifier()

    assert classify_message(session_factory, classifier, uuid.uuid4(), POLICY) is Outcome.SKIPPED
    assert classifier.calls == []


def test_database_failure_never_escapes(caplog: pytest.LogCaptureFixture) -> None:
    def broken_factory() -> Session:
        raise ConnectionError("banco fora do ar")

    # Não lança: no BackgroundTasks, uma exceção deixaria a mensagem parada sem registro.
    outcome = classify_message(broken_factory, FakeClassifier(), uuid.uuid4(), POLICY)  # type: ignore[arg-type]

    assert outcome is Outcome.ERROR
    assert "não foi possível classificar nem registrar a falha" in caplog.text


# --- Trava: a mesma mensagem nunca é processada duas vezes ----------------------------


class BlockingClassifier(FakeClassifier):
    """Fica "pensando" até o teste liberar: simula a chamada longa à IA (até 45 s ou mais)."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def classify(self, content: str, first_name: str | None) -> Classification:
        self.calls.append((content, first_name))
        self.entered.set()
        if not self.release.wait(timeout=10):
            # Erro do próprio teste (não da aplicação): o pipeline vai registrá-lo como falha
            # inesperada, e o resultado esperado pelo teste não bate.
            raise TimeoutError("o teste não liberou o classificador")
        return self.result


def start_threads(count: int, target: Callable[[], None]) -> list[threading.Thread]:
    # daemon: uma thread presa não segura o fim do pytest.
    threads = [threading.Thread(target=target, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    return threads


def join_all(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads), "thread presa"


def test_concurrent_runs_call_the_ai_only_once(session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)
    classifier = BlockingClassifier()
    workers = 5
    barrier = threading.Barrier(workers, timeout=10)
    outcomes: queue.Queue[Outcome] = queue.Queue()

    def run() -> None:
        barrier.wait()  # todos tentam reservar ao mesmo tempo
        outcomes.put(classify_message(session_factory, classifier, message_id, POLICY))

    threads = start_threads(workers, run)
    try:
        # Enquanto o vencedor está "na IA", os outros já desistiram sem chamar a IA.
        assert classifier.entered.wait(timeout=10)
        losers = [outcomes.get(timeout=10) for _ in range(workers - 1)]
    finally:
        classifier.release.set()  # nunca deixa o vencedor preso, mesmo se um assert falhar
    winner = outcomes.get(timeout=10)
    join_all(threads)

    assert losers == [Outcome.SKIPPED] * (workers - 1)
    assert winner is Outcome.CLASSIFIED
    assert len(classifier.calls) == 1
    assert load_message(session_factory, message_id).status is MessageStatus.CLASSIFIED


def test_lock_is_visible_to_others_while_the_ai_is_working(
    session_factory: sessionmaker[Session],
) -> None:
    # A reserva tem commit ANTES da chamada à IA: outro processo já a enxerga.
    message_id = save_message(session_factory)
    classifier = BlockingClassifier()

    def run() -> None:
        classify_message(session_factory, classifier, message_id, POLICY)

    threads = start_threads(1, run)
    try:
        assert classifier.entered.wait(timeout=10)
        message = load_message(session_factory, message_id)
        assert message.status is MessageStatus.PROCESSING
        assert message.processing_started_at is not None
    finally:
        classifier.release.set()
    join_all(threads)


def expire_lock(
    session_factory: sessionmaker[Session],
    message_id: uuid.UUID,
    age: timedelta = timedelta(minutes=11),
) -> None:
    """Faz a reserva parecer antiga (padrão: 11 minutos; o prazo do teste é de 10)."""
    with session_factory() as session:
        session.execute(
            update(Message)
            .where(Message.id == message_id)
            .values(processing_started_at=func.now() - age)
        )
        session.commit()


def test_expired_lock_is_taken_over_and_counts_as_a_failure(
    session_factory: sessionmaker[Session],
) -> None:
    # O processo que reservou morreu: depois do prazo, outro retoma a mensagem. A execução
    # interrompida conta como falha.
    message_id = save_message(session_factory, status=MessageStatus.PROCESSING)
    expire_lock(session_factory, message_id)

    outcome = classify_message(session_factory, FakeClassifier(), message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.CLASSIFIED
    assert message.attempts == 1
    assert message.last_error is None  # o sucesso limpa o "processamento interrompido"


def test_message_that_keeps_crashing_ends_in_needs_review(
    session_factory: sessionmaker[Session],
) -> None:
    # Já houve 2 execuções interrompidas (limite 3): a terceira vai para revisão humana em
    # vez de chamar a IA de novo. Protege contra uma mensagem que derruba o processo.
    message_id = save_message(session_factory, status=MessageStatus.PROCESSING, attempts=2)
    expire_lock(session_factory, message_id)
    classifier = FakeClassifier()

    outcome = classify_message(session_factory, classifier, message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.NEEDS_REVIEW  # não SKIPPED: o resumo da T4 conta isso
    assert classifier.calls == []
    assert message.status is MessageStatus.NEEDS_REVIEW
    assert message.attempts == 3
    assert message.last_error == repository.INTERRUPTED_ERROR
    assert message.processing_started_at is None


def test_claim_message_tells_gave_up_apart_from_unavailable(
    session_factory: sessionmaker[Session],
) -> None:
    # Os dois casos sem reserva precisam ser distinguíveis: "outro processo tem a reserva"
    # (None) e "desisti, foi para revisão" (SentToReview).
    taken = save_message(session_factory)
    exhausted = save_message(session_factory, status=MessageStatus.PROCESSING, attempts=2)
    expire_lock(session_factory, exhausted)
    with session_factory() as session:
        first = repository.claim_message(session, taken, POLICY.lease, POLICY.max_failures)
        again = repository.claim_message(session, taken, POLICY.lease, POLICY.max_failures)
        gave_up = repository.claim_message(session, exhausted, POLICY.lease, POLICY.max_failures)
        missing = repository.claim_message(session, uuid.uuid4(), POLICY.lease, POLICY.max_failures)

    assert isinstance(first, repository.Claim)
    assert again is None
    assert gave_up == repository.SentToReview(exhausted)
    assert missing is None
    # Chamar de novo depois de desistir não repete o "desisti": a mensagem já está em revisão.
    with session_factory() as session:
        assert (
            repository.claim_message(session, exhausted, POLICY.lease, POLICY.max_failures) is None
        )


def test_processing_without_start_time_is_not_stuck_forever(
    session_factory: sessionmaker[Session],
) -> None:
    # Estado que o código não gera (só um UPDATE manual): seria preso para sempre, porque
    # NULL < data não é verdadeiro no SQL.
    message_id = save_message(session_factory, status=MessageStatus.PROCESSING)

    outcome = classify_message(session_factory, FakeClassifier(), message_id, POLICY)

    assert outcome is Outcome.CLASSIFIED


@pytest.mark.parametrize(("age_seconds", "taken_over"), [(59, False), (61, True)])
def test_lock_expires_exactly_at_the_lease(
    session_factory: sessionmaker[Session], age_seconds: int, taken_over: bool
) -> None:
    policy = ClassificationPolicy(max_failures=3, lease=timedelta(minutes=1))
    message_id = save_message(session_factory, status=MessageStatus.PROCESSING)
    expire_lock(session_factory, message_id, timedelta(seconds=age_seconds))
    classifier = FakeClassifier()

    outcome = classify_message(session_factory, classifier, message_id, policy)

    assert (outcome is Outcome.CLASSIFIED) is taken_over
    assert len(classifier.calls) == (1 if taken_over else 0)


def test_fresh_lock_is_respected(session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)
    with session_factory() as session:
        claim = repository.claim_message(session, message_id, POLICY.lease, POLICY.max_failures)
    assert isinstance(claim, repository.Claim)
    classifier = FakeClassifier()

    assert classify_message(session_factory, classifier, message_id, POLICY) is Outcome.SKIPPED
    assert classifier.calls == []


class SlowThenLateClassifier(FakeClassifier):
    """Demora além do prazo: enquanto "pensa", a reserva vence e outro processo termina."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        message_id: uuid.UUID,
        error: ClassificationError | None = None,
    ) -> None:
        super().__init__(result=classification(Category.BILLING), error=error)
        self.session_factory = session_factory
        self.message_id = message_id
        self.other_outcome: Outcome | None = None

    def classify(self, content: str, first_name: str | None) -> Classification:
        expire_lock(self.session_factory, self.message_id)
        self.other_outcome = classify_message(
            self.session_factory,
            FakeClassifier(result=classification(Category.SALES)),
            self.message_id,
            POLICY,
        )
        return super().classify(content, first_name)


def test_late_result_is_discarded_by_the_fence(session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)
    late = SlowThenLateClassifier(session_factory, message_id)

    outcome = classify_message(session_factory, late, message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert late.other_outcome is Outcome.CLASSIFIED  # quem retomou gravou
    assert outcome is Outcome.SKIPPED  # o atrasado não sobrescreveu
    assert message.category is Category.SALES


def test_late_failure_is_discarded_by_the_fence(session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory)
    error = ClassificationError("tempo limite esgotado ao chamar a IA", kind=FailureKind.TRANSIENT)
    late = SlowThenLateClassifier(session_factory, message_id, error=error)

    outcome = classify_message(session_factory, late, message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert outcome is Outcome.SKIPPED
    assert message.status is MessageStatus.CLASSIFIED
    # Só a execução interrompida (contada na retomada); a falha atrasada não contou.
    assert message.attempts == 1
    assert message.last_error is None


class SlowThenRetakenClassifier(FakeClassifier):
    """Demora além do prazo; outro processo RETOMA a reserva e ainda está trabalhando nela.

    É o caso mais perigoso para a cerca: o status continua `processing`, só o horário mudou.
    Só a comparação do horário impede o atrasado de gravar por cima.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        message_id: uuid.UUID,
        error: ClassificationError | None = None,
    ) -> None:
        super().__init__(error=error)
        self.session_factory = session_factory
        self.message_id = message_id
        self.retaken: repository.Claim | repository.SentToReview | None = None

    def classify(self, content: str, first_name: str | None) -> Classification:
        expire_lock(self.session_factory, self.message_id)
        with self.session_factory() as session:
            self.retaken = repository.claim_message(
                session, self.message_id, POLICY.lease, POLICY.max_failures
            )
        return super().classify(content, first_name)


@pytest.mark.parametrize(
    "error",
    [None, ClassificationError("falha de conexão com a IA", kind=FailureKind.TRANSIENT)],
    ids=["resultado", "falha"],
)
def test_fence_compares_the_start_time_not_only_the_status(
    session_factory: sessionmaker[Session], error: ClassificationError | None
) -> None:
    message_id = save_message(session_factory)
    late = SlowThenRetakenClassifier(session_factory, message_id, error=error)

    outcome = classify_message(session_factory, late, message_id, POLICY)

    message = load_message(session_factory, message_id)
    assert isinstance(late.retaken, repository.Claim)
    assert outcome is Outcome.SKIPPED
    # A reserva de quem retomou continua intacta: nada do atrasado foi gravado.
    assert message.status is MessageStatus.PROCESSING
    assert message.processing_started_at == late.retaken.started_at
    assert message.category is None
    assert message.attempts == 1  # só a falha da execução interrompida, contada na retomada
