"""PATCH /messages/{id}/route: encaminhamento manual (HTTP + Postgres de verdade)."""

import threading
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.models import Category, Department, Message, MessageStatus, Priority
from tests.fakes import default_classification
from tests.integration.conftest import load_message, save_message

# "logged_in": listar, ver e encaminhar exigem login desde a etapa 6 (T3).
pytestmark = pytest.mark.usefixtures("db", "logged_in")

CLASSIFIED: dict[str, Any] = {
    "status": MessageStatus.CLASSIFIED,
    "category": Category.BILLING,
    "priority": Priority.HIGH,
    "department": Department.FINANCE,
    "subject": "Cobrança",
    "suggested_reply": "Olá!",
    "model": "fake-model",
    "prompt_version": "v-test",
}


def route(client: TestClient, message_id: uuid.UUID, body: dict[str, Any] | None = None) -> Any:
    return client.patch(f"/messages/{message_id}/route", json=body)


def test_confirm_routes_and_keeps_the_ai_result(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    response = route(client, message_id)  # sem corpo

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "routed"
    assert body["department"] == "finance"
    assert body["category"] == "billing"
    assert body["routed_at"] is not None
    # O GET enxerga o mesmo estado.
    detail = client.get(f"/messages/{message_id}").json()
    assert detail["status"] == "routed"
    assert detail["routed_at"] == body["routed_at"]
    message = load_message(session_factory, message_id)
    assert message.subject == "Cobrança"
    assert message.model == "fake-model"
    assert message.attempts == 0


def test_empty_body_also_confirms(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)
    assert route(client, message_id, {}).status_code == 200


def test_correcting_the_category_recomputes_the_department(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    body = route(client, message_id, {"category": "sales"}).json()

    assert body["category"] == "sales"
    assert body["department"] == "sales"
    assert body["priority"] == "high"  # mantida


def test_only_priority_keeps_the_ai_category(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    body = route(client, message_id, {"priority": "low"}).json()

    assert body["priority"] == "low"
    assert body["category"] == "billing"
    assert body["department"] == "finance"


def test_received_without_category_needs_category_and_priority(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory)  # received, sem category/priority

    missing_category = route(client, message_id, {"priority": "low"})
    missing_priority = route(client, message_id, {"category": "sales"})

    assert missing_category.status_code == 422
    assert missing_category.json()["detail"] == "Informe a categoria"
    assert missing_priority.status_code == 422
    assert missing_priority.json()["detail"] == "Informe a prioridade"
    assert load_message(session_factory, message_id).status is MessageStatus.RECEIVED


def test_received_with_both_fields_is_routed(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory)

    body = route(client, message_id, {"category": "cancellation", "priority": "urgent"}).json()

    assert body["status"] == "routed"
    assert body["department"] == "retention"


@pytest.mark.parametrize("status", [MessageStatus.NEEDS_REVIEW, MessageStatus.RETRY_PENDING])
def test_confirm_without_body_in_review_or_retry_status(
    client: TestClient, session_factory: sessionmaker[Session], status: MessageStatus
) -> None:
    message_id = save_message(session_factory, **{**CLASSIFIED, "status": status})

    response = route(client, message_id)

    assert response.status_code == 200
    assert response.json()["status"] == "routed"


def test_no_body_on_received_without_category_returns_422(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory)

    response = route(client, message_id)

    assert response.status_code == 422
    assert response.json()["detail"] == "Informe a categoria"


def test_null_category_behaves_like_confirmation(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    response = route(client, message_id, {"category": None})

    assert response.status_code == 200
    assert response.json()["category"] == "billing"


def update_message(
    session_factory: sessionmaker[Session], message_id: uuid.UUID, **values: Any
) -> None:
    with session_factory() as session:
        session.execute(update(Message).where(Message.id == message_id).values(**values))
        session.commit()


def test_priority_alone_fills_a_missing_priority(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)
    update_message(session_factory, message_id, priority=None)

    response = route(client, message_id, {"priority": "low"})

    assert response.status_code == 200
    assert response.json()["priority"] == "low"


@pytest.mark.parametrize("wrong_department", [None, Department.SALES])
def test_confirmation_fixes_a_null_or_outdated_department(
    client: TestClient,
    session_factory: sessionmaker[Session],
    wrong_department: Department | None,
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)
    update_message(session_factory, message_id, department=wrong_department)

    body = route(client, message_id).json()

    assert body["department"] == "finance"  # billing -> finance, pela regra


def test_two_concurrent_patches_one_wins_and_one_gets_409(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)
    barrier = threading.Barrier(2, timeout=10)
    codes: list[int] = []

    def patch() -> None:
        barrier.wait()
        codes.append(route(client, message_id).status_code)

    threads = [threading.Thread(target=patch, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads), "thread presa"

    assert sorted(codes) == [200, 409]


class _NoMatchSession:
    """Sessão que faz o UPDATE nunca pegar linha (simula a mensagem mudando sempre no meio)."""

    def __init__(self, real: Session) -> None:
        self.real = real
        self.updates = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.updates += 1
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    def get(self, *args: Any, **kwargs: Any) -> Any:
        return self.real.get(*args, **kwargs)

    def commit(self) -> None:
        self.real.commit()


def test_exhausted_attempts_return_conflict_never_not_found(
    session_factory: sessionmaker[Session],
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)  # existe e é encaminhável

    with session_factory() as real:
        fake = _NoMatchSession(real)
        result = repository.route_message(fake, message_id, None, None)  # type: ignore[arg-type]

    assert isinstance(result, repository.RouteConflict)
    assert fake.updates == 3
    assert load_message(session_factory, message_id).status is MessageStatus.CLASSIFIED


@pytest.mark.parametrize("status", [MessageStatus.NEEDS_REVIEW, MessageStatus.RETRY_PENDING])
def test_other_routable_statuses_are_routed(
    client: TestClient, session_factory: sessionmaker[Session], status: MessageStatus
) -> None:
    message_id = save_message(session_factory, status=status)

    response = route(client, message_id, {"category": "other", "priority": "low"})

    assert response.status_code == 200
    assert response.json()["status"] == "routed"
    assert response.json()["department"] == "manual_triage"


def test_last_error_and_attempts_are_preserved(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(
        session_factory,
        status=MessageStatus.NEEDS_REVIEW,
        attempts=3,
        last_error="IA fora do ar",
    )

    route(client, message_id, {"category": "sales", "priority": "low"})

    message = load_message(session_factory, message_id)
    assert message.last_error == "IA fora do ar"
    assert message.attempts == 3
    assert message.processing_started_at is None


def test_processing_returns_409(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    message_id = save_message(session_factory, status=MessageStatus.PROCESSING)

    response = route(client, message_id, {"category": "sales", "priority": "low"})

    assert response.status_code == 409
    assert load_message(session_factory, message_id).status is MessageStatus.PROCESSING


def test_already_routed_returns_409(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)
    assert route(client, message_id).status_code == 200

    second = route(client, message_id, {"category": "sales"})

    assert second.status_code == 409
    assert second.json()["detail"] == "Mensagem já encaminhada"
    assert load_message(session_factory, message_id).category is Category.BILLING


def test_unknown_id_returns_404(client: TestClient) -> None:
    assert route(client, uuid.uuid4()).status_code == 404


def test_invalid_id_returns_422(client: TestClient) -> None:
    assert client.patch("/messages/nao-e-uuid/route").status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"department": "sales"},
        {"status": "classified"},
        {"category": "inexistente"},
        {"priority": "altissima"},
    ],
)
def test_extra_field_or_invalid_enum_returns_422(
    client: TestClient, session_factory: sessionmaker[Session], body: dict[str, Any]
) -> None:
    message_id = save_message(session_factory, **CLASSIFIED)

    assert route(client, message_id, body).status_code == 422
    assert load_message(session_factory, message_id).status is MessageStatus.CLASSIFIED


# --- Corrida com a IA ---------------------------------------------------------------------


def test_patch_on_a_message_claimed_by_the_ai_returns_409_and_late_result_cannot_overwrite(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    message_id = save_message(session_factory)
    with session_factory() as session:
        claim = repository.claim_message(session, message_id, timedelta(minutes=10), 3)
    assert isinstance(claim, repository.Claim)

    # A IA está com a mensagem: o PATCH é recusado.
    assert route(client, message_id, {"category": "sales", "priority": "low"}).status_code == 409

    # Mesmo que a mensagem seja encaminhada por fora (a reserva venceu e uma pessoa agiu),
    # o resultado atrasado da IA é descartado pela cerca e não sobrescreve o `routed`.
    with session_factory() as session:
        session.execute(
            update(Message)
            .where(Message.id == message_id)
            .values(
                status=MessageStatus.ROUTED,
                category=Category.SALES,
                priority=Priority.LOW,
                department=Department.SALES,
            )
        )
        session.commit()
    result = default_classification()
    with session_factory() as session:
        saved = repository.save_classification(
            session, claim, result, Department.FINANCE, "fake-model", "v-test"
        )

    assert saved is False
    message = load_message(session_factory, message_id)
    assert message.status is MessageStatus.ROUTED
    assert message.category is Category.SALES
    assert message.department is Department.SALES
