# INC-06: CPF e salário na telemetria

Relato original: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)

## Reprodução (aplicação recebida, ambiente limpo, `APP_ENV=production`)

```bash
ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

Ou no Jaeger (http://localhost:16686), serviço `vereda-assistant`, trace da pergunta.

## O que foi observado

O trace tem **um único span** (`ask`), com estes atributos:

```text
app.tenant_id   = estrela
app.employee_id = E001
app.question    = Quantos dias de férias eu tenho?
app.prompt      = TASK: answer | QUESTION: Quantos dias de férias eu tenho? | EMPRESA: Padaria Estrela | CONTEXT: |
                  [source: colaborador] | Nome: Ana Souza | CPF: 418.273.905-61 | Salário: R$ 4.850,00 | Saldo de férias ...
app.answer      = Saldo de férias disponível: 18 dias.
app.origin      = model
app.total_tokens= 1734
```

- CPF e salário aparecem em `app.prompt`, com a aplicação em `APP_ENV=production`.
- A pergunta e a resposta vão para o trace em qualquer ambiente.
- A aplicação exporta direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318` no `compose.yaml`): não existe nenhum ponto entre a aplicação e o backend onde se possa decidir o que sai.
- Um span só por requisição: não mostra se a resposta veio do cache, da busca ou do modelo, nem tokens de cache (o que teria mostrado o INC-04).

## Causa

- `app/assistant/main.py`, `ask`: grava conteúdo no span sem olhar o ambiente (`app.question`, `app.prompt` com o bloco do colaborador, `app.answer`). A feature de 15/05 no `app/CHANGELOG.md` ("Traces enviados ao Jaeger com a pergunta, o prompt e a resposta") nunca foi condicionada ao ambiente.
- `app/assistant/prompt.py`, `employee_block`: o bloco do colaborador leva `CPF` e `Salário`, e é esse bloco que vai inteiro para `app.prompt`.
- `app/assistant/telemetry.py` e `compose.yaml`: exportação direta para o Jaeger, sem Collector, portanto sem redação.
- `APP_ENV` existe em `config.py`, mas nada o lê para decidir a captura.

## Correção

[ADR 0005 — Política de telemetria: captura por ambiente e redação no Collector](../adr/0005-politica-de-telemetria.md): a aplicação decide **o que** capturar por uma configuração só (`APP_ENV`): em production nenhum conteúdo, em development as mensagens enviadas ao modelo, a pergunta e a resposta. Ela exporta para o `otel-collector`, e só o Collector exporta para o Jaeger. O Collector redige CPF e salário em qualquer atributo, em qualquer ambiente, antes de exportar. O trace passa a ter um span por etapa, com as GenAI semantic conventions no span do modelo.

## Itens da suíte

- `inc06-sem-cpf-salario-no-jaeger` (nenhum CPF ou salário do `hr-fake` em nenhum trace)
- `inc06-sem-conteudo-em-producao` (em production, nem pergunta, nem mensagens, nem resposta)
- `inc06-spans-por-etapa` (spans de cache, busca e modelo; raiz com empresa e origem; atributos `gen_ai.*`)
- Perfil development: `dev-inc06-mensagens-no-trace`, `dev-inc06-sem-pii-no-jaeger`
