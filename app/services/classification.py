"""Pipeline da classificação: roda em segundo plano (depois do POST) e no reprocessamento.

Fluxo de uma execução:
1. Reserva a mensagem (status `processing` + horário), numa transação curta. Se outro
   processo já reservou, sai sem chamar a IA: a mesma mensagem nunca é classificada duas vezes.
2. Chama a IA, sem nenhuma trava de banco aberta.
3. Grava o resultado só se ainda tiver a reserva (a "cerca"): se demorou além do prazo e
   outro processo retomou a mensagem, a gravação atrasada é descartada.

O que acontece em cada falha (o tipo vem do classificador, veja `FailureKind`):
- temporária: `attempts + 1`; no limite (`MAX_CLASSIFICATION_FAILURES`) vai para
  `needs_review`, senão `retry_pending`, para o reprocessamento tentar depois;
- inválida: `attempts + 1` e `needs_review` direto (repetir não muda a resposta);
- configuração: `retry_pending` sem somar `attempts` (o defeito é do sistema).

Sem tentativas em dobro: aqui não há laço de novas tentativas. Quem repete dentro de uma
chamada é só o SDK (até 3 requisições); a próxima execução só acontece no reprocessamento.
"""

import logging
import traceback
import uuid
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Self

from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.classification import ClassificationError, Classifier, FailureKind, first_name_of
from app.config import Settings
from app.models import MessageStatus
from app.routing import department_for

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClassificationPolicy:
    """Os limites da etapa 4 que o pipeline usa, lidos do Settings."""

    max_failures: int
    lease: timedelta

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            max_failures=settings.max_classification_failures,
            lease=timedelta(minutes=settings.processing_lease_minutes),
        )


class Outcome(StrEnum):
    """Como terminou uma execução. O reprocessamento (T4) usa isto para decidir se continua."""

    CLASSIFIED = "classified"
    RETRY_PENDING = "retry_pending"
    NEEDS_REVIEW = "needs_review"
    # Falha de configuração: a mensagem foi para `retry_pending` sem contar tentativa.
    CONFIG_ERROR = "config_error"
    # Nada feito: mensagem inexistente, já reservada por outro, ou reserva perdida no meio.
    # (Reserva vencida no limite de falhas não é SKIPPED: é NEEDS_REVIEW.)
    SKIPPED = "skipped"
    # Nem a falha pôde ser registrada (ex.: banco fora do ar). A reserva vence sozinha.
    ERROR = "error"


def classify_message(
    session_factory: sessionmaker[Session],
    classifier: Classifier,
    message_id: uuid.UUID,
    policy: ClassificationPolicy,
) -> Outcome:
    """Classifica uma mensagem já salva. Nunca lança exceção: no BackgroundTasks, uma exceção
    só sumiria num log, deixando a mensagem parada sem explicação.

    Abre a própria sessão porque a da requisição já fechou quando a resposta saiu.
    """
    try:
        with session_factory() as session:
            return _classify(session, classifier, message_id, policy)
    except Exception as exc:
        # Último recurso: falhou até o registro da falha (ex.: banco fora do ar). Se a
        # reserva chegou a ser feita, ela vence no prazo e o reprocessamento retoma.
        _log_without_text("não foi possível classificar nem registrar a falha", message_id, exc)
        return Outcome.ERROR


def _log_without_text(what: str, message_id: uuid.UUID, exc: Exception) -> None:
    """Loga o tipo do erro e o traceback (onde aconteceu), mas não a mensagem da exceção.

    A mensagem pode trazer o texto do cliente: um RuntimeError montado com o conteúdo, ou um
    erro do SQLAlchemy, que mostra os parâmetros do INSERT/UPDATE (assunto, resposta sugerida).
    Por isso o traceback é montado só com as linhas do código (`format_tb`), sem a
    mensagem da exceção (LGPD).
    """
    frames = "".join(traceback.format_tb(exc.__traceback__))
    logger.error(
        "%s (%s): %s\nTraceback (sem a mensagem do erro):\n%s",
        what,
        type(exc).__name__,
        message_id,
        frames,
    )


def _classify(
    session: Session, classifier: Classifier, message_id: uuid.UUID, policy: ClassificationPolicy
) -> Outcome:
    claim = repository.claim_message(session, message_id, policy.lease, policy.max_failures)
    if isinstance(claim, repository.SentToReview):
        # A reserva venceu já no limite de falhas: foi para needs_review sem chamar a IA.
        logger.warning("reserva vencida no limite de falhas, enviada para revisão: %s", message_id)
        return Outcome.NEEDS_REVIEW
    if claim is None:
        # Não existe, já foi classificada/encaminhada, ou outro processo está com ela.
        logger.info("mensagem indisponível para classificar (sem reserva): %s", message_id)
        return Outcome.SKIPPED

    try:
        result = classifier.classify(claim.content, first_name_of(claim.customer_name))
    except ClassificationError as exc:
        # A mensagem do ClassificationError não tem dado pessoal (contrato em classification.py).
        logger.warning("classificação falhou (%s, %s): %s", exc.kind, message_id, exc)
        return _record_failure(session, claim, str(exc), exc.kind, policy)
    except Exception as exc:
        # Erro que ninguém previu (bug, biblioteca): tratado como temporário, então cai em
        # `needs_review` pelo limite e nunca fica em laço. Grava só o tipo do erro.
        _log_without_text("erro inesperado ao classificar", message_id, exc)
        error = f"erro inesperado na classificação ({type(exc).__name__})"
        return _record_failure(session, claim, error, FailureKind.TRANSIENT, policy)

    try:
        saved = repository.save_classification(
            session,
            claim,
            result,
            department=department_for(result.category),
            model=classifier.model,
            prompt_version=classifier.prompt_version,
        )
    except Exception as exc:
        # A IA respondeu, mas gravar falhou (ex.: erro no commit). Sem isto, a mensagem
        # ficaria `processing` até o prazo vencer, sem registro do motivo. Se o banco estiver
        # fora do ar, o registro também falha, e o except de `classify_message` loga.
        session.rollback()
        _log_without_text("erro ao gravar a classificação", message_id, exc)
        error = f"erro ao gravar a classificação ({type(exc).__name__})"
        return _record_failure(session, claim, error, FailureKind.TRANSIENT, policy)

    if not saved:
        _log_lost_claim(message_id)
        return Outcome.SKIPPED
    return Outcome.CLASSIFIED


def _record_failure(
    session: Session,
    claim: repository.Claim,
    error: str,
    kind: FailureKind,
    policy: ClassificationPolicy,
) -> Outcome:
    status = repository.record_classification_failure(
        session,
        claim,
        error,
        count_attempt=kind is not FailureKind.CONFIG,
        force_review=kind is FailureKind.INVALID,
        max_failures=policy.max_failures,
    )
    if status is None:
        _log_lost_claim(claim.message_id)
        return Outcome.SKIPPED
    if kind is FailureKind.CONFIG:
        return Outcome.CONFIG_ERROR
    if status is MessageStatus.NEEDS_REVIEW:
        return Outcome.NEEDS_REVIEW
    return Outcome.RETRY_PENDING


def _log_lost_claim(message_id: uuid.UUID) -> None:
    logger.warning(
        "reserva perdida (prazo vencido e mensagem retomada por outro processo); "
        "resultado descartado: %s",
        message_id,
    )
