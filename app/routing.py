"""Regra de negócio: para qual departamento vai cada assunto.

Fica no código, e não no prompt, de propósito: a IA só diz o assunto. Para onde o
atendimento vai é uma decisão da empresa, que não muda conforme o humor do modelo
e pode ser testada sem chamar a IA.
"""

from types import MappingProxyType

from app.models import Category, Department

# MappingProxyType: dicionário só de leitura. Ninguém altera a regra em tempo de execução.
DEPARTMENT_BY_CATEGORY = MappingProxyType(
    {
        Category.BILLING: Department.FINANCE,
        Category.ACCOUNT_ACCESS: Department.SUPPORT,
        Category.CANCELLATION: Department.RETENTION,
        Category.TECHNICAL_SUPPORT: Department.TECHNICAL_SUPPORT,
        Category.SALES: Department.SALES,
        Category.OTHER: Department.MANUAL_TRIAGE,
    }
)


def department_for(category: Category) -> Department:
    return DEPARTMENT_BY_CATEGORY[category]
