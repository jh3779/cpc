"""①-A 규칙 분석기의 정답 일치율을 두 세트로 나란히 보여 준다 — ①-C 20개(조정에 사용)와 보류 7개(조정에 쓰지 않음, tests/data/holdout/MANIFEST.md).

실행(code/server_guard 안에서, 호출·네트워크 없음): python3 scripts/report_rule_improvement.py
같은 스크립트를 개선 전 커밋과 개선 뒤 커밋에서 돌려 전후를 재현한다. 정답과 다르게 채운 값 중 **정답이 unknown인데 값을 채운 것**은 따로 센다(추측 채움, S0 6절 A1 0건 요구).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.analyzer_rules import analyze_rules  # noqa: E402

FIELDS = ("kind", "runtime", "framework", "entry", "port", "db_engine")
SETS = (("①-C 20개 — 개선할 빈틈을 찾는 데 쓴 세트(조정에 사용)", ROOT / "tests" / "data" / "projects", ROOT / "tests" / "data" / "expected"),
        ("보류 7개 — 개선 전에 정답을 고정한 세트(조정에 쓰지 않음)", ROOT / "tests" / "data" / "holdout" / "projects", ROOT / "tests" / "data" / "holdout" / "expected"))


def _val(profile, f):
    return profile.needs.db_engine if f == "db_engine" else getattr(profile, f)


def _exp(expected, f):
    return expected["needs"]["db_engine"] if f == "db_engine" else expected[f]


def main() -> int:
    for title, pdir, edir in SETS:
        total = ok = guesses = 0
        print(f"\n## {title}")
        for d in sorted(p for p in pdir.iterdir() if p.is_dir()):
            exp = json.loads((edir / f"{d.name}.json").read_text(encoding="utf-8"))
            prof = analyze_rules(d)
            bad = [(f, _exp(exp, f), _val(prof, f)) for f in FIELDS if _val(prof, f) != _exp(exp, f)]
            total += len(FIELDS)
            ok += len(FIELDS) - len(bad)
            guesses += sum(1 for f, e, a in bad if e == "unknown" and a != "unknown")
            if bad:
                print(f"  {d.name:34s} {len(FIELDS) - len(bad)}/6  " + "; ".join(f"{f}: 정답={e} 규칙={a}" for f, e, a in bad))
        print(f"  → 일치 {ok}/{total} = {100 * ok / total:.1f}% · 추측 채움 {guesses}건")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
