from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app


def test_app_uses_the_settings_it_receives(test_settings: Settings) -> None:
    # Os testes precisam montar a aplicação com a configuração de teste, nunca com o .env.
    settings = test_settings.model_copy(
        update={"database_url": SecretStr("postgresql+psycopg://teste:teste@127.0.0.1:1/teste")}
    )

    # O engine é criado ao ligar a aplicação, mas só conecta no primeiro uso:
    # por isso o teste roda mesmo sem banco nesse endereço.
    with TestClient(create_app(settings)) as client:
        engine_url = client.app.state.session_factory.kw["bind"].url  # type: ignore[attr-defined]

    assert engine_url.username == "teste"
    assert engine_url.database == "teste"
