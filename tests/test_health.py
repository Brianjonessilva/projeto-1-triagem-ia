from fastapi.testclient import TestClient

from app import __version__


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "app": "Triagem IA",
        "version": __version__,
        "environment": "test",
    }


def test_docs_are_available(client: TestClient) -> None:
    # A documentação interativa da API (Swagger) é gerada pelo FastAPI.
    assert client.get("/docs").status_code == 200
