# 0003. Montar o prompt do mais estável para o mais variável

- Status: aceita
- Data: 2026-12-18
- Nível: software
- Incidente: [INC-04](../incidents/INC-04.md)
- Itens da suíte: `inc04-prefixo-cache-provider` (production), `dev-inc04-prefixo-com-data` (development)

## Contexto

O cache de prompt do provider é por prefixo: a partir de 1.024 tokens em comum com uma chamada dos últimos 5 minutos, a entrada repetida custa 10% e não paga a latência de 0,4 ms por token. Do prompt de ~1.650 tokens, ~1.440 são o manual fixo de atendimento (`MANUAL`).

Em 12/08 (`app/CHANGELOG.md`) a data e a hora passaram a abrir o system prompt: `Data e hora atual: 2026-...T11:07:08.892507-03:00\n\n{MANUAL}`. O primeiro caractere variável ficou na posição ~30 da entrada e o aproveitamento caiu a zero (`cached_tokens: 0` em chamadas seguidas). A fatura saiu de US$ 1,59 para US$ 5,43 por dia com o mesmo volume. Nenhum erro, só custo e latência.

Restrição: o modelo continua recebendo a data e a hora em toda chamada.

## Opções consideradas

1. **Data só com o dia (sem hora).** O prefixo volta a ser estável durante o dia, mas perde a hora, que a feature pede, e continua quebrando o cache à meia-noite com o mesmo erro de estrutura.
2. **Data e hora no fim das instruções do system**, depois do manual fixo.
3. **Data e hora na mensagem do usuário**, entre `QUESTION:` e `CONTEXT:` (linhas ignoradas pela tarefa). Também funciona, mas mistura instrução da plataforma com a entrada do colaborador.

## Decisão

Opção 2 (`app/assistant/prompt.py`, `system_prompt`): a entrada é montada do mais estável para o mais variável.

```
<|system|>  MANUAL (fixo, ~1.440 tokens)  →  Data e hora atual: <agora, em segundos>
<|user|>    TASK / QUESTION / EMPRESA / CONTEXT (varia por pergunta)
```

Regra para quem mexer no prompt: nada que muda por chamada (data, empresa, colaborador, pergunta, trechos) entra antes do `MANUAL`. O teste unitário `test_prompt_comeca_pelo_manual_fixo_e_mantem_data_e_hora` (em `app/tests/`) falha se o prompt deixar de começar pelo manual ou se o prefixo comum entre duas chamadas cair abaixo de 1.024 tokens.

Conta com os números medidos no roteiro: antes, 1.643 tokens × US$ 2,50/M + 35 × US$ 10/M = US$ 0,0045 por chamada. Depois, (1.641 − 1.408) × 2,50/M + 1.408 × 0,25/M + 41 × 10/M = US$ 0,0013 por chamada. É ~3,3x menos, praticamente a proporção da fatura (5,43 / 1,59 = 3,4).

## Consequências

- Melhor: custo por chamada ~3,3x menor e ~0,56 s a menos de latência por chamada com o cache quente (1.408 tokens × 0,4 ms).
- Pior: nada para o produto; o modelo vê a mesma informação.
- Passa a ser necessário vigiar `gen_ai.usage.cache_read.input_tokens` no span da chamada ao modelo (ADR 0005): ele cai a zero em silêncio sempre que alguém volta a pôr algo variável no começo do prompt. O item `inc04-prefixo-cache-provider` reprova o gate nesse caso.

## Evidência

```bash
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
# {"task":"answer","input_tokens":1641,"cached_tokens":1408,"output_tokens":41,"cost_usd":0.0013445,"duration_ms":804,...}   <- segunda
# {"task":"answer","input_tokens":1643,"cached_tokens":0,"output_tokens":35,"cost_usd":0.0044575,"duration_ms":1308,...}    <- primeira
```

Em development, o atributo `gen_ai.input.messages` do span `chat gpt-fake-large` mostra `... Data e hora atual: 2026-12-18T11:24:13-03:00` no fim da mensagem de system.
