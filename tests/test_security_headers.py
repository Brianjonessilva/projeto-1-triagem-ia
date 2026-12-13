"""Cabeçalhos de segurança (app/security_headers.py): valem sem banco."""

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app
from app.security_headers import DEFAULT_CSP, PANEL_CSP


def test_panel_pages_get_the_full_policy(client: TestClient) -> None:
    response = client.get("/login")

    headers = response.headers
    assert headers["content-security-policy"] == PANEL_CSP
    assert "script-src 'self'" in PANEL_CSP
    assert "frame-ancestors 'none'" in PANEL_CSP
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "same-origin"


def test_redirect_to_login_also_gets_the_headers(client: TestClient) -> None:
    response = client.get("/painel", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["content-security-policy"] == PANEL_CSP


def test_api_and_docs_only_forbid_frames(client: TestClient) -> None:
    # A documentação (/docs) carrega scripts de um CDN: a política completa a quebraria.
    docs = client.get("/docs")
    health = client.get("/health")

    assert docs.status_code == 200
    assert docs.headers["content-security-policy"] == DEFAULT_CSP
    assert health.headers["content-security-policy"] == DEFAULT_CSP
    assert health.headers["x-frame-options"] == "DENY"
    assert health.headers["x-content-type-options"] == "nosniff"


def test_hsts_only_in_production(client: TestClient, test_settings: Settings) -> None:
    assert "strict-transport-security" not in client.get("/health").headers

    production = test_settings.model_copy(
        update={"environment": "production", "session_secret_key": SecretStr("k" * 40)}
    )
    with TestClient(create_app(production)) as production_client:
        response = production_client.get("/health")

    assert response.headers["strict-transport-security"] == "max-age=31536000"


def test_panel_layout_works_under_the_policy(client: TestClient) -> None:
    html = client.get("/login").text

    # Nada embutido que a política bloquearia: nem <style>, nem style="", nem onclick.
    assert "<style" not in html
    assert "style=" not in html
    assert " on" + "click=" not in html
    # O HTMX não injeta o <style> dele nem roda código de atributos (eval).
    assert '"includeIndicatorStyles": false' in html
    assert '"allowEval": false' in html
