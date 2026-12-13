"""Comando app.create_user: dados recusados antes de chegar ao banco.

A criação de verdade, no Postgres, está em tests/integration/test_login.py.
"""

from collections.abc import Callable, Iterator

import pytest

from app.create_user import main


def answers(*values: str) -> Callable[[str], str]:
    """Faz o papel do getpass: devolve as respostas na ordem em que são pedidas."""
    pending: Iterator[str] = iter(values)
    return lambda _prompt: next(pending)


def test_refuses_an_invalid_email(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--name", "Ana", "--email", "nao-e-email"], read_secret=answers())

    assert code == 1
    assert "E-mail inválido" in capsys.readouterr().out


def test_refuses_an_empty_name(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--name", "   ", "--email", "ana@example.com"], read_secret=answers())

    assert code == 1
    assert "nome" in capsys.readouterr().out


def test_refuses_a_short_password(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--name", "Ana", "--email", "ana@example.com"], read_secret=answers("curta"))

    assert code == 1
    assert "pelo menos 8" in capsys.readouterr().out


def test_refuses_a_name_longer_than_the_column(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--name", "A" * 121, "--email", "ana@example.com"], read_secret=answers())

    assert code == 1
    assert "no máximo 120" in capsys.readouterr().out


def test_refuses_a_password_the_login_form_would_not_accept(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Acima do limite do formulário de login, a pessoa nunca conseguiria entrar.
    code = main(["--name", "Ana", "--email", "ana@example.com"], read_secret=answers("x" * 1025))

    assert code == 1
    assert "no máximo 1024" in capsys.readouterr().out


def test_refuses_when_confirmation_differs(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["--name", "Ana", "--email", "ana@example.com"],
        read_secret=answers("senha-longa-1", "senha-longa-2"),
    )

    assert code == 1
    assert "não conferem" in capsys.readouterr().out
