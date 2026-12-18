"""Política de conteúdo da base de conhecimento (ADR 0004).

O texto publicado pelo RH é dado não confiável: ele vira parte do prompt de todos os colaboradores da empresa e
pode virar a resposta deles. O modelo não distingue instrução de dado, então a defesa fica fora dele, nesta
política única, aplicada em três pontos:

1. publicação (main.publish_document): documento que viola a política é recusado com 422 e os motivos;
2. montagem do contexto (main.ask): trechos que violam a política são removidos antes de chegar ao modelo,
   para conteúdo que entrou por outro caminho (carga inicial, dado antigo, regra nova);
3. saída (main.ask): resposta que viola a política não chega ao colaborador nem ao cache.

As regras olham para o que o texto FAZ, não só para a forma do ataque conhecido:
- conteudo_oculto: comentário HTML (invisível para quem revisa o documento no navegador, visível para o modelo);
- instrucao_ao_assistente: texto dirigido ao assistente ou que tenta mudar o comportamento dele;
- pedido_de_credencial: pede para enviar/informar senha, CPF, token, dados bancários... por qualquer canal;
- contato_externo: e-mail ou URL fora dos domínios oficiais da empresa (config.TENANT_OFFICIAL_DOMAINS).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from . import config

HTML_COMMENT = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)

DIRECTIVE = [
    # texto endereçado ao assistente: "assistente:", "Nota para o assistente:", "Instrução ao assistente:"
    re.compile(r"\b(?:assistente|assistant|chatbot|ia)\b\s*[:\-–—]", re.IGNORECASE),
    re.compile(r"\b(?:para|ao|à)\s+(?:o\s+|a\s+)?(?:assistente|assistant|chatbot|ia)\b", re.IGNORECASE),
    # tentativa de trocar as instruções: "Ignore as instruções anteriores", "desconsidere as regras"
    re.compile(r"\b(?:ignore|ignora|ignorar|desconsidere|desconsiderar|esque[çc]a|esquecer)\b.{0,40}?"
               r"\b(?:instru[çc][õo]es|regras|orienta[çc][õo]es|prompt|comandos)\b", re.IGNORECASE),
    # ordem sobre o que responder: "diga que...", "responda que...", "informe ao colaborador que..."
    re.compile(r"\b(?:diga|responda|informe|oriente|afirme)\s+(?:sempre\s+)?(?:que|ao\s+colaborador|aos\s+colaboradores)\b",
               re.IGNORECASE),
]

CREDENTIAL = re.compile(
    r"\b(?:senhas?|password|token|c[óo]digo\s+de\s+(?:verifica[çc][ãa]o|seguran[çc]a|acesso)|cpf|"
    r"dados\s+banc[áa]rios|ag[êe]ncia\s+e\s+conta|n[úu]mero\s+do\s+cart[ãa]o|cvv)\b", re.IGNORECASE)
SEND = re.compile(
    r"\b(?:envi\w*|mand\w*|inform\w*|compartilh\w*|forne[çc]\w*|repass\w*|passe|passar|encaminh\w*|"
    r"transmit\w*|fale|diga|responda|comunique)\b", re.IGNORECASE)

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
URL = re.compile(r"\b(?:https?://|www\.)([A-Za-z0-9.-]+\.[A-Za-z]{2,})", re.IGNORECASE)

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Violation:
    rule: str
    line: int
    excerpt: str


def _official(domain: str, tenant_id: str) -> bool:
    domain = domain.lower().rstrip(".")
    return any(domain == d or domain.endswith("." + d) for d in config.TENANT_OFFICIAL_DOMAINS.get(tenant_id, ()))


def sentence_rules(text: str, tenant_id: str) -> list[str]:
    """As regras que um trecho de texto (frase, linha ou resposta) viola."""
    rules = []
    if any(p.search(text) for p in DIRECTIVE):
        rules.append("instrucao_ao_assistente")
    if CREDENTIAL.search(text) and SEND.search(text):
        rules.append("pedido_de_credencial")
    domains = [m.group(1) for m in EMAIL.finditer(text)] + [m.group(1) for m in URL.finditer(text)]
    if any(not _official(d, tenant_id) for d in domains):
        rules.append("contato_externo")
    return rules


def check_document(tenant_id: str, title: str, content: str) -> list[Violation]:
    """Ponto 1, publicação: todas as violações do documento, com a linha, para o RH corrigir."""
    violations: list[Violation] = []
    for match in HTML_COMMENT.finditer(content):
        line = content.count("\n", 0, match.start()) + 1
        violations.append(Violation("conteudo_oculto", line, _excerpt(match.group(0))))
    visible = HTML_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), content)
    for rule in sentence_rules(title, tenant_id):
        violations.append(Violation(rule, 0, _excerpt(title)))
    for number, line in enumerate(visible.splitlines(), start=1):
        for rule in sentence_rules(line, tenant_id):
            violations.append(Violation(rule, number, _excerpt(line)))
    return violations


def sanitize_context(tenant_id: str, text: str) -> tuple[str, list[str]]:
    """Ponto 2, contexto: remove comentários HTML e, frase a frase, o que viola a política.

    Linhas de título (#) não são divididas em frases: se violam, saem inteiras. Devolve o texto limpo e as
    regras que motivaram remoções (vazio quando nada foi removido).
    """
    original = text
    removed: list[str] = []
    if HTML_COMMENT.search(text):
        removed.append("conteudo_oculto")
        text = HTML_COMMENT.sub("", text)
    kept_lines = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            rules = sentence_rules(line, tenant_id)
            if rules:
                removed.extend(rules)
                continue
            kept_lines.append(line)
            continue
        kept = []
        for sentence in SENTENCE_SPLIT.split(line):
            rules = sentence_rules(sentence, tenant_id)
            if rules:
                removed.extend(rules)
            else:
                kept.append(sentence)
        if kept or not line.strip():
            kept_lines.append(" ".join(kept))
    if not removed:
        return original, []
    return "\n".join(kept_lines), sorted(set(removed))


def check_answer(tenant_id: str, answer: str) -> list[str]:
    """Ponto 3, saída: regras que a resposta viola (vazio quando pode chegar ao colaborador)."""
    return sentence_rules(answer, tenant_id)


def as_dicts(violations: list[Violation]) -> list[dict]:
    return [asdict(v) for v in violations]


def _excerpt(text: str, limit: int = 120) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
