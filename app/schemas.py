"""Formatos de entrada e saída da API (Pydantic).

Ficam separados dos modelos do banco (app/models.py) de propósito: o que o cliente
pode enviar e o que a API devolve não é a mesma coisa que a tabela guarda.
Exemplo: o cliente não escolhe o status nem o número de tentativas.
"""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.models import Category, Department, MessageStatus, Priority

# strip_whitespace: tira espaços do começo e do fim antes de medir o tamanho.
# Assim, um texto só com espaços ("   ") fica vazio e é recusado pelo min_length=1.
CustomerName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]


class MessageCreate(BaseModel):
    """O que o cliente envia no POST /messages."""

    # extra="forbid": campo desconhecido gera erro 422. Sem isso, um cliente poderia
    # mandar "status": "routed" e achar que funcionou (o campo seria ignorado em silêncio).
    model_config = ConfigDict(extra="forbid")

    customer_name: CustomerName
    # EmailStr confere o formato (biblioteca email-validator), sem consultar a internet.
    customer_email: EmailStr
    content: Content


class MessageCreated(BaseModel):
    """Resposta do POST: só o necessário para o cliente acompanhar a mensagem."""

    id: uuid.UUID
    status: MessageStatus


class MessageRead(BaseModel):
    """Uma mensagem completa, como aparece no detalhe e na listagem."""

    # from_attributes: permite montar a resposta direto do objeto do SQLAlchemy.
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_name: str
    customer_email: str
    content: str
    status: MessageStatus
    category: Category | None
    priority: Priority | None
    subject: str | None
    suggested_reply: str | None
    department: Department | None
    # Quem classificou (modelo de IA e versão do prompt). Nulos até a classificação.
    model: str | None
    prompt_version: str | None
    attempts: int
    last_error: str | None
    # Quando uma pessoa encaminhou a mensagem. Nulo até o PATCH /messages/{id}/route.
    routed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RouteRequest(BaseModel):
    """Corpo do PATCH /messages/{id}/route. Tudo opcional: sem nada, confirma a IA."""

    # extra="forbid": "department" não existe aqui de propósito (a regra decide), e um campo
    # desconhecido vira 422 em vez de ser ignorado em silêncio.
    model_config = ConfigDict(extra="forbid")

    category: Category | None = None
    priority: Priority | None = None


class MessagePage(BaseModel):
    """Uma página da listagem, com o total para a tela saber quantas páginas existem."""

    items: list[MessageRead]
    total: int = Field(description="Quantas mensagens atendem aos filtros, em todas as páginas")
    limit: int
    offset: int
