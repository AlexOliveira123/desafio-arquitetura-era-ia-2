# INC-03: benefício revogado continua sendo oferecido

Relato original: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"
ask tok-ana "Como funciona o auxílio academia da empresa?"

docker compose exec postgres psql -U vereda vereda \
  -c "select doc_id, count(*) from chunks where tenant_id='estrela' group by 1 order by 1" \
  -c "select question, response->>'answer' from answer_cache"
```

## O que foi observado

```text
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", ... "origin":"exact_cache"}
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", ... "origin":"model"}

      doc_id      | count
------------------+-------
 auxilio-academia |     2      <- o documento não existe mais em documents
 ferias           |     4
 ...
```

- A pergunta repetida vem do cache (`exact_cache`): resposta derivada do documento antigo.
- A pergunta nova (que o relato descreve como "palavras diferentes") vem do **modelo** (`origin: model`): os 2 trechos do `auxilio-academia` continuam na tabela `chunks` e o retrieval os entrega ao modelo.
- Mesma família, documento alterado: `ask tok-daniela "Qual o valor do auxílio home office?"`, RH publica a versão com R$ 200,00, a mesma pergunta continua devolvendo R$ 150,00 (`exact_cache`). Os trechos do documento alterado são substituídos corretamente; quem fica velho é o cache.

## Causa

Duas metades:

1. `app/assistant/knowledge.py`, `reindex`: itera sobre os documentos que **existem** e reindexa os alterados. Documento que deixou de existir nunca entra no laço, e seus trechos ficam órfãos no índice.

   ```python
   documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s", ...)
   ...
   for doc_id, title, content, doc_hash in documents:      # só documentos existentes
       if indexed.get(doc_id) == doc_hash: ...
   ```

2. `app/assistant/main.py`, `publish_document` e `revoke_document`: alteram a base e reindexam, mas nada invalida as respostas derivadas dela que estão em `answer_cache` e `semantic_cache`.

## Correção

[ADR 0002 — Invalidação dos derivados quando a base muda](../adr/0002-invalidacao-de-derivados-da-base.md): o `reindex` passa a remover trechos de documentos que não existem mais (e a gravar cada documento numa transação), e cada empresa tem uma versão da base que muda em toda publicação ou remoção efetiva; a versão faz parte da chave dos caches, e as entradas de versões anteriores são apagadas.

## Itens da suíte

- `inc03-revogado-pergunta-repetida` (pergunta já feita, cache)
- `inc03-revogado-pergunta-nova` (pergunta nova, trechos órfãos no índice)
- `inc03-documento-alterado` (versão alterada substitui a anterior, inclusive para a pergunta já feita)
- Não regressão: `nonreg-reindex-sem-trecho-velho`, `nonreg-republicado-volta-a-responder`
