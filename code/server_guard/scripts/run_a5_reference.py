"""①-B A5 **참고 평가** 실행기 — ①-C 샘플 20개를 규칙 단독과 규칙+LLM(①-B 병합)으로 분석해 정답과의 일치율을 나란히 본다.

**공식 평가가 아닙니다.** Moreumi 님이 사전 고정한 공식 평가(A3·A4·A5, 평가 명세·실행기 v0.4)와 무관한 **소유자의 별도 참고 확인**이며,
사전 고정된 지시문 세트·판정 명세가 없어 **A3·A4는 하지 않습니다**. 결과는 "참고"로만 쓰고 공식 평가 통과로 말하지 않는다(D-053).
일치율은 **관찰값**이다 — 채택 판단은 S0 6절 A5(규칙+LLM이 낮으면 채택하지 않음)를 따른다.

기본은 **계획만** 보여 준다(키·네트워크 없음, 파일을 만들지 않음). 실제 호출(`--live`)은 아래 **다섯 조건이 모두** 있어야 시작한다:
  1. `--live`  2. `--owner-approved`(소유자가 호출·비용을 승인했다는 명시)  3. `--max-calls N`(호출 상한)  4. `--audit-log 경로`(호출마다 기록)
  5. 환경 변수 `OPENAI_API_KEY`(키는 환경 변수만 — `.env`는 읽지 않고 출력·기록하지 않는다, D-026). 계획 호출 수가 `--max-calls`를 넘으면 한 번도 부르지 않는다.
샘플은 저장소의 합성 프로젝트(`tests/data/projects`)뿐이다(외부 API로는 합성 샘플만, S0 3-1).

실행(code/server_guard 안에서):
    python3 scripts/run_a5_reference.py                         # 계획만(호출 수 확인)
    OPENAI_API_KEY=... python3 scripts/run_a5_reference.py --live --owner-approved --max-calls 60 --audit-log results/a5/audit.jsonl --out results/a5 [--model gpt-4o-mini]

안 하는 것: A3·A4, 실제 AWS 호출, 키 저장, 재시도(호출이 실패하면 그 샘플은 호출 실패로 기록하고 넘어간다).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.analyzer import merge_with_report  # noqa: E402
from server_guard.analyzer_llm import suggest_profile  # noqa: E402
from server_guard.analyzer_rules import analyze_rules  # noqa: E402

PROJECTS_DIR = ROOT / "tests" / "data" / "projects"
EXPECTED_DIR = ROOT / "tests" / "data" / "expected"
A1_FIELDS = ("kind", "runtime", "framework", "entry", "port", "db_engine")      # S0 6절 A1과 같은 필드
KEY_ENV = "OPENAI_API_KEY"
NOT_OFFICIAL = "이 결과는 공식 평가가 아닙니다 — 소유자의 별도 참고 확인입니다(Moreumi 님의 사전 고정 평가와 무관, A3·A4는 하지 않음)."


@dataclass(frozen=True)
class Sample:
    name: str
    dir: Path
    expected: dict[str, Any]


@dataclass(frozen=True)
class PlanSample:
    name: str
    eligible: bool                 # 호출이 만들어지는가(규칙이 모르는 필드가 있고 안전하게 보낼 파일이 있다)
    status: str
    targets: tuple[str, ...]
    prompt_hash: str | None


@dataclass(frozen=True)
class Plan:
    samples: tuple[PlanSample, ...]
    runs: int

    @property
    def calls_per_run(self) -> int:
        return sum(1 for s in self.samples if s.eligible)

    @property
    def total_calls(self) -> int:
        return self.calls_per_run * self.runs


@dataclass(frozen=True)
class Row:
    sample: str
    run: int
    status: str                    # no_targets | no_safe_files | received | call_failed
    rules_match: int               # 규칙 단독이 맞힌 필드 수(6개 중)
    merged_match: int              # 규칙+LLM 병합이 맞힌 필드 수
    accepted: tuple[str, ...]      # 병합이 받아들인 필드
    rejected: tuple[tuple[str, str], ...]
    prompt_hash: str | None
    call_made: bool


@dataclass
class Result:
    rows: list[Row] = field(default_factory=list)
    calls: int = 0
    runs: int = 0

    @property
    def fields_total(self) -> int:
        return len(self.rows) * len(A1_FIELDS)

    @property
    def rules_fields_matched(self) -> int:
        return sum(r.rules_match for r in self.rows)

    @property
    def merged_fields_matched(self) -> int:
        return sum(r.merged_match for r in self.rows)


# ---------- 순수 함수 ----------
def _value(profile: Any, name: str) -> Any:
    return profile.needs.db_engine if name == "db_engine" else getattr(profile, name)


def _expected(expected: dict[str, Any], name: str) -> Any:
    return expected["needs"]["db_engine"] if name == "db_engine" else expected[name]


def agreement(profile: Any, expected: dict[str, Any]) -> int:
    """A1 필드 6개 중 정답과 같은 값의 개수."""
    return sum(1 for f in A1_FIELDS if _value(profile, f) == _expected(expected, f))


def load_samples(projects_dir: Path = PROJECTS_DIR, expected_dir: Path = EXPECTED_DIR) -> list[Sample]:
    out = []
    for d in sorted(p for p in projects_dir.iterdir() if p.is_dir()):
        out.append(Sample(d.name, d, json.loads((expected_dir / f"{d.name}.json").read_text(encoding="utf-8"))))
    return out


def plan(samples: list[Sample], runs: int = 3) -> Plan:
    """호출 없이 샘플마다 호출이 만들어지는지 센다(기록만 하는 가짜 응답기를 쓴다 — 네트워크·키 없음)."""
    rows = []
    for s in samples:
        rule = analyze_rules(s.dir)
        seen: list[str] = []
        r = suggest_profile(s.dir, rule, lambda prompt: seen.append(prompt) or {"suggestions": []})
        rows.append(PlanSample(s.name, bool(seen), r.status, tuple(r.target_fields), r.prompt_hash if seen else None))
    return Plan(tuple(rows), runs)


def evaluate(samples: list[Sample], llm: Callable[[str], object], runs: int = 3) -> Result:
    """샘플마다 `runs`번: 규칙 분석 → LLM 제안 1회(해당될 때만) → ①-B 병합 → 정답과 비교. 재시도하지 않는다."""
    res = Result(runs=runs)
    for s in samples:
        rule = analyze_rules(s.dir)
        base = agreement(rule, s.expected)
        for run in range(1, runs + 1):
            made: list[int] = []
            result = suggest_profile(s.dir, rule, lambda prompt: made.append(1) or llm(prompt))
            report = merge_with_report(rule, result)
            res.calls += len(made)
            res.rows.append(Row(s.name, run, result.status, base, agreement(report.profile, s.expected),
                                tuple(p.field for p in report.accepted), tuple(report.rejected), result.prompt_hash, bool(made)))
    return res


def _pct(a: int, b: int) -> str:
    return f"{a}/{b} ({(100 * a / b):.1f}%)" if b else "-"


def render_markdown(res: Result, meta: dict[str, Any]) -> str:
    live = "실제 호출" if meta.get("live") else "가짜 응답기(실호출 아님)"
    out = ["# ①-B A5 참고 평가 결과", "", f"> **{NOT_OFFICIAL}**", "",
           f"- 방식: {live} · 모델 `{meta.get('model', '-')}` · 샘플 {len(res.rows) // max(res.runs, 1)}개 × {res.runs}회 · 실제로 부른 횟수 {res.calls}회 · 시각 {meta.get('at', '-')}",
           "- 비교: **규칙 단독** vs **규칙+LLM**(①-B 병합, 규칙이 아는 값은 바꾸지 않는다) — 정답은 ①-C `tests/data/expected/`, 필드는 A1과 같은 6개", "",
           "## 요약 (관찰값)", "",
           f"- 규칙 단독 일치: {_pct(res.rules_fields_matched, res.fields_total)}",
           f"- 규칙+LLM 일치: {_pct(res.merged_fields_matched, res.fields_total)}", "",
           "이 값은 **관찰값**이며 채택 판단이 아닙니다. 채택 여부는 S0 6절 A5(규칙+LLM이 낮으면 채택하지 않음)와 사전 고정 기준에 따라 정합니다. "
           "A3(근거 검증)·A4(지시문 삽입)는 이 실행기가 하지 않습니다.", "", "## 샘플별", "",
           "| 샘플 | 회차 | 상태 | 규칙 단독 | 규칙+LLM | 받아들인 필드 |", "|---|---|---|---|---|---|"]
    for r in res.rows:
        out.append(f"| {r.sample} | {r.run} | {r.status} | {r.rules_match}/6 | {r.merged_match}/6 | {', '.join(r.accepted) or '-'} |")
    out += ["", "## 한계", "",
            "- 정답은 팀 확정 전 작성자 초안이고 샘플은 합성 프로젝트 20개라, 일반 프로젝트의 결과로 읽을 수 없습니다.",
            "- 실제 응답이 없으면(가짜 응답기) 규칙+LLM 열은 규칙 단독과 같습니다.", ""]
    return "\n".join(out)


def to_json(res: Result, meta: dict[str, Any]) -> dict[str, Any]:
    """결과 JSON. **키·원문 응답·파일 내용은 담지 않는다**(프롬프트 해시·필드 이름·개수만)."""
    return {"notice": NOT_OFFICIAL, "meta": meta, "calls": res.calls, "runs": res.runs,
            "fields_total": res.fields_total, "rules_fields_matched": res.rules_fields_matched,
            "merged_fields_matched": res.merged_fields_matched,
            "rows": [dataclasses.asdict(r) for r in res.rows]}


# ---------- 실행 ----------
def _refuse(msg: str) -> int:
    print(f"거부: {msg}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="①-B A5 참고 평가 실행기(공식 평가 아님). 기본은 계획만 보여 준다.")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--live", action="store_true", help="실제 호출(아래 조건이 모두 있어야 한다)")
    ap.add_argument("--owner-approved", action="store_true", help="소유자가 호출·비용을 승인했다는 명시")
    ap.add_argument("--max-calls", type=int, default=None)
    ap.add_argument("--audit-log", default=None)
    ap.add_argument("--model", default="gpt-4o-mini")
    ap.add_argument("--out", default=None, help="결과를 쓸 폴더(--live일 때 필요)")
    a = ap.parse_args(argv)
    samples = load_samples()
    p = plan(samples, a.runs)
    print(f"[계획] {NOT_OFFICIAL}")
    print(f"[계획] 샘플 {len(samples)}개 × {a.runs}회 — 호출이 만들어지는 샘플 {p.calls_per_run}개, 예상 실제 호출 {p.total_calls}회(재시도 없음)")
    if not a.live:
        for s in p.samples:
            print(f"  {s.name:28s} {'호출' if s.eligible else '건너뜀'}  {s.status}  {','.join(s.targets)}")
        print("[계획] 호출하지 않았고 파일을 만들지 않았습니다. 실제 호출은 --live와 안전 조건 전부가 필요합니다(파일 머리말 참고).")
        return 0
    # ---- 실호출: 다섯 조건 ----
    if not a.owner_approved:
        return _refuse("--owner-approved가 없습니다(소유자가 호출·비용을 승인했다는 명시가 필요합니다)")
    if not a.max_calls or a.max_calls <= 0:
        return _refuse("--max-calls가 없습니다(호출 상한이 필요합니다)")
    if not a.audit_log:
        return _refuse("--audit-log가 없습니다(호출마다 기록할 파일이 필요합니다)")
    if not a.out:
        return _refuse("--out이 없습니다(결과를 쓸 폴더가 필요합니다)")
    key = os.environ.get(KEY_ENV, "").strip().strip("\"'")
    if not key:
        return _refuse(f"{KEY_ENV} 환경 변수가 없습니다(키는 환경 변수만 씁니다. .env는 읽지 않고 파일에 적지 않습니다)")
    if p.total_calls > a.max_calls:
        return _refuse(f"예상 호출 {p.total_calls}회가 상한 {a.max_calls}회를 넘어 한 번도 부르지 않습니다(상한을 올리려면 소유자 재승인)")
    import server_guard.llm_arm as arm
    chat = arm.Chat(key, a.model, max_calls=a.max_calls, audit_path=a.audit_log)
    res = evaluate(samples, chat.json_call, a.runs)
    meta = {"live": True, "model": a.model, "max_calls": a.max_calls, "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "a5_reference_results.json").write_text(json.dumps(to_json(res, meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "a5_reference_summary.md").write_text(render_markdown(res, meta), encoding="utf-8")
    print(f"완료: 실제 호출 {res.calls}회 — {out}/a5_reference_summary.md ({NOT_OFFICIAL})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
