"""Acesso ao banco para mensagens: as rotas pedem, este módulo sabe como buscar e gravar.

Separar isso das rotas deixa cada parte com uma tarefa só: a rota cuida de HTTP
(status code, validação), e aqui fica o SQL. Na etapa 3, a classificação usa as
mesmas funções sem passar por HTTP.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Category, Message, MessageStatus, Priority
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
