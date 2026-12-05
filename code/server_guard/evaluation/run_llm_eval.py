"""분석 규칙+LLM 병합 측정 — 합성 프로젝트 5개 × 같은 입력 3회(실제 API 호출 최대 15회).

실행자는 측정 담당자 본인이며, 호출은 `llm_call`(팀 `llm_arm.Chat`)을 거쳐 상한·감사 기록을 따른다(D-032).
실행: OPENAI_API_KEY=... PYTHONPATH=src python evaluation/run_llm_eval.py --model <모델> --max-calls <상한>
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))
from run_eval import FIELDS, FIXTURES, RESULTS, value  # noqa: E402
from llm_call import add_cli, open_chat, timed_call  # noqa: E402
from server_guard.analyzer_rules import analyze_rules  # noqa: E402
from server_guard.analyzer_llm import suggest_profile  # noqa: E402
from server_guard.analyzer import merge_with_report  # noqa: E402

REPEATS = 3
# analyzer._EXPECTED_SKIP_REASONS와 같다. 이 밖의 이유(file_changed 등)로 빠진 파일이 있으면 LLM이 프로젝트 일부만 보게 된다.
EXPECTED_SKIPS = {"secret_file", "ignored_directory", "unsupported_file_type"}


def preflight(answer_key: dict) -> None:
    """API 없이 파일 수집만 먼저 해 본다. 예상 밖 이유로 빠진 파일이 있으면 **호출 전에** 중단한다.
    (2026-12-02 Windows OneDrive 폴더에서 stat/fstat의 st_ctime이 어긋나 file_changed로 파일이 빠진 일이 있었다.)"""
    bad = []
    for project in answer_key:
        root = FIXTURES / "projects" / project
        result = suggest_profile(root, analyze_rules(root), lambda prompt: {})
        bad += [(project, path, reason) for path, reason in result.skipped_files if reason not in EXPECTED_SKIPS]
        bad += [(project, f.path, "secret_redacted") for f in result.files if f.redactions]   # 시험지는 비밀값 없는 합성 프로젝트여야 한다 — 가린 채 보내면 측정 입력이 원본과 달라진다
    if bad:
        raise SystemExit(f"LLM 입력에서 예상 밖으로 빠지거나 비밀값이 가려진 파일이 있어 호출 전에 중단합니다: {bad}")


def main():
    parser = argparse.ArgumentParser()
    add_cli(parser)
    args = parser.parse_args()
    answer_key = json.loads((FIXTURES / "answer_key.json").read_text(encoding="utf-8"))["analysis"]
    preflight(answer_key)
    chat = open_chat(args, planned_calls=len(answer_key) * REPEATS)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"llm-evaluation-{stamp}.jsonl"
    records = []
    for project, expected in answer_key.items():
        root = FIXTURES / "projects" / project
        profile = analyze_rules(root)
        for repeat in range(1, REPEATS + 1):
            captured = {}

            def measured(prompt):
                response, usage, latency_ms, model_actual = timed_call(chat, prompt)
                captured.update(response=response, usage=usage, latency_ms=latency_ms, model_actual=model_actual)
                return response

            suggestion = suggest_profile(root, profile, measured)
            merged = merge_with_report(profile, suggestion)
            usage = captured.get("usage", {})
            record = {"suite": "analysis_llm", "project": project, "repeat": repeat,
                      "model": args.model, "model_actual": captured.get("model_actual"),
                      "called_at_utc": datetime.now(timezone.utc).isoformat(), "prompt_hash": suggestion.prompt_hash,
                      "status": suggestion.status, "latency_ms": captured.get("latency_ms"),
                      "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                      "total_tokens": usage.get("total_tokens"), "expected": expected,
                      "rule_profile": {f: value(profile, f) for f in FIELDS},
                      "merged_profile": {f: value(merged.profile, f) for f in FIELDS}, "merge_status": merged.status,
                      "sent_files": [f.path for f in suggestion.files],   # prompt_hash는 비밀값 모양을 가린 뒤 실제로 보낸 프롬프트의 SHA-256(llm_arm 감사 기록의 prompt_sha256과 같다)
                      "skipped_files": [list(s) for s in suggestion.skipped_files],
                      "llm_suggestions": captured.get("response"), "audit_log": Path(args.audit_log).name,
                      "note": "Suggestions only; deterministic merge/evidence adoption is applied by merge_with_report."}
            records.append(record)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            # 키·프롬프트·응답 본문은 화면에 찍지 않는다(응답·프롬프트는 결과·감사 기록 파일에만).
            print(json.dumps({k: record[k] for k in ("project", "repeat", "model", "model_actual", "status",
                                                      "latency_ms", "total_tokens")}, ensure_ascii=False))
            if suggestion.status == "call_failed":
                raise SystemExit(f"호출 실패({suggestion.error_type})로 중단합니다. 지금까지의 기록: {path.name}")
    measured_rows = [r for r in records if r["latency_ms"] is not None]
    usage_rows = [r for r in records if r["total_tokens"] is not None]
    print(json.dumps({"records": len(records), "measured_calls": len(measured_rows),
                      "models_actual": sorted({str(r["model_actual"]) for r in records}),
                      "latency_ms_mean": round(sum(r["latency_ms"] for r in measured_rows) / len(measured_rows), 2) if measured_rows else None,
                      "total_tokens_sum": sum(r["total_tokens"] for r in usage_rows), "result_file": path.name},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
