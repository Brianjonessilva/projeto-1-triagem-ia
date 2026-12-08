"""Reprocessamento: tenta de novo as mensagens que ficaram paradas (comando `app.reprocess`).

Quem entra: `retry_pending` (a IA falhou), `received` órfã (a aplicação reiniciou antes de
classificar) e `processing` com a reserva vencida (o processo morreu no meio).

Cada mensagem passa pelo mesmo `classify_message` do POST, uma por vez. A segurança contra
dois reprocessamentos ao mesmo tempo vem do UPDATE condicional do `claim_message`, não da
seleção (veja `repository.select_reprocess_candidates`).

Erro de configuração (chave, créditos...) e a "mensagem envenenada":
- Um erro `config` na mensagem A pode ser do sistema (vale para todas) ou só de A (um texto
  que a IA recusa de um jeito que parece configuração). Para não gastar chamadas à toa nem
  mandar mensagens boas para revisão, A fica "suspeita" (continua em `retry_pending`) e a
  PRÓXIMA mensagem realmente processada decide:
  - outro erro `config`: o problema é do sistema, e o lote PARA (as que sobraram ficam
    intocadas);
  - classificada: o problema era de A, que vai para `needs_review` com o motivo, e o lote
    continua;
  - qualquer outro resultado não decide: A segue suspeita até a próxima.
- Se o lote acabar com A ainda suspeita (sem parar por config), procura outra prova de que
  o sistema funciona: alguma mensagem classificada neste lote (antes ou depois de A) ou uma
  classificada no banco nos últimos `orphan_after_minutes` (cobre as feitas pelo POST, caso
  comum de A sozinha na fila). Com prova, A vai para `needs_review`; sem prova, continua em
  `retry_pending` (`unresolved_suspect`). Sem isso, A gastaria uma chamada à IA a cada
  execução para sempre, já que erro de configuração não soma `attempts`.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.classification import Classifier
from app.config import Settings
from app.services.classification import ClassificationPolicy, Outcome, classify_message

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 100


@dataclass
class ReprocessSummary:
    """Quantas mensagens deram cada resultado. `processed` é a soma das demais contagens."""

    processed: int = 0
    classified: int = 0
    retry_pending: int = 0
    needs_review: int = 0
    skipped: int = 0
    errors: int = 0
    # O lote parou porque dois erros de configuração seguidos mostraram um problema do
    # sistema. As mensagens que sobraram não foram tocadas.
    stopped_by_config: bool = False
    # O lote acabou com uma mensagem suspeita (erro `config`) sem veredito: ela segue em
    # `retry_pending`. Se o aviso se repetir, confira a chave e os créditos.
    unresolved_suspect: bool = False


REASON_NEXT = "outra foi classificada em seguida"
REASON_BATCH = "outra foi classificada neste lote"
REASON_RECENT = "o sistema classificou outra mensagem recentemente"


def _poisoned_reason(proof: str, original_error: str | None) -> str:
    detail = original_error or "motivo não registrado"
    return f"erro de configuração só nesta mensagem; {proof}: {detail}"


def reprocess_pending(
    session_factory: sessionmaker[Session],
    classifier: Classifier,
    settings: Settings,
    limit: int = DEFAULT_LIMIT,
) -> ReprocessSummary:
    """Reprocessa até `limit` mensagens paradas, da mais antiga para a mais nova."""
    policy = ClassificationPolicy.from_settings(settings)
    with session_factory() as session:
        message_ids = repository.select_reprocess_candidates(
            session,
            orphan_after=timedelta(minutes=settings.orphan_after_minutes),
            lease=policy.lease,
            limit=limit,
        )

    summary = ReprocessSummary()
    suspect: uuid.UUID | None = None  # mensagem com erro `config` ainda sem veredito
    for message_id in message_ids:
        outcome = classify_message(session_factory, classifier, message_id, policy)
        summary.processed += 1

        if outcome is Outcome.CONFIG_ERROR:
            summary.retry_pending += 1  # a mensagem ficou em retry_pending, sem somar attempts
            if suspect is not None:
                summary.stopped_by_config = True
                logger.error("dois erros de configuração seguidos: lote interrompido")
                break
            suspect = message_id
            continue

        if outcome is Outcome.CLASSIFIED and suspect is not None:
            _send_suspect_to_review(session_factory, suspect, summary, REASON_NEXT)
            suspect = None

        _count(summary, outcome)

    if suspect is not None and not summary.stopped_by_config:
        _decide_leftover_suspect(session_factory, suspect, summary, settings)
    return summary


def _decide_leftover_suspect(
    session_factory: sessionmaker[Session],
    suspect: uuid.UUID,
    summary: ReprocessSummary,
    settings: Settings,
) -> None:
    """Fim do lote com suspeita sem veredito: usa outra prova de que o sistema funciona."""
    proof: str | None = REASON_BATCH if summary.classified > 0 else None
    if proof is None:
        try:
            with session_factory() as session:
                recent = repository.has_recent_classification(
                    session, timedelta(minutes=settings.orphan_after_minutes)
                )
        except Exception as exc:
            logger.error("não foi possível buscar classificação recente (%s)", type(exc).__name__)
            recent = False
        proof = REASON_RECENT if recent else None
    if proof is not None:
        # Se não moveu (alguém mexeu nela por fora), não é mais "sem veredito": sem aviso.
        _send_suspect_to_review(session_factory, suspect, summary, proof)
        return
    summary.unresolved_suspect = True
    logger.warning("lote acabou com mensagem suspeita sem veredito: %s", suspect)


def _count(summary: ReprocessSummary, outcome: Outcome) -> None:
    match outcome:
        case Outcome.CLASSIFIED:
            summary.classified += 1
        case Outcome.RETRY_PENDING:
            summary.retry_pending += 1
        case Outcome.NEEDS_REVIEW:
            summary.needs_review += 1
        case Outcome.SKIPPED:
            summary.skipped += 1
        case Outcome.ERROR:
            summary.errors += 1
        case Outcome.CONFIG_ERROR:  # tratado antes, em reprocess_pending
            raise ValueError("CONFIG_ERROR não é contado aqui")


def _send_suspect_to_review(
    session_factory: sessionmaker[Session],
    message_id: uuid.UUID,
    summary: ReprocessSummary,
    proof: str,
) -> bool:
    """Move a suspeita para `needs_review` e corrige a contagem (era retry_pending).

    Se o UPDATE não pegar nada (alguém mexeu na mensagem por fora), ela continua contada em
    `retry_pending`: o resumo conta o que ESTA execução fez, e ela terminou em retry_pending.
    """
    try:
        with session_factory() as session:
            message = repository.get_message(session, message_id)
            original = message.last_error if message is not None else None
            moved = repository.send_to_review_if_retry_pending(
                session, message_id, _poisoned_reason(proof, original)
            )
    except Exception as exc:
        # Não derruba o lote: a mensagem fica em retry_pending e entra no próximo comando.
        # Sem a mensagem do erro no log (pode trazer dado do cliente, LGPD).
        logger.error("não foi possível mover a suspeita para revisão (%s)", type(exc).__name__)
        return False
    if moved:
        summary.retry_pending -= 1
        summary.needs_review += 1
        logger.warning(
            "mensagem enviada para revisão (erro de configuração só nela): %s", message_id
        )
    return moved
