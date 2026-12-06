"""Acesso ao banco para mensagens: as rotas pedem, este módulo sabe como buscar e gravar.

Separar isso das rotas deixa cada parte com uma tarefa só: a rota cuida de HTTP
(status code, validação), e aqui fica o SQL. Na etapa 3, a classificação usa as
mesmas funções sem passar por HTTP.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select, update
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


def save_classification(
    session: Session,
    message: Message,
    result: Classification,
    department: Department,
    model: str,
    prompt_version: str,
) -> None:
    """Grava o que a IA respondeu, o departamento da regra e quem classificou."""
    message.category = result.category
    message.priority = result.priority
    message.subject = result.subject
    message.suggested_reply = result.suggested_reply
    message.department = department
    message.model = model
    message.prompt_version = prompt_version
    message.status = MessageStatus.CLASSIFIED
    # Uma falha anterior já não descreve o estado da mensagem.
    message.last_error = None
    session.commit()


def record_classification_failure(session: Session, message: Message, error: str) -> None:
    """Conta a tentativa que falhou e guarda a causa. O status não muda (etapa 4 decide).

    A soma é feita pelo banco (`attempts = attempts + 1`), e não lida e somada no Python:
    duas falhas ao mesmo tempo não perdem uma contagem.
    """
    session.execute(
        update(Message)
        .where(Message.id == message.id)
        .values(attempts=Message.attempts + 1, last_error=error)
    )
    session.commit()
    session.refresh(message)
