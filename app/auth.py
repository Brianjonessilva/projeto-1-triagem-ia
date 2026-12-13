"""Login do painel: conferir quem entra, lembrar quem entrou e barrar quem não entrou.

Como a sessão funciona (para quem nunca mexeu com isso):

- HTTP não tem memória: cada requisição chega sozinha. Para o servidor saber que a próxima
  requisição é da mesma pessoa que acabou de entrar, ele manda ao navegador um **cookie**,
  que o navegador devolve em toda requisição seguinte.
- Aqui o cookie guarda só o id do usuário, **assinado** com SESSION_SECRET_KEY (o
  SessionMiddleware do Starlette faz isso, em app/main.py). A assinatura é um selo: se
  alguém trocar o id dentro do cookie, o selo não bate, e o cookie é ignorado.
  Assinado não é cifrado: o conteúdo dá para ler, por isso ali vai só o id, nada sensível.
- `HttpOnly`: o JavaScript da página não lê o cookie, então um script injetado não o rouba.
  `SameSite=Lax`: o navegador não manda o cookie num POST vindo de outro site.
- A cada requisição, o usuário é buscado de novo no banco. Desativar a conta
  (`is_active = false`) tira o acesso na hora, mesmo de quem já estava dentro.
- Dois prazos: o do cookie (SESSION_MAX_AGE_HOURS sem usar, renovado a cada uso) e um teto
  desde o login (SESSION_ABSOLUTE_MAX_HOURS), gravado no cookie e conferido aqui. O teto
  impede que um cookie usado de tempos em tempos valha para sempre.
"""

import logging
import time
import uuid
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app import users
from app.db import get_session
from app.models import User
from app.passwords import hash_password, needs_rehash, spend_verification_time, verify_password

logger = logging.getLogger(__name__)

SESSION_USER_KEY = "user_id"
# Quando a pessoa entrou (segundos desde 1970, o "epoch"). Assinado junto com o resto.
SESSION_LOGIN_AT_KEY = "login_at"
# Folga para relógios de servidores diferentes que não batem por alguns segundos.
CLOCK_SKEW_SECONDS = 60

# O relógio usado nos prazos. Os testes trocam esta função para "avançar o tempo".
_now = time.time
# Para onde ir depois do login quando não há um destino (ou ele não é confiável).
DEFAULT_AFTER_LOGIN = "/painel"


class LoginRequired(Exception):
    """A página pede login. app/main.py transforma isto num redirecionamento para /login."""

    def __init__(self, next_path: str) -> None:
        super().__init__(next_path)
        self.next_path = next_path


def authenticate(session: Session, email: str, password: str) -> User | None:
    """Devolve o usuário se e-mail e senha conferem e a conta está ativa; senão, None.

    Os três motivos de recusa (e-mail desconhecido, senha errada, conta desativada) levam
    o mesmo tempo e dão a mesma resposta: quem tenta não descobre quais e-mails existem.
    """
    user = users.get_user_by_email(session, email)
    if user is None:
        spend_verification_time(password)
        return None
    if not verify_password(user.password_hash, password):
        return None
    if not user.is_active:
        return None
    if needs_rehash(user.password_hash):
        # Os parâmetros do Argon2 ficaram mais fortes desde que esta senha foi gravada.
        # Só agora temos a senha em mãos para refazer o hash, então é aqui que se atualiza.
        user.password_hash = hash_password(password)
        session.commit()
    return user


def login_user(request: Request, user: User) -> None:
    # Limpa o que houver antes de gravar: nada de uma sessão anterior sobrevive ao login.
    request.session.clear()
    request.session[SESSION_USER_KEY] = str(user.id)
    request.session[SESSION_LOGIN_AT_KEY] = int(_now())
    logger.info("login ok (usuário %s)", user.id)


def logout_user(request: Request) -> None:
    request.session.clear()


def _login_expired(request: Request) -> bool:
    """True se passou do teto desde o login, ou se o cookie não diz quando foi o login."""
    login_at = request.session.get(SESSION_LOGIN_AT_KEY)
    # bool é um tipo de int no Python: "true" no cookie não pode valer como horário.
    if not isinstance(login_at, int) or isinstance(login_at, bool):
        return True
    max_seconds = request.app.state.settings.session_absolute_max_hours * 3600
    elapsed = _now() - login_at
    # Login "no futuro" também é recusado: só aconteceria com um cookie adulterado.
    return elapsed > max_seconds or elapsed < -CLOCK_SKEW_SECONDS


def current_user_or_none(request: Request, session: Session) -> User | None:
    """O usuário da sessão, se o cookie é válido, está no prazo e a conta está ativa."""
    raw_id = request.session.get(SESSION_USER_KEY)
    if raw_id is None:
        return None
    if _login_expired(request):
        request.session.clear()
        return None
    try:
        user_id = uuid.UUID(raw_id)
    except (ValueError, TypeError):
        request.session.clear()
        return None
    user = users.get_user(session, user_id)
    if user is None or not user.is_active:
        # Conta apagada ou desativada: o cookie deixa de valer.
        request.session.clear()
        return None
    return user


def get_current_user(request: Request, session: Annotated[Session, Depends(get_session)]) -> User:
    """Dependência das páginas que exigem login. Sem login, manda para /login."""
    user = current_user_or_none(request, session)
    if user is None:
        path = request.url.path
        if request.url.query:
            path = f"{path}?{request.url.query}"
        raise LoginRequired(path)
    return user


# Atalho para as rotas: `user: CurrentUser` exige login e entrega o usuário.
CurrentUser = Annotated[User, Depends(get_current_user)]

API_LOGIN_REQUIRED = "Login necessário: entre no painel (/login) para usar esta rota"


def get_api_user(request: Request, session: Annotated[Session, Depends(get_session)]) -> User:
    """Dependência das rotas da API que exigem login (etapa 6, T3). Sem login, 401 em JSON.

    É o mesmo login do painel (o cookie da sessão), com as mesmas regras: prazos, conta
    desativada, cookie forjado. A diferença está na resposta: quem chama a API é um programa
    (o Swagger, um script), e não uma pessoa num navegador, então ele recebe um 401 com a
    explicação, e não um redirecionamento para a página de login.

    Ela roda antes da validação dos parâmetros: sem login, um id inexistente ou um filtro
    errado também dão 401 (e não 404 ou 422), e ninguém de fora descobre nada pela resposta.
    """
    user = current_user_or_none(request, session)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=API_LOGIN_REQUIRED)
    return user


# Para documentar o 401 nas rotas protegidas (aparece no /docs).
API_401_RESPONSE: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: {"description": "Sem login (entre no painel em /login)"}
}


def safe_next_path(value: str | None) -> str:
    """O destino depois do login, só se for um caminho deste mesmo site.

    Sem esta conferência, um link como /login?next=https://site-falso.com levaria a pessoa,
    logo depois de digitar a senha, para uma cópia falsa do painel (open redirect).
    "//site" e "/\\site" também são recusados: o navegador os trata como outro site.
    Caracteres de controle (tabulação, quebra de linha...) também: o navegador os apaga da
    URL, e "/<tab>/site" viraria "//site".
    """
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return DEFAULT_AFTER_LOGIN
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return DEFAULT_AFTER_LOGIN
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return DEFAULT_AFTER_LOGIN
    return value
