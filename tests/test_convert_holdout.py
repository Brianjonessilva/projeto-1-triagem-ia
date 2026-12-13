"""Testes da conversão do conjunto de prova, com tabelas inventadas aqui."""

from pathlib import Path

import pytest

from app.models import Category, Priority
from evals.convert_holdout import ConversionError, convert, main
from evals.dataset import Tag, load_dataset

GOOD_ROW = "| Texto secreto {n} | `billing` | high | |"


def table(*replacements: tuple[int, str]) -> str:
    """Tabela com 10 linhas boas; `replacements` troca algumas. A mensagem n fica na linha n+4."""
    rows = [GOOD_ROW.format(n=n) for n in range(1, 11)]
    for n, row in replacements:
        rows[n - 1] = row
    header = "| Valor | Quando usar |\n\n| # | Texto | Categoria | Prioridade | Outra |\n|---|---|"
    return "\n".join([header, *(f"| {n} {row}" for n, row in enumerate(rows, start=1))])


def test_converts_without_changing_text_or_answer() -> None:
    row = r"| não  abre, dá erro A\|B!! | technical_support | urgent | `sales`, other |"
    cases = convert(table((2, row)))

    assert [case.id for case in cases] == [f"brian-{n:02d}" for n in range(1, 11)]
    assert cases[0].acceptable_categories == frozenset()
    case = cases[1]
    assert case.content == "não  abre, dá erro A|B!!"
    assert (case.category, case.priority) == (Category.TECHNICAL_SUPPORT, Priority.URGENT)
    assert case.tags == {Tag.AMBIGUOUS}
    assert case.acceptable_categories == {
        Category.TECHNICAL_SUPPORT,
        Category.SALES,
        Category.OTHER,
    }


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("| Texto secreto | cobrança secreta | high | |", "linha 7: categoria"),
        ("| Texto secreto | billing | altissima secreta | |", "linha 7: prioridade"),
        ("| Texto secreto | billing | high | secreta |", "linha 7: outra categoria"),
        ("| | billing | high | |", "linha 7: texto"),
        ("| Texto | secreto | billing | high | |", "linha 7: 6 colunas, esperadas 5"),
        ("| secreto ana@exemplo.com | billing | high | |", "linha 7: texto (parece ter e-mail)"),
    ],
)
def test_error_shows_only_line_and_field(
    row: str, expected: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ConversionError) as info:
        convert(table((3, row)))
    assert str(info.value) == expected

    source, output = tmp_path / "tabela.md", tmp_path / "saida.jsonl"
    source.write_text(table((3, row)), encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        main([str(source)], output=output)
    assert "secret" not in str(exit_info.value)
    assert exit_info.value.__suppress_context__
    assert "".join(capsys.readouterr()) == ""
    assert not output.exists()


def test_wrong_number_of_messages_is_rejected() -> None:
    with pytest.raises(ConversionError, match="9 mensagens, esperadas 10"):
        convert("\n".join(table().splitlines()[:-1]))


def test_main_writes_a_readable_file_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source, output = tmp_path / "tabela.md", tmp_path / "saida.jsonl"
    row = "| Texto secreto | billing | high | sales |"
    source.write_text(table((1, row)), encoding="utf-8")

    main([str(source)], output=output)

    assert capsys.readouterr().out == "10 mensagens convertidas (1 ambíguas) em saida.jsonl\n"
    assert load_dataset(output) == convert(table((1, row)))
    with pytest.raises(SystemExit, match="já existe"):
        main([str(source)], output=output)
