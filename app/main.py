"""Ponto de entrada da aplicação. Rode com: uv run uvicorn app.main:app --reload"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.health import router as health_router
from app.api.messages import router as messages_router
from app.claude_classifier import build_classifier
from app.config import Settings, get_settings
from app.db import create_db_engine, create_session_factory
from app.panel import router as panel_router

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Roda uma vez ao ligar a aplicação (antes do yield) e uma vez ao desligar (depois)."""
    # Usa a configuração recebida pelo create_app (nos testes, a configuração de teste).
    engine = create_db_engine(app.state.settings)
    app.state.session_factory = create_session_factory(engine)
    yield
    # Ao desligar, fecha as conexões abertas com o banco.
    engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Monta a aplicação. Ser uma função facilita criar apps separados nos testes.

    Sem argumento, lê a configuração do ambiente (.env). Os testes passam a própria.
    """
    settings = settings or get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Recebe mensagens de clientes, classifica assunto e prioridade com IA "
            "e encaminha para o departamento certo."
        ),
        lifespan=lifespan,
    )
    app.state.settings = settings
    # Montado uma vez e reaproveitado: o cliente da Anthropic guarda as conexões abertas.
    # Montar não chama a IA nem falha sem chave (vira o classificador indisponível).
    app.state.classifier = build_classifier(settings)
    app.include_router(health_router)
    app.include_router(messages_router)
    app.include_router(panel_router)
    # CSS e JavaScript do painel, servidos como arquivos (sem passar por uma rota Python).
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
