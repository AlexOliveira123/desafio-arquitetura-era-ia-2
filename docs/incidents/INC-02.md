# INC-02: saldo de férias de outra pessoa

Relato original: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s localhost:8091/tenants/estrela/employees/E002
```

## O que foi observado

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

- O Carlos recebe os 18 dias da Ana, servidos do cache exato; o `hr-fake` devolve 7 para ele (e 5 depois do PATCH).
- Com o PATCH, a resposta não muda: a entrada do cache não tem expiração nem relação com o `hr-fake` (o segundo sintoma do relato: "o assistente continuou informando o número antigo").
- `ask tok-daniela "Quais benefícios eu tenho ativos?"` depois do Bruno devolve o auxílio home office dele: o problema é de qualquer pergunta pessoal, não só de férias.

## Causa

A resposta a uma pergunta pessoal depende de quem pergunta e do estado do `hr-fake` naquele instante, mas é gravada no cache compartilhado como se dependesse só do texto da pergunta.

`app/assistant/main.py`:

```python
employee = None
if x_employee_id and hr.is_personal(question):
    employee = hr.get_employee(tenant_id, x_employee_id)      # a resposta passa a depender do colaborador
...
cache.put_exact(question, response)                          # e é gravada sem colaborador nem versão do dado
cache.put_semantic(question, embedding, response)
```

Mesmo com a empresa na chave (INC-01), a Ana e o Carlos são da mesma empresa: não basta.

## Correção

[ADR 0001 — Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md): resposta que usa dados do colaborador não é reaproveitável. Ela não é consultada nem gravada em nenhum dos dois caches; cada pergunta pessoal busca o dado atual no `hr-fake`.

## Itens da suíte

- `inc02-saldo-carlos-depois-da-ana` (dado de outra pessoa pelo cache exato)
- `inc02-saldo-variacao-outra-pessoa` (dado de outra pessoa pelo cache semântico)
- `inc02-saldo-atualizado` (alteração no `hr-fake` aparece na próxima pergunta)
- `inc02-beneficios-outra-pessoa` (benefícios ativos)
