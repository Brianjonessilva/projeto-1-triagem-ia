"""Painel da equipe: páginas HTML montadas no servidor (etapa 6).

Como funciona, para quem nunca usou Jinja2 + HTMX:

- **Jinja2** preenche modelos HTML com dados do Python (veja app/templating.py).
- **HTMX** é um script pequeno, carregado no layout, que deixa um elemento HTML pedir um pedaço
  de página ao servidor e trocar só aquele pedaço, sem recarregar tudo. Ele entra de verdade
  na lista de mensagens (T5): trocar um filtro vai buscar só as linhas novas da tabela.

Toda página daqui exige login (`user: CurrentUser`): sem ele, a pessoa vai para /login.

As páginas ficam fora da documentação da API (`include_in_schema=False`): o Swagger descreve
a API em JSON, e o painel é para pessoas, não para outros sistemas.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.auth import CurrentUser
from app.templating import templates

router = APIRouter(prefix="/painel", include_in_schema=False)


@router.get("", response_class=HTMLResponse)
def panel_home(request: Request, user: CurrentUser) -> HTMLResponse:
    # O Jinja2 recebe o nome do modelo e um "contexto": as variáveis que o modelo pode usar.
    # `user` vai para o cabeçalho (nome de quem entrou e o botão de sair).
    return templates.TemplateResponse(
        request, "painel/inicio.html", {"title": "Painel", "user": user}
    )
