"""A2A 복원 시험의 마지막 정리 — `a2a-sdk` 없이도 가져올 수 있는 작은 모듈(CI가 시험한다).

정리 대상은 **이번 실행이 기록한 작업 ID(`cleanup-request-id` 태그)와 일치하는 볼륨**뿐이다. `purpose=restore-check` 태그만 보고 지우면 다른 실행(같은 시각에 도는 `l2_demo` 등)이 만든
시험 볼륨까지 지운다(자동 리뷰 #50). 이번 실행의 것이 아닌 restore-check 볼륨은 지우지 않고 ID만 알린다."""
from __future__ import annotations

import time
from typing import Any, Callable, Collection

DENIED_CODES = ("UnauthorizedOperation", "AccessDenied", "AccessDeniedException")


def error_code(exc: Exception) -> str:
    return getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)


def _tags(v: dict) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in v.get("Tags", [])}


def sweep(ec2: Any, *, request_ids: Collection[str], max_wait: float = 120.0, sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], float] = time.monotonic, log: Callable[[str], None] = lambda s: None) -> dict:
    """`request_ids`(이번 실행의 작업 ID)가 `cleanup-request-id` 태그인 `purpose=restore-check` 볼륨을 지우고, 그런 볼륨이 0개가 될 때까지 기다린다(deleting이 사라질 때까지).
    **`request_ids`는 필수다**(기본값 없음 — 호출자가 "전부 지우기"를 실수로 쓰지 못하게). 비어 있으면 아무것도 지우지 않는다.
    다른 태그의 볼륨, 이번 실행의 작업 ID가 아닌 restore-check 볼륨은 건드리지 않고 `foreign_restore_check_ids`·`other_ids`로 보고만 한다. 삭제 거부가 나오면 멈추고 코드를 돌려준다."""
    owned = set(request_ids)
    deleted: list[str] = []
    denied: str | None = None
    deadline = clock() + max_wait

    def result(mine: list[dict], allv: list[dict]) -> dict:
        ids = {v["VolumeId"] for v in mine}
        foreign = sorted(v["VolumeId"] for v in allv if _tags(v).get("purpose") == "restore-check" and v["VolumeId"] not in ids)
        return {"remaining": len(mine), "remaining_ids": sorted(ids), "deleted": sorted(set(deleted)), "denied": denied,
                "account_total": len(allv), "other_ids": sorted(v["VolumeId"] for v in allv if v["VolumeId"] not in ids),
                "foreign_restore_check_ids": foreign}

    while True:
        allv = ec2.describe_volumes()["Volumes"]
        mine = [v for v in allv if _tags(v).get("purpose") == "restore-check" and _tags(v).get("cleanup-request-id") in owned]
        if not mine:
            return result(mine, allv)
        for v in mine:
            if v["State"] not in ("available", "error"):
                continue                                  # creating/deleting 은 기다린다
            try:
                ec2.delete_volume(VolumeId=v["VolumeId"])
                deleted.append(v["VolumeId"])
                log(f"sweep: delete {v['VolumeId']} ({v['State']})")
            except Exception as e:  # noqa: BLE001
                code = error_code(e)
                if code in DENIED_CODES:
                    denied = code
                    return result(mine, allv)
                if code not in ("InvalidVolume.NotFound", "IncorrectState", "VolumeInUse"):
                    raise
        if clock() > deadline:
            return result(mine, allv)
        sleep(3.0)
