"""Acesso ao banco para mensagens: as rotas pedem, este módulo sabe como buscar e gravar.

Separar isso das rotas deixa cada parte com uma tarefa só: a rota cuida de HTTP
(status code, validação), e aqui fica o SQL. Na etapa 3, a classificação usa as
mesmas funções sem passar por HTTP.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, and_, case, func, literal, or_, select, update
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.classification import Classification
from app.models import Category, Department, Message, MessageStatus, Priority
from app.routing import DEPARTMENT_BY_CATEGORY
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


def _stale_lock(lease: timedelta) -> ColumnElement[bool]:
    """Reserva vencida: `processing` há mais que o prazo (ou sem horário).

    Um só critério para o `claim_message` (retomar) e para a escolha dos candidatos do
    reprocessamento: se os dois discordassem, uma mensagem seria escolhida e depois recusada.
    """
    return and_(
        Message.status == MessageStatus.PROCESSING,
        # Sem horário (só por UPDATE manual) também conta como vencida: senão ficaria presa.
        or_(
            Message.processing_started_at.is_(None),
            Message.processing_started_at < func.now() - lease,
        ),
    )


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
    stale = _stale_lock(lease)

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


def select_reprocess_candidates(
    session: Session, orphan_after: timedelta, lease: timedelta, limit: int
) -> list[uuid.UUID]:
    """Ids das mensagens que o reprocessamento deve tentar, da mais antiga para a mais nova.

    Candidatas: `retry_pending`; `received` parada há mais que `orphan_after` (órfã: a
    aplicação reiniciou antes de classificar); `processing` com a reserva vencida.

    Só LÊ ids, sem `FOR UPDATE` nem `SKIP LOCKED`: a trava de uma seleção acabaria quando a
    transação termina, antes do processamento, então não protegeria nada. Dois comandos
    podem escolher a mesma mensagem; quem decide é o UPDATE condicional do `claim_message`,
    e só um deles consegue reservar (o outro recebe SKIPPED, sem chamar a IA).
    """
    query = (
        select(Message.id)
        .where(
            or_(
                Message.status == MessageStatus.RETRY_PENDING,
                and_(
                    Message.status == MessageStatus.RECEIVED,
                    Message.updated_at < func.now() - orphan_after,
                ),
                _stale_lock(lease),
            )
        )
        # O id desempata mensagens criadas no mesmo instante: a ordem fica estável.
        .order_by(Message.created_at, Message.id)
        .limit(limit)
    )
    return list(session.scalars(query).all())


def has_recent_classification(session: Session, within: timedelta) -> bool:
    """Alguma mensagem foi classificada nos últimos `within`? Prova de que a IA e a chave
    funcionam (cobre as classificações feitas pelo POST, que não passam pelo reprocessamento).

    Usa `updated_at`: o `onupdate` da coluna vale também para o UPDATE do
    `save_classification` (que é feito pelo Core do SQLAlchemy), então o valor é a hora da
    classificação. Um UPDATE posterior (ex.: encaminhar) muda o status para `routed` e sai
    desta conta, o que só deixa a prova mais rígida.
    """
    query = (
        select(Message.id)
        .where(
            Message.status == MessageStatus.CLASSIFIED,
            Message.updated_at > func.now() - within,
        )
        .limit(1)
    )
    return session.scalar(query) is not None


def send_to_review_if_retry_pending(session: Session, message_id: uuid.UUID, error: str) -> bool:
    """Move uma mensagem de `retry_pending` para `needs_review`, sem somar `attempts`.

    Condicional (`WHERE status = 'retry_pending'`): se alguém mexeu nela nesse meio-tempo
    (outro processo reservou, uma pessoa encaminhou), não atropela. False: nada mudou.
    """
    row = session.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.RETRY_PENDING)
        .values(status=MessageStatus.NEEDS_REVIEW, last_error=error, processing_started_at=None)
        .returning(Message.id)
    ).one_or_none()
    session.commit()
    return row is not None


# --- Encaminhamento manual (T5) ---------------------------------------------------------

# Status em que uma pessoa pode encaminhar. `processing` fica de fora (a IA está trabalhando)
# e `routed` também (já encaminhada).
ROUTABLE_STATUSES = (
    MessageStatus.CLASSIFIED,
    MessageStatus.NEEDS_REVIEW,
    MessageStatus.RETRY_PENDING,
    MessageStatus.RECEIVED,
)


@dataclass(frozen=True)
class Routed:
    message: Message


@dataclass(frozen=True)
class RouteNotFound:
    pass


@dataclass(frozen=True)
class RouteWrongStatus:
    """A mensagem existe, mas está em `processing` ou `routed`."""

    status: MessageStatus


@dataclass(frozen=True)
class RouteMissingField:
    """Faltou informar `category` ou `priority` (e a mensagem não tem o valor)."""

    field: str


@dataclass(frozen=True)
class RouteConflict:
    """A mensagem ficou mudando durante as tentativas: melhor o cliente tentar de novo."""


RouteResult = Routed | RouteNotFound | RouteWrongStatus | RouteMissingField | RouteConflict

_ROUTE_ATTEMPTS = 3


def route_message(
    session: Session,
    message_id: uuid.UUID,
    category: Category | None,
    priority: Priority | None,
) -> RouteResult:
    """Encaminha a mensagem (`routed` + `routed_at`) num único UPDATE condicional.

    Sem janela de corrida: o que foi validado vai no próprio WHERE. Quando o corpo não traz
    `category`, o WHERE exige `category IS NOT NULL` (idem `priority`), então não existe um
    "li que tinha, depois a IA limpou". O status também está no WHERE, então um PATCH e o
    reprocessamento não se atropelam: o Postgres serializa os dois UPDATEs na linha e quem
    chega depois reavalia o WHERE.

    Quando o UPDATE não pega nada, relê a mensagem para explicar o motivo (404, 409 ou 422).
    Se a mensagem mudou entre o UPDATE e a releitura de forma que o motivo sumiu, tenta de
    novo (poucas vezes); o resultado devolvido sempre descreve o estado relido. Se esgotar as
    tentativas, devolve `RouteConflict` (nunca 404 para uma mensagem que existe).

    O departamento é sempre derivado da categoria FINAL (a do corpo ou a que a mensagem já
    tem), no próprio UPDATE: assim a confirmação sem corpo também corrige um department nulo
    ou desatualizado.

    Não mexe em `attempts`, `subject`, `suggested_reply`, `model`, `prompt_version` nem
    `last_error` (fica como histórico de por que foi para revisão).
    """
    values: dict[str, object] = {
        "status": MessageStatus.ROUTED,
        "routed_at": func.now(),
        "processing_started_at": None,
    }
    conditions = [Message.id == message_id, Message.status.in_(ROUTABLE_STATUSES)]
    if category is None:
        conditions.append(Message.category.is_not(None))
    else:
        values["category"] = category
    if priority is None:
        conditions.append(Message.priority.is_not(None))
    else:
        values["priority"] = priority

    # CASE montado a partir do mesmo mapa de `department_for` (a regra fica num lugar só).
    final_category: ColumnElement[Category] | InstrumentedAttribute[Category | None] = (
        literal(category, Message.category.type) if category is not None else Message.category
    )
    values["department"] = case(
        *[
            (final_category == known, literal(department, Message.department.type))
            for known, department in DEPARTMENT_BY_CATEGORY.items()
        ],
        else_=Message.department,
    )

    for _ in range(_ROUTE_ATTEMPTS):
        message = session.execute(
            update(Message)
            .where(*conditions)
            .values(values)
            .returning(Message)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        session.commit()
        if message is not None:
            return Routed(message)

        current = session.get(Message, message_id, populate_existing=True)
        session.commit()  # fecha a transação da leitura: a próxima enxerga o estado novo
        if current is None:
            return RouteNotFound()
        if current.status not in ROUTABLE_STATUSES:
            return RouteWrongStatus(current.status)
        if category is None and current.category is None:
            return RouteMissingField("category")
        if priority is None and current.priority is None:
            return RouteMissingField("priority")
        # Mudou no meio do caminho e agora serviria: tenta o UPDATE de novo.
    return RouteConflict()
