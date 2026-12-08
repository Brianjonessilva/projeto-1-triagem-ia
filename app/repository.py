"""Acesso ao banco para mensagens: as rotas pedem, este módulo sabe como buscar e gravar.

Separar isso das rotas deixa cada parte com uma tarefa só: a rota cuida de HTTP
(status code, validação), e aqui fica o SQL. Na etapa 3, a classificação usa as
mesmas funções sem passar por HTTP.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, and_, case, func, or_, select, update
from sqlalchemy.orm import Session

from app.classification import Classification
from app.models import Category, Department, Message, MessageStatus, Priority
from app.schemas import MessageCreate


@dataclass(frozen=True)
class MessageFilters:
    """Filtros opcionais da listagem. None significa "não filtrar por este campo"."""

    status: MessageStatus | None = None
    category: Category | None = None
    priority: Priority | None = None


def create_message(session: Session, data: MessageCreate) -> Message:
    message = Message(**data.model_dump())
    session.add(message)
    session.commit()
    # Busca de volta o que o banco preencheu sozinho (status, attempts, created_at...).
    session.refresh(message)
    return message


def get_message(session: Session, message_id: uuid.UUID) -> Message | None:
    return session.get(Message, message_id)


def list_messages(
    session: Session, filters: MessageFilters, limit: int, offset: int
) -> tuple[Sequence[Message], int]:
    """Devolve uma página de mensagens (mais novas primeiro) e o total com os filtros."""
    conditions = []
    if filters.status is not None:
        conditions.append(Message.status == filters.status)
    if filters.category is not None:
        conditions.append(Message.category == filters.category)
    if filters.priority is not None:
        conditions.append(Message.priority == filters.priority)

    total = session.scalar(select(func.count()).select_from(Message).where(*conditions)) or 0

    # O id desempata mensagens criadas no mesmo instante. Sem desempate, a ordem entre
    # elas pode mudar de uma consulta para outra, e uma mensagem apareceria em duas
    # páginas (ou em nenhuma).
    query = (
        select(Message)
        .where(*conditions)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return session.scalars(query).all(), total


# --- Trava de processamento (etapa 4) --------------------------------------------------
#
# Reservar e gravar são UPDATEs condicionais, cada um numa transação curta. Nenhuma trava de
# banco fica presa durante a chamada à IA (que pode levar 45 s ou mais). Sob concorrência,
# o Postgres faz o segundo UPDATE esperar o primeiro e reavaliar o WHERE na linha nova
# (Read Committed): só um processo consegue reservar a mesma mensagem.

# Status de onde uma mensagem pode ser reservada para classificar.
CLAIMABLE_STATUSES = (MessageStatus.RECEIVED, MessageStatus.RETRY_PENDING)


@dataclass(frozen=True)
class Claim:
    """Reserva de uma mensagem: o que a IA precisa e o horário que serve de cerca."""

    message_id: uuid.UUID
    started_at: datetime
    content: str
    customer_name: str


@dataclass(frozen=True)
class SentToReview:
    """A reserva estava vencida e já no limite de falhas: a mensagem foi para `needs_review`
    sem chamar a IA. É diferente de None ("não há o que processar"), para quem chamou contar
    o resultado certo (o resumo do reprocessamento, por exemplo)."""

    message_id: uuid.UUID


# Gravado quando uma reserva vence: a execução anterior não terminou (o processo morreu,
# ou a chamada passou do prazo e o resultado dela será descartado pela cerca).
INTERRUPTED_ERROR = "processamento interrompido (prazo da reserva vencido)"


def claim_message(
    session: Session, message_id: uuid.UUID, lease: timedelta, max_failures: int
) -> Claim | SentToReview | None:
    """Reserva a mensagem (status `processing` + horário). None: não há o que processar
    (não existe, já terminou, ou outro processo tem a reserva).

    Também retoma uma reserva vencida (`processing` há mais que o prazo). A execução que a
    tinha não terminou, então isso **conta como uma falha** (`attempts + 1`). Sem contar,
    uma mensagem que derruba o processo (falta de memória, por exemplo) seria retomada para
    sempre. Se essa falha chegar ao limite, a mensagem vai para `needs_review` em vez de
    ser reservada de novo, e o retorno é `SentToReview`.
    """
    stale = and_(
        Message.status == MessageStatus.PROCESSING,
        # Sem horário (só por UPDATE manual) também conta como vencida: senão ficaria presa.
        or_(
            Message.processing_started_at.is_(None),
            Message.processing_started_at < func.now() - lease,
        ),
    )

    # 1) Vencida e já no limite: revisão humana, sem chamar a IA de novo.
    gave_up = session.execute(
        update(Message)
        .where(Message.id == message_id, stale, Message.attempts + 1 >= max_failures)
        .values(
            status=MessageStatus.NEEDS_REVIEW,
            attempts=Message.attempts + 1,
            last_error=INTERRUPTED_ERROR,
            processing_started_at=None,
        )
        .returning(Message.id)
    ).one_or_none()
    if gave_up is not None:
        session.commit()
        return SentToReview(message_id)

    # 2) Reserva normal, ou retomada de uma vencida (que soma a falha da execução interrompida).
    row = session.execute(
        update(Message)
        .where(Message.id == message_id, or_(Message.status.in_(CLAIMABLE_STATUSES), stale))
        .values(
            status=MessageStatus.PROCESSING,
            processing_started_at=func.now(),
            attempts=case((stale, Message.attempts + 1), else_=Message.attempts),
            last_error=case((stale, INTERRUPTED_ERROR), else_=Message.last_error),
        )
        .returning(Message.processing_started_at, Message.content, Message.customer_name)
    ).one_or_none()
    # Commit já: a reserva precisa ficar visível para os outros processos antes da IA.
    session.commit()
    if row is None:
        return None
    started_at, content, customer_name = row
    if started_at is None:  # impossível: o próprio UPDATE acabou de preencher
        raise RuntimeError("reserva sem horário de início")
    return Claim(message_id, started_at, content, customer_name)


def _fenced(claim: Claim) -> ColumnElement[bool]:
    """Cerca: só grava quem ainda tem a reserva (mesmo horário de início)."""
    return and_(
        Message.id == claim.message_id,
        Message.status == MessageStatus.PROCESSING,
        Message.processing_started_at == claim.started_at,
    )


def save_classification(
    session: Session,
    claim: Claim,
    result: Classification,
    department: Department,
    model: str,
    prompt_version: str,
) -> bool:
    """Grava o que a IA respondeu, o departamento da regra e quem classificou.

    False: a reserva foi perdida (vencida e retomada por outro); nada foi gravado.
    """
    rows = session.execute(
        update(Message)
        .where(_fenced(claim))
        .values(
            category=result.category,
            priority=result.priority,
            subject=result.subject,
            suggested_reply=result.suggested_reply,
            department=department,
            model=model,
            prompt_version=prompt_version,
            status=MessageStatus.CLASSIFIED,
            # Uma falha anterior já não descreve o estado da mensagem.
            last_error=None,
            processing_started_at=None,
        )
        .returning(Message.id)
    ).all()
    session.commit()
    return len(rows) == 1


def record_classification_failure(
    session: Session,
    claim: Claim,
    error: str,
    *,
    count_attempt: bool,
    force_review: bool,
    max_failures: int,
) -> MessageStatus | None:
    """Grava a falha e decide o próximo status. None: a reserva foi perdida.

    - `force_review`: vai direto para `needs_review` (problema desta mensagem).
    - `count_attempt`: soma 1 em `attempts`; ao chegar em `max_failures`, `needs_review`,
      senão `retry_pending`.
    - Sem contar: `retry_pending` com `attempts` igual (problema do sistema, não da mensagem).

    A soma e a comparação são feitas pelo banco, na mesma instrução: o `attempts + 1` do
    CASE é o valor antigo mais um, e duas falhas ao mesmo tempo não perdem contagem.
    """
    next_status: ColumnElement[str] | MessageStatus
    if force_review:
        next_status = MessageStatus.NEEDS_REVIEW
    elif count_attempt:
        next_status = case(
            (Message.attempts + 1 >= max_failures, MessageStatus.NEEDS_REVIEW.value),
            else_=MessageStatus.RETRY_PENDING.value,
        )
    else:
        next_status = MessageStatus.RETRY_PENDING

    values: dict[str, object] = {
        "status": next_status,
        "last_error": error,
        "processing_started_at": None,
    }
    if count_attempt:
        values["attempts"] = Message.attempts + 1
    row = session.execute(
        update(Message).where(_fenced(claim)).values(values).returning(Message.status)
    ).one_or_none()
    session.commit()
    return None if row is None else MessageStatus(row[0])
