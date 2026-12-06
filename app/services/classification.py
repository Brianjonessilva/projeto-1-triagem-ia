"""Pipeline da classificação: roda em segundo plano, depois que o POST já respondeu.

Fluxo: abre a própria sessão do banco, carrega a mensagem, pede a classificação, aplica a
regra de departamento e grava o resultado. Se algo falhar, grava a causa na mensagem
(`attempts` e `last_error`) e ela continua `received`. A etapa 4 decide entre tentar de
novo (`retry_pending`) e mandar para revisão (`needs_review`).
"""

import logging
import traceback
import uuid

from sqlalchemy.orm import Session, sessionmaker

from app import repository
from app.classification import ClassificationError, Classifier, first_name_of
from app.models import MessageStatus
from app.routing import department_for

logger = logging.getLogger(__name__)


def classify_message(
    session_factory: sessionmaker[Session], classifier: Classifier, message_id: uuid.UUID
) -> None:
    """Classifica uma mensagem já salva. Nunca lança exceção: quem chama é o BackgroundTasks,
    e uma exceção ali só sumiria num log, deixando a mensagem parada sem explicação.

    Abre a própria sessão porque a da requisição já fechou quando a resposta saiu.
    """
    try:
        with session_factory() as session:
            _classify(session, classifier, message_id)
    except Exception as exc:
        # Último recurso: falhou até o registro da falha (ex.: banco fora do ar).
        _log_without_text("não foi possível classificar nem registrar a falha", message_id, exc)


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


def _classify(session: Session, classifier: Classifier, message_id: uuid.UUID) -> None:
    message = repository.get_message(session, message_id)
    if message is None:
        logger.warning("mensagem não encontrada para classificar: %s", message_id)
        return
    if message.status is not MessageStatus.RECEIVED:
        # Já foi classificada (ou está em outra etapa): não gasta outra chamada à IA.
        return

    try:
        result = classifier.classify(message.content, first_name_of(message.customer_name))
    except ClassificationError as exc:
        # A mensagem do ClassificationError não tem dado pessoal (contrato em classification.py).
        repository.record_classification_failure(session, message, str(exc))
        logger.warning("classificação falhou (%s): %s", message_id, exc)
        return
    except Exception as exc:
        # Erro que ninguém previu (bug, biblioteca). Grava só o tipo do erro: o texto dele
        # pode conter o conteúdo da mensagem.
        repository.record_classification_failure(
            session, message, f"erro inesperado na classificação ({type(exc).__name__})"
        )
        _log_without_text("erro inesperado ao classificar", message_id, exc)
        return

    try:
        repository.save_classification(
            session,
            message,
            result,
            department=department_for(result.category),
            model=classifier.model,
            prompt_version=classifier.prompt_version,
        )
    except Exception as exc:
        # A IA respondeu, mas gravar falhou (ex.: erro no commit). Sem isto, a mensagem
        # ficaria `received` sem nenhum registro do motivo. Se o banco estiver fora do ar,
        # o registro também falha, e o except de `classify_message` loga.
        session.rollback()
        repository.record_classification_failure(
            session, message, f"erro ao gravar a classificação ({type(exc).__name__})"
        )
        _log_without_text("erro ao gravar a classificação", message_id, exc)
