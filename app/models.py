"""Modelos do banco de dados: cada classe é uma tabela."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, Index, String, Text, func, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MessageStatus(StrEnum):
    """Etapas por que uma mensagem passa. Toda mensagem nasce `received`.

    `processing`, `retry_pending` e `needs_review` entram em uso na etapa 4 (resiliência).
    """

    RECEIVED = "received"
    # Reservada por um processo que está chamando a IA agora (a trava da etapa 4).
    PROCESSING = "processing"
    CLASSIFIED = "classified"
    RETRY_PENDING = "retry_pending"
    NEEDS_REVIEW = "needs_review"
    ROUTED = "routed"


class Category(StrEnum):
    """Assunto da mensagem, escolhido pela IA entre estes valores fixos."""

    BILLING = "billing"
    ACCOUNT_ACCESS = "account_access"
    CANCELLATION = "cancellation"
    TECHNICAL_SUPPORT = "technical_support"
    SALES = "sales"
    OTHER = "other"


class Priority(StrEnum):
    """Urgência da mensagem, escolhida pela IA."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class Department(StrEnum):
    """Para onde o atendimento vai. Decidido pelo código (app/routing.py), não pela IA.

    No banco fica o código em inglês; o nome em português é coisa da tela (etapa 6).
    """

    FINANCE = "finance"
    SUPPORT = "support"
    RETENTION = "retention"
    TECHNICAL_SUPPORT = "technical_support"
    SALES = "sales"
    MANUAL_TRIAGE = "manual_triage"


def text_enum(enum_class: type[StrEnum], length: int) -> Enum:
    """Coluna VARCHAR no banco que, no Python, só aceita os valores do enum.

    native_enum=False: texto comum, e não o tipo ENUM do Postgres. Incluir um valor novo
    depois não exige migration. values_callable grava o valor ("billing"), e não o nome
    do membro ("BILLING").
    """
    return Enum(
        enum_class,
        native_enum=False,
        length=length,
        values_callable=lambda enum: [member.value for member in enum],
    )


class Message(Base):
    __tablename__ = "messages"
    # O reprocessamento procura por status e pela data da última mudança ("retry_pending",
    # "received há mais de N minutos"). O índice composto também atende o filtro só por
    # status (é a primeira coluna), então substitui o índice simples de status.
    __table_args__ = (Index("ix_messages_status_updated_at", "status", "updated_at"),)

    # UUID em vez de 1, 2, 3...: não revela quantas mensagens existem e não deixa
    # alguém adivinhar o id da mensagem de outro cliente.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    # Dados enviados pelo cliente.
    customer_name: Mapped[str] = mapped_column(String(120))
    customer_email: Mapped[str] = mapped_column(String(254))  # 254: limite de um e-mail
    content: Mapped[str] = mapped_column(Text)

    # No Python, o status é MessageStatus: o mypy acusa erro de digitação como "recieved".
    status: Mapped[MessageStatus] = mapped_column(
        text_enum(MessageStatus, 20),
        default=MessageStatus.RECEIVED,
        server_default=MessageStatus.RECEIVED.value,
    )

    # Preenchidos pela classificação. Nulos até a mensagem ser classificada.
    # Os tamanhos (40, 20, 40) são os mesmos da primeira migration: tipar com enum
    # não muda nada no banco (o `alembic check` confirma).
    category: Mapped[Category | None] = mapped_column(text_enum(Category, 40), index=True)
    priority: Mapped[Priority | None] = mapped_column(text_enum(Priority, 20), index=True)
    subject: Mapped[str | None] = mapped_column(String(80))
    suggested_reply: Mapped[str | None] = mapped_column(Text)
    department: Mapped[Department | None] = mapped_column(text_enum(Department, 40))

    # Quem classificou: o modelo de IA e a versão do prompt usados. Servem de auditoria
    # e para comparar prompts na etapa 5. Nulos até a mensagem ser classificada.
    model: Mapped[str | None] = mapped_column(String(80))
    prompt_version: Mapped[str | None] = mapped_column(String(20))

    # Controle de falhas.
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)

    # Horário em que um processo reservou a mensagem (status `processing`). Serve de trava
    # com prazo: se o processo morrer, outro retoma depois de PROCESSING_LEASE_MINUTES. E de
    # "cerca": só grava o resultado quem ainda tem este mesmo horário.
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Quando uma pessoa encaminhou a mensagem (status `routed`, PATCH /messages/{id}/route).
    routed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Datas com fuso horário. O valor inicial (server_default) é preenchido pelo banco.
    # created_at tem índice porque a listagem ordena das mais novas para as mais antigas.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    # Atenção: o onupdate é aplicado pelo SQLAlchemy, não pelo banco. Um UPDATE feito
    # direto no banco (fora do Python) não atualiza o updated_at; para isso seria
    # preciso um trigger no Postgres.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# Tamanho máximo do nome de um usuário: a coluna e o comando app.create_user usam o mesmo.
USER_NAME_MAX_LENGTH = 120


class User(Base):
    """Pessoa da equipe que entra no painel (etapa 6). Criada pelo comando app.create_user."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(USER_NAME_MAX_LENGTH))
    # Sempre gravado em minúsculas (app/users.py): "Ana@X.com" e "ana@x.com" são a mesma
    # pessoa, e o índice único impede duas contas com o mesmo e-mail.
    email: Mapped[str] = mapped_column(String(254), unique=True)
    # Nunca a senha: só o hash Argon2 dela (app/auth.py), que não dá para desfazer.
    password_hash: Mapped[str] = mapped_column(String(255))
    # Desativar (em vez de apagar) tira o acesso na hora e mantém o histórico de quem
    # encaminhou o quê (etapa 6, T4).
    is_active: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
