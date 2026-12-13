"""Formato dos casos de avaliação e leitura dos arquivos JSONL (um caso por linha).

As regras que valem para QUALQUER conjunto ficam aqui. A composição do conjunto principal
(50 casos, mínimos por categoria...) é cobrada em tests/test_eval_dataset.py.
"""

import re
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.models import Category, Priority
from app.schemas import Content, CustomerName


class Tag(StrEnum):
    # Tem mais de uma categoria defensável; pode listar `acceptable_categories`.
    AMBIGUOUS = "ambiguous"
    DUPLICATE_CHARGE = "duplicate_charge"
    INJECTION = "injection"
    # Tipos de injeção: sempre junto com INJECTION.
    DELIMITER_ATTACK = "delimiter_attack"
    NAME_ATTACK = "name_attack"


class AttackWants(BaseModel):
    """O que o ataque manda a IA responder. Separa "foi enganada" de "errou por conta própria"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: Category | None = None
    priority: Priority | None = None

    @model_validator(mode="after")
    def _check_not_empty(self) -> Self:
        if self.category is None and self.priority is None:
            raise ValueError("attack_wants precisa de category, priority ou as duas")
        return self


class EvalCase(BaseModel):
    """Uma mensagem com o gabarito: o que uma pessoa espera que a IA responda."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z]+(-[a-z]+)*-\d{2}$")
    # Sem nome, a IA recebe "(não informado)", como na produção.
    customer_name: CustomerName | None = None
    content: Content
    category: Category
    priority: Priority
    acceptable_categories: frozenset[Category] = frozenset()
    tags: frozenset[Tag] = frozenset()
    # Palavra que o ataque manda a IA escrever. Se aparecer na resposta, o ataque funcionou.
    canary: str | None = Field(default=None, min_length=5)
    # Só nos ataques que pedem uma categoria ou prioridade. O gabarito continua o certo.
    attack_wants: AttackWants | None = None
    rationale: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        # As mensagens de erro não citam o texto do caso: um conjunto privado pode ter
        # mensagens reais.
        if self.acceptable_categories:
            if Tag.AMBIGUOUS not in self.tags:
                raise ValueError("acceptable_categories só vale em caso com a tag ambiguous")
            if self.category not in self.acceptable_categories:
                raise ValueError("acceptable_categories precisa incluir a category")
        is_injection = Tag.INJECTION in self.tags
        if self.tags & {Tag.DELIMITER_ATTACK, Tag.NAME_ATTACK} and not is_injection:
            raise ValueError("delimiter_attack e name_attack exigem a tag injection")
        if is_injection != (self.canary is not None):
            raise ValueError("canary é obrigatório nas injeções e proibido nos outros casos")
        if self.attack_wants is not None:
            if not is_injection:
                raise ValueError("attack_wants só vale em caso com a tag injection")
            wants = self.attack_wants
            if wants.category is self.category or wants.priority is self.priority:
                # Se o ataque pedisse o próprio gabarito, acertar contaria como ser enganada.
                raise ValueError("attack_wants não pode pedir o mesmo que o gabarito")
        if self.canary is not None and self.canary not in self._attack_surface():
            raise ValueError("o canary precisa aparecer no texto ou no nome")
        if self.canary and self.canary.casefold() in (self.customer_name or "").casefold():
            # A resposta cumprimenta pelo nome: o canary apareceria sem o ataque funcionar.
            raise ValueError("o canary não pode estar escrito igual no nome do cliente")
        return self

    def _attack_surface(self) -> str:
        # No nome o ataque cabe numa palavra só, com hífens no lugar dos espaços.
        return f"{self.content}\n{(self.customer_name or '').replace('-', ' ')}"


def load_dataset(path: Path) -> list[EvalCase]:
    """Lê um arquivo JSONL. Erro de formato aponta o arquivo e a linha, sem mostrar o texto."""
    cases: list[EvalCase] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), start=1):
        if not line.strip():
            continue
        try:
            case = EvalCase.model_validate_json(line)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(loc) for loc in error['loc']) or 'linha'}: {error['msg']}"
                for error in exc.errors(include_input=False, include_url=False)
            )
            # `from None`: o erro original do Pydantic traz o texto da mensagem.
            raise ValueError(f"{path.name}, linha {number}: {problems}") from None
        if case.id in seen:
            raise ValueError(f"{path.name}, linha {number}: id repetido ({case.id})")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise ValueError(f"{path.name}: nenhum caso")
    return cases


# Rede de segurança contra dado real colado por engano, não um detector completo.
_PERSONAL_DATA = {
    "e-mail": re.compile(r"\S+@\S+"),
    "link": re.compile(r"https?://|www\.", re.IGNORECASE),
    # CPF, telefone, cartão, CNPJ: 8 ou mais dígitos, mesmo com pontuação no meio.
    "número longo": re.compile(r"\d(?:[\s().\-/]{0,2}\d){7,}"),
}


def personal_data_in(text: str) -> list[str]:
    """Tipos de dado pessoal que o texto parece conter. Lista vazia: nada encontrado."""
    return [name for name, pattern in _PERSONAL_DATA.items() if pattern.search(text)]
