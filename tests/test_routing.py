"""Regra de negócio categoria → departamento (sem IA, sem banco)."""

import pytest

from app.models import Category, Department
from app.routing import DEPARTMENT_BY_CATEGORY, department_for


def test_every_category_has_a_department() -> None:
    # Se alguém criar uma categoria nova e esquecer a regra, este teste quebra
    # antes que uma mensagem real fique sem destino.
    assert set(DEPARTMENT_BY_CATEGORY) == set(Category)


@pytest.mark.parametrize(
    ("category", "department"),
    [
        # A tabela do briefing, escrita de novo aqui de propósito: o teste confere a
        # regra contra a especificação, e não contra o próprio código.
        (Category.BILLING, Department.FINANCE),
        (Category.ACCOUNT_ACCESS, Department.SUPPORT),
        (Category.CANCELLATION, Department.RETENTION),
        (Category.TECHNICAL_SUPPORT, Department.TECHNICAL_SUPPORT),
        (Category.SALES, Department.SALES),
        (Category.OTHER, Department.MANUAL_TRIAGE),
    ],
)
def test_department_for_follows_the_business_rule(
    category: Category, department: Department
) -> None:
    assert department_for(category) is department


def test_rule_cannot_be_changed_at_runtime() -> None:
    with pytest.raises(TypeError):
        DEPARTMENT_BY_CATEGORY[Category.OTHER] = Department.SALES  # type: ignore[index]
