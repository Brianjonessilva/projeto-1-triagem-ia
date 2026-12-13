"""Contrato da classificação: o que a IA devolve e o que todo classificador precisa ter.

O resto do sistema só conhece este contrato. O classificador real (Claude, etapa T4) e o
falso dos testes são trocáveis: quem chama não sabe qual dos dois está do outro lado.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.models import Category, Priority

# Trocar o texto do prompt exige trocar a versão: cada mensagem grava qual versão a
# classificou, e a etapa 5 compara versões. Um teste com hash do arquivo cobra isso.
# Esta é a versão da PRODUÇÃO. A avaliação (evals/) pode pedir outra, sem mexer aqui.
PROMPT_VERSION = "v1"
PROMPTS_DIR = Path(__file__).parent / "prompts"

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


class FailureKind(StrEnum):
    """Por que a classificação falhou. Decide o que o pipeline faz com a mensagem (etapa 4)."""

    # A IA estava indisponível e pode voltar sozinha (tempo esgotado, conexão, 429, 5xx).
    # Só chega aqui depois que o SDK já tentou 3 vezes.
    TRANSIENT = "transient"
    # O problema é com ESTA mensagem: resposta fora do formato, recusa, texto grande demais.
    # Tentar de novo não muda o resultado.
    INVALID = "invalid"
    # O problema é do SISTEMA, não da mensagem: sem chave, chave recusada, sem créditos,
    # modelo inexistente. Vale para todas as mensagens até alguém arrumar.
    CONFIG = "config"


class ClassificationError(Exception):
    """A classificação falhou (IA fora do ar, resposta fora do formato, sem chave...).

    O pipeline grava a mensagem do erro em `last_error`; ela não pode conter dado pessoal.
    `kind` é obrigatório: quem lança precisa dizer que tipo de falha é.
    """

    def __init__(self, message: str, *, kind: FailureKind) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class CallMetrics:
    """O que uma chamada à IA custou. Só números e nomes técnicos, nunca o texto do cliente."""

    input_tokens: int
    # Inclui os tokens de pensamento do modelo, que são cobrados como saída.
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latency_ms: float
    # O modelo que de fato atendeu, informado pela API (pode diferir do pedido).
    served_model: str
    stop_reason: str | None


@dataclass(frozen=True)
class ClassificationRun:
    """Classificação com as medidas da chamada. Só a avaliação usa; o pipeline não precisa."""

    classification: Classification
    metrics: CallMetrics


class ResponseProblem(StrEnum):
    """Por que uma resposta que chegou não serviu."""

    REFUSAL = "refusal"
    TRUNCATED = "truncated"
    INVALID_OUTPUT = "invalid_output"


class UnusableResponseError(ClassificationError):
    """A IA respondeu, mas a resposta não serve. Para o pipeline, é uma falha `invalid` comum.

    A avaliação usa `problem` para contar cada caso e `metrics` para somar o custo: uma
    resposta cortada ou recusada também é cobrada.
    """

    def __init__(
        self, message: str, *, problem: ResponseProblem, metrics: CallMetrics | None
    ) -> None:
        super().__init__(message, kind=FailureKind.INVALID)
        self.problem = problem
        self.metrics = metrics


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
        raise ClassificationError(self.reason, kind=FailureKind.CONFIG)


def first_name_of(customer_name: str) -> str | None:
    """Primeiro nome, para a resposta sugerida cumprimentar o cliente. Vazio vira None."""
    parts = customer_name.split()
    return parts[0] if parts else None


def prompt_path(version: str) -> Path:
    """Arquivo de uma versão do prompt. Versão que não existe gera erro com as disponíveis."""
    available = {path.stem.removeprefix("classify_"): path for path in _prompt_files()}
    if version not in available:
        raise ValueError(
            f"versão de prompt inexistente: {version!r} (disponíveis: {', '.join(available)})"
        )
    return available[version]


def _prompt_files() -> list[Path]:
    return sorted(PROMPTS_DIR.glob("classify_*.md"))


def load_prompt(version: str = PROMPT_VERSION) -> str:
    """Instruções fixas enviadas como `system`. O arquivo vai junto no pacote (Docker)."""
    return prompt_path(version).read_text(encoding="utf-8")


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
