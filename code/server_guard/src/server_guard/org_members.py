"""기관 회원을 공용 DB에서 읽고, 기관의 첫 담당 기관 회원을 등록한다(3.1·3.3, D-122 ①, 이슈 #603).

- 역할은 `members.role`의 `institution_manager`(담당 기관)와 `student`(교육생)만 안다. 옛 `org_access`에서 옮긴 `admin`·`member`는
  어느 쪽으로도 읽지 않는다. 팀장은 `teams.admin_enrollment_id`(D-144 ③), 승인자는 `enrollments.team_role`의 `approver`다.
- 바꾸는 일은 기관 행을 먼저 잠근 한 트랜잭션에서 한다. 확정하기 직전에 감사 기록을 남기고, 남기지 못하면 저장하지 않는다.
  변경 한 번은 한 줄이다. 기록한 뒤 오류가 나면 DB를 다시 읽어, 저장됐으면 성공으로 보고 아니면 `cancelled`, 읽지 못하면
  `result_unknown`을 잇는다. 그 사이 프로세스가 죽거나 이 기록도 남기지 못해 어긋나면 DB를 기준으로 본다.
- 첫 담당자 등록(서비스 제공자가 서버에서 실행). 활성 담당자가 없는 기관에만 된다:

      python -m server_guard.org_members register --github-id <숫자> (--name <새 기관 이름> | --institution <기관 번호>)

  `SERVER_GUARD_DB`(표를 만든 공용 DB)와 `SERVER_GUARD_WEB_STATE_DIR`(감사 기록 폴더)가 필요하다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .audit import FileAuditLog
from .db import ENV_DB, Database, Duplicate
from .discord_delivery_shared import timestamp

MANAGER, STUDENT, APPROVER = "institution_manager", "student", "approver"
ACTIVE = "active"
PERSONAL, ACADEMY = "personal", "academy"            # `institutions.mode` (ERD의 값)
MEMBER_CAP = 30                                      # 기관마다. 활성 교육생만 센다(D-119 ①)
AUDIT_FILE = "org_audit.jsonl"
ENV_STATE_DIR = "SERVER_GUARD_WEB_STATE_DIR"
_SERVICE = "service"                                 # 서버 명령을 실행한 서비스 제공자
_NAME_MAX = 191
_ATTEMPTS = 5
_MYSQL_DEADLOCK = 1213                               # MySQL이 한쪽을 골라 전부 되돌렸다
_GITHUB_USER = "https://api.github.com/user/"


class Refused(Exception):
    """바꿀 수 없는 요청이다. 저장한 것은 없다. 문장은 그대로 보여 줘도 된다."""


class ResultUnknown(Exception):
    """저장됐는지 확인하지 못했다. 문장은 그대로 보여 줘도 된다."""


class SharedMembers:
    def __init__(self, database: Database, audit: FileAuditLog | None = None) -> None:
        self._database, self._audit = database, audit

    # ---- 읽기 ----
    def manages(self, github_id: int, institution_id: str) -> bool:
        """이 사람이 지금 이 기관의 담당 기관 회원인가. 읽지 못하면 예외를 낸다(`org_registration_api`의 약속)."""
        with self._database.transaction() as tx:
            row = tx.one("SELECT institution_id, role, status FROM members WHERE institution_id = ? AND github_id = ?",
                         (institution_id, github_id))
        # MySQL은 끝의 빈칸을 무시하고 찾으므로 글자를 다시 대조한다
        return row is not None and (row["institution_id"], row["role"], row["status"]) == (institution_id, MANAGER, ACTIVE)

    def memberships(self, github_id: int) -> list[dict]:
        with self._database.transaction() as tx:
            rows = tx.all("SELECT m.member_id, m.role, m.institution_id, i.name FROM members m "
                          "JOIN institutions i ON i.institution_id = m.institution_id "
                          "WHERE m.github_id = ? AND m.status = ? ORDER BY m.institution_id", (github_id, ACTIVE))
            return [{"institution_id": row["institution_id"], "institution_name": row["name"], "member_id": row["member_id"],
                     "role": row["role"], "team": _team(tx, row) if row["role"] == STUDENT else None}
                    for row in rows if row["role"] in (MANAGER, STUDENT)]

    def institution_name(self, institution_id: str) -> str | None:
        """명령이 확인받을 때 보여 줄 이름. 기관이 없으면 거부한다. 옛 DB에서 옮긴 기관은 이름이 없을 수 있다."""
        with self._database.transaction() as tx:
            row = tx.one("SELECT institution_id, name FROM institutions WHERE institution_id = ?", (institution_id,))
        if row is None or row["institution_id"] != institution_id:
            raise Refused("그 기관을 찾을 수 없어요.")
        return row["name"]

    # ---- 첫 담당자 ----
    def register_manager(self, github_id: int, login: str, *, institution_id: str | None = None,
                         name: str | None = None) -> tuple[str, str]:
        """활성 담당자가 없는 기관에 담당자 한 명을 등록한다. `name`을 주면 기관도 함께 만든다. (기관 번호, 회원 번호)."""
        if (institution_id is None) == (name is None):
            raise Refused("새 기관 이름과 기존 기관 번호 가운데 하나만 주세요.")
        if name is not None:
            name = _clean_name(name)

        def change(tx):
            org = _create_institution(tx, name) if name is not None else _lock_institution(tx, institution_id)
            if tx.all("SELECT member_id FROM members WHERE institution_id = ? AND role = ? AND status = ?" + tx.for_update,
                      (org, MANAGER, ACTIVE)):
                raise Refused("이미 담당자가 있는 기관이에요.")
            member = _save_manager(tx, org, github_id, login)
            return (org, member), {"institution_id": org, "member_id": member, "institution_created": name is not None}

        return self._change("manager_registered", change, self._is_active_manager)

    def _is_active_manager(self, details: dict) -> bool:
        with self._database.transaction() as tx:
            # 끊긴 연결의 저장이 아직 끝나지 않았으면 기관 행에서 기다린다
            tx.one("SELECT institution_id FROM institutions WHERE institution_id = ?" + tx.for_update, (details["institution_id"],))
            row = tx.one("SELECT role, status FROM members WHERE member_id = ?" + tx.for_update, (details["member_id"],))
        return row is not None and (row["role"], row["status"]) == (MANAGER, ACTIVE)

    def _change(self, code: str, fn, saved):
        """`fn(tx)`는 (돌려줄 값, 감사 기록 내용)이고 `saved(내용)`은 그 변경이 DB에 있는지다. 겹치거나 교착하면 처음부터 다시 한다."""
        if self._audit is None:
            raise RuntimeError("감사 기록 없이는 바꾸지 않는다")
        for attempt in range(_ATTEMPTS):
            details = None
            try:
                with self._database.transaction() as tx:
                    result, details = fn(tx)
                    self._record(code, details)
                return result
            except BaseException as error:
                if details is not None and self._settle(code, details, saved, error) and isinstance(error, Exception):
                    return result
                retry = isinstance(error, Duplicate) or getattr(error, "args", ())[:1] == (_MYSQL_DEADLOCK,)
                if not retry or attempt == _ATTEMPTS - 1:
                    raise

    def _settle(self, code: str, details: dict, saved, error: BaseException) -> bool:
        """오류가 난 변경이 실제로 저장됐는지 DB에서 읽고, 저장되지 않았거나 모르면 앞 기록에 이어 남긴다."""
        try:
            done = saved(details)
        except Exception:                                            # noqa: BLE001 — 읽지 못한 것도 결과다
            done = None
        if done:
            return True
        try:
            self._record("result_unknown" if done is None else "cancelled", {**details, "of_code": code})
        except Exception:                                            # noqa: BLE001 — 원래 오류를 알린다
            pass
        if done is None:
            raise ResultUnknown("저장됐는지 확인하지 못했어요. DB 연결을 확인한 뒤 같은 명령을 다시 실행해 주세요. "
                                "이미 저장됐다면 이미 있다고 알려 드려요.") from error
        return False

    def _record(self, code: str, details: dict) -> None:
        self._audit.append("org_changed", actor="human", code=code, details={"actor_id": _SERVICE, **details})


def _team(tx, member) -> dict | None:
    row = tx.one("SELECT e.enrollment_id, e.team_role, t.team_id, t.name, t.course_id, t.admin_enrollment_id, t.institution_id "
                 "FROM enrollments e JOIN teams t ON t.team_id = e.team_id WHERE e.active_member_id = ?", (member["member_id"],))
    if row is None or row["institution_id"] != member["institution_id"]:
        return None
    return {"team_id": row["team_id"], "name": row["name"], "course_id": row["course_id"],
            "is_admin": row["admin_enrollment_id"] == row["enrollment_id"], "is_approver": row["team_role"] == APPROVER}


def _clean_name(name: str) -> str:
    name = unicodedata.normalize("NFC", name).strip()
    # 줄바꿈·터미널 제어·글자 방향 바꿈 문자는 확인 문장과 화면을 속일 수 있다
    if any(unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") for c in name):
        raise Refused("기관 이름에는 줄바꿈이나 제어 문자를 쓸 수 없어요.")
    if not 0 < len(name) <= _NAME_MAX:
        raise Refused(f"기관 이름은 1자에서 {_NAME_MAX}자까지예요.")
    return name


def _create_institution(tx, name: str) -> str:
    # 번호를 이름에서 만든다. 같은 이름을 동시에 만들어도 기본 키가 하나만 받는다
    institution_id = "inst_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]
    try:
        tx.insert("institutions", institution_id=institution_id, name=name, mode=ACADEMY, member_cap=MEMBER_CAP,
                  created_at=timestamp(datetime.now(timezone.utc)))
    except Duplicate:
        raise Refused(f"같은 이름의 기관이 이미 있어요. 담당자가 없다면 --institution {institution_id}로 등록해 주세요.") from None
    return institution_id


def _lock_institution(tx, institution_id: str) -> str:
    row = tx.one("SELECT institution_id, mode FROM institutions WHERE institution_id = ?" + tx.for_update, (institution_id,))
    if row is None or row["institution_id"] != institution_id:
        raise Refused("그 기관을 찾을 수 없어요.")
    if row["mode"] == PERSONAL:
        raise Refused("개인·소규모 팀에는 담당 기관을 등록하지 않아요.")
    return institution_id


def _save_manager(tx, institution_id: str, github_id: int, login: str) -> str:
    now = timestamp(datetime.now(timezone.utc))
    if tx.one("SELECT github_id FROM users WHERE github_id = ?", (github_id,)) is None:
        tx.insert("users", github_id=github_id, login=login, revoke_epoch=0, link_version=0)
    else:
        tx.execute("UPDATE users SET login = ? WHERE github_id = ?", (login, github_id))
    old = tx.one("SELECT member_id, status FROM members WHERE institution_id = ? AND github_id = ?" + tx.for_update,
                 (institution_id, github_id))
    if old is None:
        member_id = "mem_" + secrets.token_hex(12)
        tx.insert("members", member_id=member_id, institution_id=institution_id, github_id=github_id, role=MANAGER,
                  status=ACTIVE, joined_at=now, membership_version=1)
        return member_id
    if old["status"] == ACTIVE:                                      # 담당 기관과 팀원을 겸하지 않는다(D-124 ②)
        raise Refused("이미 이 기관의 회원이에요. 회원을 제거한 뒤 등록해 주세요.")
    if tx.all("SELECT t.team_id FROM teams t JOIN enrollments e ON e.enrollment_id = t.admin_enrollment_id "
              "WHERE e.member_id = ?" + tx.for_update, (old["member_id"],)):
        raise Refused("이 사람이 아직 팀장으로 적혀 있어요. 그 팀의 팀장을 바꾼 뒤 등록해 주세요.")
    tx.execute("UPDATE enrollments SET active_member_id = NULL WHERE active_member_id = ?", (old["member_id"],))
    tx.execute("UPDATE members SET role = ?, status = ?, joined_at = ?, membership_version = membership_version + 1 "
               "WHERE member_id = ?", (MANAGER, ACTIVE, now, old["member_id"]))
    return old["member_id"]


def from_env(env) -> SharedMembers | None:
    """웹 서버용 읽기 전용 저장소. 공용 DB가 없으면 None."""
    url = env.get(ENV_DB, "").strip()
    return SharedMembers(Database(url)) if url else None


def github_login(github_id: int) -> str:
    """GitHub 숫자 ID의 지금 계정 이름(공개 정보). 등록 전에 사람이 확인하는 데만 쓴다."""
    request = urllib.request.Request(f"{_GITHUB_USER}{github_id}", headers={"Accept": "application/vnd.github+json",
                                                                            "User-Agent": "server-guard"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 — 고정된 https 주소만 부른다
            data = json.load(response)
    except (urllib.error.URLError, OSError, ValueError):
        raise Refused("GitHub에서 그 번호의 계정을 확인하지 못했어요. 번호와 네트워크를 확인해 주세요.") from None
    if not isinstance(data, dict) or data.get("id") != github_id or not isinstance(data.get("login"), str):
        raise Refused("GitHub에서 그 번호의 계정을 확인하지 못했어요. 번호와 네트워크를 확인해 주세요.")
    return data["login"]


def main(argv=None, env=None, *, lookup=github_login, ask=input) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.org_members")
    register = parser.add_subparsers(dest="command", required=True).add_parser("register", help="기관의 첫 담당자를 등록한다")
    register.add_argument("--github-id", type=int, required=True, help="GitHub 숫자 사용자 ID")
    target = register.add_mutually_exclusive_group(required=True)
    target.add_argument("--name", help="새로 만들 기관 이름")
    target.add_argument("--institution", help="이미 있는 기관 번호")
    args = parser.parse_args(argv)
    url, state = env.get(ENV_DB, "").strip(), env.get(ENV_STATE_DIR, "").strip()
    if not url or not state:
        print(f"{ENV_DB}와 {ENV_STATE_DIR}를 설정한다", file=sys.stderr)
        return 2
    try:
        if args.github_id <= 0:
            raise Refused("GitHub 숫자 ID는 1 이상이에요.")
        database = Database(url)
        if args.name is not None:
            where = f"새 기관 「{_clean_name(args.name)}」"
        else:
            name = SharedMembers(database).institution_name(args.institution)
            where = f"기관 「{name or '이름 없음'}」({args.institution})"
        login = lookup(args.github_id)
        if ask(f"@{login} (GitHub {args.github_id})를 {where}의 첫 담당자로 등록할까요? [y/N] ").strip().lower() != "y":
            print("등록하지 않았어요.", file=sys.stderr)
            return 1
        Path(state).mkdir(mode=0o700, parents=True, exist_ok=True)
        audit = FileAuditLog(Path(state) / AUDIT_FILE, lambda: datetime.now(timezone.utc))
        org, member = SharedMembers(database, audit).register_manager(
            args.github_id, login, institution_id=args.institution, name=args.name)
    except (Refused, ResultUnknown) as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:                                       # noqa: BLE001 — DB 오류 문구에는 접속 정보가 들어 있을 수 있다
        print(f"등록하지 못했어요({type(error).__name__}).", file=sys.stderr)
        return 1
    print(json.dumps({"institution_id": org, "member_id": member}, ensure_ascii=False))
    print("로그인 조건이 바뀌기 전까지는 이 계정을 SERVER_GUARD_ALLOWED_GITHUB_IDS에도 넣어야 로그인할 수 있어요.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
