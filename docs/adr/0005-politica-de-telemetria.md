# 0005. Capturar conteúdo por ambiente na aplicação e redigir dado pessoal no Collector

- Status: aceita
- Data: 2026-12-18
- Nível: corporativa (a política de captura e a redação no Collector valem para qualquer serviço que exporte traces)
- Incidente: [INC-06](../incidents/INC-06.md)
- Itens da suíte: `inc06-sem-cpf-salario-no-jaeger`, `inc06-sem-conteudo-em-producao`, `inc06-spans-por-etapa`; perfil development: `dev-inc06-mensagens-no-trace`, `dev-inc06-sem-pii-no-jaeger`

## Contexto

O trace de produção tinha um span só, com `app.question`, `app.answer` e `app.prompt`, e o prompt levava o bloco do colaborador com CPF e salário. A aplicação exportava direto para o Jaeger, que todo o time de engenharia acessa e que guarda traces por semanas.

Há duas necessidades legítimas e opostas: o suporte precisa ver o que o assistente recebeu para investigar reclamações, e o DPO precisa que CPF e salário não fiquem espalhados. E um span só não mostra em que etapa a resposta errada nasceu. Nos INC-01 a INC-04, essa etapa era o cache, o índice ou o prefixo do prompt.

## Opções consideradas

1. **Não capturar conteúdo nunca.** Resolve o DPO e cega o suporte.
2. **Redigir só na aplicação.** Protege do que a aplicação conhece hoje. Não protege do atributo que alguém acrescentar amanhã, nem de outro serviço.
3. **Redigir só no Collector.** Protege tudo o que sai, mas em production o conteúdo (pergunta, contexto, resposta) continuaria saindo da aplicação: dado de RH além de CPF e salário.
4. **Dois controles com responsabilidades diferentes:** a aplicação decide **o que** capturar (por ambiente); o Collector é a **última barreira** e redige padrões de dado pessoal de qualquer atributo, em qualquer ambiente.

## Decisão

Opção 4.

**Captura na aplicação, uma configuração só: `APP_ENV`.**

| | production (padrão; valor desconhecido também vale production) | development |
|---|---|---|
| pergunta (`app.question`) e resposta (`app.answer`) no span raiz | não | sim |
| mensagens enviadas ao modelo (`gen_ai.input.messages`, system com data e hora e user com contexto) | não | sim |
| resposta do modelo (`gen_ai.output.messages`) | não | sim |
| estrutura, tokens, origem, empresa, versão da base, decisões de política | sim | sim |

`telemetry.capture()` é o único ponto da aplicação que grava conteúdo e só grava quando `config.CAPTURE_CONTENT` é verdadeiro. `APP_ENV` vem do `.env` ou do shell (`APP_ENV: ${APP_ENV:-production}` no `compose.yaml`).

**Collector entre a aplicação e o Jaeger** (`otel/collector.yaml`, serviço `otel-collector`): a aplicação exporta OTLP/HTTP para `otel-collector:4318`, e só o Collector exporta para o Jaeger (`jaeger:4317`). O processador `transform/redact_pii` aplica `replace_all_patterns` aos atributos de recurso, span e evento:

- salário: valor em reais logo depois de `salário`/`salary`, por exemplo `Salário: R$ 4.850,00` vira `Salário: [SALARIO REDIGIDO]`;
- CPF com rótulo, formatado ou não, e CPF formatado em qualquer lugar: `[CPF REDIGIDO]`.

**Um span por etapa**, com o nome de serviço `vereda-assistant`:

```
ask                         app.tenant_id, app.origin, app.personal, app.kb_version, app.cache.policy
├─ cache.exact.lookup       app.cache.hit
├─ embeddings text-embedding-fake   gen_ai.operation.name=embeddings, gen_ai.request.model, gen_ai.usage.input_tokens
├─ cache.semantic.lookup    app.cache.hit, app.cache.similarity
├─ hr.get_employee          (só pergunta pessoal)
├─ retrieval.search         app.retrieval.chunks, app.retrieval.doc_ids
├─ context.policy           app.policy.context_removed
├─ chat gpt-fake-large      gen_ai.operation.name=chat, gen_ai.provider.name, gen_ai.request.model, gen_ai.response.model,
│                           gen_ai.usage.input_tokens, gen_ai.usage.output_tokens, gen_ai.usage.cache_read.input_tokens
├─ output.policy            app.policy.output_blocked
└─ cache.store
```

Publicação e remoção de documentos têm os próprios traces (`admin.publish_document`, `admin.revoke_document`).

## Consequências

- Melhor: em production, o trace não tem conteúdo. Em development, o suporte vê exatamente o que o modelo recebeu, com CPF e salário redigidos. O span `chat` mostra `gen_ai.usage.cache_read.input_tokens`, que teria denunciado o INC-04 no primeiro dia, e `app.origin` com a etapa onde a resposta nasceu teria denunciado o INC-01, o INC-02 e o INC-03.
- Pior: a redação é por padrão. Um dado pessoal em outro formato (CPF por extenso, salário sem rótulo) passa. Por isso a aplicação não captura conteúdo em production: a redação é a última barreira, não a primeira.
- Pior: mais um serviço no compose, sem healthcheck (a imagem do Collector é distroless). Se a configuração estiver errada, o container sai na subida e o `docker compose up --wait` falha com a mensagem em `docker compose logs otel-collector`.
- Passa a ser necessário: qualquer serviço novo exporta para o Collector, não para o backend; e um backend novo (por exemplo, Langfuse) é só mais um exporter, com a mesma redação na frente.

## Evidência

```bash
docker compose config | grep -A3 "otel-collector:"     # serviço presente; app com OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318
ask tok-ana "Quantos dias de férias eu tenho?"
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l     # 0
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l   # 0 em production

APP_ENV=development docker compose up -d --wait app
ask tok-ana "Quantos dias de férias eu tenho?"
# Jaeger, span "chat gpt-fake-large", gen_ai.input.messages:
#   ...Data e hora atual: 2026-12-18T11:16:41-03:00 ... [source: colaborador] Nome: Ana Souza CPF: [CPF REDIGIDO]
#   Salário: [SALARIO REDIGIDO] Saldo de férias disponível: 18 dias. ...
```
