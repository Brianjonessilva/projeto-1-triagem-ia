"""Regras do Docker conferidas sem Docker: pegam uma regressão antes do build no CI.

O job "imagem" do CI prova o resto com a imagem de verdade (não root, sem .env, migrations).
"""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
DOCKERIGNORE = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
CI = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def code_lines(text: str) -> list[str]:
    return [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]


def test_env_file_never_goes_into_the_image() -> None:
    assert ".env" in DOCKERIGNORE
    assert ".env.*" in DOCKERIGNORE
    # A exceção é só o modelo, que não tem segredo.
    assert [line for line in DOCKERIGNORE if line.startswith("!.env")] == ["!.env.example"]


def test_image_runs_as_a_user_that_is_not_root() -> None:
    final_stage = DOCKERFILE.split("FROM python:3.12-slim AS runtime")[1]
    users = re.findall(r"^USER\s+(\S+)", final_stage, flags=re.MULTILINE)
    assert users == ["app"]
    assert final_stage.index("USER app") < final_stage.index("CMD")


def test_compose_does_not_copy_the_env_file_into_the_container() -> None:
    assert not any("env_file" in line for line in code_lines(COMPOSE))


def test_compose_never_takes_database_url_from_the_computer() -> None:
    # O .env do computador aponta para 127.0.0.1; dentro do container o banco é "db".
    lines = code_lines(COMPOSE)
    assert not any("${DATABASE_URL" in line for line in lines)
    (line,) = [line for line in lines if "DATABASE_URL:" in line]
    assert line.strip() == "DATABASE_URL: postgresql+psycopg://triagem:triagem@db:5432/triagem"


def test_api_and_migrations_get_every_setting_by_name() -> None:
    # Toda variável do .env.example chega ao container pelo compose.
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    names = re.findall(r"^([A-Z_]+)=", example, flags=re.MULTILINE)
    assert names
    for name in names:
        assert re.search(rf"^\s+{name}:", COMPOSE, flags=re.MULTILINE), name


def test_uv_version_is_the_same_in_the_image_and_in_ci() -> None:
    (image,) = re.findall(r"ghcr\.io/astral-sh/uv:(\S+)", DOCKERFILE)
    (ci,) = re.findall(r'^\s+version: "(\S+)"', CI, flags=re.MULTILINE)
    assert image == ci
