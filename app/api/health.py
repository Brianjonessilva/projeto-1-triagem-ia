"""Health check: rota simples que diz se a aplicação está no ar.

Serviços de hospedagem e monitoramento chamam esta rota de tempos em tempos.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app import __version__
from app.config import Settings, get_settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    app: str
    version: str
    environment: str


@router.get("/health")
def health(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    # A configuração chega por injeção de dependência (Depends), e não por import direto.
    # Assim, nos testes, dá para trocar a configuração sem mexer neste código.
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=__version__,
        environment=settings.environment,
    )
