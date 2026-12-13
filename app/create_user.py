"""Cria um usuário do painel: `uv run python -m app.create_user --name "Ana" --email ana@x.com`.

A senha é pedida no terminal, duas vezes, sem aparecer na tela. Ela não é um argumento
de propósito: o que se digita na linha de comando fica no histórico do terminal.

Código de saída: 0 = criado; 1 = dados recusados (e-mail inválido ou já usado, senha
curta ou diferente na confirmação); 2 = falha inesperada (banco fora do ar...).
"""

import argparse
import getpass
import logging
import traceback
from collections.abc import Callable, Sequence

from pydantic import EmailStr, TypeAdapter, ValidationError

from app.config import Settings, get_settings
from app.db import create_db_engine, create_session_factory
from app.models import USER_NAME_MAX_LENGTH
from app.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from app.users import EmailAlreadyUsed, create_user

logger = logging.getLogger(__name__)

_email_adapter: TypeAdapter[str] = TypeAdapter(EmailStr)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.create_user", description="Cria um usuário do painel."
    )
    parser.add_argument("--name", required=True, help="nome que aparece no painel")
    parser.add_argument("--email", required=True, help="e-mail usado para entrar")
    return parser.parse_args(argv)


def ask_password(read_secret: Callable[[str], str]) -> str | None:
    """Pede a senha duas vezes. None se o tamanho não servir ou se as duas não baterem."""
    password = read_secret("Senha: ")
    if len(password) < MIN_PASSWORD_LENGTH:
        print(f"A senha precisa de pelo menos {MIN_PASSWORD_LENGTH} caracteres.")
        return None
    if len(password) > MAX_PASSWORD_LENGTH:
        print(f"A senha pode ter no máximo {MAX_PASSWORD_LENGTH} caracteres.")
        return None
    if read_secret("Repita a senha: ") != password:
        print("As senhas não conferem.")
        return None
    return password


def main(
    argv: Sequence[str] | None = None,
    settings: Settings | None = None,
    read_secret: Callable[[str], str] = getpass.getpass,
) -> int:
    """Os testes passam a configuração de teste e uma função no lugar do getpass."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = parse_args(argv)
    name = args.name.strip()
    if not name:
        print("O nome não pode ficar vazio.")
        return 1
    # O mesmo limite da coluna: acima dele, o banco recusaria com um erro pouco claro.
    if len(name) > USER_NAME_MAX_LENGTH:
        print(f"O nome pode ter no máximo {USER_NAME_MAX_LENGTH} caracteres.")
        return 1
    try:
        email = _email_adapter.validate_python(args.email.strip())
    except ValidationError:
        print("E-mail inválido.")
        return 1
    password = ask_password(read_secret)
    if password is None:
        return 1

    try:
        settings = settings or get_settings()
        engine = create_db_engine(settings)
        try:
            with create_session_factory(engine)() as session:
                user = create_user(session, name, email, password)
        finally:
            engine.dispose()
    except EmailAlreadyUsed:
        print("Já existe um usuário com este e-mail.")
        return 1
    except Exception as exc:
        # Só o tipo e o traceback, sem a mensagem: ela pode trazer o endereço do banco
        # (com senha). Mesmo cuidado do app/reprocess.py.
        frames = "".join(traceback.format_tb(exc.__traceback__))
        logger.error("criação de usuário falhou (%s)\n%s", type(exc).__name__, frames)
        print(f"Falha inesperada ao criar o usuário ({type(exc).__name__}). Veja o log.")
        return 2
    print(f"Usuário criado: {user.name} <{user.email}>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
