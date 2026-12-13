"""Rotas de mensagens: receber, listar, ver detalhes e encaminhar.

Quem pode o quê (etapa 6, T3):
- `POST /messages` é aberto: é por ele que chega a mensagem do cliente.
- Listar, ver o detalhe e encaminhar exigem login (o mesmo do painel). Sem login, 401.
  Essas rotas mostram dados de clientes (nome, e-mail, texto) e mudam o atendimento.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi import status as http_status
from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.auth import API_401_RESPONSE, get_api_user
from app.classification import Classifier
from app.config import Settings, get_settings
from app.db import get_session, get_session_factory
from app.models import Category, MessageStatus, Priority
from app.schemas import MessageCreate, MessageCreated, MessagePage, MessageRead, RouteRequest
from app.services.classification import ClassificationPolicy, classify_message

router = APIRouter(prefix="/messages", tags=["messages"])

# Uma sessão do banco por requisição (veja app/db.py). Nos testes, pode ser trocada.
SessionDep = Annotated[Session, Depends(get_session)]
# Exige login nas rotas que usam isto em `dependencies` (veja app/auth.py, get_api_user).
REQUIRE_LOGIN = [Depends(get_api_user)]


def get_classifier(request: Request) -> Classifier:
    """O classificador montado na criação da aplicação. Nos testes, entra o falso."""
    classifier: Classifier = request.app.state.classifier
    return classifier


@router.post("", status_code=http_status.HTTP_201_CREATED)
def create_message(
    data: MessageCreate,
    session: SessionDep,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    classifier: Annotated[Classifier, Depends(get_classifier)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageCreated:
    """Recebe a mensagem de um cliente, salva e agenda a classificação.

    Salvar primeiro garante que nada se perde se a classificação falhar. A IA roda depois
    que a resposta sai, então o cliente recebe o 201 na hora, com `status: received`.
    """
    message = repository.create_message(session, data)
    policy = ClassificationPolicy.from_settings(settings)
    background_tasks.add_task(classify_message, session_factory, classifier, message.id, policy)
    # Padrão REST: o 201 vem com o endereço do que foi criado no cabeçalho Location.
    # url_path_for monta o caminho a partir do nome da rota de detalhe, sem repetir
    # "/messages/" à mão: se o prefixo mudar um dia, o Location acompanha.
    response.headers["Location"] = request.app.url_path_for(
        "get_message", message_id=str(message.id)
    )
    return MessageCreated(id=message.id, status=message.status)


@router.get("", dependencies=REQUIRE_LOGIN, responses=API_401_RESPONSE)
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


@router.get(
    "/{message_id}",
    dependencies=REQUIRE_LOGIN,
    responses={**API_401_RESPONSE, 404: {"description": "Mensagem não encontrada"}},
)
def get_message(message_id: uuid.UUID, session: SessionDep) -> MessageRead:
    """Detalhe de uma mensagem. Um id que não é UUID válido já volta 422 sozinho."""
    message = repository.get_message(session, message_id)
    if message is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail="Mensagem não encontrada"
        )
    return MessageRead.model_validate(message)


@router.patch(
    "/{message_id}/route",
    dependencies=REQUIRE_LOGIN,
    responses={
        **API_401_RESPONSE,
        404: {"description": "Mensagem não encontrada"},
        409: {"description": "Mensagem em processamento pela IA ou já encaminhada"},
        422: {"description": "Faltou informar a categoria ou a prioridade"},
    },
)
def route_message(
    message_id: uuid.UUID, session: SessionDep, data: RouteRequest | None = None
) -> MessageRead:
    """Encaminha a mensagem manualmente (status `routed`).

    Sem corpo: confirma a classificação da IA (exige categoria e prioridade já definidas).
    Com `category`/`priority`: a pessoa classifica ou corrige; o departamento sai da regra
    de negócio, a partir da categoria. Aceita mensagens `classified`, `needs_review`,
    `retry_pending` e `received`.
    """
    data = data or RouteRequest()
    result = repository.route_message(session, message_id, data.category, data.priority)
    match result:
        case repository.Routed(message=message):
            return MessageRead.model_validate(message)
        case repository.RouteNotFound():
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND, detail="Mensagem não encontrada"
            )
        case repository.RouteWrongStatus(status=status):
            detail = (
                "Mensagem já encaminhada"
                if status is MessageStatus.ROUTED
                else "Mensagem em processamento pela IA"
            )
            raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=detail)
        case repository.RouteConflict():
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail="A mensagem mudou durante o encaminhamento; tente novamente",
            )
        case repository.RouteMissingField(field=field):
            label = "a categoria" if field == "category" else "a prioridade"
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Informe {label}"
            )
