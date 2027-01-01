"""담당 기관이 정하는 교육 과정의 이름·기간·예산을 `courses`에 저장한다(D-121 ③). 읽어서 계산하는 쪽은 `course_budget`이다.

- 상한 금액은 기관이 정하고 CPC는 올리거나 내리는 판단을 하지 않는다(D-121 ⑤). 이미 쓴 금액보다 낮은 예산도, 지난 과정의 변경도 받는다.
- 예산은 0.01달러 이상이다(D-121 ②). 아직 정하지 않은 과정은 비워 두지만, 한번 정한 예산은 비우지 못한다 — 빈칸 하나로 예산 판정이 꺼지지 않게.
- 고칠 때는 읽었던 `version`을 함께 준다. 그사이 다른 담당이 바꿨으면 거부한다(두 사람의 변경이 서로를 지우지 않게).
  `version`은 저장할 때마다 새로 만드는 번호(`courses.settings_version`)라, 값을 되돌려도 예전 것과 다르다. 그 저장의 변경 기록 번호(`request_id`)와 같다.
  아직 저장한 적이 없으면 빈 글자다. 바뀐 값이 없으면 그대로 둔다.
- 저장하는 트랜잭션 안에서 요청한 사람이 아직 그 기관의 담당인지 다시 보고, 그 사람의 회원 번호로 변경 기록을 남긴다(`org_audit`).
  기록에는 바뀐 항목의 전후 값만 넣고, 과정 이름은 바뀌었다는 사실만 넣는다. 바뀐 값이 없으면 남기지 않는다.
- 같은 기관 안에서 같은 이름은 거부한다(두 번 누른 요청이 과정을 둘 만들지 않게). 쓰기는 모두 기관 행을 먼저 잠근다.
  고칠 때는 과정 행도 잠근다. SQL로 과정을 직접 고치는 일과 겹쳐도 그 변경을 덮어쓰지 않게.

아직 하지 않는 것: 과정 지우기, `course_tag` 채우기, 남긴 변경 기록 보여 주기.
부르는 쪽의 책임: `of`로 읽기 전에 요청한 사람이 그 기관의 담당인지 확인한다.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from .audit import FileAuditLog
from .cost_compare import MIN_LIMIT_USD, parse_usd
from .db import Database, Transaction, money
from .org_audit import OrgAudit
from .org_members import ACTIVE, MANAGER, PERSONAL

MAX_NAME = 100
YEARS = range(2020, 2101)                                 # 연도를 잘못 친 기간을 거른다
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")         # `fromisoformat`은 20261227 같은 모양도 받는다
_COLUMNS = "course_id, name, starts_on, ends_on, budget_limit_usd, settings_version"
_UNKNOWN = "저장됐는지 확인하지 못했어요. 과정 목록을 다시 불러와 확인해 주세요."


class InvalidCourse(ValueError):
    """받을 수 없는 값. 문구를 화면에 그대로 보여 준다."""


class CourseConflict(Exception):
    """저장된 상태와 맞지 않는 요청. 문구를 화면에 그대로 보여 준다."""


class CourseNotFound(KeyError):
    """그 기관에 그 과정이 없다(또는 기관이 없거나, 요청한 사람이 그 기관의 담당이 아니다)."""


@dataclass(frozen=True)
class CourseSetting:
    """`checked`로 만든다. 저장된 행을 읽은 값은 이 규칙을 지키지 않을 수 있어 `SavedCourse`로 준다."""
    name: str
    starts_on: str
    ends_on: str                                          # 이 날도 과정에 든다
    budget_limit_usd: Decimal | None                      # None이면 아직 정하지 않았다


@dataclass(frozen=True)
class SavedCourse:
    course_id: str
    name: str | None
    starts_on: str | None
    ends_on: str | None
    budget_limit_usd: Decimal | None
    version: str                                          # 저장할 때마다 달라진다


def checked(*, name: str, starts_on: str, ends_on: str, budget_limit_usd: str | None) -> CourseSetting:
    name = unicodedata.normalize("NFC", name).strip()     # 맥에서 적은 한글은 자모가 풀려 있어 같은 이름이 다르게 보인다
    if not 0 < len(name) <= MAX_NAME or not name.isprintable():
        raise InvalidCourse(f"과정 이름은 1~{MAX_NAME}자로 적어 주세요.")
    first, last = _day(starts_on), _day(ends_on)
    if last < first:
        raise InvalidCourse("과정이 끝나는 날은 시작하는 날보다 빠를 수 없어요.")
    return CourseSetting(name, starts_on, ends_on, None if budget_limit_usd is None else _budget(budget_limit_usd))


class CourseSettings:
    """바꾸는 `create`·`change`에는 `audit`이 있어야 한다. `github_id`는 요청한 사람의 GitHub 숫자 ID다."""

    def __init__(self, database: Database, audit: FileAuditLog | None = None) -> None:
        self._database, self._audit = database, OrgAudit(database, audit)

    def of(self, institution_id: str) -> list[SavedCourse]:
        with self._database.transaction() as tx:
            return [_saved(row) for row in tx.all(
                f"SELECT {_COLUMNS} FROM courses WHERE institution_id = ? ORDER BY starts_on, course_id", (institution_id,))]

    def create(self, institution_id: str, new: CourseSetting, *, github_id: int) -> SavedCourse:
        course_id = uuid4().hex

        def insert(tx: Transaction, number: str) -> tuple[SavedCourse, dict[str, Any]]:
            mode = _lock_institution(tx, institution_id)
            who = _manager(tx, institution_id, github_id)
            if mode == PERSONAL:
                raise CourseConflict("개인·소규모 팀 모드에는 교육 과정이 없어요.")
            _refuse_same_name(tx, institution_id, new.name, course_id)
            tx.insert("courses", course_id=course_id, institution_id=institution_id, name=new.name,
                      starts_on=new.starts_on, ends_on=new.ends_on, budget_limit_usd=new.budget_limit_usd, settings_version=number)
            made = _read(tx, institution_id, course_id)
            return made, {**who, "course_id": course_id, **_differences(None, made)}

        def exists(made: SavedCourse) -> bool:
            return self._now(institution_id, course_id) is not None

        return self._audit.change("course_created", insert, exists, unknown=_UNKNOWN)

    def change(self, institution_id: str, course_id: str, new: CourseSetting, *, version: str, github_id: int) -> SavedCourse:
        def update(tx: Transaction, number: str) -> tuple[SavedCourse, dict[str, Any] | None]:
            _lock_institution(tx, institution_id)
            who = _manager(tx, institution_id, github_id)
            seen = _read(tx, institution_id, course_id, lock=True)
            if seen.version != version:
                raise CourseConflict("그사이 과정 설정이 바뀌었어요. 다시 불러온 뒤 고쳐 주세요.")
            if new.budget_limit_usd is None and seen.budget_limit_usd is not None:
                raise CourseConflict("이미 정한 과정 예산은 비울 수 없어요. 금액을 고쳐 주세요.")
            _refuse_same_name(tx, institution_id, new.name, course_id)
            if new == CourseSetting(seen.name, seen.starts_on, seen.ends_on, seen.budget_limit_usd):
                return seen, None
            tx.execute("UPDATE courses SET name = ?, starts_on = ?, ends_on = ?, budget_limit_usd = ?, settings_version = ? "
                       "WHERE course_id = ?",
                       (new.name, new.starts_on, new.ends_on, new.budget_limit_usd, number, course_id))
            changed = _read(tx, institution_id, course_id)
            return changed, {**who, "course_id": changed.course_id, **_differences(seen, changed)}

        def is_saved(changed: SavedCourse) -> bool | None:
            now = self._now(institution_id, course_id)
            if now is not None and now.version in (changed.version, version):
                return now.version == changed.version
            return None                                   # 그사이 다른 저장이 끼어들었다. 이 변경이 그 전에 저장됐는지는 알 수 없다

        return self._audit.change("course_changed", update, is_saved, unknown=_UNKNOWN)

    def _now(self, institution_id: str, course_id: str) -> SavedCourse | None:
        with self._database.transaction() as tx:
            _lock_institution(tx, institution_id)         # 끊긴 연결의 저장이 아직 끝나지 않았으면 여기서 기다린다
            try:
                return _read(tx, institution_id, course_id)
            except CourseNotFound:
                return None


def _day(value: str) -> date:
    try:
        day = date.fromisoformat(value) if _DATE.fullmatch(value) else None
    except ValueError:
        day = None
    if day is None:
        raise InvalidCourse("날짜는 2026-12-28처럼 적어 주세요.")
    if day.year not in YEARS:
        raise InvalidCourse(f"과정 기간은 {YEARS[0]}년부터 {YEARS[-1]}년 사이여야 해요.")
    return day


def _budget(value: str) -> Decimal:
    try:
        amount = parse_usd(value)
    except ValueError:
        raise InvalidCourse("과정 예산은 1000 또는 1000.50처럼 달러 금액으로 적어 주세요(최대 10억 달러).") from None
    if amount < MIN_LIMIT_USD:
        raise InvalidCourse(f"과정 예산은 {MIN_LIMIT_USD}달러 이상이어야 해요.")
    return amount


def _lock_institution(tx: Transaction, institution_id: str) -> str | None:
    row = tx.one("SELECT mode FROM institutions WHERE institution_id = ?" + tx.for_update, (institution_id,))
    if row is None:
        raise CourseNotFound("institution")
    return row["mode"]


def _manager(tx: Transaction, institution_id: str, github_id: int) -> dict[str, str]:
    """변경 기록에 적을 사람. 회원을 바꾸는 쪽도 기관 행을 먼저 잠그므로, 잠근 뒤에 읽으면 저장할 때까지 바뀌지 않는다."""
    row = tx.one("SELECT member_id, institution_id, role, status FROM members WHERE institution_id = ? AND github_id = ?",
                 (institution_id, github_id))
    # MySQL은 끝의 빈칸을 무시하고 찾으므로 기관 번호를 다시 대조한다
    if row is None or (row["institution_id"], row["role"], row["status"]) != (institution_id, MANAGER, ACTIVE):
        raise CourseNotFound("manager")
    return {"actor_id": row["member_id"], "actor_role": row["role"], "institution_id": institution_id}


def _differences(before: SavedCourse | None, after: SavedCourse) -> dict[str, Any]:
    """바뀐 항목의 전후 값. 새로 만든 과정(`before`가 None)은 전 값이 모두 비어 있다. 이름은 바뀌었다는 사실만 남긴다."""
    found: dict[str, Any] = {}
    for field in ("starts_on", "ends_on", "budget_limit_usd"):
        old, new = (None if course is None else getattr(course, field) for course in (before, after))
        if old != new:
            found[f"{field}_before"], found[f"{field}_after"] = _plain(old), _plain(new)
    if before is not None and before.name != after.name:
        found["name_changed"] = True
    return found


def _plain(value: str | Decimal | None) -> str | None:
    return format(value, "f") if isinstance(value, Decimal) else value


def _refuse_same_name(tx: Transaction, institution_id: str, name: str, course_id: str) -> None:
    if tx.all("SELECT course_id FROM courses WHERE institution_id = ? AND name = ? AND course_id <> ?", (institution_id, name, course_id)):
        raise CourseConflict("같은 이름의 과정이 이미 있어요.")


def _read(tx: Transaction, institution_id: str, course_id: str, *, lock: bool = False) -> SavedCourse:
    row = tx.one(f"SELECT {_COLUMNS} FROM courses WHERE institution_id = ? AND course_id = ?" + (tx.for_update if lock else ""),
                 (institution_id, course_id))
    if row is None:
        raise CourseNotFound("course")
    return _saved(row)


def _saved(row: dict[str, Any]) -> SavedCourse:
    limit = money(row["budget_limit_usd"])
    plain = None if limit is None else Decimal(format(limit.normalize(), "f"))      # MySQL은 100.00000000, SQLite는 100으로 돌려준다
    return SavedCourse(row["course_id"], row["name"], row["starts_on"], row["ends_on"], plain, row["settings_version"] or "")
