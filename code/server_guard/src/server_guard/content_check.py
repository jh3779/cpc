"""`content` 복원 검증기(S4, D-100 ④ · 복원-검사-2단계-설계 3절) — 스냅샷을 **격리 복원**해 읽기 전용 임시 서버가 계산한 목록을 기준 목록과 대조한다.

이 모듈은 클라우드를 직접 부르지 않는다. 호출은 `IsolatedRestorePort`가 하고(모의: `content_check_mock.py`, 실제 어댑터는 S5 — **소유자 승인·비용 확인 뒤**, DEC-006),
이 모듈은 순서와 안전 조건을 지킨다.

**무엇을 말하는가** (소유자 결정 ①)
- 기준 목록(`reference`)이 있고 같으면 `content`. 기준은 **백업 때 원본에서 계산한 값**이어야 한다(설계 3-1의 A) — 스냅샷을 복원해 계산한 값을 기준으로 쓰지 않는다.
- 기준 목록이 없으면 `filesystem_readable`(스냅샷이 파일 시스템으로 읽힌다)까지만 말한다. **원본과 같다는 뜻이 아니며** `content`로 부르지 않는다 — 기본 요구 깊이(`content`)에는 못 미쳐 삭제는 그대로 보류된다.

- 기준도 비어 있고 복원도 비어 대조가 성공한 경우는 `content`가 아니라 `no_files`로 실패한다(비어 있지 않은 기준과 빈 복원은 `manifest_mismatch:files`).

**안전 조건** (D-100 ④)
1. 임시 자원을 만들기 **전에** 의도를 남기고(`DurableIntentLog`면 디스크 반영), 저장하지 못하면 아무것도 만들지 않는다(`intent_unavailable`).
2. 과금 호출(볼륨 복원 `CreateVolume`·임시 서버 `RunInstances`)마다 영속 예약을 **먼저** 남긴다. 검사 1회 2호출(볼륨 1·서버 1), 하루(UTC)·계정·리전당 `CHECKS_PER_DAY`회 — 상한에 닿으면
   성공으로 읽히지 않는 `BUDGET_EXHAUSTED`(게이트는 보류로 읽는다). 같은 검사의 재시도도 상한을 이어 쓴다. 결과를 원장에 저장하지 못하면 `ledger_record_failed`로 멈춘다.
3. 결과는 서버가 **15분(`CHECK_MINUTES`)** 안에 돌려줘야 한다. 못 받거나 읽지 못하면(결과 불명) 성공이 아니다.
4. 독립 생성 이력과 목록을 대조하고 해당 검사만 정리한 뒤 자원별 종료와 잔여 목록을 확인한다. 남았거나 확인하지 못하면 성공이 아니고 의도를 열어 둔다(`temp_resources_left`·`temp_resources_unverified`).
5. 중단(프로세스 종료) 뒤에는 `recover_content_checks`가 열린 의도의 생성 이력과 태그를 대조해 정리를 **이어 간다. 새로 만들지 않는다.** 열린 의도가 있는 검사를 다시 부르면
   정리만 하고 `previous_check_unfinished`로 끝낸다. 의도 종료 저장이 실패하면 성공을 반환하지 않는다.

임시 자원의 격리(인바운드 규칙 없는 보안 그룹·공인 IP 없음)와 읽기 전용 마운트는 포트 구현의 몫이다 — 이 모듈은 태그로 요구만 남긴다(`isolated`). 결과 전달은 서버가 자기 태그에
`files=<n>;bytes=<n>;checksum=<sha256 hex>` 한 줄을 남기는 방식(소유자 결정 ③, 태그 길이 한계 ⚠️ — 이 값은 약 100자)이다.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .executor import IntentLogUnreadable
from .manifest import compare_manifest
from .model import RestoreCheck
from .port import CloudError
from .restore_budget import FileBudgetLedger, InMemoryBudgetLedger, RestoreCheckBudget

BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
CHECK_MINUTES = 15                       # 검사 1회 제한 시간(권고 ④)
POLL_SECONDS = 15.0
CHECKS_PER_DAY = 5                       # 🟡 하루 검사 수 — 권고는 「작게」뿐이라 숫자는 이 구현의 가정이다(소유자가 바꾼다). 호출 수로는 2배
CALLS_PER_CHECK = 2                      # 볼륨 복원 1 + 서버 실행 1: 같은 검사의 재시도도 새 호출이라 상한에 닿으면 새 스냅샷으로만 다시 검사한다
APIS = ("CreateVolume", "RunInstances")
ACTION = "content_check"


class _ContentLimits:
    PER_CHECK = CALLS_PER_CHECK
    PER_DAY = CALLS_PER_CHECK * CHECKS_PER_DAY
    ALLOWED_APIS = APIS


class InMemoryContentLedger(_ContentLimits, InMemoryBudgetLedger):
    """시험·모의용(프로세스가 끝나면 사라진다)."""


class FileContentLedger(_ContentLimits, FileBudgetLedger):
    """파일 원장(`fsync`·잠금) — 블록 검사 원장과 같은 방식이고 상한만 임시 자원 호출용이다."""


class IsolatedRestorePort(Protocol):
    def restore_volume(self, snapshot_id: str, tags: dict[str, str]) -> str: ...
    def launch_checker(self, volume_id: str, tags: dict[str, str]) -> str:
        """볼륨을 **읽기 전용**으로 붙인 임시 서버를 인바운드 없이·공인 IP 없이 띄운다."""
        ...
    def read_result(self, checker_id: str) -> str | None:
        """서버가 남긴 결과 한 줄. 아직 없으면 None."""
        ...
    def list_temps(self, request_id: str) -> list[tuple[str, str]]:
        """`cleanup-request-id` 태그가 `request_id`인 임시 자원 (종류, ID) — 태그로만 찾는다."""
        ...
    def created_temps(self, request_id: str) -> frozenset[tuple[str, str]] | None:
        """독립된 생성 이력. 응답 유실 등으로 전체 생성 내역을 알 수 없으면 None."""
        ...
    def nothing_created(self, request_id: str) -> bool:
        """보낸 생성 요청이 있고 **모두 거절된 것이 확인됐을 때만** True. 이력이 비었다는 것만으로는 False."""
        ...
    def confirmed_absent(self, kind: str, resource_id: str) -> bool:
        """목록과 독립적으로 해당 자원의 종료가 확인된 경우만 True."""
        ...
    def delete_temp(self, kind: str, resource_id: str) -> None: ...


@dataclass(frozen=True)
class ContentCheckResult:
    check: RestoreCheck
    temps_left: tuple[tuple[str, str], ...] = ()
    request_id: str = ""


class ResultError(ValueError):
    """임시 서버가 계산하지 못했다고 직접 알린 결과(`error:<code>`)."""


_RESULT = re.compile(r"files=([0-9]+);bytes=([0-9]+);checksum=([0-9a-f]{64})")          # ASCII 숫자만(`\d`는 전각·아랍 숫자도 통과), `fullmatch`로 끝 줄바꿈도 거부


def parse_result(raw: str) -> dict[str, int | str]:
    """서버가 남긴 한 줄을 목록으로 읽는다. 모양이 조금이라도 다르면 `ValueError`(성공으로 읽지 않는다)."""
    if isinstance(raw, str) and raw.startswith("error:") and re.fullmatch(r"error:[a-z0-9_]{1,40}", raw):
        raise ResultError(raw[len("error:"):])
    m = _RESULT.fullmatch(raw) if isinstance(raw, str) else None
    if m is None:
        raise ValueError("malformed")
    return {"files": int(m.group(1)), "bytes": int(m.group(2)), "checksum": m.group(3)}


def _request_id(check_id: str) -> str:
    return f"content-{check_id}"


def _fail(reason: str, level: str = "filesystem_readable") -> RestoreCheck:
    return RestoreCheck("FAILED", level, reason)


def _teardown(port: IsolatedRestorePort, request_id: str, require_evidence: bool, observed, before_create) -> tuple[tuple[tuple[str, str], ...], bool]:
    """목록과 생성 근거가 모두 맞는 임시 자원만 처리한다. 빈 목록만으로 의도를 닫지 않는다."""
    try:
        created = port.created_temps(request_id)
        if (type(created) is not frozenset or (before_create and created)
                or (require_evidence and not created and not before_create and port.nothing_created(request_id) is not True) or not observed <= created
                or any(k not in ("instance", "volume") or type(rid) is not str or not rid.strip() for k, rid in created)):
            return (), True
        visible = set(port.list_temps(request_id))
        if visible - created:
            return (), True
        for kind, rid in sorted(created):  # instance 종료 확인이 volume 삭제보다 먼저다.
            if (kind, rid) in visible:
                try:
                    port.delete_temp(kind, rid)
                except CloudError:
                    pass
            if port.confirmed_absent(kind, rid) is not True:
                left = tuple(port.list_temps(request_id))
                return left, not left
        return tuple(port.list_temps(request_id)), False
    except (CloudError, OSError):
        return (), True


def _settle(port: IsolatedRestorePort, intents, request_id: str, outcome: RestoreCheck, observed=frozenset(), *, before_create=False) -> ContentCheckResult:
    require_evidence = outcome.status == "SUCCEEDED" or outcome.reason in ("previous_check_unfinished", "recovered_cleaned")
    left, unverified = _teardown(port, request_id, require_evidence, observed, before_create)
    if left:
        return ContentCheckResult(_fail("temp_resources_left", outcome.level), left, request_id)       # 의도는 열어 둔다 — 복구가 이어서 정리한다
    if unverified:
        return ContentCheckResult(_fail("temp_resources_unverified", outcome.level), (), request_id)
    try:
        intents.done(request_id)
    except (OSError, IntentLogUnreadable):
        if outcome.status == "SUCCEEDED":
            return ContentCheckResult(_fail("intent_unavailable", outcome.level), (), request_id)
    return ContentCheckResult(outcome, (), request_id)


def check_content(port: IsolatedRestorePort, ledger, intents, *, volume_id: str, snapshot_id: str, reference: dict | None, day: str | Callable[[], str],
                  account: str, region: str, sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic) -> ContentCheckResult:
    check_id = f"{volume_id}:{snapshot_id}"
    try:
        with intents.dispatch_lease(_request_id(check_id)) as acquired:
            if not acquired:
                return ContentCheckResult(_fail("check_in_progress"), (), _request_id(check_id))
            return _check_locked(port, ledger, intents, check_id, snapshot_id, reference, day, account, region, sleep, monotonic)
    except (OSError, IntentLogUnreadable):
        return ContentCheckResult(_fail("intent_unavailable"), (), _request_id(check_id))


def _check_locked(port, ledger, intents, check_id, snapshot_id, reference, day, account, region, sleep, monotonic):
    request_id = _request_id(check_id)
    try:
        unfinished = next((e for e in intents.pending() if e["request_id"] == request_id), None)
    except (OSError, IntentLogUnreadable):                                     # 의도 기록을 읽지 못하면 열린 검사가 있는지 알 수 없다 — 아무것도 만들지 않는다
        return ContentCheckResult(_fail("intent_unavailable"), (), request_id)
    if unfinished:                                                             # 이전 검사가 끝나지 않았다 — 새로 만들지 않고 정리만 잇는다
        return _settle(port, intents, request_id, _fail("previous_check_unfinished", "shallow"),
                       before_create=unfinished.get("dispatching") == "not_started")
    try:
        intents.record(request_id, ACTION, snapshot_id, track_creation=True)                        # 임시 자원을 만들기 전에 — 저장하지 못하면(기록 손상 포함) 호출하지 않는다
    except (OSError, IntentLogUnreadable):
        return ContentCheckResult(_fail("intent_unavailable"), (), request_id)
    observed = set()
    try:
        outcome = _run(port, observed, ledger, intents, request_id, check_id, snapshot_id, reference, day, account, region, sleep, monotonic)
    except Exception as exc:                                                   # 예상 밖 오류도 임시 자원 정리는 거친다(프로세스 종료 같은 BaseException은 그대로 올라간다)
        outcome = _fail(f"check_error:{type(exc).__name__}")
    return _settle(port, intents, request_id, outcome, observed)


def _run(port, observed, ledger, intents, request_id, check_id, snapshot_id, reference, day, account, region, sleep, monotonic) -> RestoreCheck:
    def reserve(api: str):
        return ledger.reserve(check_id=check_id, api=api, day=day() if callable(day) else day, account=account, region=region)    # 호출마다 그 시각의 UTC 날짜

    base = {"env": "test", "purpose": "restore-check", "cleanup-request-id": request_id, "content-check": "1"}

    def paid(api: str, call, failure: str):
        """예약 → 호출 → 결과 기록. (값, 실패한 검사 결과)."""
        try:
            res = reserve(api)
        except RestoreCheckBudget:
            return None, RestoreCheck(BUDGET_EXHAUSTED, "content", "restore_check_budget")
        except OSError:
            return None, _fail("ledger_unavailable")
        if api == "CreateVolume":
            try:
                if not intents.dispatching(request_id):
                    return None, _fail("intent_unavailable", "shallow")
            except (IntentLogUnreadable, OSError):
                return None, _fail("intent_unavailable", "shallow")
        try:
            value = call()
            observed.add(("volume" if api == "CreateVolume" else "instance", value))
        except CloudError as exc:
            return None, (_fail("ledger_record_failed") if not ledger.finish(res, ok=False) else _fail(f"{failure}:{type(exc).__name__}"))
        if not ledger.finish(res, ok=True):                                    # 호출은 됐는데 기록하지 못했다 — 이어가지 않는다(만든 자원은 정리한다)
            return None, _fail("ledger_record_failed")
        return value, None

    vol, err = paid("CreateVolume", lambda: port.restore_volume(snapshot_id, dict(base)), "restore_volume_failed")
    if err is not None:
        return err
    checker, err = paid("RunInstances", lambda: port.launch_checker(vol, {**base, "isolated": "no-inbound-no-public-ip"}), "launch_failed")
    if err is not None:
        return err

    deadline = monotonic() + CHECK_MINUTES * 60
    unreadable = False
    while True:
        try:
            raw = port.read_result(checker)
            unreadable = False
        except CloudError:
            raw, unreadable = None, True
        if raw is not None:
            break
        if monotonic() >= deadline:
            return _fail("result_unreadable" if unreadable else "result_timeout")
        sleep(POLL_SECONDS)
    try:
        restored = parse_result(raw)
    except ResultError as exc:
        return _fail(f"result_error:{exc}")
    except ValueError:
        return _fail("result_malformed")
    if reference is None:
        if restored["files"] == 0:
            return _fail("no_files")
        return RestoreCheck("SUCCEEDED", "filesystem_readable", "no_reference_manifest")      # 원본과 같다는 뜻이 아니다 — content가 아니다
    status, reason = compare_manifest(reference, restored)
    if status == "SUCCEEDED" and restored["files"] == 0:                       # 기준도 비고 복원도 비었다 — 기준을 만드는 쪽 오류와 빈 복원이 겹쳐도 내용 검증으로 말하지 않는다
        return _fail("no_files")
    return RestoreCheck(status, "content", reason)


def recover_content_checks(port: IsolatedRestorePort, intents, *, retry_delays: tuple[float, ...] = (),
                           sleep: Callable[[float], None] = time.sleep) -> list[ContentCheckResult]:
    """중단된 검사의 정리를 잇는다(서버 시작 때). 열린 `content_check` 의도마다 생성 이력과 목록이 일치하는 자원만 지우고 개별 종료를 확인한다 — **새로 만들지 않는다.**
    깨끗하면 의도를 닫는다(`recovered_cleaned`). 남았거나 확인하지 못하면 열어 둔다. 의도 기록을 읽을 수 없으면(`IntentLogUnreadable`) 결과로 바꾸지 않고
    **예외를 그대로 낸다** — 시작 경로가 깨진 기록에서 멈추는 쪽이다(`web_backend._make_aws_backend` ①)."""
    out: list[ContentCheckResult] = []
    for e in [x for x in intents.pending() if x.get("action") == ACTION]:
        with intents.dispatch_lease(e["request_id"]) as acquired:
            if acquired and e in intents.pending():
                prior = _fail("recovered_cleaned", "shallow")
                before = e.get("dispatching") == "not_started"
                result = _settle(port, intents, e["request_id"], prior, before_create=before)
                for delay in retry_delays:
                    if result.check.reason != "temp_resources_unverified":
                        break
                    sleep(delay)
                    result = _settle(port, intents, e["request_id"], prior, before_create=before)
                out.append(result)
    return out
