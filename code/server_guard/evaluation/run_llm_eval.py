"""Owner-operated OpenAI measurement on synthetic fixtures only (3 repeats)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
from run_eval import FIXTURES, RESULTS
from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import suggest_profile
from server_guard.analyzer import merge_with_report


def call_openai(prompt: str, model: str, api_key: str) -> tuple[dict, dict, float, int]:
    payload = {"model": model, "response_format": {"type": "json_object"},
               "messages": [{"role": "user", "content": prompt}]}
    if not model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
        payload["temperature"] = 0
    body = json.dumps(payload).encode("utf-8")
    start = time.perf_counter()
    retries = 0
    for attempt in range(4):
        request = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < 3:
                retries += 1
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"OpenAI API HTTP {exc.code}") from None
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    content = data["choices"][0]["message"]["content"]
    return json.loads(content), data.get("usage") or {}, elapsed_ms, retries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, help="Pin the exact model identifier for this run")
    parser.add_argument("--repeats", type=int, default=3, choices=(3,))
    args = parser.parse_args()
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("OPENAI_API_KEY environment variable is required; key was not read from a file")
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"llm-evaluation-{stamp}.jsonl"
    answer_key = json.loads((FIXTURES / "answer_key.json").read_text(encoding="utf-8"))["analysis"]
    records = []
    for project, expected in answer_key.items():
        root = FIXTURES / "projects" / project
        profile = analyze_rules(root)
        for repeat in range(1, args.repeats + 1):
            captured = {}
            def measured(prompt):
                response, usage, latency_ms, retries = call_openai(prompt, args.model, api_key)
                captured.update(response=response, usage=usage, latency_ms=latency_ms, retries=retries,
                                prompt_hash=hashlib.sha256(prompt.encode()).hexdigest())
                return response
            suggestion = suggest_profile(root, profile, measured)
            merged = merge_with_report(profile, suggestion)
            actual = {}
            for field in ("kind", "runtime", "framework", "entry", "port", "needs.db", "needs.db_engine", "needs.storage"):
                actual[field] = getattr(merged.profile.needs, field.split(".", 1)[1]) if field.startswith("needs.") else getattr(merged.profile, field)
            record = {"suite":"analysis_llm", "project":project, "repeat":repeat, "model":args.model,
                "called_at_utc":datetime.now(timezone.utc).isoformat(), "prompt_hash":captured.get("prompt_hash", suggestion.prompt_hash),
                "status":suggestion.status, "latency_ms":captured.get("latency_ms"), "retries":captured.get("retries", 0),
                "input_tokens":captured.get("usage", {}).get("prompt_tokens"),
                "output_tokens":captured.get("usage", {}).get("completion_tokens"),
                "total_tokens":captured.get("usage", {}).get("total_tokens"),
                "expected":expected, "rule_profile":{field:(getattr(profile.needs, field.split(".",1)[1]) if field.startswith("needs.") else getattr(profile,field)) for field in actual},
                "merged_profile":actual, "merge_status":merged.status,
                "llm_suggestions":captured.get("response"),
                "note":"Suggestions only; deterministic merge/evidence adoption is not scored by this call recorder."}
            records.append(record)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            # Keep output to summary metrics; do not print API key, prompt, or response body.
            print(json.dumps({k:record[k] for k in ("project","repeat","model","status","latency_ms","retries","input_tokens","output_tokens","total_tokens")}, ensure_ascii=False))
    measured = [r for r in records if r["latency_ms"] is not None]
    usage_rows = [r for r in records if r["total_tokens"] is not None]
    print(json.dumps({"records":len(records), "measured_calls":len(measured),
        "latency_ms_mean":round(sum(r["latency_ms"] for r in measured)/len(measured),2) if measured else None,
        "input_tokens_sum":sum(r["input_tokens"] for r in usage_rows),
        "output_tokens_sum":sum(r["output_tokens"] for r in usage_rows),
        "total_tokens_sum":sum(r["total_tokens"] for r in usage_rows), "result_file":path.name}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
