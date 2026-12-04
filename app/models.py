"""Modelos do banco de dados: cada classe é uma tabela."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MessageStatus(StrEnum):
    """Etapas por que uma mensagem passa. Nesta etapa, toda mensagem nasce `received`.

    Os outros estados entram em uso nas próximas etapas (classificação e resiliência).
    """

    RECEIVED = "received"
    CLASSIFIED = "classified"
    RETRY_PENDING = "retry_pending"
    NEEDS_REVIEW = "needs_review"
    ROUTED = "routed"


class Message(Base):
    __tablename__ = "messages"

    # UUID em vez de 1, 2, 3...: não revela quantas mensagens existem e não deixa
    # alguém adivinhar o id da mensagem de outro cliente.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    # Dados enviados pelo cliente.
    customer_name: Mapped[str] = mapped_column(String(120))
    customer_email: Mapped[str] = mapped_column(String(254))  # 254: limite de um e-mail
    content: Mapped[str] = mapped_column(Text)

    # No banco, o status é texto (VARCHAR), e não ENUM do Postgres: incluir um estado novo
    # depois não exige migration. No Python, é MessageStatus: o mypy acusa erro de
    # digitação como "recieved". values_callable grava o valor ("received"), não o nome
    # do membro ("RECEIVED").
    status: Mapped[MessageStatus] = mapped_column(
        Enum(
            MessageStatus,
            native_enum=False,
            length=20,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        default=MessageStatus.RECEIVED,
        server_default=MessageStatus.RECEIVED.value,
        index=True,
    )

    # Preenchidos pela IA a partir da etapa 3. Por enquanto, ficam nulos.
    category: Mapped[str | None] = mapped_column(String(40), index=True)
    priority: Mapped[str | None] = mapped_column(String(20), index=True)
    subject: Mapped[str | None] = mapped_column(String(80))
    suggested_reply: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(String(40))

    # Controle de falhas (usados na etapa 4).
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)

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
