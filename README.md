# Triagem IA

[![CI](https://github.com/Brianjonessilva/projeto-1-triagem-ia/actions/workflows/ci.yml/badge.svg)](https://github.com/Brianjonessilva/projeto-1-triagem-ia/actions/workflows/ci.yml)

Sistema que recebe mensagens de clientes, usa IA (Claude) para identificar o assunto
e a prioridade de cada uma e encaminha o atendimento para o departamento certo,
com uma sugestão de resposta que uma pessoa revisa antes de enviar.

> 🚧 **Em construção — etapa 1 de 7 (fundação).** Veja o [roteiro do projeto](docs/roteiro.md).

## Problema que resolve

Uma empresa que recebe centenas de mensagens por dia ("fui cobrado duas vezes",
"não consigo entrar na minha conta", "quero cancelar") precisa de alguém lendo
cada uma e repassando para o setor responsável. O Triagem IA automatiza essa
triagem, sem tirar a pessoa do processo: a IA classifica e sugere, a equipe revisa e decide.

O foco do projeto não é só "chamar uma IA", e sim construir um software que continua
funcionando quando a IA erra ou sai do ar, e que mede com dados se ela está acertando.

## Tecnologias

| Para quê | O quê |
|---|---|
| Linguagem e API | Python 3.12, FastAPI |
| Validação e configuração | Pydantic, pydantic-settings |
| Testes e qualidade | pytest, mypy (tipos), Ruff (estilo) |
| Integração contínua | GitHub Actions |
| IA *(etapa 3)* | Claude (Anthropic) |
| Banco de dados *(etapa 2)* | PostgreSQL, SQLAlchemy, Alembic, Docker Compose |

## Como executar

Pré-requisito: [uv](https://docs.astral.sh/uv/getting-started/installation/)
(gerenciador de projetos Python; ele instala até o Python certo, se precisar).

```bash
git clone https://github.com/Brianjonessilva/projeto-1-triagem-ia.git
cd projeto-1-triagem-ia
cp .env.example .env      # no Windows (PowerShell): copy .env.example .env
uv sync                   # cria o ambiente e instala as dependências
uv run uvicorn app.main:app --reload
```

Depois abra:

- <http://localhost:8000/health>: confirma que a aplicação está no ar
- <http://localhost:8000/docs>: documentação interativa da API

## Como rodar os testes

```bash
uv run pytest             # testes
uv run ruff check .       # estilo
uv run mypy app tests     # tipos
```

Os mesmos comandos rodam automaticamente no GitHub a cada push (veja `.github/workflows/ci.yml`).

## Estrutura

```
projeto-1-triagem-ia/
├── app/
│   ├── main.py          # monta a aplicação FastAPI
│   ├── config.py        # configuração via variáveis de ambiente
│   └── api/
│       └── health.py    # rota /health
├── tests/               # testes automatizados
├── docs/
│   └── roteiro.md       # etapas e decisões do projeto
├── .env.example         # modelo das variáveis de ambiente (sem segredos)
└── pyproject.toml       # dependências e configuração das ferramentas
```

## Limitações conhecidas

- Por enquanto existe só a fundação (rota `/health`). Recebimento de mensagens,
  banco de dados e classificação com IA chegam nas próximas etapas.

## Autor

Brian Jones Silva
