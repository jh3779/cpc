"""서비스 제공자가 서버에서 실행하는 명령. 입금을 확인한 뒤 과정의 인원 상한과 기관이 동시에 운영하는 과정 수를 올린다(이슈 #603, D-154).

    python -m server_guard.course_caps members --institution <기관 번호> --course <과정 번호> --cap <30, 40, 50 …>
    python -m server_guard.course_caps courses --institution <기관 번호> --cap <1 이상>

`SERVER_GUARD_DB`와 `SERVER_GUARD_WEB_STATE_DIR`(감사 기록 폴더)가 필요하다. 가입과 같은 기관 행을 잠그고 바꾼다.
- 과정의 상한은 30명에서 10명씩이다. 정원(`student_cap`)이 새 상한보다 크면 함께 낮춘다. 이미 가입한 교육생은 그대로다.
- 과정 수를 세어 막는 일은 과정을 만들고 고치는 쪽(`course_settings`)이 한다. 여기서는 칸만 바꾼다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audit import FileAuditLog
from .db import ENV_DB, Database, Transaction
from .org_audit import AUDIT_FILE, OrgAudit, ResultUnknown
from .org_members import ENV_STATE_DIR, MEMBER_CAP, Refused

CAP_STEP = 10
_SERVICE = "service"
_UNKNOWN = "저장됐는지 확인하지 못했어요. DB 연결을 확인한 뒤 같은 명령을 다시 실행해 주세요."


def _institution(tx: Transaction, institution_id: str) -> dict[str, Any]:
    row = tx.one("SELECT institution_id, name, course_cap FROM institutions WHERE institution_id = ?" + tx.for_update,
                 (institution_id,))
    if row is None or row["institution_id"] != institution_id:
        raise Refused("그 기관을 찾을 수 없어요.")
    return row


def _course(tx: Transaction, institution_id: str, course_id: str) -> dict[str, Any]:
    row = tx.one("SELECT course_id, name, member_cap, student_cap FROM courses WHERE institution_id = ? AND course_id = ?",
                 (institution_id, course_id))
    if row is None or row["course_id"] != course_id:
        raise Refused("그 기관에서 과정을 찾을 수 없어요.")
    return row


def read(database: Database, institution_id: str, course_id: str | None) -> dict[str, Any]:
    """확인받을 때 보여 줄 지금 값."""
    with database.transaction() as tx:
        institution = _institution(tx, institution_id)
        return institution if course_id is None else _course(tx, institution_id, course_id)


def set_member_cap(database: Database, audit: FileAuditLog, institution_id: str, course_id: str, cap: int) -> None:
    if cap < MEMBER_CAP or (cap - MEMBER_CAP) % CAP_STEP:
        raise Refused(f"과정의 인원 상한은 {MEMBER_CAP}명에서 {CAP_STEP}명씩이에요.")

    def work(tx: Transaction, _number: str) -> tuple[int, dict[str, Any] | None]:
        _institution(tx, institution_id)
        course = _course(tx, institution_id, course_id)
        if course["member_cap"] == cap:
            return cap, None
        seats = course["student_cap"]
        lowered = seats is not None and seats > cap
        tx.execute("UPDATE courses SET member_cap = ?, student_cap = ? WHERE course_id = ?",
                   (cap, cap if lowered else seats, course_id))
        return course["member_cap"], {"actor_id": _SERVICE, "institution_id": institution_id, "course_id": course_id,
                     "member_cap_before": course["member_cap"], "member_cap_after": cap,
                     **({"student_cap_before": seats, "student_cap_after": cap} if lowered else {})}

    def saved(before: int) -> bool | None:      # 고치기 전 값이면 저장되지 않았다. 아니면 누가 바꿨는지 모른다
        return False if read(database, institution_id, course_id)["member_cap"] == before else None

    OrgAudit(database, audit).change("member_cap_changed", work, saved, unknown=_UNKNOWN)


def set_course_cap(database: Database, audit: FileAuditLog, institution_id: str, cap: int) -> None:
    if cap < 1:
        raise Refused("동시에 운영하는 과정 수는 1 이상이에요.")

    def work(tx: Transaction, _number: str) -> tuple[int, dict[str, Any] | None]:
        before = _institution(tx, institution_id)["course_cap"]
        if before == cap:
            return cap, None
        tx.execute("UPDATE institutions SET course_cap = ? WHERE institution_id = ?", (cap, institution_id))
        return before, {"actor_id": _SERVICE, "institution_id": institution_id, "course_cap_before": before, "course_cap_after": cap}

    def saved(before: int) -> bool | None:
        return False if read(database, institution_id, None)["course_cap"] == before else None

    OrgAudit(database, audit).change("course_cap_changed", work, saved, unknown=_UNKNOWN)


def main(argv=None, env=None, *, ask=input) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.course_caps")
    commands = parser.add_subparsers(dest="command", required=True)
    members = commands.add_parser("members", help="과정의 인원 상한을 바꾼다")
    members.add_argument("--course", required=True, help="과정 번호")
    courses = commands.add_parser("courses", help="기관이 동시에 운영하는 과정 수를 바꾼다")
    for command in (members, courses):
        command.add_argument("--institution", required=True, help="기관 번호")
        command.add_argument("--cap", type=int, required=True)
    args = parser.parse_args(argv)
    url, state = env.get(ENV_DB, "").strip(), env.get(ENV_STATE_DIR, "").strip()
    if not url or not state:
        print(f"{ENV_DB}와 {ENV_STATE_DIR}를 설정한다", file=sys.stderr)
        return 2
    course_id = args.course if args.command == "members" else None
    try:
        database = Database(url)
        now = read(database, args.institution, course_id)
        what = (f"과정 「{now['name']}」의 인원 상한을 {now['member_cap']}명에서 {args.cap}명으로" if course_id else
                f"기관 「{now['name'] or '이름 없음'}」의 동시 과정 수를 {now['course_cap']}개에서 {args.cap}개로")
        if ask(f"{what} 바꿀까요? [y/N] ").strip().lower() != "y":
            print("바꾸지 않았어요.", file=sys.stderr)
            return 1
        Path(state).mkdir(mode=0o700, parents=True, exist_ok=True)
        audit = FileAuditLog(Path(state) / AUDIT_FILE, lambda: datetime.now(timezone.utc))
        if course_id:
            set_member_cap(database, audit, args.institution, course_id, args.cap)
        else:
            set_course_cap(database, audit, args.institution, args.cap)
    except (Refused, ResultUnknown) as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:                                       # noqa: BLE001 — DB 오류 문구에는 접속 정보가 들어 있을 수 있다
        print(f"바꾸지 못했어요({type(error).__name__}).", file=sys.stderr)
        return 1
    print(json.dumps({"institution_id": args.institution, "course_id": course_id, "cap": args.cap}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
