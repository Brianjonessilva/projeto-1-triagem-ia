"""Senhas: gerar o hash e conferir, com Argon2 (etapa 6).

O que é um hash de senha: uma "impressão digital" calculada a partir da senha, que não dá
para desfazer. O banco guarda só ela. No login, calculamos de novo a partir da senha
digitada e comparamos. Se o banco vazar, quem pegar os dados não tem as senhas.

Por que Argon2: ele é lento e gasta memória de propósito (dezenas de milissegundos por
conta). Para quem entra, a demora não se nota; para quem tenta adivinhar bilhões de senhas
a partir de um banco vazado, fica caro demais. É o algoritmo recomendado pela OWASP.
Cada hash leva um "sal" aleatório: duas pessoas com a mesma senha têm hashes diferentes.
"""

import threading
from functools import cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# Parâmetros padrão da biblioteca (seguem a recomendação da RFC 9106). Ficam gravados
# dentro de cada hash, então dá para endurecê-los no futuro sem invalidar senhas antigas.
_hasher = PasswordHasher()

# Abaixo disso a senha é recusada no cadastro (mínimo da NIST SP 800-63B).
MIN_PASSWORD_LENGTH = 8
# Acima disso, recusada no cadastro e no login. O limite barra envios gigantes no login
# (calcular o hash de uma "senha" de megabytes ocuparia o servidor à toa) e é o mesmo nos
# dois lados: uma senha aceita no cadastro sempre cabe no formulário de login.
MAX_PASSWORD_LENGTH = 1024

# Quantos cálculos de Argon2 rodam ao mesmo tempo, por processo. Cada um reserva
# memory_cost de memória (64 MiB no padrão). Sem limite, o FastAPI atende até 40 logins em
# paralelo (40 × 64 MiB ≈ 2,5 GB): uma rajada de logins, mesmo com senhas erradas,
# derrubaria um servidor pequeno por falta de memória. Com 4, o pico fica em ~256 MiB, e o
# excesso espera na fila. Um login leva ~0,1 s, então 4 de cada vez dão ~40 logins/s.
MAX_CONCURRENT_HASHES = 4
_hash_slots = threading.BoundedSemaphore(MAX_CONCURRENT_HASHES)


def hash_password(password: str) -> str:
    with _hash_slots:
        return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """True se a senha bate com o hash. Hash corrompido conta como senha errada."""
    with _hash_slots:
        try:
            return _hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False


def needs_rehash(password_hash: str) -> bool:
    """True se o hash foi feito com parâmetros mais fracos que os atuais (não calcula hash)."""
    return _hasher.check_needs_rehash(password_hash)


@cache
def _dummy_hash() -> str:
    return hash_password("senha-que-nao-pertence-a-ninguem")


def spend_verification_time(password: str) -> None:
    """Gasta o mesmo tempo de uma conferência de verdade, sem conferir nada.

    Usado no login quando o e-mail não existe. Sem isso, "e-mail desconhecido" responderia
    bem mais rápido que "senha errada", e alguém medindo o tempo descobriria quais e-mails
    têm conta. Passa pelo mesmo limite de cálculos simultâneos, então também espera na
    mesma fila que um login de verdade.
    """
    verify_password(_dummy_hash(), password)
