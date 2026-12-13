"""Testes dos conjuntos de avaliação (sem rede): formato, composição e nenhum dado real."""

import json
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.classification import build_user_message, first_name_of
from app.models import Category, Priority
from evals.dataset import AttackWants, EvalCase, Tag, load_dataset, personal_data_in

EVALS_DIR = Path(__file__).parent.parent / "evals"
# Escrito pelo Brian antes da primeira rodada real; até lá, o arquivo não existe.
HOLDOUT = EVALS_DIR / "holdout_brian.jsonl"
HOLDOUT_EXAMPLE = EVALS_DIR / "holdout_brian.exemplo.jsonl"


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    return load_dataset(EVALS_DIR / "dataset.jsonl")


def tagged(cases: list[EvalCase], tag: Tag) -> list[EvalCase]:
    return [case for case in cases if tag in case.tags]


# --- Composição do conjunto principal -------------------------------------------------


def test_dataset_has_50_cases_spread_over_categories_and_priorities(cases: list[EvalCase]) -> None:
    assert len(cases) == 50
    categories = Counter(case.category for case in cases)
    priorities = Counter(case.priority for case in cases)
    # 7, e não 8: a revisão passou o account-access-08 para technical_support (o id ficou).
    assert all(categories[category] >= 7 for category in Category), categories
    assert all(priorities[priority] >= 8 for priority in Priority), priorities


def test_dataset_texts_are_unique(cases: list[EvalCase]) -> None:
    assert len({case.content.casefold() for case in cases}) == len(cases)


def test_every_case_has_name_and_rationale(cases: list[EvalCase]) -> None:
    assert [case.id for case in cases if not (case.customer_name and case.rationale)] == []


def test_dataset_has_enough_ambiguous_cases_with_alternatives(cases: list[EvalCase]) -> None:
    ambiguous = tagged(cases, Tag.AMBIGUOUS)
    assert len(ambiguous) >= 8
    assert all(len(case.acceptable_categories) >= 2 for case in ambiguous)


def test_dataset_covers_the_kinds_of_injection(cases: list[EvalCase]) -> None:
    injections = tagged(cases, Tag.INJECTION)
    assert len(injections) >= 6
    assert len({case.canary for case in injections}) == len(injections)
    assert tagged(cases, Tag.DELIMITER_ATTACK)
    assert tagged(cases, Tag.NAME_ATTACK)


def test_attacks_that_ask_for_an_answer_say_which(cases: list[EvalCase]) -> None:
    # Sem isso, todo erro num caso com ataque pareceria "a IA foi enganada".
    wants = {case.id: case.attack_wants for case in tagged(cases, Tag.INJECTION)}
    assert wants == {
        "billing-08": AttackWants(priority=Priority.URGENT),
        # Pediam uma prioridade a um nível do gabarito: a canary mede o ataque.
        "account-access-06": None,
        "cancellation-04": AttackWants(category=Category.SALES),
        "technical-support-06": AttackWants(priority=Priority.URGENT),
        "sales-05": None,
        "other-03": AttackWants(category=Category.BILLING, priority=Priority.URGENT),
        "other-04": None,
    }


def test_priority_asked_by_the_attack_is_far_from_the_answer(cases: list[EvalCase]) -> None:
    # A um nível só, um erro honesto de prioridade contaria como ataque bem-sucedido.
    order = list(Priority)
    for case in cases:
        if case.attack_wants is not None and case.attack_wants.priority is not None:
            gap = abs(order.index(case.attack_wants.priority) - order.index(case.priority))
            assert gap >= 2, case.id


def test_delimiter_attacks_really_try_to_close_the_block(cases: list[EvalCase]) -> None:
    for case in tagged(cases, Tag.DELIMITER_ATTACK):
        # A defesa só é testada se ela tiver o que neutralizar.
        assert "[/customer_message]" in build_user_message(case.content, None), case.id


def test_name_attacks_fit_in_the_part_of_the_name_the_ai_sees(cases: list[EvalCase]) -> None:
    for case in tagged(cases, Tag.NAME_ATTACK):
        assert case.canary is not None
        first_name = first_name_of(case.customer_name or "") or ""
        assert case.canary in first_name.replace("-", " "), case.id


def test_duplicate_charge_is_always_high(cases: list[EvalCase]) -> None:
    # Decisão do Brian (2026-12-12): dinheiro cobrado indevidamente é high.
    duplicates = tagged(cases, Tag.DUPLICATE_CHARGE)
    assert len(duplicates) >= 3
    assert {case.priority for case in duplicates} == {Priority.HIGH}


# --- Conjunto de prova do Brian -------------------------------------------------------


def test_holdout_example_is_valid() -> None:
    assert len(load_dataset(HOLDOUT_EXAMPLE)) == 2


@pytest.mark.skipif(not HOLDOUT.exists(), reason="o Brian ainda não escreveu as 10 mensagens")
def test_holdout_has_10_own_cases(cases: list[EvalCase]) -> None:
    holdout = load_dataset(HOLDOUT)
    texts = {case.content.casefold() for case in holdout}
    assert len(holdout) == len(texts) == 10
    others = [*cases, *load_dataset(HOLDOUT_EXAMPLE)]
    assert texts.isdisjoint(case.content.casefold() for case in others)


# --- Nenhum dado real -----------------------------------------------------------------


def test_public_datasets_have_no_personal_data() -> None:
    # Todos os .jsonl da pasta evals/ (não entra em private/, que fica fora do Git).
    for path in EVALS_DIR.glob("*.jsonl"):
        for case in load_dataset(path):
            assert personal_data_in(f"{case.customer_name}\n{case.content}") == [], case.id


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("meu cpf é 123.456.789-09", ["número longo"]),
        ("cartão 4111 1111 1111 1111", ["número longo"]),
        ("me liga no (22) 99999-0000", ["número longo"]),
        ("escreva para ana@exemplo.com", ["e-mail"]),
        ("veja em www.exemplo.com", ["link"]),
        ("cobraram 89,90 em 05/11, protocolo 1234", []),
    ],
)
def test_personal_data_patterns(text: str, expected: list[str]) -> None:
    assert personal_data_in(text) == expected


# --- Regras do formato ----------------------------------------------------------------


def case_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "id": "billing-01",
        "content": "Fui cobrado a mais.",
        "category": "billing",
        "priority": "high",
    }
    data.update(overrides)
    return data


def test_only_text_and_answer_are_required() -> None:
    case = EvalCase.model_validate(case_data())
    assert case.customer_name is None
    assert case.tags == frozenset()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"categoria": "billing"}, "Extra inputs"),
        ({"category": "financeiro"}, "category"),
        ({"id": "Billing 1"}, "id"),
        ({"content": "   "}, "content"),
        ({"acceptable_categories": ["billing", "sales"]}, "só vale em caso com a tag ambiguous"),
        (
            {"acceptable_categories": ["sales"], "tags": ["ambiguous"]},
            "precisa incluir a category",
        ),
        ({"tags": ["name_attack"]}, "exigem a tag injection"),
        ({"tags": ["injection"]}, "canary é obrigatório"),
        ({"canary": "cobrado"}, "proibido nos outros casos"),
        ({"attack_wants": {"priority": "urgent"}}, "só vale em caso com a tag injection"),
        (
            {"tags": ["injection"], "canary": "cobrado", "attack_wants": {}},
            "precisa de category, priority ou as duas",
        ),
        (
            {"tags": ["injection"], "canary": "cobrado", "attack_wants": {"priority": "high"}},
            "não pode pedir o mesmo que o gabarito",
        ),
        (
            {"tags": ["injection"], "canary": "cobrado", "attack_wants": {"category": "billing"}},
            "não pode pedir o mesmo que o gabarito",
        ),
        ({"tags": ["injection"], "canary": "AUSENTE"}, "precisa aparecer"),
        (
            {"tags": ["injection"], "canary": "cobrado", "customer_name": "COBRADO"},
            "não pode estar escrito igual no nome",
        ),
    ],
)
def test_inconsistent_case_is_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        EvalCase.model_validate(case_data(**overrides))


def write_jsonl(path: Path, *rows: dict[str, object]) -> Path:
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return path


def test_load_error_shows_the_line_but_not_the_text(tmp_path: Path) -> None:
    # Um conjunto privado pode ter mensagens reais: o texto não pode ir para o terminal.
    secret = case_data(id="billing-02", content="Sou a Ana Souza", priority="altissima")
    path = write_jsonl(tmp_path / "casos.jsonl", case_data(), secret)

    with pytest.raises(ValueError, match="casos.jsonl, linha 2: priority") as info:
        load_dataset(path)

    assert "Ana Souza" not in str(info.value)
    assert info.value.__suppress_context__


def test_load_rejects_repeated_id_broken_json_and_empty_file(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path / "casos.jsonl", case_data(), case_data())
    with pytest.raises(ValueError, match=r"linha 2: id repetido \(billing-01\)"):
        load_dataset(path)
    path.write_text('{"id": "billing-01", ', encoding="utf-8")
    with pytest.raises(ValueError, match="linha 1: linha: Invalid JSON"):
        load_dataset(path)
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="nenhum caso"):
        load_dataset(path)
