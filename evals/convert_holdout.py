"""Converte a tabela das 10 mensagens do Brian (Markdown) em evals/holdout_brian.jsonl.

    uv run python -m evals.convert_holdout ../minhas-10-mensagens.md

O conjunto de prova só vale se quem escreve o prompt não o conhece. Por isso o script nunca
mostra o texto: um erro traz só a linha do arquivo e o campo. Texto e gabarito passam sem
nenhuma mudança, e um conjunto já convertido não é sobrescrito.
"""

import argparse
import re
from pathlib import Path

from pydantic import ValidationError

from evals.dataset import EvalCase, Tag, personal_data_in

OUTPUT = Path(__file__).parent / "holdout_brian.jsonl"
EXPECTED_CASES = 10
COLUMNS = ("número", "texto", "categoria", "prioridade", "outra categoria")
FIELD_NAMES = {
    "content": "texto",
    "category": "categoria",
    "priority": "prioridade",
    "acceptable_categories": "outra categoria",
}
EMPTY = {"", "-", "—"}


class ConversionError(Exception):
    """Lista de problemas, cada um com a linha e o campo, nunca com o conteúdo."""


def convert(markdown: str) -> list[EvalCase]:
    cases: list[EvalCase] = []
    problems: list[str] = []
    for number, line in enumerate(markdown.splitlines(), start=1):
        # Só as linhas da tabela de mensagens começam com um número na primeira coluna.
        if not re.match(r"\s*\|\s*\d+\s*\|", line):
            continue
        # Barra vertical dentro do texto precisa vir escapada (\|), como no Markdown.
        cells = [
            cell.strip().replace(r"\|", "|")
            for cell in re.split(r"(?<!\\)\|", line.strip().removeprefix("|").removesuffix("|"))
        ]
        if len(cells) != len(COLUMNS):
            problems.append(f"linha {number}: {len(cells)} colunas, esperadas {len(COLUMNS)}")
            continue
        _, content, category, priority, other = cells
        others = [] if other in EMPTY else [_value(part) for part in other.split(",")]
        data: dict[str, object] = {
            "id": f"brian-{len(cases) + len(problems) + 1:02d}",
            "content": content,
            "category": _value(category),
            "priority": _value(priority),
        }
        if others:
            data["tags"] = [Tag.AMBIGUOUS]
            data["acceptable_categories"] = [_value(category), *others]
        try:
            case = EvalCase.model_validate(data)
        except ValidationError as exc:
            locs = [error["loc"] for error in exc.errors(include_input=False)]
            names = [FIELD_NAMES.get(str(loc[0]), str(loc[0])) if loc else "linha" for loc in locs]
            problems.append(f"linha {number}: {', '.join(dict.fromkeys(names))}")
            continue
        if found := personal_data_in(case.content):
            problems.append(f"linha {number}: texto (parece ter {', '.join(found)})")
            continue
        cases.append(case)
    if not problems and len(cases) != EXPECTED_CASES:
        problems.append(f"{len(cases)} mensagens, esperadas {EXPECTED_CASES}")
    if problems:
        raise ConversionError("\n".join(problems))
    return cases


def _value(cell: str) -> str:
    return cell.strip().strip("`")


def main(argv: list[str] | None = None, output: Path = OUTPUT) -> None:
    parser = argparse.ArgumentParser(description="Converte a tabela do Brian em JSONL.")
    parser.add_argument("source", type=Path)
    source: Path = parser.parse_args(argv).source
    if output.exists():
        raise SystemExit(f"{output.name} já existe: o gabarito não muda depois de convertido.")
    try:
        cases = convert(source.read_text(encoding="utf-8-sig"))
    except ConversionError as exc:
        raise SystemExit(f"Nada foi gravado. Corrija em {source.name}:\n{exc}") from None
    lines = [case.model_dump_json(exclude_defaults=True) for case in cases]
    output.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    ambiguous = sum(Tag.AMBIGUOUS in case.tags for case in cases)
    print(f"{len(cases)} mensagens convertidas ({ambiguous} ambíguas) em {output.name}")


if __name__ == "__main__":
    main()
