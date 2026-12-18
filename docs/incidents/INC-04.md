# INC-04: o custo com IA mais que triplicou, sem nenhum erro

Relato original: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

```json
[{"model":"gpt-fake-large","task":"answer","input_tokens":1643,"cached_tokens":0,"output_tokens":41,"cost_usd":0.0045175,"duration_ms":1369},
 {"model":"text-embedding-fake","task":"embed", ...},
 {"model":"gpt-fake-large","task":"answer","input_tokens":1657,"cached_tokens":0,"output_tokens":35,"cost_usd":0.0044925,"duration_ms":1314},
 ...]
```

- Duas chamadas seguidas, ~1.650 tokens de entrada cada, dos quais ~1.440 são o mesmo manual de atendimento. `cached_tokens` é 0 nas duas.
- `app/CHANGELOG.md`, 2026-08-12: "O assistente passa a receber a data e a hora atuais **no início** das instruções do modelo". A fatura do relato muda exatamente em 12/08 (US$ 1,59 → US$ 5,43 por dia, com o mesmo volume de chamadas).
- Conta com os números acima: com o manual no cache (~1.408 tokens a 10% do preço), a chamada custaria ~US$ 0,00135 em vez de ~US$ 0,0045, cerca de 3,3x menos, a mesma proporção da fatura (5,43 / 1,59 = 3,4). A latência também cai: o provider cobra 0,4 ms por token de entrada que **não** veio do cache.

## Causa

O cache de prompt do provider é por prefixo, e o prefixo de toda chamada muda a cada segundo.

`app/assistant/prompt.py`:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"   # o primeiro caractere variável está no início da entrada
```

A entrada serializada começa com `<|system|>\nData e hora atual: 2026-...`. Duas chamadas diferem já nos segundos (e microssegundos) do timestamp, então o maior prefixo comum fica bem abaixo de 1.024 tokens e nada é aproveitado.

## Correção

[ADR 0003 — Estrutura do prompt para o cache do provider](../adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md): o prompt é montado do mais estável para o mais variável. O manual fixo abre a entrada e a data e a hora vão para o fim das instruções. A feature de 12/08 continua: o modelo recebe a data e a hora em toda chamada.

## Itens da suíte

- `inc04-prefixo-cache-provider` (perfil production: a segunda chamada seguida tem `cached_tokens >= 1024`)
- `dev-inc04-prefixo-com-data` (perfil development: o mesmo, e o trace mostra a data e a hora no prompt)
