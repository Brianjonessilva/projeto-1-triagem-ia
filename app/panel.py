"""Painel da equipe: páginas HTML montadas no servidor (etapa 6).

Como funciona, para quem nunca usou Jinja2 + HTMX:

- **Jinja2** é um sistema de modelos (templates). Um modelo é um arquivo HTML com lacunas,
  como `{{ title }}`, que o Python preenche antes de mandar a página ao navegador. Os modelos
  ficam em `app/templates/`. O `base.html` é o layout comum (cabeçalho, CSS, scripts) e cada
  página "estende" esse layout, preenchendo só o miolo (o bloco `content`).
- **HTMX** é um script pequeno, carregado no layout, que deixa um elemento HTML pedir um pedaço
  de página ao servidor e trocar só aquele pedaço, sem recarregar tudo. Ele entra de verdade
  na lista de mensagens (T5): trocar um filtro vai buscar só as linhas novas da tabela.

As páginas ficam fora da documentação da API (`include_in_schema=False`): o Swagger descreve
a API em JSON, e o painel é para pessoas, não para outros sistemas.
"""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

# Um só objeto para todas as páginas. O Jinja2 escapa o HTML das variáveis por padrão
# (arquivos .html): um texto de cliente com "<script>" aparece como texto, não executa.
templates = Jinja2Templates(directory=TEMPLATES_DIR)

router = APIRouter(prefix="/painel", include_in_schema=False)


@router.get("", response_class=HTMLResponse)
def panel_home(request: Request) -> HTMLResponse:
    # O Jinja2 recebe o nome do modelo e um "contexto": as variáveis que o modelo pode usar.
    # O request vai junto porque o modelo pode precisar dele (ex.: montar links).
    return templates.TemplateResponse(request, "painel/inicio.html", {"title": "Painel"})
