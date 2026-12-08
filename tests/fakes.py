"""Classificador falso: responde sem chamar a IA. Só existe nos testes."""

import time
from dataclasses import dataclass, field

from app.classification import Classification, ClassificationError
from app.models import Category, Priority


def default_classification() -> Classification:
    return Classification(
        category=Category.BILLING,
        priority=Priority.HIGH,
        subject="Cobrança em duplicidade",
        suggested_reply="Olá! Vamos verificar a sua fatura.",
    )


@dataclass
class FakeClassifier:
    """Devolve `result`, ou lança `error` se ele for informado.

    Guarda cada chamada em `calls` para o teste conferir o que chegou ao classificador
    (por exemplo, que o e-mail nunca chega).
    """

    result: Classification = field(default_factory=default_classification)
    error: ClassificationError | None = None
    model: str = "fake-model"
    prompt_version: str = "v-test"
    calls: list[tuple[str, str | None]] = field(default_factory=list)
    # Erro só para um texto específico (o resto segue `result`/`error`): simula a mensagem
    # "envenenada", que falha enquanto as outras funcionam.
    # Pausa (segundos) em cada chamada: força threads a disputarem as mesmas mensagens.
    delay: float = 0.0
    error_by_content: dict[str, ClassificationError] = field(default_factory=dict)

    def classify(self, content: str, first_name: str | None) -> Classification:
        self.calls.append((content, first_name))
        if self.delay:
            time.sleep(self.delay)
        if content in self.error_by_content:
            raise self.error_by_content[content]
        if self.error is not None:
            raise self.error
        return self.result
