# Imagem da API (e do comando de migrations). Construída pelo docker-compose.yml e pelo CI.
#
# Dois estágios:
# 1. "build": instala as dependências com o uv num .venv.
# 2. "runtime": copia só o .venv e o código. Fica sem uv, sem cache e sem compiladores.
#
# O .env NUNCA entra aqui (veja o .dockerignore): as variáveis vêm do compose ou do ambiente.

# Mesma versão do uv no computador e no CI (.github/workflows/ci.yml).
FROM ghcr.io/astral-sh/uv:0.13.12 AS uv

FROM python:3.12-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
# Compila os .pyc na instalação (a API sobe mais rápido) e copia os arquivos em vez de usar
# links, porque o .venv vai ser levado para outra imagem.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Primeiro só as dependências: enquanto pyproject.toml e uv.lock não mudarem, o Docker
# reaproveita esta camada, e mudar o código não reinstala nada.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim AS runtime
# Usuário sem privilégios: se alguém explorar uma falha da API, não vira root no container.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=build /app/.venv /app/.venv
# Só o que roda: a API (com os prompts e, do painel, templates e static) e as migrations.
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./

USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
