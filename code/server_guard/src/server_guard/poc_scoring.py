"""#417 PoC 필드 채점.

score_field(name, answer_field, got_field) -> {"outcome", "tp", "fp", "fn"}
score_record(answer_fields, got_fields, scorers=None) -> {"fields": {이름: 결과}, "totals": {outcome: 개수}}

outcome
- correct: 정답이 confirmed·not_applicable이고 같게 냈다.
- wrong_confirmed(오확정): 정답과 다른 값을 확정했거나, 정답이 「해당 없음」이 아닌데 「해당 없음」이라고 했다(정답이 미확인이어도 같다).
- missed(누락): 정답이 있는데 후보·미확인으로 남겼다.
- correct_abstain(올바른 보류): 정답이 미확인·후보이고 확정하지 않았다.
- needs_review: 정답이 unknown인데 candidate를 냈다. 사람이 본다.
- execution_error: 결과에 그 필드가 없다(실행 오류는 누락과 섞지 않는다).

`score_field`는 `env_names`·`db_candidates`를 집합으로 비교해 tp·fp·fn을 센다. 둘 다 확정일 때 더 낸 것이 있으면 오확정, 아니고 빠진 것이 있으면 누락이다.
`build_command`는 `yarn build`와 `yarn run build`를 같은 답으로 본다. 그 밖의 값은 글자가 같아야 한다.
`score_record`는 `db_candidates`만 `poc_db_scoring.score_databases`로 채점한다. 건수와 판정은 그 파일의 판정표를 따른다(#486).
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from .poc_db_scoring import score_databases
from .poc_fields import FIELD_NAMES, SET_FIELDS

Scorer = Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any]]
_DECIDED = ("confirmed", "not_applicable")
_SAME_BUILD = {"yarn build": "yarn run build"}      # yarn은 `run`을 생략할 수 있다. 팀이 합의한 짝만 적는다(#417)
_DEFAULT_SCORERS: dict[str, Scorer] = {"db_candidates": score_databases}


def _key(name: str, value: Any) -> str:
    """비교 키. 문자열은 앞뒤 공백만 지우고, 자료형이 다르면 다른 값이다(1과 True, 8000과 "8000")."""
    if isinstance(value, str):
        value = value.strip()
        if name == "build_command":
            value = _SAME_BUILD.get(value, value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _candidate_keys(name: str, item: dict[str, Any]) -> set[str]:
    return {_key(name, c["value"] if "value" in c else {"argv": c.get("argv"), "condition": c.get("condition")})
            for c in item["candidates"]}


def _result(outcome: str, tp: int = 0, fp: int = 0, fn: int = 0) -> dict[str, Any]:
    return {"outcome": outcome, "tp": tp, "fp": fp, "fn": fn}


def _set_values(name: str, item: dict[str, Any]) -> set[str]:
    if item["status"] != "confirmed":
        return set()
    if name == "db_candidates":          # 결과 형식 초안(#459): DB 값은 `candidates`에서만 읽는다
        return {_key(name, c["value"]) for c in item["candidates"]}
    return {_key(name, v) for v in item["value"] or []}


def score_field(name: str, answer: dict[str, Any], got: dict[str, Any]) -> dict[str, Any]:
    if name not in FIELD_NAMES:
        raise ValueError(name)
    expected, actual = answer["status"], got["status"]
    tp = fp = fn = 0
    if name in SET_FIELDS:
        wanted, produced = _set_values(name, answer), _set_values(name, got)
        tp, fp, fn = len(wanted & produced), len(produced - wanted), len(wanted - produced)

    if actual == "confirmed":
        if expected != "confirmed":
            outcome = "wrong_confirmed"
        elif name in SET_FIELDS:
            outcome = "wrong_confirmed" if fp else "missed" if fn else "correct"
        else:
            outcome = "correct" if _key(name, answer["value"]) == _key(name, got["value"]) else "wrong_confirmed"
    elif actual == "not_applicable":
        outcome = "correct" if expected == "not_applicable" else "wrong_confirmed"
    elif expected == "unknown":
        outcome = "correct_abstain" if actual == "unknown" else "needs_review"
    elif expected == "candidate" and actual == "candidate" and _candidate_keys(name, answer) == _candidate_keys(name, got):
        outcome = "correct_abstain"
    else:
        outcome = "missed"
    return _result(outcome, tp, fp, fn)


def score_record(answer: Mapping[str, dict[str, Any]], got: Mapping[str, dict[str, Any]],
                 scorers: Mapping[str, Scorer] | None = None) -> dict[str, Any]:
    """정답이 있는 필드를 모두 채점한다. `scorers`에 필드 이름으로 다른 채점 함수를 등록할 수 있다."""
    chosen = {**_DEFAULT_SCORERS, **(scorers or {})}
    results: dict[str, dict[str, Any]] = {}
    for name, expected in answer.items():
        if name not in got:
            results[name] = _result("execution_error")
        else:
            results[name] = chosen.get(name, score_field)(name, expected, got[name])
    totals: dict[str, int] = {}
    for result in results.values():
        totals[result["outcome"]] = totals.get(result["outcome"], 0) + 1
    return {"fields": results, "totals": totals}
