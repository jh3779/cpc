"""#417 분석 결과의 근거 번호. 소스 수집·실행·기술·의존성 분석과 답 반영이 모두 이 함수를 쓴다.

번호는 순서가 아니라 근거의 내용으로 만든다. 그래서 모듈이 따로 만들어도 같은 근거는 번호가 같고, 일부만 다시
분석해도 이미 있는 번호가 바뀌지 않는다. 모양과 이유는 docs/02_technical-design/분석-결과-입출력-형식-20270101.md 2절.

근거에는 위치와 이름만 담는다. 코드 줄·환경변수의 값은 담지 않으며, 정한 칸이 아닌 것이 있으면 거절한다.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

COLUMNS = ("source_id", "path", "line_start", "line_end", "type", "key")
USER_ANSWER = "user_answer"
_TYPE = re.compile(r"[a-z]+(?:_[a-z]+)*")
_NOT_RELATIVE = re.compile(r"~|.:")          # 홈 폴더와 드라이브로 읽히는 앞 글자. 최종 결과 검사(`analysis_result`)도 거절한다
# 줄바꿈으로 이어 계산하므로 줄을 나누는 글자가 든 값은 다른 근거와 같은 번호가 될 수 있다. Cs는 UTF-8로 적을 수 없다.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


class EvidenceConflict(ValueError):
    """번호와 근거의 내용이 맞지 않는다. 합치기를 멈춰야 한다."""


def evidence_id(row: Mapping[str, Any]) -> str:
    """근거 한 줄의 번호. 없는 칸은 null과 같고, 모양이 틀린 근거는 ValueError다(오류에 값을 적지 않는다)."""
    _check(row)
    return "ev-" + _digest("\n".join("" if row.get(name) is None else str(row[name]) for name in COLUMNS))


def with_id(row: Mapping[str, Any]) -> dict[str, Any]:
    """번호를 붙인 새 근거. 없는 칸은 null로 적는다. 사용자의 답은 저장소의 자리가 없으므로 `type`과 `key`만 적는다."""
    names = ("type", "key") if row.get("type") == USER_ANSWER else COLUMNS
    return {"evidence_id": evidence_id(row), **{name: row.get(name) for name in names}}


def merge_evidence(*groups: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """모듈마다 만든 근거를 하나로 합친다. 같은 번호는 처음 것만 남기고, 번호와 내용이 어긋나면 EvidenceConflict다."""
    merged: dict[str, dict[str, Any]] = {}
    for row in (row for group in groups for row in group):
        number = row.get("evidence_id")
        full = with_id({name: value for name, value in row.items() if name != "evidence_id"})
        if number != full["evidence_id"] or merged.setdefault(number, full) != full:
            raise EvidenceConflict("근거 번호가 내용과 맞지 않는다")
    return list(merged.values())


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _check(row: Mapping[str, Any]) -> None:
    if set(row) - set(COLUMNS):
        raise ValueError("근거에 정하지 않은 칸이 있다")
    kind, key = row.get("type"), row.get("key")
    if not isinstance(kind, str) or not _TYPE.fullmatch(kind):
        raise ValueError("type은 영어 소문자와 밑줄로 적는다")
    if key is not None and not _plain(key):
        raise ValueError("key는 한 줄 글자이거나 null이다")
    if kind == USER_ANSWER:
        if key is None or any(row.get(name) is not None for name in ("source_id", "path", "line_start", "line_end")):
            raise ValueError("user_answer는 key에 질문 번호만 적는다")
        return
    if not _plain(row.get("source_id")):
        raise ValueError("source_id가 없거나 한 줄 글자가 아니다")
    path = row.get("path")
    if not _plain(path) or "\\" in path or _NOT_RELATIVE.match(path) or any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError("path는 저장소 맨 위에서 시작하는 상대 경로다")
    start, end = row.get("line_start"), row.get("line_end")
    if type(start) is not int or start < 1:
        raise ValueError("line_start는 1 이상의 정수다")
    if type(end) is not int or end < start:
        raise ValueError("line_end는 line_start 이상의 정수다")


def _plain(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and not any(unicodedata.category(c) in _REFUSED_CATEGORIES for c in value)
