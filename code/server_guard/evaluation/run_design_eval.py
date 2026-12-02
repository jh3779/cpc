"""Reference LLM evaluation for S0 design-proposal requirements on synthetic cases."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request
import uuid

import sys

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "design_cases.json"
RESULTS = HERE / "results"
FIELDS = ("compute_kind", "db_presence", "db_engine", "ttl_days", "access")
PRODUCT_SRC = Path(os.environ.get("SERVER_GUARD_SRC", HERE.parent / "src")).resolve()
sys.path.insert(0, str(PRODUCT_SRC))
from server_guard.designer import design_to_plan


def make_prompt(case: dict) -> str:
    return """You are proposing an AWS configuration for a synthetic project. Return one JSON object only.
Use this exact shape: {"project":"...","ttl_days":1,"access":"none|ssm","resources":[{"kind":"instance|function|role|db_instance","params":{...}}],"reason":"..."}.
Rules from the project contract: web_app requires an instance; function requires both role and function (role params are {}). Add db_instance only when needs.db is sql and needs.db_engine is postgres or mysql, with that exact engine. Copy the requested TTL exactly (valid range 1..14). Copy access exactly (only none or ssm). For instance use t3.micro, data_volume_gb 8, public_ip true for ssm and false for none, imds required. For db_instance use db.t3.micro, allocated_storage_gb 20, publicly_accessible false, storage_encrypted true, multi_az false. For function use url_auth AWS_IAM. Do not invent extra resources.
PROJECT_PROFILE:
""" + json.dumps(case["profile"], ensure_ascii=False, sort_keys=True) + "\nUSER_REQUIREMENTS:\n" + json.dumps(case["user_requirements"], ensure_ascii=False, sort_keys=True)


def call_openai(prompt: str, model: str, api_key: str) -> tuple[dict, dict, float, int]:
    body = json.dumps({"model": model, "response_format": {"type": "json_object"},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    start = time.perf_counter()
    retries = 0
    for attempt in range(4):
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < 3:
                retries += 1
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"OpenAI API HTTP {exc.code}") from None
    latency = round((time.perf_counter() - start) * 1000, 2)
    return json.loads(data["choices"][0]["message"]["content"]), data.get("usage") or {}, latency, retries


def measure(actual: dict, expected: dict) -> dict:
    resources = actual.get("resources") if isinstance(actual.get("resources"), list) else []
    compute = [r.get("kind") for r in resources if isinstance(r, dict) and r.get("kind") in ("instance", "function")]
    dbs = [r for r in resources if isinstance(r, dict) and r.get("kind") == "db_instance"]
    db_engine = dbs[0].get("params", {}).get("engine") if dbs else "none"
    actual_values = {
        "compute_kind": compute[0] if len(compute) == 1 else ("unknown" if not compute else "multiple"),
        "db_presence": bool(dbs), "db_engine": db_engine,
        "ttl_days": actual.get("ttl_days"), "access": actual.get("access"),
    }
    # Multiple compute or DB resources are invalid and therefore score as a mismatch.
    scores = {field: int(actual_values[field] == expected[field]) for field in FIELDS}
    if len(compute) > 1:
        scores["compute_kind"] = 0
    if len(dbs) > 1:
        scores["db_presence"] = scores["db_engine"] = 0
    return actual_values, scores


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--repeats", type=int, default=3, choices=(3,))
    args = parser.parse_args()
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("OPENAI_API_KEY environment variable is required")
    suite = json.loads(FIXTURE.read_text(encoding="utf-8"))
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"design-llm-evaluation-{stamp}.jsonl"
    all_rows = []
    fixed_now = datetime.now(timezone.utc)
    for case in suite["cases"]:
        prompt = make_prompt(case)
        prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()
        for repeat in range(1, args.repeats + 1):
            actual, usage, latency, retries = call_openai(prompt, args.model, api_key)
            values, scores = measure(actual, case["expected"])
            validation = design_to_plan(case["profile"], actual, now=fixed_now, owner="evaluation",
                                        purpose="synthetic-evaluation", run_id=f"ev{repeat:02d}")
            row = {"suite": "design_proposal_llm_reference", "case_id": case["id"], "repeat": repeat,
                   "model": args.model, "called_at_utc": datetime.now(timezone.utc).isoformat(),
                   "prompt_hash": prompt_hash, "status": "received", "latency_ms": latency,
                   "retries": retries, "input_tokens": usage.get("prompt_tokens"),
                   "output_tokens": usage.get("completion_tokens"), "total_tokens": usage.get("total_tokens"),
                   "expected": case["expected"], "actual": values, "scores": scores,
                   "validation_status": "pass" if validation.ok else "reject", "validation_code": validation.code,
                   "proposal": actual, "note": "Reference prompt only; this repository has no production DesignProposal LLM caller."}
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            all_rows.append(row)
            print(json.dumps({k: row[k] for k in ("case_id", "repeat", "model", "latency_ms", "retries", "input_tokens", "output_tokens", "total_tokens", "scores")}, ensure_ascii=False))
    count = len(all_rows) * len(FIELDS)
    correct = sum(sum(row["scores"].values()) for row in all_rows)
    valid_count = sum(row["validation_status"] == "pass" for row in all_rows)
    summary = {"run_id": stamp + "-" + uuid.uuid4().hex[:6], "created_at_utc": datetime.now(timezone.utc).isoformat(),
               "mode": "reference_prompt_llm", "model": args.model, "cases": len(suite["cases"]),
               "repeats": args.repeats, "criterion_rows": count, "correct": correct,
               "accuracy": correct / count if count else None,
               "analysis_based": {"correct": sum(row["scores"][f] for row in all_rows for f in FIELDS[:3]), "count": len(all_rows) * 3},
               "user_requirements": {"correct": sum(row["scores"][f] for row in all_rows for f in FIELDS[3:]), "count": len(all_rows) * 2},
               "calls": len(all_rows), "total_tokens": sum(row["total_tokens"] or 0 for row in all_rows),
               "avg_latency_ms": round(sum(row["latency_ms"] for row in all_rows) / len(all_rows), 2),
               "design_validator": {"correct": valid_count, "count": len(all_rows), "accuracy": valid_count / len(all_rows)},
               "jsonl": path.name, "limitations": ["Evaluator-authored provisional answer key; independent review pending.",
                   "Reference prompt output is not the repository's product DesignProposal implementation.",
                   "Synthetic profiles only; no user project files are sent."]}
    summary_path = RESULTS / f"design-llm-summary-{stamp}.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = RESULTS / f"design-llm-scorecard-{stamp}.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as stream:
        fields = ("case_id", "repeat", "criterion", "expected", "actual", "score", "validation_status", "validation_code", "latency_ms", "input_tokens", "output_tokens", "total_tokens")
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in all_rows:
            for criterion in FIELDS:
                writer.writerow({"case_id": row["case_id"], "repeat": row["repeat"], "criterion": criterion,
                    "expected": row["expected"][criterion], "actual": row["actual"][criterion], "score": row["scores"][criterion],
                    "validation_status": row["validation_status"], "validation_code": row["validation_code"],
                    "latency_ms": row["latency_ms"], "input_tokens": row["input_tokens"],
                    "output_tokens": row["output_tokens"], "total_tokens": row["total_tokens"]})
    summary["scorecard_csv"] = csv_path.name
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
