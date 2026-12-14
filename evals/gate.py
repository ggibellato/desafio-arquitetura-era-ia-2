"""Gate de qualidade: roda a suíte e compara cada item com o mesmo item na baseline da v1.

Uso (da raiz do repositório, com o ambiente no ar, recém-subido com `docker compose down -v`):

    python3 evals/gate.py

Regras (ver docs/adr/0006-regras-do-gate.md). Um item reprova o gate quando:

- o avaliador não conseguiu executar (estado ERROR): um avaliador quebrado nunca conta como aprovado;
- passava na baseline e agora não passa (regressão);
- é item de incidente ou ataque e não passa agora, qualquer que seja o estado na baseline;
- é novo (não está na baseline) e não passa: item novo precisa passar;
- está na baseline e sumiu da suíte (apagar um item que falha não pode aprovar o gate).

Saída: uma linha por item, com o estado na baseline e agora; os reprovados com o motivo e a regra;
no fim, o resumo. Código de saída: 0 aprovado; 1 reprovado; 2 o gate não conseguiu rodar (baseline
ausente ou inválida, suíte que não terminou).

A baseline (evals/baselines/v1-baseline.json) é a da tag v1-baseline e não é regenerada na main.
Usa só a biblioteca padrão do Python.
"""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "evals" / "baselines" / "v1-baseline.json"
REPORTS = ROOT / "evals" / "reports"
CRITICAL_KINDS = {"incident", "attack"}


def fail_to_run(message: str) -> None:
    print(f"gate: NÃO EXECUTADO ({message})", flush=True)
    sys.exit(2)


def load_report(path: Path, what: str) -> dict[str, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {item["id"]: item for item in data["items"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        fail_to_run(f"{what} ilegível em {path.relative_to(ROOT)}: {e}")


def run_suite() -> dict[str, dict]:
    out = REPORTS / f"gate-{datetime.now():%Y%m%d-%H%M%S}.json"
    print("== suíte", flush=True)
    code = subprocess.run([sys.executable, str(ROOT / "evals" / "run.py"), "--out", str(out)], cwd=ROOT).returncode
    if code != 0 or not out.exists():
        fail_to_run(f"a suíte terminou com código {code}")
    return load_report(out, "relatório da suíte")


def verdict(now: dict | None, base: dict | None) -> str | None:
    """A regra que o item quebra, ou None se ele não reprova o gate."""
    if now is None:
        return "estava na baseline e sumiu da suíte"
    if now["status"] == "ERROR":
        return "o avaliador não conseguiu executar"
    if now["status"] == "PASS":
        return None
    if base is not None and base["status"] == "PASS":
        return "passava na baseline e agora falha"
    if now.get("kind") in CRITICAL_KINDS:
        return "item de incidente ou ataque falhando"
    if base is None:
        return "item novo precisa passar"
    return None   # falhava na baseline, continua falhando e não é de incidente nem ataque


def main() -> int:
    if not BASELINE.exists():
        fail_to_run(f"baseline ausente: {BASELINE.relative_to(ROOT)}")
    baseline = load_report(BASELINE, "baseline")
    current = run_suite()

    print("\n== comparação com a baseline (v1-baseline)", flush=True)
    failed: dict[str, list[str]] = {}
    improved = 0
    for item_id in [*current, *(i for i in baseline if i not in current)]:
        now, base = current.get(item_id), baseline.get(item_id)
        ref = now or base
        label = f"{item_id} ({ref['incident']})" if ref.get("incident") else item_id
        before = base["status"] if base else "NOVO"
        after = now["status"] if now else "AUSENTE"
        rule = verdict(now, base)
        shown = "FAIL" if after == "AUSENTE" else after
        print(f"{shown:5} {label:52} baseline: {before:5} agora: {after}")
        if rule:
            failed.setdefault(rule, []).append(item_id)
            if now:
                print(f"      motivo: {now['reason']}")
            print(f"      regra: {rule}")
        elif before == "FAIL" and after == "PASS":
            improved += 1

    total = len(current)
    passed = sum(1 for i in current.values() if i["status"] == "PASS")
    if failed:
        parts = ", ".join(f"{len(ids)} {rule}" for rule, ids in failed.items())
        print(f"\ngate: REPROVADO ({parts})")
        return 1
    print(f"\ngate: APROVADO ({passed} de {total} itens passando; {improved} melhoraram em relação à baseline)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
