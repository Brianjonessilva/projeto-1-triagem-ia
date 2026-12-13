"""Modelos Jinja2 do painel, compartilhados por todas as páginas (app/panel.py, app/login.py).

Jinja2 é um sistema de modelos: um arquivo HTML com lacunas, como `{{ title }}`, que o
Python preenche antes de mandar a página ao navegador. Os modelos ficam em app/templates/.
O `base.html` é o layout comum, e cada página o "estende", preenchendo só o miolo.
"""

from pathlib import Path

from fastapi.templating import Jinja2Templates

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

# Um só objeto para todas as páginas. O Jinja2 escapa o HTML das variáveis por padrão
# (arquivos .html): um texto de cliente com "<script>" aparece como texto, não executa.
templates = Jinja2Templates(directory=TEMPLATES_DIR)
