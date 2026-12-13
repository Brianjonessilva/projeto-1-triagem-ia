"""Acesso ao banco para usuários do painel (etapa 6). Mesmo papel do app/repository.py."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User
from app.passwords import hash_password

# Nome dado pela convenção de app/db.py (uq_<tabela>_<coluna>), o mesmo da migration.
EMAIL_UNIQUE_CONSTRAINT = "uq_users_email"


class EmailAlreadyUsed(Exception):
    """Já existe uma conta com este e-mail."""


def normalize_email(email: str) -> str:
    """E-mail em minúsculas e sem espaços nas pontas: a forma gravada e a buscada."""
    return email.strip().lower()


def create_user(session: Session, name: str, email: str, password: str) -> User:
    user = User(
        name=name.strip(),
        email=normalize_email(email),
        password_hash=hash_password(password),
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as error:
        # Quem garante o e-mail único é o índice do banco, e não um SELECT antes:
        # dois cadastros ao mesmo tempo passariam pelos dois SELECTs.
        session.rollback()
        # Só a violação do índice do e-mail vira "já usado"; outro erro segue como é.
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if constraint == EMAIL_UNIQUE_CONSTRAINT:
            raise EmailAlreadyUsed(user.email) from error
        raise
    return user


def get_user_by_email(session: Session, email: str) -> User | None:
    return session.scalar(select(User).where(User.email == normalize_email(email)))


def get_user(session: Session, user_id: uuid.UUID) -> User | None:
    return session.get(User, user_id)
