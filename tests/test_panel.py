"""Painel sem banco: layout, arquivos estáticos e o bloqueio de quem não entrou.

O painel com um usuário logado de verdade está em tests/integration/test_login.py.
"""

import pytest
from fastapi.testclient import TestClient


def test_login_page_renders_the_layout(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    # A página estende o layout: título preenchido, CSS e HTMX carregados.
    assert "<title>Entrar · Triagem IA</title>" in html
    assert 'href="/static/vendor/pico.min.css"' in html
    assert 'src="/static/vendor/htmx.min.js"' in html
    assert 'href="/static/painel.css"' in html
    # O tema é aplicado antes de a página aparecer: o script não pode ter "defer".
    assert '<script src="/static/theme.js"></script>' in html
    # A página começa pelo DOCTYPE: texto antes dele (ex.: um comentário do Jinja2 fechado
    # antes da hora) aparece na tela e joga o navegador no modo de compatibilidade.
    assert html.startswith("<!DOCTYPE html>")
    # Comentários do Jinja2 não chegam ao navegador, nem pedaços deles.
    assert "{#" not in html
    assert "#}" not in html
    # Sem login, o menu (com o botão Sair) não aparece...
    assert 'action="/logout"' not in html
    # ...mas a chave de tema sim: dá para escolher o tema já na tela de login.
    assert 'id="theme-toggle"' in html
    assert 'role="switch"' in html


def test_panel_without_login_redirects_to_login(client: TestClient) -> None:
    response = client.get("/painel?status=needs_review", follow_redirects=False)

    assert response.status_code == 303
    # Depois de entrar, a pessoa volta para a página (e os filtros) que tentou abrir.
    assert response.headers["location"] == "/login?next=%2Fpainel%3Fstatus%3Dneeds_review"


def test_htmx_request_without_login_asks_for_a_full_page_redirect(client: TestClient) -> None:
    response = client.get("/painel", headers={"HX-Request": "true"}, follow_redirects=False)

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/login?next=%2Fpainel"


def test_forged_session_cookie_is_ignored(client: TestClient) -> None:
    # Um cookie montado à mão, sem a assinatura certa, não vale como login.
    client.cookies.set("triagem_sessao", "eyJ1c2VyX2lkIjogIngifQ==.falso.falso")

    response = client.get("/painel", follow_redirects=False)

    assert response.status_code == 303


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/static/vendor/pico.min.css", "text/css"),
        ("/static/vendor/htmx.min.js", "javascript"),
        ("/static/painel.css", "text/css"),
        ("/static/theme.js", "javascript"),
    ],
)
def test_panel_static_files_are_served(client: TestClient, path: str, content_type: str) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert content_type in response.headers["content-type"]


def test_panel_is_not_part_of_the_api_docs(client: TestClient) -> None:
    # O Swagger descreve a API em JSON; as páginas do painel e do login ficam de fora.
    paths = client.get("/openapi.json").json()["paths"]

    assert not any(path.startswith(("/painel", "/login", "/logout")) for path in paths)
