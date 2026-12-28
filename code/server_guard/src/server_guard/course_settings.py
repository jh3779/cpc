"""담당 기관이 정하는 교육 과정의 이름·기간·예산을 `courses`에 저장한다(D-121 ③). 읽어서 계산하는 쪽은 `course_budget`이다.

- 상한 금액은 기관이 정하고 CPC는 올리거나 내리는 판단을 하지 않는다(D-121 ⑤). 이미 쓴 금액보다 낮은 예산도, 지난 과정의 변경도 받는다.
- 예산은 0.01달러 이상이다(D-121 ②). 아직 정하지 않은 과정은 비워 두지만, 한번 정한 예산은 비우지 못한다 — 빈칸 하나로 예산 판정이 꺼지지 않게.
- 고칠 때는 읽었던 `version`을 함께 준다. 그사이 다른 담당이 바꿨으면 거부한다(두 사람의 변경이 서로를 지우지 않게).
- 같은 기관 안에서 같은 이름은 거부한다(두 번 누른 요청이 과정을 둘 만들지 않게). 쓰기는 모두 기관 행을 먼저 잠근다.

아직 하지 않는 것: 과정 지우기, `course_tag` 채우기, 누가 언제 바꿨는지 남기기(감사 원장에 기관 설정을 적는 코드가 없다).
부르는 쪽의 책임: 요청한 사람이 그 기관의 담당인지 확인한다.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from .cost_compare import MIN_LIMIT_USD, parse_usd
from .db import Database, Transaction, money

MAX_NAME = 100
YEARS = range(2020, 2101)                                 # 연도를 잘못 친 기간을 거른다
PERSONAL = "personal"                                     # `institutions.mode`. 이 모드에는 과정이 없다
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")         # `fromisoformat`은 20261227 같은 모양도 받는다
_COLUMNS = "course_id, name, starts_on, ends_on, budget_limit_usd"


class InvalidCourse(ValueError):
    """받을 수 없는 값. 문구를 화면에 그대로 보여 준다."""


class CourseConflict(Exception):
    """저장된 상태와 맞지 않는 요청. 문구를 화면에 그대로 보여 준다."""


class CourseNotFound(KeyError):
    """그 기관에 그 과정이 없다(또는 기관이 없다)."""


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
    version: str                                          # 저장된 값이 바뀌면 달라진다


def checked(*, name: str, starts_on: str, ends_on: str, budget_limit_usd: str | None) -> CourseSetting:
    name = unicodedata.normalize("NFC", name).strip()     # 맥에서 적은 한글은 자모가 풀려 있어 같은 이름이 다르게 보인다
    if not 0 < len(name) <= MAX_NAME or not name.isprintable():
        raise InvalidCourse(f"과정 이름은 1~{MAX_NAME}자로 적어 주세요.")
    first, last = _day(starts_on), _day(ends_on)
    if last < first:
        raise InvalidCourse("과정이 끝나는 날은 시작하는 날보다 빠를 수 없어요.")
    return CourseSetting(name, starts_on, ends_on, None if budget_limit_usd is None else _budget(budget_limit_usd))


class CourseSettings:
    def __init__(self, database: Database) -> None:
        self._database = database

    def of(self, institution_id: str) -> list[SavedCourse]:
        with self._database.transaction() as tx:
            return [_saved(row) for row in tx.all(
                f"SELECT {_COLUMNS} FROM courses WHERE institution_id = ? ORDER BY starts_on, course_id", (institution_id,))]

    def create(self, institution_id: str, new: CourseSetting) -> SavedCourse:
        course_id = uuid4().hex
        with self._database.transaction() as tx:
            if _lock_institution(tx, institution_id) == PERSONAL:
                raise CourseConflict("개인·소규모 팀 모드에는 교육 과정이 없어요.")
            _refuse_same_name(tx, institution_id, new.name, course_id)
            tx.insert("courses", course_id=course_id, institution_id=institution_id, name=new.name,
                      starts_on=new.starts_on, ends_on=new.ends_on, budget_limit_usd=new.budget_limit_usd)
            return _read(tx, institution_id, course_id)

    def change(self, institution_id: str, course_id: str, new: CourseSetting, *, version: str) -> SavedCourse:
        with self._database.transaction() as tx:
            _lock_institution(tx, institution_id)
            seen = _read(tx, institution_id, course_id)
            if seen.version != version:
                raise CourseConflict("그사이 과정 설정이 바뀌었어요. 다시 불러온 뒤 고쳐 주세요.")
            if new.budget_limit_usd is None and seen.budget_limit_usd is not None:
                raise CourseConflict("이미 정한 과정 예산은 비울 수 없어요. 금액을 고쳐 주세요.")
            _refuse_same_name(tx, institution_id, new.name, course_id)
            tx.execute("UPDATE courses SET name = ?, starts_on = ?, ends_on = ?, budget_limit_usd = ? WHERE course_id = ?",
                       (new.name, new.starts_on, new.ends_on, new.budget_limit_usd, course_id))
            return _read(tx, institution_id, course_id)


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


def _refuse_same_name(tx: Transaction, institution_id: str, name: str, course_id: str) -> None:
    if tx.all("SELECT course_id FROM courses WHERE institution_id = ? AND name = ? AND course_id <> ?", (institution_id, name, course_id)):
        raise CourseConflict("같은 이름의 과정이 이미 있어요.")


def _read(tx: Transaction, institution_id: str, course_id: str) -> SavedCourse:
    row = tx.one(f"SELECT {_COLUMNS} FROM courses WHERE institution_id = ? AND course_id = ?", (institution_id, course_id))
    if row is None:
        raise CourseNotFound("course")
    return _saved(row)


def _saved(row: dict[str, Any]) -> SavedCourse:
    limit = money(row["budget_limit_usd"])
    plain = None if limit is None else format(limit.normalize(), "f")      # MySQL은 100.00000000, SQLite는 100으로 돌려준다
    values = [row["course_id"], row["name"], row["starts_on"], row["ends_on"], plain]
    version = hashlib.sha256(json.dumps(values, ensure_ascii=True).encode()).hexdigest()[:32]
    return SavedCourse(*values[:4], None if plain is None else Decimal(plain), version)
