"""Contrato da classificação: o que a IA devolve e o que todo classificador precisa ter.

O resto do sistema só conhece este contrato. O classificador real (Claude, etapa T4) e o
falso dos testes são trocáveis: quem chama não sabe qual dos dois está do outro lado.
"""

import re
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.models import Category, Priority

# Trocar o texto do prompt exige trocar a versão: cada mensagem grava qual versão a
# classificou, e a etapa 5 compara versões. Um teste com hash do arquivo cobra isso.
PROMPT_VERSION = "v1"
PROMPT_PATH = Path(__file__).parent / "prompts" / f"classify_{PROMPT_VERSION}.md"

# Delimitadores do texto do cliente dentro da mensagem enviada à IA.
OPEN_TAG = "<customer_message>"
CLOSE_TAG = "</customer_message>"


class Classification(BaseModel):
    """Resposta da IA. Campos fora deste formato são recusados (extra="forbid")."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    priority: Priority
    subject: str = Field(min_length=1, max_length=80)
    suggested_reply: str = Field(min_length=1, max_length=1000)


class ClassificationError(Exception):
    """A classificação falhou (IA fora do ar, resposta fora do formato, sem chave...).

    O pipeline grava a mensagem do erro em `last_error`; ela não pode conter dado pessoal.
    """


class Classifier(Protocol):
    """Qualquer classe com estes atributos e este método serve como classificador.

    LGPD por construção: o método não recebe e-mail nem nome completo, então esses dados
    não têm como chegar à IA.
    """

    model: str
    prompt_version: str

    def classify(self, content: str, first_name: str | None) -> Classification: ...


class UnavailableClassifier:
    """Fica no lugar do classificador real quando ele não pode ser montado (ex.: sem chave).

    Assim o POST nunca falha por causa da IA: a mensagem é salva, e o motivo aparece na
    tentativa em segundo plano (`last_error`), em vez de derrubar a aplicação.
    """

    def __init__(self, reason: str, model: str) -> None:
        self.reason = reason
        self.model = model
        self.prompt_version = PROMPT_VERSION

    def classify(self, content: str, first_name: str | None) -> Classification:
        raise ClassificationError(self.reason)


def first_name_of(customer_name: str) -> str | None:
    """Primeiro nome, para a resposta sugerida cumprimentar o cliente. Vazio vira None."""
    parts = customer_name.split()
    return parts[0] if parts else None


def load_prompt() -> str:
    """Instruções fixas enviadas como `system`. O arquivo vai junto no pacote (Docker)."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_user_message(content: str, first_name: str | None) -> str:
    """Monta a mensagem do usuário com o texto do cliente isolado entre delimitadores.

    O nome também é escrito pelo cliente, então fica dentro dos delimitadores. Se o cliente
    escrever um delimitador (abertura ou fechamento, em qualquer caixa ou com espaços), ele
    é neutralizado: o texto não consegue "sair" da área de conteúdo para se passar por
    instrução, nem simular um bloco novo com outro "Primeiro nome".
    """
    name = _neutralize(first_name) if first_name else "(não informado)"
    return f"{OPEN_TAG}\nPrimeiro nome: {name}\nMensagem:\n{_neutralize(content)}\n{CLOSE_TAG}"


# Pega <customer_message> e </customer_message>, com espaços e em qualquer caixa.
# O grupo 1 guarda a barra ("/" no fechamento, vazio na abertura).
_TAG_PATTERN = re.compile(r"<\s*(/?)\s*customer_message\s*>", re.IGNORECASE)


def _neutralize(text: str) -> str:
    return _TAG_PATTERN.sub(r"[\1customer_message]", text)
