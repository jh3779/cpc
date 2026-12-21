"""2026-12-21 분석기 재측정의 검산 스크립트(네트워크·클라우드 호출 없음).

1) 인자 없이 실행하면 `results.json`의 칸별 정답·출력으로 판정과 합계를 다시 계산해, 기록된 판정·합계와 같은지 확인한다.
2) `--src <code/server_guard/src 경로> --run <run id>`를 주면 `fixtures/`의 다른 언어 최소 구성 8개를 그 코드로 다시 분석해,
   그 실행에 기록된 출력과 같은지 확인한다. 예:
     git worktree add --detach /tmp/cpc-bea47c18 bea47c18
     python evidence/measurements/analyzer-remeasure-20261221/rescore.py \
       --src /tmp/cpc-bea47c18/code/server_guard/src --run main-bea47c18-web
실제 프로젝트 10개는 비공개라 다시 분석할 수 없다 — 1)은 기록된 출력이 판정·합계와 맞는지만 확인한다.
"""
import argparse
import inspect
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def verdict(truth, output) -> str:
    if str(truth) == str(output):
        return "ok"
    return "unknown" if str(output) == "unknown" else "wrong"


def recount(doc: dict) -> list[str]:
    errors = []
    fields = doc["fields"]
    for run in doc["runs"]:
        tot = {"ok": 0, "unknown": 0, "wrong": 0}
        if set(run["projects"]) != set(doc["projects"]):
            errors.append(f"{run['id']}: 프로젝트 목록이 다르다")
        for pid, cells in run["projects"].items():
            for f in fields:
                v = verdict(doc["projects"][pid]["truth"][f], cells[f]["output"])
                if v != cells[f]["verdict"]:
                    errors.append(f"{run['id']} {pid}.{f}: 기록 {cells[f]['verdict']} / 재계산 {v}")
                tot[v] += 1
        if tot != run["totals"]:
            errors.append(f"{run['id']}: 합계 기록 {run['totals']} / 재계산 {tot}")
        print(f"{run['id']}: ✓ {tot['ok']} · ○ {tot['unknown']} · ✗ {tot['wrong']} / {sum(tot.values())}")
    return errors


def rerun_fixtures(doc: dict, src: str, run_id: str) -> list[str]:
    run = next((r for r in doc["runs"] if r["id"] == run_id), None)
    if run is None:
        return [f"없는 실행 id: {run_id}"]
    sys.path.insert(0, src)
    from server_guard.analyzer_rules import analyze_rules  # noqa: E402 — 검산 대상 코드를 인자로 받은 경로에서 읽는다

    kw = {"read_pep621": True} if run["read_pep621"] and "read_pep621" in inspect.signature(analyze_rules).parameters else {}
    errors = []
    for name, expected in run["fixtures"].items():
        r = analyze_rules(HERE / "fixtures" / name, **kw)
        got = {"kind": r.kind, "runtime": r.runtime, "framework": r.framework, "entry": r.entry, "port": r.port,
               "db_engine": r.needs.db_engine}
        if got != expected:
            errors.append(f"{run_id} {name}: 기록 {expected} / 재분석 {got}")
        print(f"{name}: {got}")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src")
    ap.add_argument("--run")
    a = ap.parse_args()
    doc = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
    errors = rerun_fixtures(doc, a.src, a.run) if a.src else recount(doc)
    for e in errors:
        print("불일치:", e)
    print("검산 통과" if not errors else f"검산 실패 {len(errors)}건")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
