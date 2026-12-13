# Roteiro do projeto

Este documento mostra como o Triagem IA está sendo construído, etapa por etapa.
Cada etapa termina com testes passando e um commit no GitHub, então o histórico
do repositório conta a evolução do projeto.

## Como o sistema funciona (visão geral)

```
Cliente envia mensagem
        │
        ▼
┌──────────────────┐   1. salva a mensagem ANTES de tudo (nada se perde)
│  API (FastAPI)   │───────────────────────────────┐
└──────────────────┘                               ▼
        │                                  ┌───────────────┐
        │ 2. pede a classificação          │  PostgreSQL   │
        ▼                                  └───────────────┘
┌──────────────────┐                               ▲
│  Classificador   │  3. devolve JSON:             │
│  (Claude)        │     categoria, prioridade,    │
└──────────────────┘     assunto, resposta sugerida│
        │                                          │
        ▼                                          │
┌──────────────────┐  4. valida o JSON e aplica    │
│ Regras de negócio│     as regras (categoria →    │
│                  │     departamento)  ───────────┘
└──────────────────┘
        │
        ▼
Painel: a equipe vê os atendimentos, revisa a resposta sugerida e encaminha
```

**Ideia central:** a IA só *classifica*. Quem decide para onde o atendimento vai,
o que acontece quando a IA erra e o que acontece quando ela sai do ar é o nosso código.

### Ciclo de vida de um atendimento

| Status (no código) | Significado |
|---|---|
| `received` | Mensagem salva, ainda não classificada |
| `processing` | Reservada: a IA está classificando agora (etapa 4) |
| `classified` | A IA classificou e a resposta passou na validação |
| `retry_pending` | A IA estava fora do ar, ou houve erro de configuração; vai ser reprocessada |
| `needs_review` | A IA devolveu algo inválido, ou falhou vezes demais; uma pessoa precisa classificar |
| `routed` | Uma pessoa confirmou ou corrigiu e encaminhou ao departamento |

## Etapas

### Etapa 1 — Fundação ✅
Estrutura do projeto, servidor FastAPI rodando, configuração por variáveis de
ambiente, primeiro endpoint (`/health`), testes automatizados, verificação de
estilo (Ruff) e de tipos (mypy), e pipeline de CI no GitHub Actions.

- **Você aprende:** organização de projeto Python, FastAPI, injeção de dependência, pytest, CI.
- **O recrutador vê:** projeto que roda com poucos comandos e testes rodando a cada push.

### Etapa 2 — Banco de dados e API de mensagens ✅
PostgreSQL via Docker Compose, SQLAlchemy, migrations com Alembic.
Endpoints para receber uma mensagem, listar (com filtros) e ver detalhes.
Validação dos dados de entrada e testes de integração com banco.

- **Você aprende:** modelagem de dados, migrations, Docker Compose, testes de integração.
- **O recrutador vê:** API validada, banco versionado por migrations e CI que testa contra um Postgres de verdade e barra modelo alterado sem migration.

### Etapa 3 — Classificação com IA ✅
Integração com o Claude pedindo saída estruturada (JSON). Validação da resposta
com Pydantic. Regras de negócio no código (categoria → departamento).
Uma interface `Classifier` com duas implementações: a real (Claude) e uma falsa
para os testes rodarem sem gastar com a API.

- **Você aprende:** integrar IA como *peça de software*, prompts, validação, testes com dublês.
- **Decisão:** a saída estruturada usa `messages.parse(output_format=...)`, que restringe a
  resposta ao schema e devolve o objeto já validado. O briefing falava em "tool use com schema
  JSON", que era a forma antiga de obter JSON; o `parse` é o caminho atual e mais simples.
- **Teste manual com a API real (2026-12-06):** modelo `claude-haiku-5-5`, prompt v1, esforço `low`.
  Cobrança → billing/medium (2,3 s); sistema fora do ar → technical_support/urgent (1,9 s);
  tentativa de prompt injection → other/low (2,1 s), ou seja, a defesa funcionou. Nenhuma resposta
  prometeu prazo nem reembolso, e o tempo limite de 15 s tem folga de sobra. O primeiro erro foi um
  400 por falta de créditos na conta; por isso o erro da API passou a mostrar o tipo e a mensagem
  devolvidos, não só o número do status.
- **Teste manual de ponta a ponta (2026-12-06):** POST pela documentação interativa respondeu 201
  `received`; o GET em seguida mostrou `classified`, `billing`/`medium`, departamento `finance` e a
  resposta sugerida, sem prometer prazo nem estorno. Prints na seção "Demonstração" do README.

### Etapa 4 — Resiliência ✅
Cada falha da IA ganhou um tipo (temporária, da mensagem, de configuração), e o tipo decide o
próximo status: `retry_pending` ou `needs_review`. Uma reserva (`processing`) impede que dois
processos classifiquem a mesma mensagem. O comando `uv run python -m app.reprocess` tenta de novo
as mensagens paradas, e o `PATCH /messages/{id}/route` deixa uma pessoa confirmar ou corrigir e
encaminhar. Detalhes no README, em "Quando a IA falha".

- **Aceite (cenário do vídeo):** "IA fora do ar; todas as mensagens recebidas nesse período ficam
  guardadas e são processadas quando ela volta." Virou um teste de integração: 5 mensagens chegam
  com a IA fora do ar, todas respondem 201 e ficam `retry_pending`; a IA volta, o reprocessamento
  roda e as 5 ficam `classified`, com exatamente 5 chamadas à IA.
- **Resolvido o que estava anotado na etapa 3:** sem camada de tentativas por cima da do SDK;
  a mensagem é reservada (`processing`) antes de chamar a IA; as `received` órfãs entram no
  reprocessamento; erro de configuração ganhou tratamento próprio (não soma `attempts`).
- **Teste manual com a API real (2026-12-11):** a chave da API tinha vencido em 06/12, então o
  cenário "IA com problema de configuração" era real.
  - POST com a chave vencida → `retry_pending`, `attempts: 0`, `last_error: "chave da API recusada (401)"`.
  - Reprocessamento com 1 mensagem só (a segunda ainda não tinha sido enviada): suspeita sem
    veredito, aviso no resumo, saída 0. Isso testou sem querer o caso corrigido no `534988f`.
  - Reprocessamento com 2 mensagens: dois 401, "dois erros de configuração seguidos: lote
    interrompido", aviso de ATENÇÃO e as duas continuaram `retry_pending`.
  - Chave nova no `.env` → reprocessamento: dois `200 OK`, 2 processadas, 2 classificadas.
  - `PATCH /route` com `{"category": "billing", "priority": "low"}` → 200, `routed`, `finance`,
    `routed_at` preenchido.
  - O mesmo corpo aplicado por engano na mensagem de acesso à conta, que a IA tinha classificado
    certo, também foi aceito: o sistema obedece à correção humana, como deve. Isso gerou uma ideia
    para a etapa 6 (abaixo).
  - Prints no README, na seção "Quando a IA falha".

- **Você aprende:** tratamento de falhas, o que o vídeo chama de "integrar uma tecnologia que você não controla";
  concorrência no banco (UPDATE condicional, reserva com prazo, cerca).

### Etapa 5 — Avaliação da IA ✅
Um conjunto de 50 mensagens fictícias classificadas à mão. Um script compara o que
a IA respondeu com o esperado e gera um relatório (acerto por categoria, onde ela
mais erra). Serve para provar se uma mudança de prompt ou de modelo melhorou ou piorou.

> **Anotado na etapa 3:** incluir cobrança duplicada no dataset e decidir se dinheiro cobrado
> indevidamente deve ser prioridade `high`. Hoje o critério de `high` fala só em "impede o uso",
> e por isso a IA classificou a cobrança como `medium`. Se o critério mudar, vira o prompt v2.

- **Feito:**
  - 50 mensagens fictícias com gabarito, mais 10 escritas pelo Brian como conjunto de prova;
  - o comando `evals.run`, com custo máximo e confirmação antes de gastar;
  - relatório com acerto, variação entre repetições, injeções, tempo e custo;
  - comparação entre esforços e entre versões do prompt, com travas automáticas.
- **Resposta à anotação da etapa 3:** o Brian decidiu que dinheiro cobrado indevidamente é `high`,
  e os gabaritos seguem isso. A regra entrou nos prompts v2 e v3. Os dois corrigiram a cobrança
  duplicada, mas foram rejeitados por empurrar casos vizinhos. O v1 continua em produção, e o
  erro da cobrança duplicada continua conhecido.
- **Resultado:** o v1 com esforço `low` acerta 94% da categoria (98% com as aceitáveis) e 89% da
  prioridade, e resistiu aos 21 ataques. O v2 trocou 9 acertos por 9 erros; o v3 ganhou nas 50 e
  perdeu no conjunto de prova (overfitting). Detalhes no README, em "Avaliação da IA".

> **Próximo passo para a prioridade (backlog):** parar de acrescentar regras ao prompt e tirar a
> decisão de prioridade dele. A IA só extrairia sinais objetivos:
> - cobrança acontecendo agora ou prestes a acontecer;
> - conta invadida ou dados expostos;
> - serviço todo parado;
> - pedido de ação ou pedido de informação.
>
> O código aplicaria a tabela de prioridade, que pode ser testada sem chamar a API. É o mesmo
> princípio do projeto: a IA só classifica, as regras ficam no código. Um prompt novo vai precisar
> de um conjunto de prova novo, porque o atual foi aberto para explicar a rejeição do v3.

- **Você aprende:** medir qualidade de IA com dados, em vez de "achar que funciona".

### Etapa 6 — Painel
Página web simples para a equipe ver os atendimentos, filtrar por categoria,
prioridade e status, revisar a resposta sugerida e encaminhar.

> **Anotado na etapa 4 (teste manual):** ao encaminhar com correção, guardar a classificação
> original da IA (categoria e prioridade) antes de sobrescrever. Hoje o `PATCH` substitui os
> valores, e a sugestão da IA se perde. Guardada, ela serve para auditoria (quem mudou o quê) e
> vira dado de avaliação: cada correção humana é um exemplo de onde a IA errou (etapa 5).

- **Em andamento** (uma tarefa por PR):
  - T1: esqueleto do painel (`/painel`, layout base com Pico CSS e HTMX);
  - T2: usuários e login (tabela `users`, comando `app.create_user`, `/login` e `/logout`),
    com cabeçalhos de segurança, teto de sessão, tema claro/escuro e telas responsivas;
  - T3: listar, ver e encaminhar pela API exigem o login do painel (401 sem ele); o
    `POST /messages` continua aberto.
- **Próximas:** guardar a sugestão da IA e quem encaminhou (T4),
  lista, detalhe e encaminhamento pela tela (T5 a T7), um só formato de `422` (T8) e o
  fechamento (T9).
- **Backlog de segurança do login** (fora das 9 tarefas, cada um num PR próprio):
  - limite de tentativas por e-mail e por IP (ex.: 5 erros em 15 minutos bloqueiam por um tempo).
    As contagens precisam ficar num lugar compartilhado entre os processos da API (o banco),
    senão cada processo contaria sozinho;
  - configurar o log da aplicação no `uvicorn`: hoje os registros `INFO` (como "login recusado")
    não aparecem, e sem eles não há como ver uma tentativa de adivinhar senhas;
  - verificação em duas etapas (2FA), antes de uso real com dados de clientes;
  - token de API por sistema (um CRM, um robô de WhatsApp, um relatório), para quando o
    primeiro sistema precisar ler ou encaminhar mensagens. Mostrado uma vez, guardado só como
    hash, revogável um a um, e aceito junto com o cookie (não o substitui).
- **Você aprende:** páginas montadas no servidor (Jinja2) com atualização parcial (HTMX); login
  com hash de senha e sessão em cookie assinado.

### Etapa 7 — Acabamento
README completo, limitações conhecidas, demonstração em vídeo/GIF, Docker para
subir tudo com um comando, versão do README em inglês e deploy opcional.

## Depois do portfólio (versão para vender)

Coisas que uma empresa de verdade pediria, fora do escopo da versão de portfólio:
entrada por WhatsApp/e-mail/Instagram, várias empresas no mesmo sistema
(multi-tenant), login e permissões, adequação à LGPD e cobrança.

## Decisões já tomadas

- **Python + FastAPI:** linguagem mais usada com IA; FastAPI gera documentação da API sozinho.
- **Salvar a mensagem antes de classificar:** se a IA falhar, nenhuma mensagem do cliente se perde.
- **A IA só classifica, as regras ficam no código:** o comportamento do sistema não depende do humor do modelo.
- **Interface para o classificador:** permite testar sem a API e trocar de modelo/fornecedor depois.
- **Código em inglês, documentação em português:** padrão comum no mercado brasileiro.
- **`customer_name` obrigatório (etapa 2):** a resposta sugerida pela IA usa o nome para
  cumprimentar o cliente; uma mensagem sem nome geraria uma resposta impessoal.
- **Status como texto no banco, enum no Python (etapa 2):** a coluna é VARCHAR, então um
  status novo não exige migration; no código, o tipo `MessageStatus` deixa o mypy pegar
  erros de digitação.
- **Banco em `127.0.0.1`, não `localhost` (etapa 2):** o Postgres local só aceita conexões
  do próprio computador; no Windows, `localhost` tenta antes o IPv6 e a conexão travava
  (detalhes no README, em "Problemas encontrados").
- **Banco criado só por migrations (etapa 2):** a tabela nasce do `alembic upgrade head`, nunca
  do `Base.metadata.create_all()`. Assim o banco do seu computador, o do CI e o de produção
  passam pela mesma fila de mudanças, versionada no Git.
- **URL do banco fora do `alembic.ini` (etapa 2):** o Alembic lê a mesma `DATABASE_URL` da
  aplicação. Uma fonte só da verdade, e a senha não vai para o Git.
- **Esquemas da API separados dos modelos do banco (etapa 2):** `app/schemas.py` define o
  que entra e sai pela API; `app/models.py`, o que a tabela guarda. O cliente não consegue
  definir `status` ou `attempts`, e um campo extra é recusado com 422 (`extra="forbid"`).
- **Consultas num módulo próprio (etapa 2):** `app/repository.py` concentra o SQL. As rotas
  cuidam só de HTTP, e a classificação da etapa 3 reaproveita as mesmas funções.
- **Paginação por `limit`/`offset`, com teto de 100 (etapa 2):** simples de usar e de testar.
  A ordenação por `created_at` + `id` evita que uma mensagem apareça em duas páginas.
- **Testes de integração num banco separado (etapa 2):** `triagem_test`, criado pelas
  migrations e esvaziado a cada teste. No computador, sem Postgres, esses testes são pulados;
  no CI, viram falha, para o CI nunca ficar verde sem ter testado o banco.
- **Categoria, prioridade e departamento com valores fixos (etapa 3):** enums no Python e
  VARCHAR no banco, com os mesmos tamanhos de antes (sem migration). Filtro com valor
  desconhecido responde 422, em vez de uma lista vazia que parece "não tem nenhuma".
- **Departamento gravado como código em inglês (etapa 3):** `finance`, `support`... O nome em
  português é de exibição e pode mudar; o código no banco, não. A tela (etapa 6) traduz.
- **Regra categoria → departamento no código, não no prompt (etapa 3):** `app/routing.py`.
  Um teste quebra se uma categoria nova for criada sem departamento.
- **Classificação em segundo plano (etapa 3):** o `POST /messages` responde na hora e a IA roda
  depois, no `BackgroundTasks`. A tarefa abre a própria sessão do banco, porque a da requisição
  já fechou quando a resposta saiu.
- **Sem chave, a API continua de pé (etapa 3):** o classificador é montado uma vez, na criação
  da aplicação. Sem `ANTHROPIC_API_KEY`, entra um classificador "indisponível", e cada mensagem
  registra o motivo em `last_error`, em vez de o POST falhar.
- **Falha na etapa 3 não muda o status:** a mensagem continua `received`, com `attempts` e
  `last_error`. Os status `retry_pending` e `needs_review` são decisão da etapa 4. `attempts`
  conta só as tentativas que falharam. *(Substituída na etapa 4: agora o tipo da falha decide o status.)*
- **Reserva por status `processing` + horário + cerca, sem segurar trava do banco (etapa 4):**
  segurar um `SELECT ... FOR UPDATE` durante a chamada à IA (45 s ou mais) prenderia uma conexão
  do pool e travaria a linha para o `PATCH`. O `UPDATE` condicional garante que só um processo
  reserva; a cerca descarta a gravação de quem perdeu a reserva por prazo vencido.
- **Sem `SKIP LOCKED` na escolha do lote (etapa 4):** a trava sumiria quando a transação da
  seleção terminasse, antes do processamento. A segurança vem só do `UPDATE` condicional.
- **Erro de configuração não soma `attempts` (etapa 4):** o defeito é do sistema. Se somasse,
  uma chave vencida mandaria todas as mensagens boas para a revisão humana.
- **400 genérico conta como configuração, e 413 como problema da mensagem (etapa 4):** o 400
  costuma valer para todas (créditos, pedido mal montado). A proteção contra uma mensagem que
  cause 400 sozinha é a regra da "suspeita" no reprocessamento.
- **`attempts` conta execuções que falharam, não requisições (etapa 4):** quem repete dentro de
  uma execução é só o SDK. Pior caso: `MAX_CLASSIFICATION_FAILURES × 3` requisições por mensagem.
- **Reprocessamento por comando, não por rota nem por tarefa dentro da API (etapa 4):** uma rota
  sem login deixaria qualquer um disparar gasto com a IA; uma tarefa dentro da API rodaria uma vez
  por cópia e morreria junto com ela. Códigos de saída: 0 terminou, 1 parou por configuração,
  2 falha inesperada.
- **`PATCH` recalcula o departamento pela regra (etapa 4):** o corpo não aceita `department`.
  Exceções, se a empresa quiser, entram como regra nova e testada.
- **Encaminhar exige categoria e prioridade, e mantém o `last_error` (etapa 4):** a prioridade
  ordena o trabalho do departamento, então não pode faltar. O `last_error` fica como histórico de
  por que a mensagem foi para revisão.
- **`model` e `prompt_version` expostos na API (etapa 4):** dá para ver, em cada mensagem, quem a
  classificou.
- **Erro inesperado sem texto do cliente (etapa 3):** o `last_error` guarda só o tipo do erro
  (ex.: `RuntimeError`), porque a mensagem da exceção pode conter o conteúdo enviado.
- **Medição por um gancho no cliente HTTP do SDK (etapa 5):** o caminho óbvio seria ler tokens e
  `stop_reason` do retorno do `messages.parse`. Só que o `parse` valida o JSON **antes** de expor o
  `stop_reason`: numa resposta cortada no meio, ele lança erro de validação, e o motivo real e os
  tokens (que foram cobrados) se perdem. O `CallRecorder`, em `app/claude_classifier.py`, lê as
  medidas na chegada da resposta HTTP, antes da validação. De quebra, mede só a última tentativa,
  sem a espera entre as repetições do SDK. O gancho guarda **só números e nomes técnicos** (tokens,
  tempo, modelo, `stop_reason`), nunca o texto do cliente nem o da resposta (LGPD).
- **Esforço `low` (etapa 5):** `medium` e `high` não acertaram mais que o `low`. O `high` custou 46%
  a mais, foi mais lento e deixou passar um ataque.
- **Um prompt novo só entra com travas (etapa 5):** a média não basta. Ele é reprovado se um caso
  urgente cair de nível, se um caso sempre certo passar a estar sempre errado, ou se o conjunto de
  prova cair mais de 10 pontos. Assim foram barrados o v2 e o v3.
- **Painel em Jinja2 + HTMX, não um front separado em React (etapa 6):** as páginas são montadas
  pelo próprio FastAPI e o HTMX troca só os pedaços que mudam. Fica tudo em Python, com o mesmo
  CI e o mesmo pytest, sem Node, sem segundo deploy e sem CORS. Para lista, filtro, detalhe e
  formulário, é menos código e uma página mais leve. Pico CSS e HTMX ficam como cópias fixas em
  `app/static/vendor` (com versão e SHA-256 no LEIA-ME), para o painel não depender de CDN.
- **Senha com Argon2 (etapa 6):** o banco guarda só o hash, com sal aleatório. É o algoritmo
  recomendado pela OWASP, lento de propósito para encarecer quem tenta adivinhar senhas de um
  banco vazado. Senha de 8 a 1024 caracteres; o teto é o mesmo no cadastro e no login, para uma
  senha aceita no cadastro sempre caber no formulário.
- **Sessão em cookie assinado, conferida no banco a cada página (etapa 6):** o cookie guarda só o
  id do usuário (`HttpOnly`, `SameSite=Lax`, só HTTPS em produção). Buscar o usuário a cada
  página faz desativar a conta (`is_active = false`) tirar o acesso na hora. Sem tabela de
  sessões, sair do painel não invalida uma cópia antiga do cookie. `SESSION_SECRET_KEY` é
  obrigatória em produção.
- **Dois prazos de sessão (etapa 6):** 8 h sem usar (o cookie se renova a cada uso) e um teto de
  12 h desde o login, gravado assinado no cookie e conferido a cada página. Sem o teto, um cookie
  copiado e usado de tempos em tempos valeria para sempre. Cookie sem o horário do login, ou com
  horário no futuro, é recusado.
- **No máximo 4 cálculos de Argon2 ao mesmo tempo (etapa 6):** cada cálculo reserva 64 MiB, e o
  FastAPI atende até 40 requisições em paralelo (~2,5 GB numa rajada de logins). O semáforo
  segura o pico em ~256 MiB por processo; o excesso espera. Não substitui o limite de tentativas
  (backlog acima): só impede que uma rajada derrube o servidor.
- **Cabeçalhos de segurança num middleware ASGI próprio (etapa 6):** `X-Frame-Options` e
  `frame-ancestors` contra *clickjacking*, `nosniff`, `Referrer-Policy` e, em produção, HSTS. As
  páginas do painel ganham uma `Content-Security-Policy` completa (só scripts e CSS do próprio
  site); a API e o `/docs` ficam só com a proibição de quadros, porque o Swagger carrega scripts
  de um CDN. Por causa da CSP, nada de `style=""` ou `<script>` embutido nos modelos, e o HTMX
  roda com `includeIndicatorStyles` e `allowEval` desligados. Middleware ASGI "puro", e não
  `@app.middleware("http")`, porque o atalho do Starlette tem problemas com tarefas em segundo
  plano.
- **Contas criadas por comando, sem cadastro aberto (etapa 6):** `uv run python -m app.create_user`,
  no estilo do `app.reprocess`. A senha é pedida no terminal, e não como argumento, porque o que
  se digita na linha de comando fica no histórico.
- **Login sem revelar quais e-mails existem (etapa 6):** e-mail desconhecido, senha errada e conta
  desativada dão a mesma resposta (`401`, "E-mail ou senha incorretos.") e levam o mesmo tempo
  (com e-mail desconhecido, o Argon2 roda contra um hash falso).
- **Voltar para a página pedida, só se for deste site (etapa 6):** o `next` do login aceita apenas
  caminhos que começam com uma `/`. Recusa `//site`, `/\site`, endereço com esquema e caracteres
  de controle, que o navegador apagaria (`/<tab>/site` viraria `//site`).
- **API protegida pelo mesmo login do painel, sem token por enquanto (etapa 6, T3):** quem usa
  a API hoje é a equipe, pelo `/docs`; o painel nem usa a API JSON (as páginas leem o banco
  direto). Um token de API serviria a outros sistemas, que ainda não existem: entra no backlog
  e, quando vier, convive com o cookie.
- **Sem login, 401 em JSON e antes de tudo (etapa 6, T3):** a API não redireciona para
  `/login` (quem chama é um programa). A conferência roda antes da validação dos parâmetros,
  então um id inexistente ou um filtro errado também dão 401, e não 404 ou 422: quem não tem
  acesso não descobre nada pela resposta.
- **Cookie numa API que muda dados (`PATCH`) sem token CSRF (etapa 6, T3):** outro site não
  consegue disparar o `PATCH` com o cookie de quem está logado. O `SameSite=Lax` não manda o
  cookie em pedidos de outros sites que não sejam navegação, e um `PATCH` vindo de outro site
  precisaria da permissão de CORS, que a API não dá. Os formulários HTML do painel, que usam
  `POST`, ganham token CSRF na T7.
