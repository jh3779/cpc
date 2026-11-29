"""①-C 평가 결과를 샘플별로 눈으로 확인하기 위한 스크립트.

pytest 없이 바로 실행: `python3 scripts/report_analyzer_eval.py` (code/server_guard 안에서)
tests/test_analyzer_eval.py와 같은 판정 기준(S0 6절 A1·A2)을 쓰지만, 통과/실패 대신
샘플마다 정답·분석 결과를 나란히 보여준다. 마지막 줄의 MANIFEST 해시는 `tests/data/expected/`의
정답 파일이 고정된 뒤 바뀌지 않았는지 다른 사람이 재현해 대조할 수 있게 출력한다.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.analyzer_rules import analyze_rules  # noqa: E402

PROJECTS_DIR = ROOT / "tests" / "data" / "projects"
EXPECTED_DIR = ROOT / "tests" / "data" / "expected"
A1_FIELDS = ("kind", "runtime", "framework", "entry", "port", "db_engine")


def _value(obj_or_dict, field: str):
    if field == "db_engine":
        return obj_or_dict.needs.db_engine if hasattr(obj_or_dict, "needs") else obj_or_dict["needs"]["db_engine"]
    return getattr(obj_or_dict, field) if hasattr(obj_or_dict, field) else obj_or_dict[field]


def main() -> None:
    sample_dirs = sorted(p for p in PROJECTS_DIR.iterdir() if p.is_dir())
    total = correct = 0
    print(f"{'샘플':28s} {'필드':10s} {'정답':15s} {'분석기':15s}")
    print("-" * 72)

    for sample_dir in sample_dirs:
        expected = json.loads((EXPECTED_DIR / f"{sample_dir.name}.json").read_text(encoding="utf-8"))
        profile = analyze_rules(sample_dir)
        mismatches = []
        for field in A1_FIELDS:
            exp, act = _value(expected, field), _value(profile, field)
            total += 1
            if exp == act:
                correct += 1
            else:
                mismatches.append((field, exp, act))

        if not mismatches:
            print(f"{sample_dir.name:28s} 전부 일치")
        else:
            for field, exp, act in mismatches:
                print(f"{sample_dir.name:28s} {field:10s} {str(exp):15s} {str(act):15s}")

    print("-" * 72)
    print(f"A1 필드 일치율: {correct}/{total} = {correct / total:.1%}")

    ambiguous = [d for d in sample_dirs if json.loads((EXPECTED_DIR / f"{d.name}.json").read_text())["kind"] == "unknown"]
    wrong = [d.name for d in ambiguous if analyze_rules(d).kind != "unknown"]
    print(f"A2 모호 샘플 unknown 비율: {len(ambiguous) - len(wrong)}/{len(ambiguous)}" + (f" (틀림: {wrong})" if wrong else ""))
    print(f"MANIFEST 해시(정답 파일, 재현용): {_manifest_hash()}")


def _manifest_hash() -> str:
    """tests/data/expected/*.json을 파일명 순서로 이어붙인 SHA-256. 정답이 고정 뒤 바뀌지 않았는지 대조하는 용도."""
    h = hashlib.sha256()
    for path in sorted(EXPECTED_DIR.glob("*.json")):
        h.update(path.read_bytes())
    return h.hexdigest()


if __name__ == "__main__":
    main()
