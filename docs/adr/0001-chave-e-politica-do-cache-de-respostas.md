# 0001. Pôr na chave do cache tudo de que a resposta depende e não cachear respostas pessoais

- Status: aceita
- Data: 2026-12-18
- Nível: solução
- Incidentes: [INC-01](../incidents/INC-01.md), [INC-02](../incidents/INC-02.md)
- Itens da suíte: `inc01-vr-boreal-semantico`, `inc01-vr-boreal-exato`, `inc01-va-estrela-depois-da-boreal`, `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-variacao-outra-pessoa`, `inc02-saldo-atualizado`, `inc02-beneficios-outra-pessoa`; não regressão: `nonreg-cache-mesma-empresa`, `nonreg-cache-semantico-mesma-empresa`

## Contexto

O `/ask` consulta o cache exato e o semântico antes de qualquer etapa que dependa de quem pergunta. A chave dos dois era só a pergunta, e a resposta depende de mais coisas:

| A resposta depende de | Onde | Estava na chave? |
|---|---|---|
| a pergunta | prompt | sim |
| a empresa | `retrieval.search` filtra por `tenant_id`; o prompt leva `EMPRESA:` | **não** (INC-01) |
| os documentos da empresa naquele momento | trechos no `CONTEXT:` | **não** (INC-03, ADR 0002) |
| o colaborador e o estado atual dele no `hr-fake` | bloco `[source: colaborador]` | **não** (INC-02) |

Fatos medidos na aplicação recebida: a resposta da Estrela foi servida à Boreal com `origin: semantic_cache` (variação da pergunta) e `origin: exact_cache` (mesma pergunta), sem nenhuma chamada `answer` nova em `/admin/calls`. O saldo da Ana (18) foi servido ao Carlos (7) com `origin: exact_cache`, e um PATCH no `hr-fake` não mudou a resposta.

Restrição: os dois caches continuam existindo e servindo o que pode ser reaproveitado. Desligar o cache resolve o INC-01 e o INC-02 e devolve o custo do INC-04.

## Opções consideradas

1. **Desligar os caches.** Correto e caro: toda pergunta repetida volta a chamar o modelo (~US$ 0,0045 por chamada sem prefixo em cache). Viola a restrição.
2. **Empresa na chave; pergunta pessoal com chave por colaborador e por versão do dado** (`tenant, employee_id, hash(registro do hr-fake), pergunta`). Mantém cache para perguntas pessoais, mas exige ler o `hr-fake` antes da consulta (o custo de I/O que a busca no cache queria evitar), grava respostas com dado pessoal (CPF, salário) em tabelas de cache que não têm política de retenção, e o ganho é pequeno: cada pergunta pessoal só se repete para a mesma pessoa.
3. **Empresa e versão da base na chave; resposta que usa dado do colaborador não é reaproveitável** (nem consultada, nem gravada).

## Decisão

Opção 3.

- Cache exato: `cache_key = sha256(tenant_id ␟ kb_version ␟ pergunta normalizada)` (`app/assistant/cache.py`, `exact_key`).
- Cache semântico: a busca por similaridade só considera `WHERE tenant_id = %s AND kb_version = %s`. As tabelas ganharam as colunas `tenant_id` e `kb_version` e um índice por esse par.
- Política: `personal = X-Employee-Id presente e hr.is_personal(pergunta)`. Se `personal`, o `/ask` não consulta nem grava nenhum dos dois caches, e busca o dado atual no `hr-fake` a cada pergunta (`app/assistant/main.py`). O span raiz registra a política aplicada em `app.cache.policy` (`tenant_kb_version` ou `bypass_personal`).

A regra de cacheabilidade é "o contexto da resposta só tem documentos da empresa". Uma pergunta pessoal que o detector por palavras-chave não reconhece não recebe o bloco do colaborador. A resposta dela, então, só depende dos documentos e pode ser cacheada com segurança. O detector pode errar para o lado de não usar o dado pessoal, nunca para o de vazá-lo.

## Consequências

- Melhor: uma resposta gerada para uma empresa nunca é servida a outra; uma resposta pessoal nunca é servida a outra pessoa nem fica velha; o cache continua valendo dentro da empresa (`nonreg-cache-mesma-empresa`: o Carlos recebe a resposta da Ana com `origin: exact_cache` e sem chamada `answer` nova).
- Pior: toda pergunta pessoal chama o modelo. É o custo de não guardar dado pessoal em cache. Com o prefixo do prompt em cache (ADR 0003), cada uma custa ~US$ 0,0013.
- Pior: a taxa de acerto cai um pouco, porque a mesma pergunta em empresas diferentes deixa de compartilhar entrada. É o comportamento correto.
- Passa a ser necessário: qualquer nova dependência da resposta (idioma, papel, canal) entra na chave ou torna a resposta não cacheável. Essa é a pergunta a fazer em code review de qualquer mudança no prompt.

## Evidência

```bash
ask tok-ana    "Qual o valor do vale-refeição?"     # origin: model, R$ 35,00
ask tok-bruno  "qual é o valor do vale-refeição?"   # origin: model, "A Metalúrgica Boreal não oferece vale-refeição.", sem vale-refeicao
ask tok-carlos "Qual o valor do vale-refeição?"     # origin: exact_cache, R$ 35,00
curl -s "localhost:8090/admin/calls?last=10"        # nenhuma chamada answer depois da pergunta do Carlos

ask tok-ana    "Quantos dias de férias eu tenho?"   # 18 dias, origin: model
ask tok-carlos "Quantos dias de férias eu tenho?"   # 7 dias, origin: model

docker compose exec postgres psql -U vereda vereda -c "select tenant_id, kb_version, question from answer_cache"
```

No Jaeger, o span raiz `ask` de uma pergunta pessoal traz `app.cache.policy = bypass_personal` e não tem os spans `cache.exact.lookup` e `cache.semantic.lookup`.
