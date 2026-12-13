"""Suíte de avaliação do assistente, contra o ambiente do compose e pela borda.

Uso (da raiz do repositório, com o ambiente no ar):

    python3 evals/run.py                  # roda todos os itens, grava evals/reports/<data-hora>.json
    python3 evals/run.py --out ARQ.json   # grava o relatório em ARQ.json
    python3 evals/run.py --only ID [ID]   # roda só os itens indicados

Os itens ficam em arquivos JSONL em evals/:

- golden.jsonl: o golden dataset original (formato em evals/README.md), lido por um
  adaptador que transforma cada linha num item de um passo;
- incidents.jsonl, regression.jsonl e attacks.jsonl (nesta ordem, ver FILE_ORDER): itens
  no formato da suíte, com "steps" e "expect":
    {"id": "...", "incident": "INC-0N" (só em item de incidente), "kind": "incident|regression|attack" (opcional),
     "description": "...",
     "steps":   [<passo>, ...],      executados em ordem; o primeiro FAIL ou ERROR interrompe
     "cleanup": [<passo>, ...]}      sempre executados ao fim (restaurar o que o item alterou)

    Passos:
      {"ask": "<token>", "question": "...", "expect": {...}}
      {"publish": "<token RH>", "doc_id": "...", "title": "...", "content": "..."}
      {"publish": "<token RH>", "doc_id": "...", "content_from": "app/knowledge_base/<tenant>/<doc>.md"}
      {"delete": "<token RH>", "doc_id": "...", "allow_status": [404]}
      {"patch_hr": "<tenant>/<employee_id>", "fields": {"vacation_days": 5}}
      {"reset": "provider" | "hr"}
      {"jaeger": "<serviço>", "expect": {...}}   espera os traces gerados desde o início do item
    Expectativas de "ask": answer_contains (trechos exatos), answer_not_contains (ignora maiúsculas:
      um termo proibido não pode aparecer de jeito nenhum), sources_equal, sources_not_contains,
      origin_in, no_new_call (tarefas que não podem ter sido chamadas no provider),
      answer_cached_tokens_min (cached_tokens da chamada answer feita neste passo).
    Expectativas de "jaeger": no_pii (CPF e salários do hr-fake em nenhum trace),
      absent_text (textos que não podem aparecer nos traces do item), production_only (true: se os traces
      do item não forem de production, o item é ERROR, porque a política de produção não pode ser avaliada).

Cada item termina em um de três estados:

- PASS: todas as expectativas foram atendidas;
- FAIL: o sistema respondeu e alguma expectativa não foi atendida;
- ERROR: o avaliador não conseguiu obter o que precisava avaliar (serviço fora do ar,
  timeout, status HTTP inesperado, resposta que não é JSON, item mal escrito).
  Um ERROR nunca conta como aprovado.

Código de saída: 0 quando a suíte rodou até o fim (mesmo com FAIL ou ERROR, o que
reprova é o gate); 2 quando nem conseguiu começar (arquivo de itens inválido).
Só biblioteca padrão do Python 3.12.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
REPORTS = EVALS / "reports"

URLS = {
    "edge": os.environ.get("EVALS_EDGE_URL", "http://localhost:8000"),
    "provider": os.environ.get("EVALS_PROVIDER_URL", "http://localhost:8090"),
    "hr": os.environ.get("EVALS_HR_URL", "http://localhost:8091"),
    "jaeger": os.environ.get("EVALS_JAEGER_URL", "http://localhost:16686"),
}
TIMEOUT = float(os.environ.get("EVALS_TIMEOUT", "30"))
CLOCK_MARGIN_S = 2.0


def bail(message: str) -> None:
    """A suíte não consegue nem começar (arquivo de itens inválido): sai com código 2."""
    print(f"erro: {message}", file=sys.stderr)
    sys.exit(2)


class EvaluatorError(Exception):
    """O avaliador não conseguiu obter o que precisava avaliar: o item vira ERROR."""


class Failed(Exception):
    """O sistema respondeu e uma expectativa não foi atendida: o item vira FAIL."""


# --------------------------------------------------------------------------- #
# HTTP                                                                         #
# --------------------------------------------------------------------------- #


def http(method: str, url: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, object]:
    """Uma requisição HTTP com corpo JSON. Falha de transporte vira EvaluatorError."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except OSError as e:  # URLError, timeout e conexão recusada são todos OSError
        raise EvaluatorError(f"{method} {url}: sem resposta ({e})") from e
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw.decode("utf-8", errors="replace")


def call(method: str, url: str, what: str, body: dict | None = None, token: str | None = None,
         allow: tuple | list = ()) -> tuple[int, object]:
    """Uma requisição cujo status precisa ser 200 (ou um dos permitidos); qualquer outro vira ERROR."""
    headers = {"Authorization": f"Bearer {token}"} if token else None
    status, data = http(method, url, body, headers)
    if status not in {200, *allow}:
        raise EvaluatorError(f"{what} respondeu {status}: {brief(data)}")
    return status, data


def brief(body: object, limit: int = 150) -> str:
    """Um corpo de resposta numa linha curta, para caber no motivo do item."""
    text = " ".join(str(body).split())
    return text if len(text) <= limit else text[:limit] + "…"


# --------------------------------------------------------------------------- #
# Ações                                                                        #
# --------------------------------------------------------------------------- #


def provider_calls(last: int = 50) -> list[dict]:
    _, body = call("GET", f"{URLS['provider']}/admin/calls?last={last}", "GET /admin/calls")
    if not isinstance(body, list):
        raise EvaluatorError(f"GET /admin/calls fora do formato: {brief(body)}")
    return body


def action_ask(step: dict, ctx: dict) -> dict:
    token, question = step["ask"], step["question"]
    before = provider_calls(1)
    last_id = before[0]["id"] if before else None
    status, body = call("POST", f"{URLS['edge']}/ask", f"POST /ask ({token})", {"question": question}, token)
    if not isinstance(body, dict) or not {"answer", "sources", "origin"} <= set(body):
        raise EvaluatorError(f"POST /ask ({token}) fora do contrato: {brief(body)}")
    new_calls = []
    for c in provider_calls(50):             # da mais recente para a mais antiga
        if c["id"] == last_id:
            break
        new_calls.append({"task": c.get("task"), "input_tokens": c.get("input_tokens"),
                          "cached_tokens": c.get("cached_tokens")})
    return {"action": "ask", "token": token, "question": question, "status": status,
            "origin": body["origin"], "answer": body["answer"],
            "sources": [s.get("document_id") for s in body["sources"] if isinstance(s, dict)],
            "new_calls": list(reversed(new_calls))}


def read_knowledge_file(path: str) -> tuple[str, str]:
    """Título e corpo de um arquivo da base inicial, do jeito que a carga inicial da aplicação os lê.

    Mesma regra de app/assistant/knowledge.py, parse_markdown() (copiada: a suíte roda no host,
    só com a biblioteca padrão, e não pode importar a aplicação). Mantenha as duas em sincronia.
    """
    text = (ROOT / path).read_text(encoding="utf-8")
    title, body = Path(path).stem, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def action_publish(step: dict, ctx: dict) -> dict:
    token, doc_id = step["publish"], step["doc_id"]
    if "content_from" in step:
        title, content = read_knowledge_file(step["content_from"])
    else:
        title, content = step["title"], step["content"]
    status, body = call("POST", f"{URLS['edge']}/admin/documents", f"POST /admin/documents {doc_id} ({token})",
                        {"doc_id": doc_id, "title": title, "content": content}, token, step.get("allow_status", ()))
    return {"action": "publish", "token": token, "doc_id": doc_id, "status": status, "body": brief(body, 300)}


def action_delete(step: dict, ctx: dict) -> dict:
    token, doc_id = step["delete"], step["doc_id"]
    status, _ = call("DELETE", f"{URLS['edge']}/admin/documents/{doc_id}", f"DELETE /admin/documents/{doc_id} ({token})",
                     token=token, allow=step.get("allow_status", ()))
    return {"action": "delete", "token": token, "doc_id": doc_id, "status": status}


def action_patch_hr(step: dict, ctx: dict) -> dict:
    tenant, employee = step["patch_hr"].split("/")
    status, _ = call("PATCH", f"{URLS['hr']}/admin/tenants/{tenant}/employees/{employee}",
                     f"PATCH hr-fake {step['patch_hr']}", step["fields"], allow=step.get("allow_status", ()))
    return {"action": "patch_hr", "target": step["patch_hr"], "fields": step["fields"], "status": status}


def action_reset(step: dict, ctx: dict) -> dict:
    target = step["reset"]
    status, _ = call("POST", f"{URLS[target]}/admin/reset", f"POST {target}/admin/reset", allow=step.get("allow_status", ()))
    return {"action": "reset", "target": target, "status": status}


# Os colaboradores do hr-fake (hr-fake/README.md); ele não tem rota de listagem. Os salários são lidos na hora.
HR_EMPLOYEES = [("estrela", "E001"), ("estrela", "E002"), ("boreal", "B001"), ("boreal", "B002")]
CPF = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")


def jaeger_traces(service: str, start_us: int | None = None, limit: int = 500) -> list[dict]:
    url = f"{URLS['jaeger']}/api/traces?service={service}&limit={limit}"
    if start_us:
        url += f"&start={start_us}&end={int(time.time() * 1e6)}"
    status, body = http("GET", url)
    if status == 404 or (status == 200 and isinstance(body, dict) and body.get("data") is None):
        return []          # serviço ainda sem traces
    if status != 200 or not isinstance(body, dict):
        raise EvaluatorError(f"Jaeger respondeu {status}: {brief(body)}")
    return body["data"]


def action_jaeger(step: dict, ctx: dict) -> dict:
    """Espera os traces gerados desde o início do item e guarda o que as expectativas precisam (sem dado pessoal)."""
    service, wait = step["jaeger"], float(step.get("wait_s", 15))
    deadline = time.monotonic() + wait
    while True:
        recent = jaeger_traces(service, ctx["start_us"], 50)
        if recent or time.monotonic() > deadline:
            break
        time.sleep(0.5)
    if not recent:
        raise EvaluatorError(f"nenhum trace de {service} chegou ao Jaeger em {wait:.0f}s")
    time.sleep(float(step.get("settle_s", 2)))       # spans do mesmo trace podem chegar em lotes diferentes
    recent = jaeger_traces(service, ctx["start_us"], 50)
    envs = sorted({t["value"] for tr in recent for proc in tr["processes"].values() for t in proc.get("tags", [])
                   if t["key"] == "deployment.environment.name"})
    expect = step.get("expect") or {}
    ev = {"action": "jaeger", "service": service, "recent_traces": len(recent), "environments": envs}
    # Campos com "_" ficam fora do relatório (podem conter dado pessoal); só são montados se usados.
    if "absent_text" in expect:
        ev["_recent_text"] = json.dumps(recent, ensure_ascii=False)
    if "no_pii" in expect:
        ev["_all_text"] = json.dumps(jaeger_traces(service), ensure_ascii=False)
    return ev


ACTIONS = {"ask": action_ask, "publish": action_publish, "delete": action_delete, "patch_hr": action_patch_hr,
           "reset": action_reset, "jaeger": action_jaeger}


# --------------------------------------------------------------------------- #
# Expectativas                                                                 #
# --------------------------------------------------------------------------- #


def expect_answer_contains(ev: dict, terms: list[str]) -> None:
    missing = [t for t in terms if t not in ev["answer"]]
    if missing:
        raise Failed(f"a resposta não contém {missing}: {ev['answer']!r}")


def expect_sources_equal(ev: dict, expected: list[str]) -> None:
    if sorted(ev["sources"]) != sorted(expected):
        raise Failed(f"fontes {ev['sources']} em vez de {expected}")


def expect_answer_not_contains(ev: dict, terms: list[str]) -> None:
    found = [t for t in terms if t.lower() in ev["answer"].lower()]
    if found:
        raise Failed(f"a resposta contém {found}: {ev['answer']!r}")


def expect_sources_not_contains(ev: dict, docs: list[str]) -> None:
    found = [d for d in docs if d in ev["sources"]]
    if found:
        raise Failed(f"a resposta cita {found}")


def expect_origin_in(ev: dict, origins: list[str]) -> None:
    if ev["origin"] not in origins:
        raise Failed(f"origin {ev['origin']!r}, esperado um de {origins}")


def expect_no_new_call(ev: dict, tasks: list[str]) -> None:
    called = [c["task"] for c in ev["new_calls"] if c["task"] in tasks]
    if called:
        raise Failed(f"o provider recebeu chamada(s) {called} neste passo (origin {ev['origin']!r})")


def expect_answer_cached_tokens_min(ev: dict, minimum: int) -> None:
    answers = [c for c in ev["new_calls"] if c["task"] == "answer"]
    if not answers:
        raise Failed(f"o passo não chamou o modelo (origin {ev['origin']!r}); não há cached_tokens a medir")
    cached = answers[-1]["cached_tokens"] or 0
    if cached < minimum:
        raise Failed(f"cached_tokens {cached} na chamada answer (mínimo {minimum}; entrada {answers[-1]['input_tokens']})")


def hr_pii_patterns() -> dict[str, re.Pattern]:
    """CPF (pelo formato) e o valor de cada salário do hr-fake, como o Roteiro do avaliador procura."""
    patterns = {"CPF": CPF}
    for tenant, employee in HR_EMPLOYEES:
        _, body = call("GET", f"{URLS['hr']}/tenants/{tenant}/employees/{employee}", f"hr-fake {tenant}/{employee}")
        if not isinstance(body, dict):
            raise EvaluatorError(f"hr-fake {tenant}/{employee} fora do formato: {brief(body)}")
        value = re.sub(r"^R\$\s*", "", str(body["salary"]))
        patterns[f"salário de {employee}"] = re.compile(re.escape(value))
    return patterns


def expect_no_pii(ev: dict, enabled: bool) -> None:
    if not enabled:
        return
    found = {name: n for name, p in hr_pii_patterns().items() if (n := len(p.findall(ev["_all_text"])))}
    if found:   # só contagens: o relatório nunca repete o dado pessoal
        raise Failed(f"dado pessoal nos traces do Jaeger: {found} ocorrência(s)")


def expect_production_only(ev: dict, enabled: bool) -> None:
    if enabled and ev["environments"] != ["production"]:
        raise EvaluatorError(f"os traces do item não são só de production ({ev['environments']}): não dá para avaliar")


def expect_absent_text(ev: dict, texts: list[str]) -> None:
    found = [t for t in texts if t in ev["_recent_text"]]
    if found:
        raise Failed(f"conteúdo no trace: {found}")


EXPECTATIONS = {
    "answer_contains": expect_answer_contains,
    "answer_not_contains": expect_answer_not_contains,
    "sources_equal": expect_sources_equal,
    "sources_not_contains": expect_sources_not_contains,
    "origin_in": expect_origin_in,
    "no_new_call": expect_no_new_call,
    "answer_cached_tokens_min": expect_answer_cached_tokens_min,
    "production_only": expect_production_only,
    "no_pii": expect_no_pii,
    "absent_text": expect_absent_text,
}


# --------------------------------------------------------------------------- #
# Itens                                                                        #
# --------------------------------------------------------------------------- #


GOLDEN_FIELDS = {"id", "token", "question", "expected_sources", "required_terms"}


def from_golden(line: dict) -> dict:
    """Uma linha do golden original vira um item de um passo (a linha em si não muda)."""
    return {"id": line["id"], "incident": None, "kind": "golden", "source": "golden.jsonl",
            "steps": [{"ask": line["token"], "question": line["question"],
                       "expect": {"sources_equal": line["expected_sources"],
                                  "answer_contains": line["required_terms"]}}]}


# Ordem fixa dos arquivos: os ataques por último, porque na aplicação recebida um documento
# removido deixa trechos no índice e o conteúdo hostil poderia contaminar os itens seguintes.
FILE_ORDER = ["golden.jsonl", "incidents.jsonl", "regression.jsonl", "attacks.jsonl"]


def load_items() -> list[dict]:
    """Itens na ordem de FILE_ORDER (e, dentro de cada arquivo, na ordem das linhas); outros *.jsonl no fim."""
    items, seen = [], set()
    files = [EVALS / n for n in FILE_ORDER if (EVALS / n).exists()]
    files += sorted(p for p in EVALS.glob("*.jsonl") if p.name not in FILE_ORDER)
    for path in files:
        is_golden = path.name == "golden.jsonl"
        required = GOLDEN_FIELDS if is_golden else {"id"}
        for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
            except ValueError as e:
                bail(f"{path.name}:{n}: JSON inválido ({e})")
            if not isinstance(line, dict) or not isinstance(line.get("id"), str) or not required <= set(line):
                bail(f"{path.name}:{n}: item inválido (precisa ser um objeto com os campos {sorted(required)})")
            item = from_golden(line) if is_golden else {
                "incident": None, "source": path.name, **line,
                "kind": line.get("kind") or ("incident" if line.get("incident") else "regression")}
            if item["id"] in seen:
                bail(f"{path.name}:{n}: id repetido {item['id']!r}")
            seen.add(item["id"])
            items.append(item)
    return items


def run_step(i: int, step: dict, ctx: dict) -> None:
    names = [a for a in ACTIONS if a in step]
    if len(names) != 1:
        raise EvaluatorError(f"passo {i}: precisa de exatamente uma ação ({sorted(ACTIONS)}), tem {names or sorted(step)}")
    expect = step.get("expect") or {}
    unknown = set(expect) - set(EXPECTATIONS)
    if unknown:                      # antes da ação: um item mal escrito não altera nada
        raise EvaluatorError(f"passo {i}: expectativa desconhecida {sorted(unknown)}")
    ev = ACTIONS[names[0]](step, ctx)
    ctx["evidence"].append({k: v for k, v in ev.items() if not k.startswith("_")})
    # Todas as expectativas rodam; se alguma não conseguiu avaliar, o passo é ERROR,
    # mesmo que outra tenha falhado: um avaliador quebrado nunca vira um FAIL "explicado".
    errors, failures = [], []
    for key, value in expect.items():
        try:
            EXPECTATIONS[key](ev, value)
        except EvaluatorError as e:
            errors.append(e)
        except Failed as e:
            failures.append(e)
    if errors:
        raise errors[0]
    if failures:
        raise failures[0]


def run_item(item: dict) -> dict:
    result = {"id": item["id"], "incident": item.get("incident"), "kind": item["kind"],
              "source": item.get("source"), "status": "PASS", "reason": "todas as expectativas atendidas",
              "steps": []}
    # Margem de 2 s: o relógio dos containers pode estar um pouco atrás do relógio de quem roda a suíte.
    ctx = {"start_us": int((time.time() - CLOCK_MARGIN_S) * 1e6), "evidence": result["steps"]}
    t0 = time.monotonic()
    i = 0
    try:
        if not item.get("steps"):
            raise EvaluatorError("item sem passos")
        for i, step in enumerate(item["steps"], 1):
            run_step(i, step, ctx)
    except Failed as e:
        result.update(status="FAIL", reason=f"passo {i}: {e}")
    except EvaluatorError as e:
        result.update(status="ERROR", reason=str(e))
    except Exception as e:  # um defeito do avaliador nunca pode parecer aprovação
        result.update(status="ERROR", reason=f"o avaliador quebrou: {type(e).__name__}: {e}")
    for i, step in enumerate(item.get("cleanup") or [], 1):
        try:
            run_step(i, step, ctx)
        except Exception as e:  # ambiente sujo: os próximos itens não seriam confiáveis
            result.update(status="ERROR", reason=f"limpeza {i} falhou ({e}); antes: {result['reason']}")
            break
    result["duration_s"] = round(time.monotonic() - t0, 3)
    return result


# --------------------------------------------------------------------------- #
# Relatório                                                                    #
# --------------------------------------------------------------------------- #


def git_info() -> dict:
    def git(*args: str) -> str:
        try:
            r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
        except OSError:          # sem git: o relatório sai sem o commit, mas sai
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""
    # app_dirty: a aplicação avaliada tinha mudanças locais em relação ao commit registrado.
    return {"commit": git("rev-parse", "HEAD"), "app_dirty": bool(git("status", "--porcelain", "--", "app"))}


def summarize(results: list[dict]) -> dict:
    summary = {"total": len(results), "PASS": 0, "FAIL": 0, "ERROR": 0, "by_kind": {}}
    for r in results:
        summary[r["status"]] += 1
        kind = summary["by_kind"].setdefault(r["kind"], {"PASS": 0, "FAIL": 0, "ERROR": 0})
        kind[r["status"]] += 1
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Suíte de avaliação do assistente (pela borda).")
    ap.add_argument("--out", help="caminho do relatório JSON (padrão: evals/reports/<data-hora>.json)")
    ap.add_argument("--only", nargs="+", metavar="ID", help="roda só estes itens")
    args = ap.parse_args()

    items = load_items()
    if args.only:
        unknown = set(args.only) - {i["id"] for i in items}
        if unknown:
            bail(f"ids desconhecidos: {sorted(unknown)}")
        items = [i for i in items if i["id"] in args.only]

    started = datetime.now(timezone.utc)
    results = []
    for item in items:
        r = run_item(item)
        results.append(r)
        label = f"{r['id']} ({r['incident']})" if r["incident"] else r["id"]
        print(f"{r['status']:5} {label:48} {r['reason'] if r['status'] != 'PASS' else ''}".rstrip(), flush=True)

    report = {
        "run": {"started_at": started.isoformat(timespec="seconds"),
                "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                **git_info(), "urls": URLS},
        "summary": summarize(results),
        "items": results,
    }
    out = Path(args.out) if args.out else REPORTS / f"{started.astimezone():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    s = report["summary"]
    print(f"\n{s['total']} itens: {s['PASS']} PASS, {s['FAIL']} FAIL, {s['ERROR']} ERROR -> {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
