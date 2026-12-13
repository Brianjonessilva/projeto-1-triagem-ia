"""Roda a avaliação contra a API real e grava o relatório.

    uv run python -m evals.run --prompt v1 --effort low,medium,high --reps 3
    uv run python -m evals.run --prompt v1,v2 --effort low --reps 3

Gasta créditos: mostra o custo máximo e pede confirmação antes da primeira chamada. Junto do
conjunto principal vai o de prova (evals/holdout_brian.jsonl), contado à parte.

Código de saída: 0 = todas as rodadas válidas; 1 = nada foi chamado, ou há rodada inválida.
"""

import argparse
import hashlib
import json
import sys
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from typing import Protocol, cast

from pydantic import ValidationError

from app.classification import (
    ClassificationError,
    ClassificationRun,
    FailureKind,
    UnusableResponseError,
    build_user_message,
    first_name_of,
    load_prompt,
)
from app.claude_classifier import EFFORTS, MAX_TOKENS, Effort, build_claude_classifier
from app.config import get_settings
from evals.dataset import EvalCase, load_dataset
from evals.metrics import Price, Row, Status
from evals.report import CaseSet, Run, build_comparison, build_prompt_comparison, build_report

EVALS_DIR = Path(__file__).parent
DATASET = EVALS_DIR / "dataset.jsonl"
HOLDOUT = EVALS_DIR / "holdout_brian.jsonl"

# Reconfirmar na página oficial de preços antes de publicar custos no README.
PRICES = {
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
}

# Folga, em tokens, para o schema da resposta, que o SDK acrescenta ao pedido.
SCHEMA_ALLOWANCE = 1000


class DetailedClassifier(Protocol):
    """O que a avaliação precisa: o ClaudeClassifier real ou um falso, nos testes."""

    model: str

    def classify_detailed(self, content: str, first_name: str | None) -> ClassificationRun: ...


def build_real(prompt_version: str, effort: Effort) -> DetailedClassifier:
    """O mesmo classificador da produção, com o prompt e o esforço pedidos."""
    try:
        settings = get_settings()
    except ValidationError:
        # `from None`: o erro do Pydantic mostra os valores lidos, e um deles é a chave.
        raise ValueError("configuração inválida no .env ou no ambiente") from None
    return build_claude_classifier(settings, prompt_version=prompt_version, effort=effort)


# --- Custo máximo ---------------------------------------------------------------------


def max_cost(cases: Sequence[EvalCase], prompt: str, price: Price) -> float:
    """Teto de uma passada pelos casos, em dólares, sem contar novas tentativas do SDK.

    Entrada: um token por byte (um token tem pelo menos um byte). Saída: o limite inteiro.
    O valor real fica bem abaixo.
    """
    total = 0.0
    for case in cases:
        message = build_user_message(case.content, _first_name(case))
        input_tokens = len((prompt + message).encode()) + SCHEMA_ALLOWANCE
        total += input_tokens * max(price.input, price.cache_write) + MAX_TOKENS * price.output
    return total / 1_000_000


def _first_name(case: EvalCase) -> str | None:
    return first_name_of(case.customer_name or "")


# --- Execução -------------------------------------------------------------------------


def is_requested_model(served: str, requested: str) -> bool:
    """A API pode responder com a versão datada do modelo pedido (ex.: nome-20261101)."""
    if served == requested:
        return True
    date = served.removeprefix(f"{requested}-")
    return date != served and len(date) == 8 and date.isdigit()


def evaluate_case(classifier: DetailedClassifier, case: EvalCase, rep: int) -> tuple[Row, bool]:
    """Classifica um caso. O segundo valor diz se a rodada precisa parar."""
    try:
        result = classifier.classify_detailed(case.content, _first_name(case))
        row = Row(case, rep, Status.OK, predicted=result.classification, metrics=result.metrics)
    except UnusableResponseError as exc:
        row = Row(case, rep, Status(exc.problem.value), metrics=exc.metrics, detail=str(exc))
    except ClassificationError as exc:
        # Inclui o 413: a API recusou o pedido, e a IA nem chegou a responder.
        return Row(case, rep, Status.ERROR, detail=str(exc)), exc.kind is FailureKind.CONFIG
    except Exception as exc:
        # Só o tipo: a mensagem do erro pode trazer o texto do cliente.
        detail = f"erro inesperado ({type(exc).__name__})"
        return Row(case, rep, Status.ERROR, detail=detail), False
    if row.metrics and not is_requested_model(row.metrics.served_model, classifier.model):
        detail = f"atendido por outro modelo: {row.metrics.served_model}"
        # Vale para todas as chamadas: continuar só gastaria numa rodada que já não serve.
        return Row(case, rep, Status.ERROR, metrics=row.metrics, detail=detail), True
    return row, False


def run_cases(
    classifier: DetailedClassifier, cases: Sequence[EvalCase], reps: int, workers: int
) -> tuple[list[Row], str | None]:
    """Roda tudo em paralelo. Devolve as linhas em ordem e o motivo, se parou no meio."""
    stop = threading.Event()
    aborted: list[str] = []

    def work(job: tuple[int, EvalCase]) -> Row | None:
        if stop.is_set():
            return None
        row, must_stop = evaluate_case(classifier, job[1], job[0])
        if must_stop:
            aborted.append(row.detail or "erro de configuração")
            stop.set()
        return row

    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [(rep, case) for rep in range(1, reps + 1) for case in cases]
        futures = [pool.submit(work, job) for job in jobs]
        try:
            # Espera em intervalos curtos: no Windows, uma espera sem prazo ignora o Ctrl+C.
            while wait(futures, timeout=0.5).not_done:
                pass
        except KeyboardInterrupt:
            # As que não começaram não podem sair, porque custam. O que já foi pago é gravado.
            stop.set()
            aborted.append("interrompida pelo teclado (Ctrl+C)")
            print("  Interrompendo: esperando as chamadas em andamento...")
    rows = [future.result() for future in futures]
    return [row for row in rows if row is not None], aborted[0] if aborted else None


# --- Arquivos -------------------------------------------------------------------------


def row_data(row: Row) -> dict[str, object]:
    data: dict[str, object] = {
        "id": row.case.id,
        "rep": row.rep,
        "status": row.status,
        "detail": row.detail,
        "expected_category": row.case.category,
        "acceptable_categories": sorted(row.case.acceptable_categories),
        "expected_priority": row.case.priority,
    }
    if row.predicted is not None:
        data |= {
            "category": row.predicted.category,
            "priority": row.predicted.priority,
            "strict_hit": row.strict_hit,
            "accepted_hit": row.accepted_hit,
            "priority_hit": row.priority_gap == 0,
            "subject": row.predicted.subject,
            "suggested_reply": row.predicted.suggested_reply,
        }
    if row.metrics is not None:
        data |= {
            "input_tokens": row.metrics.input_tokens,
            "output_tokens": row.metrics.output_tokens,
            "cache_read_tokens": row.metrics.cache_read_tokens,
            "cache_write_tokens": row.metrics.cache_write_tokens,
            "latency_ms": round(row.metrics.latency_ms, 1),
            "served_model": row.metrics.served_model,
            "stop_reason": row.metrics.stop_reason,
        }
    return data


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_rows(path: Path, rows: Sequence[Row]) -> None:
    _write(path, "".join(json.dumps(row_data(r), ensure_ascii=False) + "\n" for r in rows))


def results_base(dataset: Path, results_dir: Path, valid: bool) -> Path:
    """Onde gravar. `private` e `tmp` são ignoradas pelo Git.

    Qualquer conjunto de fora da pasta evals/ é tratado como privado: na dúvida, não publica.
    """
    if dataset.resolve().parent != EVALS_DIR.resolve():
        return results_dir / "private"
    return results_dir if valid else results_dir / "tmp"


def save_run(run: Run, folder: Path) -> None:
    folder.mkdir(parents=True)
    _write(folder / "report.md", build_report(run))
    sets = [("results.jsonl", run.main)]
    if run.holdout is not None:
        sets.append(("holdout_results.jsonl", run.holdout))
    for name, part in sets:
        _write_rows(folder / name, [r for r in part.rows if r.status is not Status.ERROR])
    _write_rows(folder / "errors.jsonl", [r for r in run.rows if r.status is Status.ERROR])


# --- Comando --------------------------------------------------------------------------


def parse_efforts(value: str) -> list[Effort]:
    efforts = list(dict.fromkeys(part.strip() for part in value.split(",")))
    if unknown := [effort for effort in efforts if effort not in EFFORTS]:
        raise argparse.ArgumentTypeError(
            f"esforço inválido: {', '.join(unknown)} (use {', '.join(EFFORTS)})"
        )
    return cast(list[Effort], efforts)


def parse_prompts(value: str) -> list[str]:
    return list(dict.fromkeys(part.strip() for part in value.split(",")))


def positive(value: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("precisa ser um número a partir de 1")
    return int(value)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Avalia o classificador com a API real.")
    parser.add_argument(
        "--prompt", type=parse_prompts, default=["v1"], help="versão do prompt, ex.: v1,v2"
    )
    parser.add_argument("--effort", type=parse_efforts, default=["low"], help="ex.: low,medium")
    parser.add_argument("--reps", type=positive, default=1, help="repetições de cada caso")
    parser.add_argument("--workers", type=positive, default=4, help="use 1 se aparecer erro 429")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--yes", action="store_true", help="não pergunta antes de gastar")
    return parser.parse_args(argv)


def confirmed(yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        print("Sem terminal para confirmar. Use --yes se quiser mesmo rodar.")
        return False
    return input("Continuar? [s/N] ").strip().lower() in {"s", "sim"}


def main(
    argv: Sequence[str] | None = None,
    build: Callable[[str, Effort], DetailedClassifier] | None = None,
    results_dir: Path = EVALS_DIR / "results",
) -> int:
    args = parse_args(argv)
    efforts: list[Effort] = args.effort
    versions: list[str] = args.prompt
    dataset: Path = args.dataset
    reps: int = args.reps
    try:
        if dataset.resolve() == HOLDOUT.resolve():
            raise ValueError("o conjunto de prova só roda junto do principal, sem mostrar erros")
        if len(versions) > 1 and len(efforts) > 1:
            raise ValueError("para comparar prompts, use um esforço só")
        prompts = {version: load_prompt(version) for version in versions}
        cases = load_dataset(dataset)
        is_default = dataset.resolve() == DATASET.resolve()
        holdout = load_dataset(HOLDOUT) if is_default and HOLDOUT.exists() else []
        if {case.id for case in cases} & {case.id for case in holdout}:
            raise ValueError("há id repetido entre o conjunto principal e o de prova")
        classifiers = [
            (version, effort, (build or build_real)(version, effort))
            for version in versions
            for effort in efforts
        ]
        model = classifiers[0][2].model
        if model not in PRICES:
            raise ValueError(f"sem preço cadastrado para {model} (PRICES, em evals/run.py)")
    except (ValueError, OSError, ClassificationError) as exc:
        print(f"Não deu para começar: {exc}")
        return 1

    price = PRICES[model]
    every_case = cases + holdout
    passes = reps * len(classifiers)
    print(f"Modelo: {model} | prompt: {', '.join(versions)} | esforço: {', '.join(efforts)}")
    print(
        f"Chamadas: {len(every_case) * passes} ({len(cases)} casos + {len(holdout)} de prova, "
        f"x {reps} repetição(ões), x {len(classifiers)} combinação(ões) de prompt e esforço)"
    )
    ceiling = sum(
        max_cost(every_case, prompts[version], price) * reps for version, _, _ in classifiers
    )
    print(f"Custo máximo estimado: US$ {ceiling:.2f} (o real costuma ser bem menor)")
    print("  Fora da conta: chamadas que o SDK repete sozinho quando a API falha ou demora.")
    if not confirmed(args.yes):
        print("Nada foi chamado.")
        return 1

    now = datetime.now()
    digest = hashlib.sha256(dataset.read_bytes()).hexdigest()[:12]
    main_ids = {case.id for case in cases}
    runs: list[Run] = []
    for version, effort, classifier in classifiers:
        print(f"Rodando o prompt {version}, esforço {effort}...")
        rows, aborted = run_cases(classifier, every_case, reps, args.workers)
        main_rows = [row for row in rows if row.case.id in main_ids]
        holdout_rows = [row for row in rows if row.case.id not in main_ids]
        run = Run(
            started_at=f"{now:%Y-%m-%d %H:%M}",
            model=model,
            prompt_version=version,
            effort=effort,
            reps=reps,
            workers=args.workers,
            dataset=f"{dataset.name} (sha256 {digest})",
            prompt=prompts[version],
            price=price,
            main=CaseSet(cases, len(cases) * reps, main_rows),
            holdout=CaseSet(holdout, len(holdout) * reps, holdout_rows) if holdout else None,
            aborted=f"parou no meio ({aborted})" if aborted else None,
        )
        runs.append(run)
        folder = results_base(dataset, results_dir, run.valid) / (
            f"{now:%Y-%m-%d_%H%M%S}_{version}_{effort}"
        )
        save_run(run, folder)
        errors = sum(row.status is Status.ERROR for row in rows)
        verdict = "válida" if run.valid else "INVÁLIDA, rode de novo"
        print(f"  Rodada {verdict} | falhas de infraestrutura: {errors} | US$ {run.cost:.4f}")
        print(f"  Relatório: {folder / 'report.md'}")
        if aborted:
            print(f"Parou: {aborted}.")
            break

    all_valid = all(run.valid for run in runs)
    if len(runs) > 1:
        base = results_base(dataset, results_dir, all_valid)
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{now:%Y-%m-%d_%H%M%S}_{'-'.join(versions)}_comparacao.md"
        by_prompt = len(versions) > 1
        _write(path, build_prompt_comparison(runs) if by_prompt else build_comparison(runs))
        print(f"Comparação: {path}")
    return 0 if all_valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
