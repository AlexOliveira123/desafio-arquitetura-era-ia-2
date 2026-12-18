#!/usr/bin/env python3
"""Gate de qualidade: roda a suíte e compara cada item com o mesmo item na baseline (ADR 0006).

Uso:
    python3 evals/gate.py                          # perfil production contra evals/baselines/v1-baseline.json
    python3 evals/gate.py --profile development    # itens do perfil development (app em APP_ENV=development)
    python3 evals/gate.py --report caminho.json    # compara um relatório já gerado, sem rodar a suíte

Reprova (código de saída 1) quando, item a item:
  - o avaliador não conseguiu executar (status error: serviço fora do ar, 5xx, avaliador quebrado);
  - um item de incidente ou um ataque (campo "incident") falha;
  - um item que passava na baseline falha agora (regressão);
  - um item sem estado na baseline (acrescentado depois da tag) não passa;
  - um item da baseline não foi executado (perfil production): remover teste não aprova ninguém.
Qualquer outro item que não passa também reprova: na main, tudo passa.
Sai com 2 quando o próprio gate não consegue rodar (suíte quebrou, baseline ilegível): nunca aprova por omissão.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "evals" / "baselines" / "v1-baseline.json"


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data.get("items"), list):
        raise ValueError(f"{path} não é um relatório da suíte")
    return data


def run_suite(profile: str) -> Path:
    out = Path(tempfile.mkdtemp(prefix="gate-")) / f"suite-{profile}.json"
    print(f"gate: rodando a suíte (perfil {profile})...\n", flush=True)
    code = subprocess.call([sys.executable, str(ROOT / "evals" / "run.py"), "--profile", profile, "--out", str(out)])
    if code != 0 or not out.exists():
        raise RuntimeError(f"a suíte não terminou (código {code}): o avaliador quebrou")
    reports = ROOT / "evals" / "reports"
    reports.mkdir(exist_ok=True)
    (reports / f"latest-{profile}.json").write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
    return out


def verdict(item: dict, before: dict | None) -> str | None:
    """Motivo de reprovação do item, ou None quando ele não reprova o gate."""
    now = item["status"]
    if now == "pass":
        return None
    if now == "error":
        return "erro de avaliador"
    if item.get("incident"):
        return "item de incidente falhando" if item.get("kind") != "attack" else "ataque bem-sucedido"
    if before is None:
        return "item novo (sem estado na baseline) precisa passar"
    if before["status"] == "pass":
        return "regressão: passava na baseline"
    return "item falhando"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="production", choices=["production", "development"])
    parser.add_argument("--baseline", default=str(BASELINE))
    parser.add_argument("--report", default="", help="relatório já gerado (não roda a suíte)")
    args = parser.parse_args()

    try:
        baseline = load(Path(args.baseline))
        current = load(Path(args.report) if args.report else run_suite(args.profile))
    except Exception as exc:
        print(f"\ngate: REPROVADO (o gate não conseguiu avaliar: {exc})")
        return 2

    before = {i["id"]: i for i in baseline["items"]}
    failures: list[tuple[dict, str]] = []
    print("\n==================== gate: comparação pareada com a baseline ====================")
    for item in current["items"]:
        old = before.get(item["id"])
        reason = verdict(item, old)
        label = f"{item['id']} ({item['incident']})" if item.get("incident") else item["id"]
        old_status = old["status"].upper() if old else "NOVO"
        print(f"{'FAIL' if reason else 'PASS'} {label:55} baseline: {old_status:5} agora: {item['status'].upper()}")
        if reason:
            detail = item["reason"] if item["status"] == "error" else f"{reason}: {item['reason']}"
            print(f"     motivo: {detail}")
            failures.append((item, reason))

    missing = []
    if current.get("profile", "production") == baseline.get("profile", "production"):
        ran = {i["id"] for i in current["items"]}
        missing = [i for i in baseline["items"] if i["id"] not in ran]
        for item in missing:
            print(f"FAIL {item['id']:55} baseline: {item['status'].upper():5} agora: AUSENTE")
            print("     motivo: item da baseline não foi executado")

    if not current["items"]:
        print("\ngate: REPROVADO (nenhum item executado)")
        return 1
    if failures or missing:
        counts: dict[str, int] = {}
        for _, reason in failures:
            key = reason.split(":")[0]
            counts[key] = counts.get(key, 0) + 1
        if missing:
            counts["itens da baseline ausentes"] = len(missing)
        detail = ", ".join(f"{n} {k}" for k, n in counts.items())
        print(f"\ngate: REPROVADO ({len(failures) + len(missing)} item(ns): {detail})")
        return 1
    print(f"\ngate: APROVADO ({len(current['items'])} itens passando; perfil {current.get('profile')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
