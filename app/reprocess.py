"""Comando de reprocessamento: `uv run python -m app.reprocess`.

Tenta de novo as mensagens paradas (`retry_pending`, `received` órfã, `processing` vencida).
Pode rodar sozinho de tempos em tempos (cron ou Agendador de Tarefas do Windows).

Código de saída: 0 = terminou; 1 = parou por erro de configuração (chave, créditos...),
que precisa de uma pessoa arrumando antes de rodar de novo; 2 = falha inesperada (banco
fora do ar, configuração inválida...).
"""

import logging
import traceback

from app.claude_classifier import build_classifier
from app.config import Settings, get_settings
from app.db import create_db_engine, create_session_factory
from app.services.reprocess import ReprocessSummary, reprocess_pending

logger = logging.getLogger(__name__)


def format_summary(summary: ReprocessSummary) -> str:
    lines = [
        "Reprocessamento concluído.",
        f"  Processadas:    {summary.processed}",
        f"  Classificadas:  {summary.classified}",
        f"  Para tentar de novo (retry_pending): {summary.retry_pending}",
        f"  Para revisão humana (needs_review):  {summary.needs_review}",
        f"  Ignoradas:      {summary.skipped}",
        f"  Com erro:       {summary.errors}",
    ]
    if summary.unresolved_suspect:
        lines.append(
            "Aviso: uma mensagem teve erro de configuração e não houve outra para confirmar "
            "se o problema era dela. Se repetir, confira a chave e os créditos da IA."
        )
    if summary.stopped_by_config:
        lines.append(
            "ATENÇÃO: parou por erro de configuração (chave, créditos ou modelo). "
            "As mensagens restantes não foram tocadas. Corrija e rode de novo."
        )
    return "\n".join(lines)


def main(settings: Settings | None = None) -> int:
    """Monta o banco e o classificador real, reprocessa e imprime o resumo."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = settings or get_settings()
        engine = create_db_engine(settings)
        try:
            summary = reprocess_pending(
                create_session_factory(engine), build_classifier(settings), settings
            )
        finally:
            engine.dispose()
    except Exception as exc:
        # Só o tipo e o traceback do código, sem a mensagem do erro: ela pode trazer o
        # endereço do banco (com senha) ou texto de cliente (LGPD).
        frames = "".join(traceback.format_tb(exc.__traceback__))
        logger.error(
            "reprocessamento falhou (%s)\nTraceback (sem a mensagem do erro):\n%s",
            type(exc).__name__,
            frames,
        )
        print(f"Falha inesperada no reprocessamento ({type(exc).__name__}). Veja o log.")
        return 2
    print(format_summary(summary))
    return 1 if summary.stopped_by_config else 0


if __name__ == "__main__":
    raise SystemExit(main())
