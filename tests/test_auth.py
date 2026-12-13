"""Senhas e destino depois do login: regras que não precisam de banco."""

import threading
import time

import pytest

from app import passwords
from app.auth import DEFAULT_AFTER_LOGIN, safe_next_path
from app.passwords import MAX_CONCURRENT_HASHES, hash_password, verify_password


def test_hash_is_not_the_password_and_verifies() -> None:
    password_hash = hash_password("cavalo-correto-bateria")

    assert "cavalo-correto-bateria" not in password_hash
    assert password_hash.startswith("$argon2id$")
    assert verify_password(password_hash, "cavalo-correto-bateria")
    assert not verify_password(password_hash, "cavalo-errado-bateria")


def test_same_password_gives_different_hashes() -> None:
    # O "sal" aleatório: dois hashes iguais entregariam quem usa a mesma senha.
    assert hash_password("mesma-senha-123") != hash_password("mesma-senha-123")


def test_corrupted_hash_counts_as_wrong_password() -> None:
    assert not verify_password("isto-nao-e-um-hash", "qualquer")


@pytest.mark.parametrize(
    "value",
    ["/painel", "/painel?status=needs_review", "/painel/mensagens/123"],
)
def test_next_path_keeps_paths_of_this_site(value: str) -> None:
    assert safe_next_path(value) == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "https://site-falso.com/painel",
        "//site-falso.com/painel",
        "/\\site-falso.com",
        "painel",
        "javascript:alert(1)",
        # O navegador apaga tabulação e quebra de linha: "/\t/site" viraria "//site".
        "/\t/site-falso.com",
        "/\n/site-falso.com",
        "/painel\r\nSet-Cookie: x=1",
    ],
)
def test_next_path_refuses_other_sites(value: str | None) -> None:
    assert safe_next_path(value) == DEFAULT_AFTER_LOGIN


class SlowHasher:
    """Faz o papel do Argon2: demora um pouco e conta quantos cálculos rodam juntos."""

    def __init__(self) -> None:
        self.running = 0
        self.peak = 0
        self.lock = threading.Lock()

    def verify(self, _hash: str, _password: str) -> bool:
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        time.sleep(0.05)
        with self.lock:
            self.running -= 1
        return True


def test_at_most_a_few_password_checks_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # Cada cálculo de verdade reserva 64 MiB: uma rajada de logins não pode rodar toda junta.
    slow = SlowHasher()
    monkeypatch.setattr(passwords, "_hasher", slow)

    threads = [threading.Thread(target=verify_password, args=("hash", "senha")) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert slow.peak == MAX_CONCURRENT_HASHES
