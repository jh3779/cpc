"""#417 PoC `db_candidates` 채점(#486). DB 이름을 **찾았는지**와 DB를 쓴다고 **확정했는지**를 따로 본다.

score_databases(name, answer_field, got_field) -> {"outcome", "tp", "fp", "fn"}

- 건수(tp·fp·fn): 후보든 확정이든 `candidates`의 이름을 모두 센다. 이름을 다 찾고 후보로 남긴 것과 하나도 못 찾은 것이 건수로 구분된다.
- 판정(outcome): 이름과 상태를 함께 본다. 여럿에 해당하면 오확정, 누락, 사람 확인 순으로 먼저 맞는 것을 쓴다.

| 정답 | 확정으로 냄 | 후보로 냄 | 미확인 | 해당 없음 |
|---|---|---|---|---|
| 확정 | 같으면 correct, 더 내면 wrong_confirmed, 빠지면 missed | missed | missed | wrong_confirmed |
| 후보 | wrong_confirmed | 같으면 correct_abstain, 빠지면 missed, 더 내면 needs_review | missed | wrong_confirmed |
| 미확인 | wrong_confirmed | needs_review | correct_abstain | wrong_confirmed |
| 해당 없음 | wrong_confirmed | needs_review | missed | correct |

이름은 글자가 같아야 같은 DB다(`postgres`로 통일, #486).
"""
from __future__ import annotations

from typing import Any


def _names(item: dict[str, Any]) -> set[str]:
    if item["status"] not in ("confirmed", "candidate"):
        return set()
    return {str(c["value"]).strip() for c in item["candidates"]}


def _outcome(expected: str, actual: str, extra: bool, lacking: bool) -> str:
    if actual == "not_applicable":
        return "correct" if expected == "not_applicable" else "wrong_confirmed"
    if actual == "confirmed":
        if expected != "confirmed" or extra:
            return "wrong_confirmed"
        return "missed" if lacking else "correct"
    if actual == "unknown":
        return "correct_abstain" if expected == "unknown" else "missed"
    if expected == "confirmed" or lacking:                       # 여기부터는 후보로 낸 경우다
        return "missed"
    return "correct_abstain" if expected == "candidate" and not extra else "needs_review"


def score_databases(name: str, answer: dict[str, Any], got: dict[str, Any]) -> dict[str, Any]:
    wanted, produced = _names(answer), _names(got)
    tp, fp, fn = len(wanted & produced), len(produced - wanted), len(wanted - produced)
    return {"outcome": _outcome(answer["status"], got["status"], fp > 0, fn > 0), "tp": tp, "fp": fp, "fn": fn}
