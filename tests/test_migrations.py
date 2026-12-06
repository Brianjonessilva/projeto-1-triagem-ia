"""Testes das migrations que não precisam de banco: conferem a fila de arquivos.

Aplicar e desfazer as migrations num Postgres de verdade (e conferir que batem com os
modelos) fica para os testes de integração, junto com o banco no CI.
"""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parent.parent


def load_scripts() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(ROOT / "alembic.ini"))


def test_migrations_have_a_single_head() -> None:
    # Duas pessoas criando migrations ao mesmo tempo geram duas "pontas" (heads) na fila.
    # Aí o `alembic upgrade head` não sabe qual seguir e falha no deploy.
    # Este teste pega o problema antes, no CI.
    heads = load_scripts().get_heads()

    assert len(heads) == 1, f"mais de uma head: {heads}. Use `alembic merge`."
