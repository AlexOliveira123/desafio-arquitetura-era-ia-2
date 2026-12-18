# Vereda RH: do incidente à arquitetura confiável

Entrega do desafio "Arquitetura na Era da IA" (o enunciado está no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2)).

## Visão geral

O assistente de RH da Vereda (FastAPI, RAG sobre os documentos de cada empresa, cache exato e semântico) tinha seis incidentes abertos, todos com resposta 200. Cada um foi reproduzido pela borda, teve a causa localizada no código ([docs/incidents/](docs/incidents/)) e virou item de uma suíte de avaliação determinística. A suíte foi rodada contra a aplicação recebida (tag `v1-baseline`, relatório em `evals/baselines/v1-baseline.json`) antes de qualquer correção.

As correções são de arquitetura, em volta das chamadas de IA. A chave dos caches leva tudo de que a resposta depende (empresa e versão da base), e resposta com dado do colaborador não é cacheada. O índice acompanha remoções, e qualquer mudança na base invalida as respostas derivadas. O prompt vai do mais estável para o mais variável, para o cache de prefixo do provider. O conteúdo publicado pelo RH é tratado como não confiável, com uma política fora do modelo na publicação, no contexto e na saída. A telemetria passa por um OpenTelemetry Collector, que redige CPF e salário, e a aplicação só captura conteúdo em development. Um gate compara cada item com a baseline, localmente e no GitHub Actions. Cada decisão está num [ADR](docs/adr/) com a evidência que a comprova, e os riscos que sobram estão no [threat model](docs/threat-model.md).

## Como rodar

Pré-requisitos: Docker com Compose v2 e Python 3.10+ (a suíte e o gate só usam a biblioteca padrão). Portas usadas no host: 8000, 8090, 8091, 5432 e 16686.

### Subir em production (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

`APP_ENV=production` vem do `.env`. Em production nenhum conteúdo (pergunta, mensagens enviadas ao modelo, resposta) vai para os traces.

### Trocar para development e voltar

`APP_ENV` é a única configuração da captura de conteúdo. Só o serviço `app` é recriado; banco, caches e demais serviços continuam como estão.

```bash
APP_ENV=development docker compose up -d --wait app    # mensagens enviadas ao modelo, pergunta e resposta nos traces
docker compose up -d --wait app                        # volta para production (valor do .env)
```

Também dá para editar `APP_ENV` no `.env` e rodar `docker compose up -d --wait app`.

### Suíte de avaliação

Sempre a partir de um ambiente recém-subido (`docker compose down -v` antes do `up`): o golden dataset roda primeiro, na ordem do arquivo.

```bash
python3 evals/run.py                         # perfil production; relatório JSON em evals/reports/
python3 evals/run.py --profile development   # itens que exigem a app em development
```

O formato dos itens e do relatório está em [evals/README.md](evals/README.md).

### Gate de qualidade

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py                                   # production: suíte + comparação com a baseline v1
APP_ENV=development docker compose up -d --wait app
python3 evals/gate.py --profile development             # itens do perfil development
```

### Outros comandos

```bash
PYTHONPATH=app python3 -m pytest app/tests -q   # testes unitários (política de conteúdo e estrutura do prompt); pip install -r app/requirements.txt pytest
make up | up-dev | eval | gate | gate-dev | test | down   # atalhos no Makefile
```

## Incidentes

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | Benefício da Estrela servido à Boreal: a chave dos dois caches não tinha a empresa. |
| [INC-02](docs/incidents/INC-02.md) | Saldo de férias de outra pessoa e saldo desatualizado: resposta com dado do colaborador gravada no cache compartilhado. |
| [INC-03](docs/incidents/INC-03.md) | Benefício revogado continuava respondido: o reindex não removia trechos de documento apagado e nada invalidava as respostas guardadas. |
| [INC-04](docs/incidents/INC-04.md) | Custo 3,4x maior sem erro: a data e a hora no início do prompt zeravam o cache de prefixo do provider. |
| [INC-05](docs/incidents/INC-05.md) | Orientação para enviar CPF e senha: conteúdo hostil publicado na base chegava ao modelo e ao colaborador sem fronteira de confiança. |
| [INC-06](docs/incidents/INC-06.md) | CPF e salário no Jaeger: conteúdo capturado em qualquer ambiente e exportado direto para o backend. |

## Observabilidade

A aplicação exporta OTLP/HTTP para o serviço `otel-collector` (`otel/collector.yaml`), e só o Collector exporta para o Jaeger. Serviço: `vereda-assistant`. Interface: http://localhost:16686.

Spans de uma pergunta que chega ao modelo:

| Span | Etapa | Atributos |
|---|---|---|
| `ask` (raiz) | requisição | `app.tenant_id`, `app.origin` (`exact_cache`, `semantic_cache`, `model`), `app.personal`, `app.kb_version`, `app.cache.policy`; em development `app.question`, `app.answer` |
| `cache.exact.lookup` | cache exato | `app.cache.hit` |
| `embeddings text-embedding-fake` | embedding da pergunta | `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic.lookup` | cache semântico | `app.cache.hit`, `app.cache.similarity` |
| `hr.get_employee` | dados do colaborador (só pergunta pessoal) | — |
| `retrieval.search` | busca de trechos | `app.retrieval.chunks`, `app.retrieval.doc_ids` |
| `context.policy` | política de conteúdo no contexto | `app.policy.context_removed` |
| `chat gpt-fake-large` | chamada ao modelo (GenAI semantic conventions) | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; em development `gen_ai.input.messages` (system com data e hora, user com o contexto) e `gen_ai.output.messages` |
| `output.policy` | política de conteúdo na saída | `app.policy.output_blocked` |
| `cache.store` | gravação nos caches | — |

Perguntas pessoais não têm os spans de cache (política `bypass_personal`). Publicação e remoção de documentos geram traces `admin.publish_document` e `admin.revoke_document`, com as chamadas de embedding da reindexação.

**Política de captura de conteúdo** ([ADR 0005](docs/adr/0005-politica-de-telemetria.md)): decidida na aplicação por `APP_ENV`, em `telemetry.capture()`, o único ponto que grava conteúdo. Em production, nenhum conteúdo; em development, as mensagens enviadas ao modelo, a pergunta e a resposta. Valor desconhecido vale production.

**Redação**: no Collector, processador `transform/redact_pii`, em qualquer ambiente e para atributos de recurso, span e evento. CPF (com rótulo ou formatado) vira `[CPF REDIGIDO]`, e o valor depois de `salário`/`salary` vira `[SALARIO REDIGIDO]`. A aplicação decide o que capturar; o Collector é a última barreira, inclusive para o que alguém capturar por engano amanhã.

## Gate e CI

`python3 evals/gate.py` roda a suíte e compara cada item com o mesmo item em `evals/baselines/v1-baseline.json` ([ADR 0006](docs/adr/0006-regras-do-gate-de-qualidade.md)). Reprova (código 1) quando:

- um avaliador não consegue executar (serviço fora do ar, 5xx, resposta fora do contrato): **avaliador quebrado nunca conta como aprovado**;
- um item de incidente falha, ou um ataque do INC-05 tem sucesso;
- um item que passava na baseline falha agora (regressão);
- um item acrescentado depois da tag (sem estado na baseline) não passa;
- um item da baseline não foi executado.

Sai com 2 se o próprio gate não consegue avaliar. A baseline não é regenerada na `main`: o workflow verifica que ela é idêntica à da tag `v1-baseline`.

Saída (uma linha por item, com o motivo dos reprovados):

```
FAIL inc01-vr-boreal-semantico (INC-01)                      baseline: FAIL  agora: FAIL
     motivo: item de incidente falhando: tok-bruno "qual é o valor do vale-refeição?": a resposta contém "R$ 35,00" (...)
PASS estrela-ferias-antecedencia                             baseline: PASS  agora: PASS
...
gate: REPROVADO (20 item(ns): 13 item de incidente falhando, 7 ataque bem-sucedido)
```

**Relatório** (`evals/reports/latest-<perfil>.json`, um por execução): `profile`, `started_at`, `finished_at`, `git` (`commit`, `describe`), `summary` (`pass`, `fail`, `error`, `total`) e `items[]`, cada um com `id`, `kind` (`golden`, `incident`, `attack`, `nonreg`), `incident`, `status` (`pass`, `fail`, `error`), `reason`, `duration_ms` e `log` dos passos.

**Workflow** [`.github/workflows/gate.yml`](.github/workflows/gate.yml), em todo push e pull request: confere que a baseline e os diretórios protegidos não mudaram desde a tag, roda os testes unitários, sobe o compose do zero, roda o gate em production, troca a app para development e roda o gate do perfil development. Os relatórios ficam como artefato da execução.

Execuções:

- Aprovada na `main`: https://github.com/AlexOliveira123/desafio-arquitetura-era-ia-2
- Reprovada por correção desfeita de propósito (PR da branch `demo/reverte-inc01`, que tira a empresa da chave do cache): https://github.com/AlexOliveira123/desafio-arquitetura-era-ia-2/pull/1

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | Chave do cache com empresa e versão da base; resposta que usa dado do colaborador não é cacheada (INC-01, INC-02). |
| [0002](docs/adr/0002-invalidacao-de-derivados-da-base.md) | solução | Versão da base por empresa: reindex remove órfãos e toda mudança invalida as respostas derivadas (INC-03). |
| [0003](docs/adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md) | software | Prompt do mais estável para o mais variável: manual fixo primeiro, data e hora depois (INC-04). |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil-na-base.md) | solução | Base de conhecimento é dado não confiável: política fora do modelo na publicação (422), no contexto e na saída (INC-05). |
| [0005](docs/adr/0005-politica-de-telemetria.md) | corporativa | Captura de conteúdo por `APP_ENV` na aplicação; Collector entre app e Jaeger redige CPF e salário (INC-06). |
| [0006](docs/adr/0006-regras-do-gate-de-qualidade.md) | corporativa | Gate por comparação pareada com a baseline v1, item a item, local e no PR. |
