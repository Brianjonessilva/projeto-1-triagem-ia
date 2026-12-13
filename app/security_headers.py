"""Cabeçalhos de segurança em todas as respostas (etapa 6).

Cabeçalhos HTTP que dizem ao navegador o que ele pode e não pode fazer com a página:

- `X-Frame-Options: DENY` e `frame-ancestors 'none'`: nenhum outro site pode mostrar estas
  páginas dentro de um quadro (<iframe>). Sem isso, um site falso poderia exibir o painel
  "invisível" por cima de um botão dele e fazer a pessoa clicar sem saber (clickjacking).
- `X-Content-Type-Options: nosniff`: o navegador respeita o tipo declarado do arquivo e não
  "adivinha" (um texto não vira script).
- `Referrer-Policy: same-origin`: o endereço das páginas do painel (que pode ter filtros e
  ids) não vai para outros sites quando alguém clica num link externo.
- `Content-Security-Policy` completa nas páginas do painel: só roda script e só carrega CSS
  deste mesmo site. Se um dia algum texto escapar do Jinja2 e virar <script>, o navegador
  se recusa a executá-lo. Fica só nas páginas do painel porque a documentação da API
  (/docs) carrega scripts de um CDN.
- `Strict-Transport-Security` (só em produção): depois da primeira visita, o navegador só
  aceita falar com o site por HTTPS, mesmo se alguém digitar http://.

É um middleware ASGI "puro" (e não um @app.middleware("http")): o atalho do Starlette tem
problemas conhecidos com tarefas em segundo plano, e a classificação da IA usa uma.
"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Páginas do painel, que recebem a política completa de conteúdo.
PANEL_PATH_PREFIXES = ("/painel", "/login", "/logout")

# Só o próprio site. img-src aceita "data:" porque o Pico CSS e o painel.css desenham ícones
# (setas, sol e lua) como imagens embutidas no CSS. form-action: formulários só enviam para
# este site. base-uri e object-src: fecham dois truques antigos de injeção.
PANEL_CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "object-src 'none'",
    ]
)
# No resto (API, /docs), só a proibição de quadros.
DEFAULT_CSP = "frame-ancestors 'none'"
# Um ano. Sem includeSubDomains: este cabeçalho não deve decidir por outros subdomínios.
HSTS = "max-age=31536000"


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, https_only: bool) -> None:
        self.app = app
        self.https_only = https_only

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope["path"]
        csp = PANEL_CSP if path.startswith(PANEL_PATH_PREFIXES) else DEFAULT_CSP
        extra = [
            (b"x-frame-options", b"DENY"),
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"same-origin"),
            (b"content-security-policy", csp.encode()),
        ]
        if self.https_only:
            extra.append((b"strict-transport-security", HSTS.encode()))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                # Não duplica um cabeçalho que a rota já tenha definido.
                existing = {name.lower() for name, _ in message.get("headers", [])}
                headers = list(message.get("headers", []))
                headers.extend(item for item in extra if item[0] not in existing)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
