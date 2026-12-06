"""Ambiente do Alembic: diz onde está o banco e quais são os modelos.

O Alembic executa este arquivo a cada comando (upgrade, downgrade, revision...).
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

import app.models  # noqa: F401  (importar registra as tabelas no Base.metadata)
from app.config import get_settings
from app.db import Base

config = context.config

if config.config_file_name is not None:
    # disable_existing_loggers=False: o padrão (True) desliga todo logger que já existe.
    # Quando a migration roda dentro de outro processo (os testes de integração chamam
    # `command.upgrade`), os logs da aplicação sumiriam em silêncio.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Os modelos que o --autogenerate compara com o banco para escrever a migration.
target_metadata = Base.metadata


def get_database_url() -> str:
    """URL do banco: a passada direto ao Alembic (útil nos testes) ou a da aplicação.

    Assim existe uma única fonte da verdade (DATABASE_URL) e a senha não fica escrita
    no alembic.ini, que vai para o Git.
    """
    url = config.get_main_option("sqlalchemy.url")
    return url or get_settings().database_url.get_secret_value()


def run_migrations_offline() -> None:
    """Modo offline (`--sql`): não conecta, só imprime o SQL que seria executado.

    Útil para revisar o SQL ou entregá-lo a um DBA aplicar à mão.
    """
    context.configure(
        url=get_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Modo normal: conecta no banco e aplica as migrations."""
    # NullPool: o Alembic roda e termina, não precisa manter conexões guardadas.
    engine = create_engine(
        get_database_url(),
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": 5},
    )

    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        # No Postgres, cada migration roda dentro de uma transação: se der erro
        # no meio, nada fica aplicado pela metade.
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
