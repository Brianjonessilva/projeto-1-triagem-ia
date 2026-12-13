"""Páginas de entrar e sair do painel (etapa 6).

Não existe cadastro pela tela: quem cria contas é o comando `uv run python -m app.create_user`.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.auth import authenticate, current_user_or_none, login_user, logout_user, safe_next_path
from app.db import get_session
from app.passwords import MAX_PASSWORD_LENGTH
from app.templating import templates

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

SessionDep = Annotated[Session, Depends(get_session)]

# A mesma frase para e-mail desconhecido, senha errada e conta desativada (veja authenticate).
LOGIN_ERROR = "E-mail ou senha incorretos."


def render_login(
    request: Request, next_path: str, *, email: str = "", error: str | None = None
) -> HTMLResponse:
    # 401 quando o login falha: o navegador mostra a página do mesmo jeito, e o código
    # deixa a falha visível para testes e monitoramento.
    return templates.TemplateResponse(
        request,
        "login.html",
        {"title": "Entrar", "next": next_path, "email": email, "error": error},
        status_code=status.HTTP_401_UNAUTHORIZED if error else status.HTTP_200_OK,
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, session: SessionDep, next: str | None = None) -> Response:
    next_path = safe_next_path(next)
    if current_user_or_none(request, session) is not None:
        # Quem já entrou não precisa ver o formulário de novo.
        return RedirectResponse(next_path, status_code=status.HTTP_303_SEE_OTHER)
    return render_login(request, next_path)


@router.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    session: SessionDep,
    # Os campos chegam de um formulário HTML (Form), e não de um JSON.
    # Os limites de tamanho barram envios gigantes (veja MAX_PASSWORD_LENGTH).
    email: Annotated[str, Form(max_length=254)] = "",
    password: Annotated[str, Form(max_length=MAX_PASSWORD_LENGTH)] = "",
    next: Annotated[str, Form(max_length=2048)] = "",
) -> Response:
    next_path = safe_next_path(next)
    user = authenticate(session, email, password) if email and password else None
    if user is None:
        # Sem o e-mail no log: o registro serve para ver tentativas, não quem tentou.
        logger.info("login recusado")
        return render_login(request, next_path, email=email, error=LOGIN_ERROR)
    login_user(request, user)
    # 303 "See Other": depois de um POST, o navegador segue com um GET. Assim, apertar F5
    # na página seguinte não reenvia o formulário com a senha.
    return RedirectResponse(next_path, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/logout")
def logout(request: Request) -> RedirectResponse:
    # POST, e não um link (GET): um <img src="/logout"> em outro site não desloga ninguém.
    logout_user(request)
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
