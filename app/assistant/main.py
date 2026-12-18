import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, content_policy, db, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

NOT_FOUND = "Não encontrei essa informação nos documentos da sua empresa."

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    with telemetry.tracer.start_as_current_span("knowledge.seed"):
        knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    tracer = telemetry.tracer
    with tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        telemetry.capture(span, "app.question", question)

        # Política do cache (ADR 0001): a chave leva a empresa e a versão da base; resposta que usa dados do
        # colaborador depende de quem pergunta e do estado atual do hr-fake, então não é consultada nem gravada.
        personal = bool(x_employee_id) and hr.is_personal(question)
        kb_version = knowledge.kb_version(tenant_id)
        span.set_attribute("app.personal", personal)
        span.set_attribute("app.kb_version", kb_version)
        span.set_attribute("app.cache.policy", "bypass_personal" if personal else "tenant_kb_version")

        if not personal:
            with tracer.start_as_current_span("cache.exact.lookup") as step:
                cached = cache.get_exact(tenant_id, kb_version, question)
                step.set_attribute("app.cache.hit", cached is not None)
            if cached is not None:
                return _respond(span, cached, "exact_cache")

        embedding = llm.embed([question])[0]
        if not personal:
            with tracer.start_as_current_span("cache.semantic.lookup") as step:
                semantic = cache.get_semantic(tenant_id, kb_version, embedding)
                step.set_attribute("app.cache.hit", semantic is not None)
                if semantic is not None:
                    step.set_attribute("app.cache.similarity", semantic[1])
            if semantic is not None:
                return _respond(span, semantic[0], "semantic_cache")

        employee = None
        if personal:
            with tracer.start_as_current_span("hr.get_employee"):
                employee = hr.get_employee(tenant_id, x_employee_id)
        with tracer.start_as_current_span("retrieval.search") as step:
            chunks = retrieval.search(tenant_id, embedding)
            step.set_attribute("app.retrieval.chunks", len(chunks))
            step.set_attribute("app.retrieval.doc_ids", sorted({c["doc_id"] for c in chunks}))
        with tracer.start_as_current_span("context.policy") as step:
            # Defesa do INC-05, ponto 2 (ADR 0004): conteúdo da base é dado não confiável.
            removed_rules: set[str] = set()
            for c in chunks:
                c["content"], removed = content_policy.sanitize_context(tenant_id, c["content"])
                removed_rules.update(removed)
            step.set_attribute("app.policy.context_removed", sorted(removed_rules))
        messages = build_messages(tenant_id, question, chunks, employee)
        text, usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        with tracer.start_as_current_span("output.policy") as step:
            # Ponto 3: o que viola a política não chega ao colaborador nem ao cache, nem como aviso.
            blocked = content_policy.check_answer(tenant_id, answer)
            step.set_attribute("app.policy.output_blocked", blocked)
        if blocked:
            answer, cited = NOT_FOUND, []

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        if not personal and not blocked:
            with tracer.start_as_current_span("cache.store"):
                cache.put_exact(tenant_id, kb_version, question, response)
                cache.put_semantic(tenant_id, kb_version, question, embedding, response)
        return _respond(span, response, "model")


def _respond(span, response: dict, origin: str) -> dict:
    span.set_attribute("app.origin", origin)
    telemetry.capture(span, "app.answer", response["answer"])
    return {**response, "origin": origin}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with telemetry.tracer.start_as_current_span("admin.publish_document") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", body.doc_id)
        # Defesa do INC-05, ponto 1 (ADR 0004): documento hostil não entra na base.
        violations = content_policy.check_document(tenant_id, body.title, body.content)
        if violations:
            span.set_attribute("app.policy.rejected", sorted({v.rule for v in violations}))
            raise HTTPException(status_code=422, detail={
                "message": "documento recusado pela política de conteúdo da base de conhecimento: corrija os "
                           "trechos indicados e publique de novo",
                "violations": content_policy.as_dicts(violations)})
        knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
        return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with telemetry.tracer.start_as_current_span("admin.revoke_document") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", doc_id)
        if not knowledge.delete_document(tenant_id, doc_id):
            raise HTTPException(status_code=404, detail="documento não encontrado")
        return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
