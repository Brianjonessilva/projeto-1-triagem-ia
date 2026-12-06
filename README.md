# Triagem IA

[![CI](https://github.com/Brianjonessilva/projeto-1-triagem-ia/actions/workflows/ci.yml/badge.svg)](https://github.com/Brianjonessilva/projeto-1-triagem-ia/actions/workflows/ci.yml)

Sistema que recebe mensagens de clientes, usa IA (Claude) para identificar o assunto
e a prioridade de cada uma e encaminha o atendimento para o departamento certo,
com uma sugestão de resposta que uma pessoa revisa antes de enviar.

> 🚧 **Em construção — etapa 2 de 7 concluída (banco de dados e API de mensagens).** Próxima: classificação com IA. Veja o [roteiro do projeto](docs/roteiro.md).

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

## Endpoints

| Método e rota | O que faz | Respostas |
|---|---|---|
| `POST /messages` | Recebe e salva a mensagem de um cliente | 201 com `id` e `status: received`; 422 se os dados forem inválidos |
| `GET /messages` | Lista as mensagens, mais novas primeiro | 200 com `items`, `total`, `limit`, `offset` |
| `GET /messages/{id}` | Detalhe de uma mensagem | 200; 404 se não existir; 422 se o id não for UUID |
| `GET /health` | Diz se a aplicação está no ar | 200 |

Filtros da listagem (todos opcionais, só aceitam os valores abaixo; outro valor → 422):

| Filtro | Valores |
|---|---|
| `status` | `received`, `classified`, `retry_pending`, `needs_review`, `routed` |
| `category` | `billing`, `account_access`, `cancellation`, `technical_support`, `sales`, `other` |
| `priority` | `low`, `medium`, `high`, `urgent` |

O departamento sai da categoria por uma regra no código (`app/routing.py`):

| Categoria | Departamento |
|---|---|
| `billing` | `finance` (Financeiro) |
| `account_access` | `support` (Suporte) |
| `cancellation` | `retention` (Retenção) |
| `technical_support` | `technical_support` (Suporte Técnico) |
| `sales` | `sales` (Comercial) |
| `other` | `manual_triage` (Triagem manual) |
Paginação: `limit` (1 a 100, padrão 20) e `offset` (padrão 0).

Exemplo (terminal Linux, macOS ou Git Bash):

```bash
curl -i -X POST http://localhost:8000/messages \
  -H "Content-Type: application/json" \
  -d '{
    "customer_name": "Ana Souza",
    "customer_email": "ana@example.com",
    "content": "Meu pedido chegou com defeito."
  }'
```

No Windows (PowerShell), use `curl.exe` no lugar de `curl`, porque lá `curl` é um apelido
de outro comando (`Invoke-WebRequest`). Ou teste pelo `/docs`, no botão **Try it out**.

A resposta vem com o cabeçalho `Location: /messages/<id>`, o endereço da mensagem criada.

Regras de validação: `customer_name` com 1 a 120 caracteres, `customer_email` em formato
válido, `content` com 1 a 5000 caracteres (espaços nas pontas são removidos antes de contar).
Campos que a API não conhece, como `status`, são recusados com 422.

## Como rodar os testes

```bash
docker compose up -d --wait        # os testes de integração precisam do Postgres
uv run pytest                      # todos os testes
uv run pytest -m "not integration" # só os rápidos, sem banco
uv run ruff check .                # estilo
uv run mypy app tests migrations   # tipos
```

Os testes de integração usam um banco separado, `triagem_test`, criado sozinho na primeira
vez. Ele é esvaziado a cada teste, então seus dados do banco `triagem` nunca são tocados.
Se o Postgres estiver desligado, esses testes aparecem como *skipped* (pulados) no seu
computador; no CI, banco fora do ar é falha.

No GitHub, a cada push, o CI sobe um PostgreSQL de verdade e roda, nesta ordem: estilo,
tipos, `alembic upgrade head` (migrations do zero), `alembic check` (modelo alterado sem
migration quebra o CI), `downgrade base` + `upgrade head` (o caminho de volta funciona)
e todos os testes. Veja `.github/workflows/ci.yml`.

## Estrutura

```
projeto-1-triagem-ia/
├── app/
│   ├── main.py          # monta a aplicação FastAPI
│   ├── config.py        # configuração via variáveis de ambiente
│   ├── db.py            # conexão com o banco (SQLAlchemy)
│   ├── models.py        # tabelas do banco (modelo Message)
│   ├── schemas.py       # formatos de entrada e saída da API (validação)
│   ├── repository.py    # consultas ao banco (criar, buscar, listar mensagens)
│   ├── routing.py       # regra de negócio: categoria → departamento
│   └── api/
│       ├── health.py    # rota /health
│       └── messages.py  # rotas /messages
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

- A classificação com IA ainda não existe (etapa 3): toda mensagem fica como `received`.
- As rotas de leitura (`GET /messages`) não têm autenticação e expõem dados de clientes
  (nome, e-mail, texto). Não publique a API assim; o acesso protegido chega com o painel (etapa 6).
- A paginação usa `limit`/`offset`, simples e suficiente para o volume deste projeto.
  Com milhões de linhas, páginas muito distantes ficam lentas; aí o caminho seria
  paginação por cursor (continuar a partir do último item visto).

## Autor

Brian Jones Silva
