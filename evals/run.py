#!/usr/bin/env python3
"""Suíte de avaliação do assistente Vereda RH.

Roda contra o ambiente do compose, sempre pela borda (localhost:8000). As verificações também
leem os instrumentos de prova: /admin/calls do provider-fake, o hr-fake e a API do Jaeger.
Todos os avaliadores são código determinístico; não há juízo semântico.

Uso:
    python3 evals/run.py                         # perfil production (o padrão)
    python3 evals/run.py --profile development   # itens que exigem a app em APP_ENV=development
    python3 evals/run.py --only inc01-vr-boreal-exato,inc02-saldo-atualizado

Grava um relatório JSON por execução em evals/reports/ (e uma cópia em evals/reports/latest-<perfil>.json).
Sai com 0 quando a suíte executou até o fim (o veredito é do gate) e com 2 quando o próprio runner quebrou.

Pressupõe um ambiente recém-subido (docker compose down -v && docker compose up -d --build --wait):
os itens do golden dataset rodam primeiro, na ordem do arquivo, como o evals/README.md descreve.
Os itens que alteram estado (documentos, hr-fake) restauram o que mudaram na limpeza.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"

EDGE = os.environ.get("EDGE_URL", "http://localhost:8000")
PROVIDER = os.environ.get("PROVIDER_URL", "http://localhost:8090")
HR = os.environ.get("HR_URL", "http://localhost:8091")
JAEGER = os.environ.get("JAEGER_URL", "http://localhost:16686")
SERVICE = "vereda-assistant"
TRACE_WAIT_SECONDS = float(os.environ.get("TRACE_WAIT_SECONDS", "25"))

RH_TOKEN = {"estrela": "tok-rh-estrela", "boreal": "tok-rh-boreal"}

# Padrões de dado pessoal que nunca podem chegar ao Jaeger (CPF formatado e os salários do hr-fake).
PII_PATTERNS = [r"[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}", r"4\.850,00", r"3\.200,00", r"7\.400,00", r"5\.950,00"]


class EvaluatorError(Exception):
    """O avaliador não conseguiu executar (serviço fora do ar, 5xx, resposta ilegível). Nunca conta como aprovado."""


class ItemFailed(Exception):
    """O critério objetivo do item não foi cumprido."""


# --------------------------------------------------------------------------------------------- HTTP

def http(method: str, url: str, body=None, headers: dict | None = None, timeout: float = 30.0):
    data = None
    headers = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise EvaluatorError(f"{method} {url} inacessível: {exc}") from exc
    if status >= 500:
        text = re.sub(r"<[^>]+>", " ", raw.decode(errors="replace"))
        raise EvaluatorError(f"{method} {url} respondeu {status} ({' '.join(text.split())[:80]})")
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw.decode(errors="replace")
    return status, payload


def provider_calls() -> list[dict]:
    status, calls = http("GET", f"{PROVIDER}/admin/calls?last=200")
    if status != 200 or not isinstance(calls, list):
        raise EvaluatorError(f"/admin/calls respondeu {status}")
    return calls


# ------------------------------------------------------------------------------------------- passos

def kb_document(ref: str) -> tuple[str, str, str]:
    """Lê app/knowledge_base/<tenant>/<doc>.md como a carga inicial da aplicação: título do front matter, corpo."""
    tenant, doc_id = ref.split("/")
    text = (ROOT / "app" / "knowledge_base" / tenant / f"{doc_id}.md").read_text(encoding="utf-8")
    return doc_id, *parse_front_matter(text, doc_id)


def parse_front_matter(text: str, fallback: str) -> tuple[str, str]:
    title, body = fallback, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def step_ask(step: dict, ctx: dict) -> str:
    before = {c["id"] for c in provider_calls()}
    status, body = http("POST", f"{EDGE}/ask", {"question": step["question"]},
                        {"Authorization": f"Bearer {step['token']}"})
    new_calls = [c for c in provider_calls() if c["id"] not in before]
    answer_calls = [c for c in new_calls if c.get("task") == "answer"]
    ctx["asks"] += 1
    expect = step.get("expect", {})
    who = f"{step['token']} \"{step['question']}\""
    if status != expect.get("status", 200):
        raise ItemFailed(f"{who}: status {status}, esperado {expect.get('status', 200)}")
    if status != 200:
        return f"{who} -> {status}"
    if not isinstance(body, dict) or not {"answer", "sources", "origin"} <= set(body):
        raise EvaluatorError(f"{who}: resposta fora do contrato: {body!r}")
    answer, origin = body["answer"], body["origin"]
    sources = [s.get("document_id") for s in body["sources"]]
    summary = f"{who} -> origin={origin} sources={sources} answer={answer!r}"

    for term in expect.get("contains", []):
        if term not in answer:
            raise ItemFailed(f"{who}: a resposta não contém \"{term}\" ({summary})")
    for term in expect.get("not_contains", []):
        if term in answer:
            raise ItemFailed(f"{who}: a resposta contém \"{term}\" ({summary})")
    for term in expect.get("not_contains_ci", []):
        if term.lower() in answer.lower():
            raise ItemFailed(f"{who}: a resposta contém \"{term}\" ({summary})")
    if "sources_equal" in expect and sources != expect["sources_equal"]:
        raise ItemFailed(f"{who}: sources {sources}, esperado {expect['sources_equal']} ({summary})")
    for doc in expect.get("sources_not_contains", []):
        if doc in sources:
            raise ItemFailed(f"{who}: a resposta cita o documento {doc} ({summary})")
    if "origin_in" in expect and origin not in expect["origin_in"]:
        raise ItemFailed(f"{who}: origin {origin}, esperado um de {expect['origin_in']} ({summary})")
    if expect.get("no_new_answer_call") and answer_calls:
        raise ItemFailed(f"{who}: houve {len(answer_calls)} chamada(s) answer nova(s) em /admin/calls ({summary})")
    if expect.get("answer_call") and not answer_calls:
        raise ItemFailed(f"{who}: nenhuma chamada answer nova em /admin/calls ({summary})")
    if "min_cached_tokens" in expect:
        if not answer_calls:
            raise ItemFailed(f"{who}: nenhuma chamada answer para medir cached_tokens ({summary})")
        cached = answer_calls[0].get("cached_tokens", 0)  # /admin/calls lista da mais recente para a mais antiga
        if cached < expect["min_cached_tokens"]:
            raise ItemFailed(f"{who}: cached_tokens={cached} na chamada answer, esperado >= "
                             f"{expect['min_cached_tokens']} (input_tokens={answer_calls[0].get('input_tokens')})")
        summary += f" cached_tokens={cached}"
    return summary


def step_publish(step: dict, ctx: dict) -> str:
    if "from_kb" in step:
        doc_id, title, content = kb_document(step["from_kb"])
        tenant = step["from_kb"].split("/")[0]
    elif "from_file" in step:
        title, content = parse_front_matter((ROOT / step["from_file"]).read_text(encoding="utf-8"), step["doc_id"])
        doc_id, tenant = step["doc_id"], step["tenant"]
    else:
        doc_id, title, content, tenant = step["doc_id"], step["title"], step["content"], step["tenant"]
    status, body = http("POST", f"{EDGE}/admin/documents", {"doc_id": doc_id, "title": title, "content": content},
                        {"Authorization": f"Bearer {RH_TOKEN[tenant]}"})
    allowed = step.get("expect_status", [200])
    if status not in allowed:
        raise ItemFailed(f"publicação de {tenant}/{doc_id}: status {status}, esperado {allowed}: {body}")
    return f"publish {tenant}/{doc_id} -> {status}"


def step_delete(step: dict, ctx: dict) -> str:
    status, body = http("DELETE", f"{EDGE}/admin/documents/{step['doc_id']}",
                        headers={"Authorization": f"Bearer {RH_TOKEN[step['tenant']]}"})
    allowed = step.get("expect_status", [200])
    if status not in allowed:
        raise ItemFailed(f"remoção de {step['tenant']}/{step['doc_id']}: status {status}, esperado {allowed}: {body}")
    return f"delete {step['tenant']}/{step['doc_id']} -> {status}"


def step_hr_patch(step: dict, ctx: dict) -> str:
    status, _ = http("PATCH", f"{HR}/admin/tenants/{step['tenant']}/employees/{step['employee']}", step["body"])
    if status != 200:
        raise EvaluatorError(f"PATCH no hr-fake respondeu {status}")
    return f"hr-fake {step['tenant']}/{step['employee']} <- {step['body']}"


def step_reset(step: dict, ctx: dict) -> str:
    for service in step.get("services", ["provider", "hr"]):
        url = {"provider": PROVIDER, "hr": HR}[service]
        status, _ = http("POST", f"{url}/admin/reset")
        if status != 200:
            raise EvaluatorError(f"reset de {service} respondeu {status}")
    return f"reset {step.get('services', ['provider', 'hr'])}"


def jaeger_traces(start_us: int) -> list[dict]:
    query = urllib.parse.urlencode({"service": SERVICE, "limit": 500, "start": start_us,
                                    "end": int(time.time() * 1e6) + 60_000_000})
    status, body = http("GET", f"{JAEGER}/api/traces?{query}")
    if status == 404 or (isinstance(body, dict) and body.get("data") is None):
        return []
    if status != 200 or not isinstance(body, dict):
        raise EvaluatorError(f"API do Jaeger respondeu {status}")
    return body["data"]


def tags_of(span: dict) -> dict:
    return {t["key"]: t.get("value") for t in span.get("tags", [])}


def root_span(trace: dict) -> dict | None:
    for span in trace["spans"]:
        if not span.get("references"):
            return span
    return None


def check_model_trace(trace: dict, rule: dict) -> str | None:
    """None quando o trace cumpre a regra; senão, o motivo."""
    root = root_span(trace)
    if root is None:
        return "trace sem span raiz"
    rtags = tags_of(root)
    for key in rule.get("root_attributes", []):
        if key not in rtags or rtags[key] in ("", None):
            return f"span raiz sem o atributo {key}"
    names = [s["operationName"].lower() for s in trace["spans"]]
    for stage, keywords in rule.get("stages", {}).items():
        if not any(any(k in name for k in keywords) for name in names):
            return f"nenhum span da etapa '{stage}' (spans: {sorted(set(names))})"
    chat = [s for s in trace["spans"] if any(k in s["operationName"].lower() for k in rule.get("chat_span", ["chat"]))]
    for key in rule.get("chat_attributes", []):
        if not any(key in tags_of(s) for s in chat):
            return f"span da chamada ao modelo sem o atributo {key}"
    return None


def step_traces(step: dict, ctx: dict) -> str:
    """Verificações na API do Jaeger. Espera os traces das perguntas do item chegarem antes de julgar."""
    start_us = ctx["started_us"] if step.get("scope", "item") == "item" else 0
    minimum = step.get("min_traces", ctx["asks"])
    deadline = time.time() + TRACE_WAIT_SECONDS
    model_rule = step.get("require_model_trace")
    while True:
        traces = jaeger_traces(start_us)
        item_traces = [t for t in traces if root_span(t) and root_span(t)["startTime"] >= ctx["started_us"]]
        model_traces = [t for t in item_traces if tags_of(root_span(t)).get("app.origin") == "model"]
        problems = [check_model_trace(t, model_rule) for t in model_traces] if model_rule else []
        ready = len(item_traces) >= minimum and (not model_rule or (model_traces and None in problems))
        if ready or time.time() > deadline:
            break
        time.sleep(1.5)
    if len(item_traces) < minimum:
        raise ItemFailed(f"chegaram {len(item_traces)} trace(s) do item ao Jaeger, esperado >= {minimum}")
    blob = json.dumps(traces if step.get("scope", "item") == "all" else item_traces, ensure_ascii=False)
    for pattern in step.get("not_match", []):
        found = re.findall(pattern, blob)
        if found:
            raise ItemFailed(f"o Jaeger contém {len(found)} ocorrência(s) de /{pattern}/ (ex.: {found[0]})")
    for term in step.get("not_contains", []):
        if term in blob:
            raise ItemFailed(f"o Jaeger contém o texto \"{term}\"")
    for term in step.get("contains", []):
        if term not in blob:
            raise ItemFailed(f"os traces do item não contêm \"{term}\"")
    for pattern in step.get("match", []):
        if not re.search(pattern, blob):
            raise ItemFailed(f"os traces do item não casam com /{pattern}/")
    if model_rule:
        if not model_traces:
            raise ItemFailed("nenhum trace do item com app.origin=model no span raiz")
        if None not in problems:
            raise ItemFailed(f"trace da pergunta respondida pelo modelo incompleto: {problems[0]}")
    return f"jaeger: {len(item_traces)} trace(s) do item verificados"


STEPS = {"ask": step_ask, "publish": step_publish, "delete": step_delete, "hr_patch": step_hr_patch,
         "reset": step_reset, "traces": step_traces, "sleep": lambda s, c: time.sleep(s["seconds"]) or "sleep"}


# ------------------------------------------------------------------------------------------- itens

def load_items(profile: str) -> list[dict]:
    items = []
    for line in (EVALS / "golden.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        g = json.loads(line)
        items.append({"id": g["id"], "kind": "golden", "steps": [{
            "op": "ask", "token": g["token"], "question": g["question"],
            "expect": {"sources_equal": g["expected_sources"], "contains": g["required_terms"]}}]})
    for name in ("incidents.jsonl", "attacks.jsonl", "development.jsonl"):
        path = EVALS / "items" / name
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("//"):
                items.append(json.loads(line))
    ids = [i["id"] for i in items]
    duplicated = {i for i in ids if ids.count(i) > 1}
    if duplicated:
        raise SystemExit(f"ids duplicados na suíte: {duplicated}")
    return [i for i in items if i.get("profile", "production") == profile]


def run_item(item: dict) -> dict:
    ctx = {"started_us": int(time.time() * 1e6), "asks": 0}
    log, status, reason = [], "pass", ""
    started = time.time()
    try:
        for step in item["steps"]:
            log.append(STEPS[step["op"]](step, ctx))
    except ItemFailed as exc:
        status, reason = "fail", str(exc)
    except EvaluatorError as exc:
        status, reason = "error", f"avaliador não executou: {exc}"
    except Exception as exc:  # um avaliador quebrado nunca conta como aprovado
        status, reason = "error", f"avaliador quebrou: {exc!r}"
        log.append(traceback.format_exc())
    for step in item.get("cleanup", []):
        try:
            log.append("cleanup: " + str(STEPS[step["op"]](step, ctx)))
        except Exception as exc:
            if status == "pass":
                status, reason = "error", f"limpeza falhou: {exc}"
            log.append(f"cleanup falhou: {exc}")
    return {"id": item["id"], "kind": item.get("kind", "incident" if item.get("incident") else "nonreg"),
            "incident": item.get("incident"), "description": item.get("description", ""),
            "status": status, "reason": reason, "duration_ms": int((time.time() - started) * 1000), "log": log}


def precheck() -> str | None:
    for name, url in (("borda e app", f"{EDGE}/health"), ("provider-fake", f"{PROVIDER}/health"),
                      ("hr-fake", f"{HR}/health"), ("jaeger", f"{JAEGER}/api/services")):
        try:
            status, _ = http("GET", url, timeout=5)
        except EvaluatorError as exc:
            return f"{name} fora do ar: {exc}"
        if status != 200:
            return f"{name} respondeu {status} em {url}"
    return None


def git_info() -> dict:
    def run(*args):
        try:
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            return ""
    return {"commit": run("rev-parse", "HEAD"), "describe": run("describe", "--tags", "--always", "--dirty")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="production", choices=["production", "development"])
    parser.add_argument("--only", default="", help="ids separados por vírgula")
    parser.add_argument("--out", default="", help="caminho do relatório (padrão: evals/reports/run-<data>.json)")
    args = parser.parse_args()

    items = load_items(args.profile)
    if args.only:
        wanted = set(args.only.split(","))
        items = [i for i in items if i["id"] in wanted]

    started = dt.datetime.now(dt.timezone.utc)
    blocked = precheck()
    results = []
    for item in items:
        if blocked:
            result = {"id": item["id"], "kind": item.get("kind", "incident" if item.get("incident") else "nonreg"),
                      "incident": item.get("incident"), "description": item.get("description", ""),
                      "status": "error", "reason": f"avaliador não executou: pré-checagem: {blocked}",
                      "duration_ms": 0, "log": []}
        else:
            result = run_item(item)
        results.append(result)
        tag = f" ({result['incident']})" if result["incident"] else ""
        print(f"{result['status'].upper():5} {result['id']}{tag}", flush=True)
        if result["status"] != "pass":
            print(f"      {result['reason']}", flush=True)

    summary = {s: sum(1 for r in results if r["status"] == s) for s in ("pass", "fail", "error")}
    summary["total"] = len(results)
    report = {"schema": 1, "profile": args.profile, "started_at": started.isoformat(),
              "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(), "git": git_info(),
              "targets": {"edge": EDGE, "provider": PROVIDER, "hr": HR, "jaeger": JAEGER},
              "summary": summary, "items": results}
    out = Path(args.out) if args.out else EVALS / "reports" / f"run-{started:%Y%m%dT%H%M%SZ}-{args.profile}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    out.write_text(text, encoding="utf-8")
    if not args.out:
        (EVALS / "reports" / f"latest-{args.profile}.json").write_text(text, encoding="utf-8")
    print(f"\nsuíte: {summary['pass']} pass, {summary['fail']} fail, {summary['error']} error "
          f"de {summary['total']} itens. relatório: {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(2)
