from fastapi.testclient import TestClient


def test_panel_home_renders_the_layout(client: TestClient) -> None:
    response = client.get("/painel")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    # A página estende o layout: título preenchido, CSS e HTMX carregados.
    assert "<title>Painel · Triagem IA</title>" in html
    assert 'href="/static/vendor/pico.min.css"' in html
    assert 'src="/static/vendor/htmx.min.js"' in html
    # Comentários do Jinja2 não chegam ao navegador.
    assert "{#" not in html


def test_panel_static_files_are_served(client: TestClient) -> None:
    css = client.get("/static/vendor/pico.min.css")
    js = client.get("/static/vendor/htmx.min.js")

    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]


def test_panel_is_not_part_of_the_api_docs(client: TestClient) -> None:
    # O Swagger descreve a API em JSON; as páginas do painel ficam de fora.
    paths = client.get("/openapi.json").json()["paths"]

    assert not any(path.startswith("/painel") for path in paths)
