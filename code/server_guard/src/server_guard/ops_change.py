"""배포한 커밋과 지금 커밋의 분석 결과를 비교해 운영 알림 종류를 정한다(2026-12-25 결정).

- 입력은 #417 PoC 결과 형식(초안 #459)의 `run_status`·`errors`·`fields`다. 근거 줄은 비교하지 않는다(줄이 밀려도 변화가 아니다).
- 서버 여부·DB 후보가 달라지면 「서버 구성 검토」, 나머지 항목이 달라지면 「설정 확인」이다.
- 알던 항목이 `unknown`·빠진 칸이 되었거나 **지금 분석이** 잘리거나 전부·일부 실패하면 「확인하지 못함」이다.
- 기준(배포 때) 분석이 불완전했어도 지금 분석이 온전하면 전부를 「확인하지 못함」으로 묶지 않는다. 기준에서 몰랐던 항목에 값이 나오면 아래 규칙대로 알린다.
- 배포 때도 지금도 모르는 항목은 알리지 않고 `still_unknown`에 둔다(화면 표시용).
- 배포 때는 몰랐는데 값이 나오면 알린다(DB가 없던 앱에 DB가 생기면 분석기는 `unknown`에서 값으로 바뀐다).
- 환경변수는 이름만 다룬다. 이 모듈은 저장·호출을 하지 않는다.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping

DESIGN_FIELDS = ("is_server", "db_candidates")
CONFIG_FIELDS = ("env_names", "port", "entry", "start_command", "build_tool", "build_command",
                 "language", "version", "framework")
FIELDS = DESIGN_FIELDS + CONFIG_FIELDS
_SET_FIELDS = ("env_names", "db_candidates")
REVIEW_DESIGN, CHECK_CONFIG, UNVERIFIED = "review_design", "check_config", "unverified"


@dataclass(frozen=True)
class Change:
    field: str
    before: tuple[str, ...] | None   # 비교용으로 정리한 값. 「해당 없음」은 빈 튜플, 배포 때 몰랐으면 None
    after: tuple[str, ...]
    tentative: bool                  # 어느 한쪽이 후보(`candidate`)


@dataclass(frozen=True)
class ChangeReport:
    design: tuple[Change, ...]
    config: tuple[Change, ...]
    unverified: tuple[str, ...]
    still_unknown: tuple[str, ...]   # 알리지 않고 화면에만 보인다


@dataclass(frozen=True)
class Notice:
    kind: str
    change_key: str
    fields: tuple[str, ...]


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _values(name: str, item: Any) -> tuple[str, ...] | None:
    """항목의 비교용 값. 알 수 없으면 None(빈 튜플은 「없다」를 확인한 것)."""
    if not isinstance(item, Mapping):
        return None
    status = item.get("status")
    if status == "not_applicable":
        return ()
    if status not in ("confirmed", "candidate"):
        return None
    raw: list[Any] = []
    if status == "confirmed" and item.get("value") is not None:
        value = item["value"]
        raw = list(value) if name in _SET_FIELDS and isinstance(value, list) else [value]
    else:                                                  # 후보, 그리고 `db_candidates`는 확정이어도 `candidates`에 있다
        for option in item.get("candidates") or ():
            if name == "start_command":
                value = {"argv": option.get("argv"), "condition": option.get("condition")}
            else:
                value = option.get("value")
            raw.extend(value if name in _SET_FIELDS and isinstance(value, list) else [value])
    if not raw and not (name in _SET_FIELDS and status == "confirmed" and item.get("value") == []):
        return None
    return tuple(sorted({_text(v) for v in raw}))


def _incomplete(result: Mapping[str, Any]) -> bool:
    return result.get("run_status") in ("failure", "partial_failure") or any(
        e.get("code") == "explore_limit" for e in result.get("errors") or ())


def compare(baseline: Mapping[str, Any], current: Mapping[str, Any]) -> ChangeReport:
    cut_after = _incomplete(current)
    design: list[Change] = []
    config: list[Change] = []
    unverified: list[str] = []
    still_unknown: list[str] = []
    for name in FIELDS:
        old_item, new_item = baseline["fields"].get(name), current["fields"].get(name)
        old, new = _values(name, old_item), _values(name, new_item)
        if cut_after or (new is None and old is not None):
            unverified.append(name)
        elif old is None and new is None:
            still_unknown.append(name)
        if new is None or old == new or (old is None and not new):
            continue
        if cut_after and old is not None and set(new) < set(old):              # 다 못 읽어 안 보이는 것을 「없어졌다」고 하지 않는다
            continue
        tentative = "candidate" in (new_item["status"], old_item["status"] if old is not None else "")
        (design if name in DESIGN_FIELDS else config).append(Change(name, old, new, tentative))
    return ChangeReport(tuple(design), tuple(config), tuple(unverified), tuple(still_unknown))


def notices(report: ChangeReport, watch_id: str, baseline_sha: str) -> tuple[Notice, ...]:
    """알림 종류별로 하나씩. `change_key`에는 지금 커밋을 넣지 않아, 내용이 같으면 같은 값이다."""
    groups = (
        (REVIEW_DESIGN, [(c.field, c.before, c.after, c.tentative) for c in report.design]),
        (CHECK_CONFIG, [(c.field, c.before, c.after, c.tentative) for c in report.config]),
        (UNVERIFIED, [(name,) for name in report.unverified]),
    )
    out = []
    for kind, rows in groups:
        if rows:
            body = json.dumps([watch_id, baseline_sha, kind, rows], ensure_ascii=False)
            out.append(Notice(kind, hashlib.sha256(body.encode()).hexdigest(), tuple(r[0] for r in rows)))
    return tuple(out)
