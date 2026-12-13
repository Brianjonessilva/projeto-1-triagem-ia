"""Ponto de entrada da aplicação. Rode com: uv run uvicorn app.main:app --reload"""

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request, status
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import __version__
from app.api.health import router as health_router
from app.api.messages import router as messages_router
from app.auth import LoginRequired
from app.claude_classifier import build_classifier
from app.config import Settings, get_settings
from app.db import create_db_engine, create_session_factory
from app.login import router as login_router
from app.panel import router as panel_router
from app.security_headers import SecurityHeadersMiddleware

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Nome do cookie da sessão no navegador.
SESSION_COOKIE = "triagem_sessao"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Roda uma vez ao ligar a aplicação (antes do yield) e uma vez ao desligar (depois)."""
    # Usa a configuração recebida pelo create_app (nos testes, a configuração de teste).
    engine = create_db_engine(app.state.settings)
    app.state.session_factory = create_session_factory(engine)
    yield
    # Ao desligar, fecha as conexões abertas com o banco.
    engine.dispose()


def session_secret(settings: Settings) -> str:
    """A chave que assina o cookie de sessão. Sem ela configurada, sorteia uma (fora de produção).

    Em produção a configuração já recusa a falta da chave (veja app/config.py).
    """
    if settings.session_secret_key is not None:
        return settings.session_secret_key.get_secret_value()
    logger.warning(
        "SESSION_SECRET_KEY não configurada: usando uma chave sorteada agora. "
        "Todo mundo precisa entrar de novo no painel quando a aplicação reiniciar, e o "
        "login falha com mais de um processo (--workers), porque cada um sorteia a sua."
    )
    return secrets.token_urlsafe(48)


async def redirect_to_login(request: Request, exc: Exception) -> Response:
    """Página que exige login, acessada sem login: manda para /login e volta depois."""
    assert isinstance(exc, LoginRequired)
    login_url = f"/login?next={quote(exc.next_path, safe='')}"
    if request.headers.get("HX-Request"):
        # Pedido feito pelo HTMX (um pedaço de página): um redirecionamento comum colocaria
        # a página de login inteira dentro desse pedaço. O cabeçalho HX-Redirect pede ao
        # HTMX que troque a página toda.
        return Response(
            status_code=status.HTTP_401_UNAUTHORIZED, headers={"HX-Redirect": login_url}
        )
    return RedirectResponse(login_url, status_code=status.HTTP_303_SEE_OTHER)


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
    # Sessão do painel num cookie assinado (veja app/auth.py).
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret(settings),
        session_cookie=SESSION_COOKIE,
        max_age=settings.session_max_age_hours * 3600,
        same_site="lax",
        # Em produção o cookie só viaja por HTTPS: numa rede aberta (wi-fi de café),
        # ninguém o copia no caminho. No seu computador é HTTP, então fica desligado.
        https_only=settings.environment == "production",
    )
    # Adicionado por último = o mais de fora: os cabeçalhos valem para toda resposta,
    # inclusive os redirecionamentos para /login (veja app/security_headers.py).
    app.add_middleware(SecurityHeadersMiddleware, https_only=settings.environment == "production")
    app.add_exception_handler(LoginRequired, redirect_to_login)
    app.include_router(health_router)
    app.include_router(messages_router)
    app.include_router(login_router)
    app.include_router(panel_router)
    # CSS e JavaScript do painel, servidos como arquivos (sem passar por uma rota Python).
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
