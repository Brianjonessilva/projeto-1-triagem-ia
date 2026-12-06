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
docker compose up -d --wait   # sobe o PostgreSQL e espera ficar pronto (Docker Desktop aberto)
uv run alembic upgrade head   # cria as tabelas no banco
uv run uvicorn app.main:app --reload
```

Depois abra:

- <http://localhost:8000/health>: confirma que a aplicação está no ar
- <http://localhost:8000/docs>: documentação interativa da API

## Como rodar os testes

```bash
uv run pytest             # testes
uv run ruff check .       # estilo
uv run mypy app tests migrations   # tipos
```

Os mesmos comandos rodam automaticamente no GitHub a cada push (veja `.github/workflows/ci.yml`).

## Estrutura

```
projeto-1-triagem-ia/
├── app/
│   ├── main.py          # monta a aplicação FastAPI
│   ├── config.py        # configuração via variáveis de ambiente
│   ├── db.py            # conexão com o banco (SQLAlchemy)
│   ├── models.py        # tabelas do banco (modelo Message)
│   └── api/
│       └── health.py    # rota /health
├── migrations/          # histórico de mudanças do banco (Alembic)
│   └── versions/        # uma migration por arquivo, em ordem de data
├── tests/               # testes automatizados
├── docs/
│   └── roteiro.md       # etapas e decisões do projeto
├── .env.example         # modelo das variáveis de ambiente (sem segredos)
├── alembic.ini          # configuração do Alembic
├── docker-compose.yml   # PostgreSQL para desenvolvimento
└── pyproject.toml       # dependências e configuração das ferramentas
```

## Problemas encontrados e como foram resolvidos

### Conexão com o banco travando no Windows (etapa 2)

**Sintoma:** ao testar o modelo `Message` no PostgreSQL de verdade, o script travou
e nunca terminou, sem mostrar erro nenhum.

**Investigação:** testei a conexão de duas formas, mudando só o endereço.
Com `127.0.0.1` ela abriu em 0,02 s. Com `localhost`, demorou 5 s, e só não travou
para sempre porque o teste tinha um tempo limite.

**Causa:** no Windows, `localhost` tenta primeiro o endereço IPv6 (`::1`) e só depois
o IPv4 (`127.0.0.1`). Por segurança, o Postgres do `docker-compose.yml` foi configurado
para aceitar conexões só em `127.0.0.1`, o que impede outros aparelhos da rede de
acessar o banco. A tentativa por `::1` ficava esperando uma resposta que não vinha.

**Correção:**
- O endereço padrão do banco passou a ser `127.0.0.1` (commit `fix: banco em 127.0.0.1 em vez de localhost`).
- A conexão ganhou tempo limite de 5 s (`connect_timeout`): se o banco não responder,
  a aplicação mostra um erro em vez de travar em silêncio.

**Lição:** um ajuste de segurança (restringir a porta) mudou o comportamento de outra
parte do sistema. Testar contra o banco real, e não só com testes sem banco, foi o que revelou o problema.

## Limitações conhecidas

- Por enquanto existe só a fundação (rota `/health`). Recebimento de mensagens,
  banco de dados e classificação com IA chegam nas próximas etapas.

## Autor

Brian Jones Silva
