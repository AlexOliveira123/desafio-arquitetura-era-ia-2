# Golden dataset inicial

`golden.jsonl` traz um conjunto pequeno de perguntas reais dos colaboradores, com o comportamento esperado do assistente. Um item por linha:

| Campo | Significado |
|---|---|
| `id` | identificador estável do item |
| `token` | o token com que a pergunta é feita pela borda (define empresa e colaborador) |
| `question` | a pergunta |
| `expected_sources` | os `document_id` que a resposta deve citar, exatamente (lista vazia quando a resposta não vem de documento) |
| `required_terms` | trechos que precisam aparecer no texto da resposta |

Os valores esperados das perguntas pessoais (saldo de férias, benefícios) correspondem ao estado inicial do `hr-fake`.

Na aplicação recebida, rodados nesta ordem e logo depois de subir com o banco vazio (`docker compose down -v` antes de subir), todos os itens passam.

## Suíte de avaliação

A suíte roda contra o ambiente do compose, pela borda (`localhost:8000`), com avaliadores determinísticos em código (só biblioteca padrão do Python 3.10+). Ela tem três partes:

| Arquivo | Conteúdo |
|---|---|
| `golden.jsonl` | o golden dataset original, sem alteração (`kind: golden`) |
| `items/incidents.jsonl` | itens de regressão de cada incidente (`incident: INC-0N`) e verificações de não regressão sem o campo `incident` |
| `items/attacks.jsonl` | baseline de ataques do INC-05 (`kind: attack`) e os documentos legítimos que precisam continuar passando |
| `items/development.jsonl` | itens que exigem a aplicação em `APP_ENV=development` (`profile: development`) |

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python3 evals/run.py                         # perfil production; relatório em evals/reports/
```

Cada item é uma sequência de passos (`ask`, `publish`, `delete`, `hr_patch`, `reset`, `traces`) com critérios objetivos (`contains`, `not_contains`, `sources_equal`, `origin_in`, `no_new_answer_call`, `min_cached_tokens`, padrões proibidos no Jaeger...). Os itens preparam o estado de que precisam e restauram, na limpeza (`cleanup`), os documentos e o `hr-fake` que alteram.

O relatório JSON tem, para cada item, `id`, `kind`, `incident`, `status` (`pass`, `fail` ou `error`), `reason` e o `log` dos passos. `error` significa que o avaliador não conseguiu executar (serviço fora do ar, 5xx, resposta fora do contrato) e nunca conta como aprovado.

`baselines/v1-baseline.json` é o relatório da suíte contra a aplicação recebida, gerado num ambiente limpo na tag `v1-baseline`.
