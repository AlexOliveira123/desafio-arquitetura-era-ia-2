"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector). Política no ADR 0001.

A chave contém tudo de que a resposta depende: a empresa (o retrieval e o prompt dependem dela) e a versão da
base de conhecimento da empresa (ADR 0002). Respostas que usam dados do colaborador não entram aqui: quem decide
isso é o chamador, em main.ask.
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, kb_version: int, question: str) -> str:
    # DEMO: correção do INC-01 desfeita de propósito (a empresa saiu da chave). O gate precisa reprovar.
    return hashlib.sha256(f"{kb_version}\x1f{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, kb_version: int, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                           (exact_key(tenant_id, kb_version, question),)).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, kb_version: int, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, kb_version, question, response) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, kb_version, question), tenant_id, kb_version, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, kb_version: int, embedding: list[float]) -> tuple[dict, float] | None:
    """A entrada mais parecida entre as da mesma empresa e da mesma versão da base."""
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE kb_version = %s ORDER BY embedding <=> %s::vector LIMIT 1",  # DEMO: sem filtro de empresa
            (vector, kb_version, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, kb_version: int, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (tenant_id, kb_version, question, embedding, response) "
                     "VALUES (%s, %s, %s, %s::vector, %s)",
                     (tenant_id, kb_version, question, db.vector_literal(embedding), Jsonb(response)))


def purge_stale(conn, tenant_id: str, kb_version: int) -> int:
    """Apaga as respostas da empresa derivadas de versões anteriores da base (ADR 0002)."""
    removed = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s AND kb_version < %s",
                           (tenant_id, kb_version)).rowcount
    removed += conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s AND kb_version < %s",
                            (tenant_id, kb_version)).rowcount
    return removed
