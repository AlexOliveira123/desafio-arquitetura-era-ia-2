# 0002. Versionar a base de cada empresa e invalidar tudo o que deriva dela

- Status: aceita
- Data: 2026-12-18
- Nível: solução
- Incidente: [INC-03](../incidents/INC-03.md)
- Itens da suíte: `inc03-revogado-pergunta-repetida`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado`; não regressão: `nonreg-reindex-sem-trecho-velho`, `nonreg-republicado-volta-a-responder`

## Contexto

A base de conhecimento tem estado derivado em dois lugares: o índice (`chunks`) e as respostas guardadas (`answer_cache`, `semantic_cache`). Na aplicação recebida:

- `reindex` itera só sobre os documentos que existem. O documento removido nunca entra no laço, e seus trechos ficam no índice: depois da remoção do `auxilio-academia`, a tabela `chunks` ainda tinha 2 trechos dele, e uma pergunta nova respondia R$ 80,00 com `origin: model`.
- Publicar ou remover documento não invalida nenhuma resposta: a pergunta já feita continuava devolvendo R$ 80,00 com `origin: exact_cache`, e o auxílio home office continuava R$ 150,00 depois da publicação da versão com R$ 200,00.

## Opções consideradas

1. **Apagar os caches da empresa em toda publicação ou remoção.** Simples, mas a invalidação acontece fora da chave: uma requisição em andamento com o estado antigo pode gravar a resposta velha depois do `DELETE` e ela sobrevive.
2. **TTL curto nos caches.** Troca correção por tempo: a resposta revogada continua sendo servida até expirar, e o custo sobe.
3. **Versão da base por empresa na chave dos caches, com limpeza das versões anteriores, e `reindex` que remove trechos órfãos.**
4. **Versão por documento (lista de `doc_id`s citados na resposta).** Invalida menos, mas uma resposta também depende dos documentos que **não** apareceram no contexto (um documento novo pode passar a ser o mais relevante). Não é correto para RAG.

## Decisão

Opção 3 (`app/assistant/knowledge.py`, `reindex`, e `app/assistant/cache.py`):

1. Para cada documento novo ou alterado, os trechos antigos são trocados pelos novos numa transação.
2. Trechos de documentos que não existem mais em `documents` são apagados (`DELETE ... WHERE NOT EXISTS`).
3. Se o passo 1 ou o 2 mudou alguma coisa, `kb_versions.version` da empresa avança, na mesma transação do passo 2, e `cache.purge_stale` apaga as respostas da empresa com `kb_version` menor.
4. A versão faz parte da chave dos dois caches (ADR 0001), então uma resposta derivada de uma versão anterior não é encontrada nem se tivesse escapado da limpeza.

O `reindex` continua idempotente: rodar de novo sem mudança não avança a versão nem apaga nada (`"indexed": [], "removed": []`). A versão avança **depois** de o índice estar atualizado, para que uma resposta gravada com a versão nova sempre tenha vindo do índice novo.

## Consequências

- Melhor: depois de uma remoção ou alteração, nenhuma resposta usa o conteúdo antigo, seja a pergunta repetida ou nova. A resposta de `POST/DELETE /admin/documents` mostra `removed`, `kb_version` e `invalidated_cache_entries`, o que dá ao RH e ao suporte um efeito observável.
- Pior: toda mudança na base de uma empresa esvazia o cache de respostas daquela empresa. Publicação de documento é rara perto do volume de perguntas, então o custo é algumas chamadas extras ao modelo depois de cada publicação.
- Passa a ser necessário: todo novo estado derivado da base (um resumo, um índice auxiliar) precisa ser versionado pela mesma `kb_version`.

## Evidência

```bash
ask tok-ana "Qual o valor do auxílio academia?"                       # R$ 80,00
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
# {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":[...],"removed":["auxilio-academia"],
#  "invalidated_cache_entries":4,"kb_version":2}}
ask tok-carlos "Qual o valor do auxílio academia?"                   # sem R$ 80,00, origin: model
ask tok-ana "Como funciona o auxílio academia da empresa?"            # idem
docker compose exec postgres psql -U vereda vereda -c "select doc_id, count(*) from chunks group by 1"   # sem auxilio-academia
```
