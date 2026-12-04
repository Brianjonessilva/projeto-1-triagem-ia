"""Ponto de entrada da aplicação. Rode com: uv run uvicorn app.main:app --reload"""

from fastapi import FastAPI

from app import __version__
from app.api.health import router as health_router
from app.config import get_settings


def create_app() -> FastAPI:
    """Monta a aplicação. Ser uma função facilita criar apps separados nos testes."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Recebe mensagens de clientes, classifica assunto e prioridade com IA "
            "e encaminha para o departamento certo."
        ),
    )
    app.include_router(health_router)
    return app


app = create_app()
