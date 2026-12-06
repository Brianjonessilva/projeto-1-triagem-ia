"""Conexão com o banco de dados (SQLAlchemy 2.0)."""

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine, MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import Settings

# Padrão de nomes para índices e restrições (chave primária, única, estrangeira...).
# Sem isso, o Postgres inventa nomes, e as migrations do Alembic ficam imprevisíveis
# quando precisam apagar ou renomear uma restrição.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Classe-mãe de todos os modelos. Cada subclasse vira uma tabela."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def create_db_engine(settings: Settings) -> Engine:
    # O engine guarda um "pool" de conexões abertas e reaproveita entre requisições.
    # Criar o engine não conecta ainda: a conexão só abre no primeiro uso.
    # pool_pre_ping testa a conexão antes de usar, para não falhar se o banco reiniciou.
    # connect_timeout: se o banco não responder em 5 s, dá erro em vez de travar para sempre.
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False: depois do commit, o objeto continua com os dados
    # carregados, e a rota consegue devolvê-lo na resposta sem nova consulta ao banco.
    return sessionmaker(bind=engine, expire_on_commit=False)


def get_session(request: Request) -> Iterator[Session]:
    """Dependência do FastAPI: uma sessão por requisição, fechada ao final.

    Nos testes, esta dependência é trocada por uma sessão ligada ao banco de teste.
    """
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session


def get_session_factory(request: Request) -> sessionmaker[Session]:
    """Dependência do FastAPI: a fábrica de sessões, para tarefas em segundo plano.

    A tarefa roda depois que a resposta saiu, quando a sessão da requisição já fechou;
    por isso ela recebe a fábrica e abre a própria sessão.
    """
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    return session_factory
