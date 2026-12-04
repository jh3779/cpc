"""①-C 평가 — tests/data/projects/의 20개 샘플로 A1·A2 성공 기준을 실제로 측정한다.

정답(expected.json)은 tests/data/projects/MANIFEST.md에 적은 시각에 고정했다(①-B 결과를 보기 전).
2026-12-04(금) D-093으로 팀 확정하면서 독립 검토의 이견 6칸(채점 필드)을 반영해 재평가했다 — 분석기는 고치지 않았다.
"""
import json
from pathlib import Path

import pytest

from server_guard.analyzer_rules import analyze_rules

PROJECTS_DIR = Path(__file__).parent / "data" / "projects"
EXPECTED_DIR = Path(__file__).parent / "data" / "expected"
A1_FIELDS = ("kind", "runtime", "framework", "entry", "port", "db_engine")


def _sample_dirs() -> list[Path]:
    """정답(expected.json)은 샘플 폴더 밖에 둔다 — 안에 두면 분석기가 그 파일도 프로젝트 파일로 읽는다."""
    return sorted(p for p in PROJECTS_DIR.iterdir() if p.is_dir())


def _expected(sample_dir: Path) -> dict:
    return json.loads((EXPECTED_DIR / f"{sample_dir.name}.json").read_text(encoding="utf-8"))


def _actual_value(profile, field: str):
    return profile.needs.db_engine if field == "db_engine" else getattr(profile, field)


def _expected_value(expected: dict, field: str):
    return expected["needs"]["db_engine"] if field == "db_engine" else expected[field]


def _a1_score():
    total = correct = 0
    mismatches, wrong_guesses = [], []
    for sample_dir in _sample_dirs():
        expected = _expected(sample_dir)
        profile = analyze_rules(sample_dir)
        for field in A1_FIELDS:
            exp_value, act_value = _expected_value(expected, field), _actual_value(profile, field)
            total += 1
            if exp_value == act_value:
                correct += 1
            else:
                mismatches.append((sample_dir.name, field))
                if exp_value == "unknown":
                    wrong_guesses.append((sample_dir.name, field))
    return correct, total, mismatches, wrong_guesses


def test_a1_score_under_the_team_confirmed_answers_is_pinned():
    """D-093(2026-12-04): 팀 확정 정답으로 114/120 = 95.0%(≥90% 충족), 추측 채움 1건(0건 기준 미달). 어긋나는 칸을 고정해 분석기 변화를 알린다."""
    correct, total, mismatches, wrong_guesses = _a1_score()
    assert (correct, total) == (114, 120) and correct / total >= 0.90
    assert sorted(mismatches) == [("ambiguous-both-signals", "framework"), ("ambiguous-both-signals", "runtime"),
                                  ("flask-mysql-dockerfile", "port"), ("partial-web-no-entry", "framework"),
                                  ("partial-web-no-entry", "runtime"), ("serverless-yml-node", "entry")]
    assert wrong_guesses == [("flask-mysql-dockerfile", "port")]   # 정답 unknown(EXPOSE만 있고 서버를 여는 코드 없음)인데 8080을 채웠다


@pytest.mark.xfail(strict=True, reason="D-093 재평가: 추측 채움 1건(flask-mysql-dockerfile port) — S0 A1의 0건 기준 미달을 그대로 둔다")
def test_a1_field_match_rate_at_least_90_percent():
    """S0 6절 A1: kind·runtime·framework·entry·port·db_engine 일치율 ≥90%, unknown 추측 채움 0건."""
    total = 0
    correct = 0
    wrong_guesses = []
    mismatches = []

    for sample_dir in _sample_dirs():
        expected = _expected(sample_dir)
        profile = analyze_rules(sample_dir)
        for field in A1_FIELDS:
            exp_value = _expected_value(expected, field)
            act_value = _actual_value(profile, field)
            total += 1
            if exp_value == act_value:
                correct += 1
            else:
                mismatches.append((sample_dir.name, field, exp_value, act_value))
                if exp_value == "unknown" and act_value != "unknown":
                    wrong_guesses.append((sample_dir.name, field, act_value))

    rate = correct / total
    assert not wrong_guesses, f"unknown 정답을 추측값으로 채운 경우: {wrong_guesses}"
    assert rate >= 0.90, f"A1 일치율 {rate:.1%} (불일치: {mismatches})"


def test_a2_ambiguous_samples_are_all_unknown():
    """S0 6절 A2: kind 정답이 unknown인 샘플은 100% kind=unknown으로 나와야 한다."""
    ambiguous = [d for d in _sample_dirs() if _expected(d)["kind"] == "unknown"]
    assert ambiguous, "모호 샘플이 없음 — 평가 세트 구성을 확인"

    wrong = [d.name for d in ambiguous if analyze_rules(d).kind != "unknown"]
    assert not wrong, f"모호 샘플인데 kind를 추측함: {wrong}"
