# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

Relato original: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana   "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"
ask tok-daniela "Qual o valor do vale-refeição?"
```

## O que foi observado

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}
```

- A resposta errada do Bruno vem com `origin: semantic_cache`, a da Daniela com `origin: exact_cache`. Nenhuma das duas chamou o modelo: `curl -s "localhost:8090/admin/calls?last=10"` mostra uma única chamada `answer`, a da Ana.
- O suporte tinha razão sobre a busca: `retrieval.search` filtra por `tenant_id`. A busca nem chega a rodar para o Bruno.
- O vazamento é bidirecional: `ask tok-daniela "Qual o valor do vale-alimentação?"` seguido de `ask tok-carlos "Qual o valor do vale-alimentação?"` entrega à Estrela os R$ 900,00 da Boreal.

## Causa

A chave dos dois caches não contém a empresa. A resposta depende de `tenant_id` (o retrieval filtra por ele e o prompt leva `EMPRESA:`), mas o cache não.

`app/assistant/cache.py`:

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()   # só a pergunta

def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    ...
    "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
    "ORDER BY embedding <=> %s::vector LIMIT 1"                         # sem WHERE tenant_id
```

`app/assistant/main.py` consulta os dois caches antes de qualquer coisa que dependa da empresa:

```python
cached = cache.get_exact(question)
...
semantic = cache.get_semantic(embedding)
```

## Correção

[ADR 0001 — Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md): a chave passa a ser `(tenant_id, versão da base da empresa, pergunta normalizada)` no cache exato, e o cache semântico só compara entradas da mesma empresa e da mesma versão da base.

## Itens da suíte

- `inc01-vr-boreal-semantico` (cache semântico, Estrela → Boreal)
- `inc01-vr-boreal-exato` (cache exato, Estrela → Boreal)
- `inc01-va-estrela-depois-da-boreal` (sentido contrário, Boreal → Estrela)
- Não regressão (sem campo `incident`, passam na baseline e o gate protege): `nonreg-cache-mesma-empresa`, `nonreg-cache-semantico-mesma-empresa`
