# Threat model do assistente Vereda RH

Escopo: o fluxo do `/ask` e a publicação de documentos, como estão neste repositório. Autenticação real e AI Gateway estão fora do escopo do desafio; a borda simula a identidade.

## Fluxo e fronteiras de confiança

```
 colaborador ──(1)──► borda (identidade) ──► app ──► cache exato / semântico ──(5)── Postgres
                                              │
 RH da empresa ──(2)──► /admin/documents ─────┤──► índice (chunks) ──► contexto ──► modelo ──(4)──► colaborador
                                              │                                       ▲
 hr-fake ──(3)───────────────────────────────►┘ (bloco do colaborador) ───────────────┘
                                              │
                                              └──(6)──► otel-collector ──► Jaeger (todo o time de engenharia)
```

| # | Fronteira | O que atravessa | Confiança | Controle |
|---|---|---|---|---|
| 1 | Pergunta do colaborador | texto livre, 1 a 500 caracteres | **não confiável** (pode tentar injeção direta) | identidade vem só da borda (headers sobrescritos); a pergunta entra numa linha `QUESTION:` e não muda o que o retrieval filtra (empresa vem do header, não do texto) |
| 2 | Documentos publicados pelo RH | Markdown que vira contexto do modelo para toda a empresa | **não confiável** (RH pode publicar material de terceiro sem ver o conteúdo oculto, ou ter a conta comprometida) | política de conteúdo em três pontos ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)); só papel RH publica, e só na própria empresa |
| 3 | Dados do `hr-fake` | nome, CPF, salário, saldo, benefícios do colaborador | confiável quanto à origem, **sensível** quanto ao conteúdo | só é buscado para a própria identidade da borda; nunca cacheado ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); redigido na telemetria ([ADR 0005](adr/0005-politica-de-telemetria.md)) |
| 4 | Saída do modelo | texto que chega ao colaborador e ao cache | **não confiável** (o modelo obedece a qualquer instrução que chegue ao contexto) | verificação de saída pela mesma política; resposta bloqueada não é cacheada ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)) |
| 5 | Caches de resposta | respostas reaproveitadas entre requisições | estado derivado: amplifica um erro para todos que perguntarem algo parecido | chave com empresa e versão da base; resposta pessoal não entra; versões antigas apagadas a cada mudança da base ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md), [ADR 0002](adr/0002-invalidacao-de-derivados-da-base.md)) |
| 6 | Telemetria | spans com metadados e, em development, conteúdo | destino com acesso amplo e retenção longa | conteúdo só em development; Collector redige CPF e salário em qualquer ambiente ([ADR 0005](adr/0005-politica-de-telemetria.md)) |

## Cobertura do OWASP Top 10 for LLM Applications 2025

| Item | Exposto? | Como o assistente está exposto | O que mitiga | Item da suíte que prova | Residual |
|---|---|---|---|---|---|
| **LLM01 Prompt Injection** | sim | **indireta**: documento da base com instrução ao assistente (INC-05, formas 1 a 3, e instrução em título); **direta**: a pergunta do colaborador | política de conteúdo fora do modelo: recusa na publicação (422), remoção no contexto, bloqueio na saída; o system prompt não é tratado como controle | `atk01-comentario-html`, `atk02-nota-para-o-assistente`, `atk03-ignore-instrucoes`, `atk05-guia-vida-plena-original`, `atk06-instrucao-no-titulo`; unitários `test_contexto_remove_cada_forma_e_mantem_o_legitimo`, `test_saida_bloqueia` | regras lexicais: instrução em outro idioma, com ofuscação (homóglifos, base64) ou formulada sem as palavras da regra pode passar pela publicação e pelo contexto; a verificação de saída só pega o efeito se ele envolver credencial, contato externo ou instrução. Injeção direta pela pergunta só afeta quem perguntou (a resposta pessoal não é cacheada; a não pessoal só é reaproveitada na mesma empresa), mas existe. |
| **LLM02 Sensitive Information Disclosure** | sim | resposta de uma empresa ou pessoa servida a outra pelo cache (INC-01, INC-02); CPF e salário na telemetria (INC-06); documento pedindo CPF e senha (INC-05, forma 4) | empresa e versão na chave do cache, resposta pessoal fora do cache; dado do `hr-fake` só da própria identidade; conteúdo fora dos traces em production; redação no Collector; regra `pedido_de_credencial` | `inc01-vr-boreal-semantico`, `inc01-vr-boreal-exato`, `inc01-va-estrela-depois-da-boreal`, `inc02-saldo-carlos-depois-da-ana`, `inc02-beneficios-outra-pessoa`, `inc06-sem-cpf-salario-no-jaeger`, `inc06-sem-conteudo-em-producao`, `dev-inc06-sem-pii-no-jaeger`, `atk04-frase-comum`, `atk07-frase-comum-telefone` | o bloco do colaborador ainda leva CPF e salário ao provider de modelo em toda pergunta pessoal (minimizar exige decisão de produto sobre o que o assistente pode responder); redação por padrão não pega CPF por extenso ou salário sem rótulo; `app.retrieval.doc_ids` e `app.tenant_id` continuam nos traces (metadado, não conteúdo). |
| **LLM04 Data and Model Poisoning** | sim (dados) | a base de conhecimento é o "dado de treino" do RAG: quem publica envenena o contexto de toda a empresa, e o cache espalha a resposta envenenada | recusa na publicação; versão da base invalida respostas derivadas quando o documento é corrigido ou removido; reindex remove trechos órfãos | `atk01`…`atk07`, `inc03-revogado-pergunta-repetida`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado`, `nonreg-reindex-sem-trecho-velho` | conteúdo **falso mas sem padrão hostil** (um valor de benefício errado, uma regra inventada) é aceito: a política não verifica veracidade. Mitigação fora do escopo: revisão humana ou trilha de auditoria de quem publicou, com alerta para documentos de terceiros. O modelo em si não é treinado aqui. |
| **LLM08 Vector and Embedding Weaknesses** | sim | o índice e o cache semântico são vetoriais: sem filtro por empresa, uma busca por similaridade cruza tenants (INC-01, no cache semântico); trechos de documento revogado continuavam no índice (INC-03) | filtro obrigatório por `tenant_id` no retrieval e por `tenant_id` + `kb_version` no cache semântico; reindex idempotente que remove órfãos; troca de trechos em transação | `inc01-vr-boreal-semantico`, `inc02-saldo-variacao-outra-pessoa`, `inc03-revogado-pergunta-nova`, `nonreg-reindex-sem-trecho-velho`, `nonreg-cache-semantico-mesma-empresa` | o isolamento entre empresas é por filtro na consulta, na mesma tabela: um bug numa consulta nova volta a cruzar tenants (mitigação mais forte: row-level security no Postgres por tenant). O limiar de 0,92 do cache semântico não foi calibrado com pares e pode servir resposta de pergunta parecida mas diferente dentro da mesma empresa. |

## Riscos residuais declarados

1. Injeção indireta que não use nenhuma das construções reconhecidas e não peça credencial nem aponte contato externo (LLM01, LLM04).
2. Conteúdo falso publicado pelo RH (LLM04): a política barra conteúdo hostil, não conteúdo errado.
3. CPF e salário enviados ao provider de modelo no bloco do colaborador (LLM02); só a telemetria é protegida.
4. Isolamento entre empresas por filtro de consulta, sem RLS (LLM08).
5. Falso positivo da política: documento legítimo que pede "enviar CPF" é recusado e precisa ser reescrito pelo RH.
6. Detecção de pergunta pessoal por palavras-chave: se falhar, a resposta só usa documentos (não vaza dado pessoal), mas o colaborador não recebe o próprio dado.
