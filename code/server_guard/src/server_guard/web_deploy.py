"""웹에서 실제 AWS에 배포하는 모드(`aws-start`, D-091 초안)의 승인 파일과 실행 원장.

소유자가 정한 상한(D-091: 소유자 개인 계정 시드니, 배포 시작 3회 + 재시도 2회 = 5회, t3.micro 1대, 1시간 안에 정리, 금액 $5)을
**저장소 밖 승인 파일**로 받아, 서버를 시작할 때(MFA를 묻기 전에) 확인한다. 승인 파일이 없거나 틀리면 서버를 시작하지 않는다.
원장(`web_deploy_ledger.jsonl`, 승인 파일과 같은 폴더)은 배포 승인마다 **세션을 만들기 전에** 시작 한 칸을 쓰고, 세션을 만들지 못한
시작만 되돌린다. 서버를 다시 켜도, 결과 폴더를 바꿔도 원장 하나를 보므로 상한을 넘지 못한다. 계정 번호는 원장에 쓰지 않는다.
금액 상한은 코드가 계산하지 못한다 — 서버 1대로 제한하고 1시간 안의 정리를 **시도**한다(서버가 켜져 있을 때 — D-091 ①과 2026-12-05(토) 보탬, 완료 보장 아님. 청구액은 사람이 확인한다 ⬜).
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ENV_DEPLOY_APPROVAL = "SERVER_GUARD_WEB_DEPLOY_APPROVAL_FILE"
DEFAULT_APPROVAL = Path("~/.config/server-guard/web_deploy_approval.json")
LEDGER_NAME = "web_deploy_ledger.jsonl"
DECISION = "D-091"
MAX_STARTS_CAP = 5
_ACCOUNT = re.compile(r"[0-9]{12}")


class DeployApprovalError(ValueError):
    """승인 파일이 없거나 틀렸다 — 서버를 시작하지 않는다. 메시지에 계정 번호를 싣지 않는다."""


class LedgerLimit(Exception):
    """승인한 시작 횟수를 다 썼다."""


class LedgerError(Exception):
    """원장을 읽거나 쓰지 못했다 — 몇 번 실행했는지 알 수 없으므로 시작하지 않는다."""


class DeployLedger:
    def __init__(self, path: Path, limit: int):
        self.path, self.limit = path, limit

    @classmethod
    def from_env(cls, env: Mapping[str, str], account: str | None) -> "DeployLedger":
        raw = env.get(ENV_DEPLOY_APPROVAL, "").strip()
        path = Path(raw).expanduser() if raw else DEFAULT_APPROVAL.expanduser()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise DeployApprovalError(f"웹 배포 승인 파일을 읽지 못했다({ENV_DEPLOY_APPROVAL} 또는 {DEFAULT_APPROVAL}) — "
                                      f"소유자 승인({DECISION}) 없이 실제 AWS에 배포하지 않는다") from None
        if not isinstance(data, dict) or data.get("decision") != DECISION:
            raise DeployApprovalError(f"웹 배포 승인 파일의 결정 번호가 {DECISION}가 아니다")
        if not isinstance(account, str) or not _ACCOUNT.fullmatch(account) or data.get("account") != account:
            raise DeployApprovalError("웹 배포 승인 파일의 계정이 설정 계정(SERVER_GUARD_ACCOUNT_ID)과 다르다")
        if not isinstance(data.get("approved_by"), str) or not data["approved_by"].strip():
            raise DeployApprovalError("웹 배포 승인 파일에 승인한 사람이 없다")
        limit = data.get("max_starts")
        if type(limit) is not int or not 1 <= limit <= MAX_STARTS_CAP:
            raise DeployApprovalError(f"웹 배포 승인 파일의 max_starts는 1~{MAX_STARTS_CAP}의 정수여야 한다")
        return cls(path.parent / LEDGER_NAME, limit)

    def _events(self, fh: Any) -> list[dict[str, Any]]:
        fh.seek(0)
        return [json.loads(line) for line in fh.read().splitlines() if line.strip()]

    def _append(self, fh: Any, event: str, plan_id: str, **info: Any) -> None:
        fh.seek(0, os.SEEK_END)
        fh.write(json.dumps({"event": event, "plan": plan_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **info},
                            ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())

    def _locked(self, fn: Any) -> Any:
        import fcntl
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a+", encoding="utf-8") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                return fn(fh)
        except (LedgerLimit, LedgerError):
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise LedgerError(type(exc).__name__) from None

    def used(self) -> int:
        def count(fh: Any) -> int:
            events = [e["event"] for e in self._events(fh)]
            return events.count("start") - events.count("released")
        return self._locked(count)

    def reserve(self, plan_id: str) -> int:
        """세션을 만들기 **전에** 한 칸을 쓴다. 다 썼으면 `LedgerLimit`. 돌려주는 값 = 이번이 몇 번째인지."""
        def take(fh: Any) -> int:
            events = [e["event"] for e in self._events(fh)]
            used = events.count("start") - events.count("released")
            if used >= self.limit:
                raise LedgerLimit(f"웹 배포 실행 상한({self.limit}회)에 닿았다 — 더 하려면 새 승인이 필요하다")
            self._append(fh, "start", plan_id)
            return used + 1
        return self._locked(take)

    def release(self, plan_id: str, why: str) -> None:
        """세션을 만들지 못해 AWS를 부르지 않은 시작만 되돌린다."""
        self._locked(lambda fh: self._append(fh, "released", plan_id, why=why))

    def note_teardown_once(self, plan_id: str, attempt: str, outcome: str, left: int) -> None:
        def record(fh: Any) -> None:
            for row in self._events(fh):
                if row.get("event") == "teardown" and row.get("attempt") == attempt:
                    if (row.get("plan"), row.get("outcome"), row.get("left")) != (plan_id, outcome, left):
                        raise LedgerError("conflicting teardown")
                    return
            self._append(fh, "teardown", plan_id, attempt=attempt, outcome=outcome, left=left)
        self._locked(record)

    def note(self, event: str, plan_id: str, **info: Any) -> None:
        """배포 결과·되돌리기 결과(호출 수 대신 결과와 만든 자원 수만 — ID·계정 번호는 쓰지 않는다)."""
        self._locked(lambda fh: self._append(fh, event, plan_id, **info))
