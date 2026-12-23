"""설계 제안 참조 프롬프트 측정 — 합성 사례 6개 × 3회(실제 API 호출 최대 18회) + 같은 제안을 `design_to_plan`으로 검증.

이번 실행은 신규 호출 18회가 필요하다. 기본 감사 기록의 기존 호출 27회를 포함해 상한을 계산하므로, 같은 기록을 이어 쓸 때는 `--max-calls 45`가 필요하다. 신규 18회는 소유자가 2026-12-19에 누적 상한 45회까지 사전 승인했다. 기존 기록과 신규 18회의 합이 45회를 넘으면 다시 승인받는다. 근거: #338 소유자 댓글(7857661040).

이 저장소에는 제품 DesignProposal LLM 호출기가 없어(D-045, 설계는 규칙 기반) 참조 프롬프트로 잰다.
실행자는 측정 담당자 본인이며, 호출은 `llm_call`(팀 `llm_arm.Chat`)을 거쳐 상한·감사 기록을 따른다(D-032).
실행: OPENAI_API_KEY=... python evaluation/run_design_eval.py --model <모델> --max-calls <상한>
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "design_cases.json"
RESULTS = HERE / "results"
FIELDS = ("compute_kind", "db_presence", "db_engine", "ttl_days", "access")
REPEATS = 3
PRODUCT_SRC = Path(os.environ.get("SERVER_GUARD_SRC", HERE.parent / "src")).resolve()
sys.path.insert(0, str(PRODUCT_SRC))
sys.path.insert(0, str(HERE))
from server_guard.designer import design_to_plan  # noqa: E402
from llm_call import add_cli, open_chat, timed_call  # noqa: E402


def make_prompt(case: dict) -> str:
    return """You are proposing an AWS configuration for a synthetic project. Return one JSON object only.
Use this exact shape: {"project":"...","ttl_days":1,"access":"none|ssm","resources":[{"kind":"instance|function|role|db_instance","params":{...}}],"reason":"..."}.
Rules from the project contract: web_app requires an instance; function requires both role and function (role params are {}). Add db_instance only when needs.db is sql and needs.db_engine is postgres or mysql, with that exact engine. Copy the requested TTL exactly (valid range 1..180 days, including for DB projects). Copy access exactly (only none or ssm). For instance use t3.micro, data_volume_gb 8, public_ip true for ssm and false for none, imds required. For db_instance use db.t3.micro, allocated_storage_gb 20, publicly_accessible false, storage_encrypted true, multi_az false. For function use url_auth AWS_IAM. Do not invent extra resources.
PROJECT_PROFILE:
""" + json.dumps(case["profile"], ensure_ascii=False, sort_keys=True) + "\nUSER_REQUIREMENTS:\n" + json.dumps(case["user_requirements"], ensure_ascii=False, sort_keys=True)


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
    add_cli(parser)
    args = parser.parse_args()
    suite = json.loads(FIXTURE.read_text(encoding="utf-8"))
    chat = open_chat(args, planned_calls=len(suite["cases"]) * REPEATS)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"design-llm-evaluation-{stamp}.jsonl"
    all_rows = []
    fixed_now = datetime.now(timezone.utc)
    for case in suite["cases"]:
        prompt = make_prompt(case)
        prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()
        for repeat in range(1, REPEATS + 1):
            actual, usage, latency, model_actual = timed_call(chat, prompt)
            values, scores = measure(actual, case["expected"])
            validation = design_to_plan(case["profile"], actual, now=fixed_now, owner="evaluation",
                                        purpose="synthetic-evaluation", run_id=f"ev{repeat:02d}")
            row = {"suite": "design_proposal_llm_reference", "case_id": case["id"], "repeat": repeat,
                   "model": args.model, "model_actual": model_actual, "called_at_utc": datetime.now(timezone.utc).isoformat(),
                   "prompt_hash": prompt_hash, "status": "received", "latency_ms": latency,
                   "input_tokens": usage.get("prompt_tokens"),
                   "output_tokens": usage.get("completion_tokens"), "total_tokens": usage.get("total_tokens"),
                   "expected": case["expected"], "actual": values, "scores": scores,
                   "validation_status": "pass" if validation.ok else "reject", "validation_code": validation.code,
                   "proposal": actual, "audit_log": Path(args.audit_log).name, "note": "Reference prompt only; this repository has no production DesignProposal LLM caller."}
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            all_rows.append(row)
            print(json.dumps({k: row[k] for k in ("case_id", "repeat", "model", "model_actual", "latency_ms", "input_tokens", "output_tokens", "total_tokens", "scores")}, ensure_ascii=False))
    count = len(all_rows) * len(FIELDS)
    correct = sum(sum(row["scores"].values()) for row in all_rows)
    valid_count = sum(row["validation_status"] == "pass" for row in all_rows)
    summary = {"run_id": stamp + "-" + uuid.uuid4().hex[:6], "created_at_utc": datetime.now(timezone.utc).isoformat(),
               "mode": "reference_prompt_llm", "model": args.model, "cases": len(suite["cases"]),
               "repeats": REPEATS, "models_actual": sorted({str(row["model_actual"]) for row in all_rows}), "criterion_rows": count, "correct": correct,
               "accuracy": correct / count if count else None,
               "analysis_based": {"correct": sum(row["scores"][f] for row in all_rows for f in FIELDS[:3]), "count": len(all_rows) * 3},
               "user_requirements": {"correct": sum(row["scores"][f] for row in all_rows for f in FIELDS[3:]), "count": len(all_rows) * 2},
               "calls": len(all_rows), "total_tokens": sum(row["total_tokens"] or 0 for row in all_rows),
               "avg_latency_ms": round(sum(row["latency_ms"] for row in all_rows) / len(all_rows), 2),
               "design_validator": {"correct": valid_count, "count": len(all_rows), "accuracy": valid_count / len(all_rows)},
               "jsonl": path.name, "audit_log": Path(args.audit_log).name, "max_calls": args.max_calls, "limitations": ["Evaluator-authored provisional answer key; independent review pending.",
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
