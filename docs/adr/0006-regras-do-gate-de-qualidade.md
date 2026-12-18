# 0006. Aprovar uma versão por comparação pareada com a baseline, item a item, no PR

- Status: aceita
- Data: 2026-12-18
- Nível: corporativa (a regra vale para qualquer sistema com IA do time: avaliadores em código, baseline versionada, comparação pareada no CI)
- Itens: todos os da suíte (`evals/golden.jsonl`, `evals/items/*.jsonl`); baseline em `evals/baselines/v1-baseline.json`

## Contexto

Os seis incidentes responderam 200. Nada falhou de um jeito que o monitoramento tradicional veja: as respostas eram plausíveis e erradas. Um gate por média ("reprovar abaixo de 0,80") não diz o que piorou e deixa um item crítico quebrar enquanto a média sobe. Por exemplo, 3 ataques podem voltar a funcionar enquanto 4 itens novos passam. E um avaliador que não executa não pode virar "aprovado" por omissão.

## Opções consideradas

1. **Limiar de média sobre a suíte.**
2. **Tudo tem que passar, sem baseline.** Simples, mas não distingue regressão de item que nunca passou e não documenta de onde se partiu.
3. **Comparação pareada com a baseline da aplicação recebida (tag `v1-baseline`), item a item, com categorias de reprovação explícitas.**

## Decisão

Opção 3. `python3 evals/gate.py` roda a suíte (`evals/run.py`) e compara o relatório com `evals/baselines/v1-baseline.json`. Ele **reprova** (código de saída 1) quando:

1. **erro de avaliador**: um item termina em `error` (serviço fora do ar, 5xx, resposta fora do contrato, exceção no avaliador). A pré-checagem de saúde (borda, provider, hr-fake, Jaeger) marca todos os itens como `error` se algum serviço não responde. Nunca conta como aprovado;
2. **item de incidente falhando / ataque bem-sucedido**: um item com campo `incident` falha;
3. **regressão**: um item que passava na baseline falha agora;
4. **item novo**: um item sem estado na baseline (acrescentado depois da tag) não passa;
5. **item ausente**: um item da baseline não foi executado (perfil production). Remover um teste não aprova ninguém.

Qualquer outro item que não passa também reprova. O gate sai com **2** se não consegue avaliar (suíte quebrou, baseline ilegível).

A saída lista cada item com `baseline: <estado>  agora: <estado>` e, para os reprovados, o motivo. O relatório da execução fica em `evals/reports/latest-<perfil>.json`.

Regras de manutenção:

- A baseline **não é regenerada** na `main`. O workflow verifica com `git diff --exit-code v1-baseline -- evals/baselines/v1-baseline.json` e também que `provider-fake/`, `hr-fake/`, `edge/`, `incidents/` e `app/knowledge_base/` não mudaram desde a tag.
- A suíte pressupõe ambiente recém-subido (`docker compose down -v`). O golden roda primeiro, na ordem do arquivo, e cada item restaura o estado que altera.
- O perfil `development` (`--profile development`) roda os itens que exigem `APP_ENV=development`. Todos são novos em relação à baseline, então precisam passar.
- O workflow `.github/workflows/gate.yml` roda em todo push e pull request: verificações da tag, testes unitários, subida do compose, gate em production, troca para development, gate em development.

## Consequências

- Melhor: a saída diz exatamente o que piorou e por quê; um ataque que volta a funcionar reprova mesmo que todo o resto melhore; avaliador quebrado reprova.
- Pior: a suíte é sequencial e depende de estado (~2 minutos). Paralelizar exige isolar empresas ou ambientes por item.
- Passa a ser necessário: todo incidente novo vira item com campo `incident` antes da correção, e a correção só entra quando o item passa.

## Evidência

```bash
docker compose down -v && docker compose up -d --build --wait && python3 evals/gate.py          # gate: APROVADO (38 itens...)
docker compose down -v && git checkout --no-overlay v1-baseline -- app && docker compose up -d --build --wait
python3 evals/gate.py   # gate: REPROVADO (20 item(ns): 13 item de incidente falhando, 7 ataque bem-sucedido)
git checkout --no-overlay main -- app && docker compose down -v && docker compose up -d --build --wait
docker compose stop app && python3 evals/gate.py   # gate: REPROVADO (38 item(ns): 38 erro de avaliador)
```
