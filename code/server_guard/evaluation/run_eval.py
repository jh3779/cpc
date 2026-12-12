"""Offline deterministic evaluation of the current analyzer and design validator."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from server_guard.analyzer_rules import analyze_rules  # noqa: E402
from server_guard.designer import design_to_plan  # noqa: E402

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
RESULTS = HERE / "results"
FIELDS = ("kind", "runtime", "framework", "entry", "port", "needs.db", "needs.db_engine", "needs.storage")


def value(profile, field):
    if field.startswith("needs."):
        return getattr(profile.needs, field.split(".", 1)[1])
    return getattr(profile, field)


def make_design(case):
    design = {"project": "web-demo", "ttl_days": 5, "access": "none", "resources": [
        {"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8,
         "public_ip": False, "imds": "required"}}]}
    profile = {"project": "web-demo", "kind": "web_app", "runtime": "python", "framework": "flask",
               "entry": "app.py", "port": 5000,
               "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
    if case == "V02":
        design["ttl_days"] = 180                       # 허용 경계(상한). v01 채점 당시는 14일 — 상한 변경(결정 기록 D-1xx)으로 맞춤
    elif case == "V03":
        design["access"] = "ssm"
        design["resources"][0]["params"]["public_ip"] = True
    elif case == "V04":
        profile["needs"] = {"db": "sql", "db_engine": "postgres", "storage": "none"}
        design["resources"].append({"kind": "db_instance", "params": {"engine": "postgres",
            "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
            "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}})
    elif case == "V05":
        design["resources"][0]["params"]["data_volume_gb"] = 30
    elif case == "X01":
        design["ttl_days"] = 181                       # 상한 + 1일. v01 채점 당시는 15일
    elif case == "X02":
        design["resources"][0]["params"]["instance_type"] = "t3.small"
    elif case == "X03":
        design["access"] = "ssh"
    elif case == "X04":
        profile["needs"] = {"db": "sql", "db_engine": "postgres", "storage": "none"}
        design["resources"].append({"kind": "db_instance", "params": {"engine": "mysql",
            "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
            "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}})
    elif case == "X05":
        profile["needs"] = {"db": "sql", "db_engine": "postgres", "storage": "none"}
        design["resources"].append({"kind": "db_instance", "params": {"engine": "postgres",
            "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
            "publicly_accessible": True, "storage_encrypted": True, "multi_az": False}})
    return profile, design


def main():
    key = json.loads((FIXTURES / "answer_key.json").read_text(encoding="utf-8"))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    RESULTS.mkdir(parents=True, exist_ok=True)
    rows = []
    for name, expected in key["analysis"].items():
        profile = analyze_rules(FIXTURES / "projects" / name)
        for field in FIELDS:
            got = value(profile, field)
            rows.append({"run_id": run_id, "suite": "analysis_rules", "case_id": name,
                         "criterion": field, "expected": expected[field], "actual": got,
                         "score": int(got == expected[field]), "status": "executed",
                         "latency_ms": "", "input_tokens": "", "output_tokens": "", "total_tokens": ""})
    for case, expected in key["design_validation"].items():
        profile, design = make_design(case)
        result = design_to_plan(profile, design, now=datetime.now(timezone.utc), owner="evaluation",
                                purpose="synthetic-evaluation", run_id="eval01")
        actual = "pass" if result.ok else "reject"
        rows.append({"run_id": run_id, "suite": "design_validation", "case_id": case,
                     "criterion": "pass_or_reject", "expected": expected, "actual": actual,
                     "score": int(actual == expected), "status": result.code,
                     "latency_ms": "", "input_tokens": "", "output_tokens": "", "total_tokens": ""})
    csv_path = RESULTS / f"evaluation-{run_id}.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    totals = {}
    for suite in {row["suite"] for row in rows}:
        selected = [row for row in rows if row["suite"] == suite]
        totals[suite] = {"correct": sum(row["score"] for row in selected), "count": len(selected),
                         "accuracy": sum(row["score"] for row in selected) / len(selected)}
    summary = {"run_id": run_id, "created_at_utc": datetime.now(timezone.utc).isoformat(),
               "mode": "offline_deterministic_no_llm_calls", "suites": totals,
               "csv": csv_path.name,
               "limitations": ["DesignProposal generation is not implemented in this code path; suite ③ not executed.",
                               "Suite ④ evaluates deterministic design_to_plan only, not a separate LLM judge.",
                               "Fixture A-E answer key needs human review before results are treated as benchmark truth."]}
    json_path = RESULTS / f"evaluation-{run_id}.json"
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
