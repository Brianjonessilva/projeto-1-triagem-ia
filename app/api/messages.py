"""Rotas de mensagens: receber, listar e ver detalhes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi import status as http_status
from sqlalchemy.orm import Session

from app import repository
from app.db import get_session
from app.models import Category, MessageStatus, Priority
from app.schemas import MessageCreate, MessageCreated, MessagePage, MessageRead

router = APIRouter(prefix="/messages", tags=["messages"])

# Uma sessão do banco por requisição (veja app/db.py). Nos testes, pode ser trocada.
SessionDep = Annotated[Session, Depends(get_session)]


@router.post("", status_code=http_status.HTTP_201_CREATED)
def create_message(
    data: MessageCreate, session: SessionDep, request: Request, response: Response
) -> MessageCreated:
    """Recebe a mensagem de um cliente e salva antes de qualquer outra coisa.

    Salvar primeiro garante que nada se perde se a classificação (etapa 3) falhar.
    """
    message = repository.create_message(session, data)
    # Padrão REST: o 201 vem com o endereço do que foi criado no cabeçalho Location.
    # url_path_for monta o caminho a partir do nome da rota de detalhe, sem repetir
    # "/messages/" à mão: se o prefixo mudar um dia, o Location acompanha.
    response.headers["Location"] = request.app.url_path_for(
        "get_message", message_id=str(message.id)
    )
    return MessageCreated(id=message.id, status=message.status)


@router.get("")
def list_messages(
    session: SessionDep,
    status: MessageStatus | None = None,
    category: Category | None = None,
    priority: Priority | None = None,
    # Limite máximo por página: sem ele, alguém pede limit=1000000 e derruba o banco.
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MessagePage:
    """Lista as mensagens, mais novas primeiro, com filtros opcionais."""
    filters = repository.MessageFilters(status=status, category=category, priority=priority)
    messages, total = repository.list_messages(session, filters, limit=limit, offset=offset)
    return MessagePage(
        items=[MessageRead.model_validate(message) for message in messages],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{message_id}", responses={404: {"description": "Mensagem não encontrada"}})
def get_message(message_id: uuid.UUID, session: SessionDep) -> MessageRead:
    """Detalhe de uma mensagem. Um id que não é UUID válido já volta 422 sozinho."""
    message = repository.get_message(session, message_id)
    if message is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail="Mensagem não encontrada"
        )
    return MessageRead.model_validate(message)
