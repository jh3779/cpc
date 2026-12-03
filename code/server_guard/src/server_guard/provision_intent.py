"""생성 의도 기록 — 클라우드 호출 **전에** 의도를 먼저 적는다(S0 C2). `provision.py`에서 나뉘었다(동작 불변).
`CreateIntentLog`(메모리)·`FileIntentLog`(파일 잠금 + 원자적 저장)·`IntentLogCorrupt`. 이 모듈은 `provision`을 import하지 않는다(순환 방지).
`server_guard.provision`이 이 모듈의 이름을 다시 내보낸다(클래스 객체는 하나라 `provision.FileIntentLog.record`를 바꿔 끼워도 같은 클래스에 적용된다)."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl                                  # 파일 잠금(POSIX). 없으면 FileIntentLog를 쓰지 않는다
except ImportError:                             # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from .model import ResourceSpec
from .provision_plan import SPEC_TAG


@dataclass
class CreateIntentLog:
    """생성 호출 **전에** 의도를 먼저 적는다(프로세스가 죽은 뒤 확정하기 위한 기록, S0 C2). 정리 쪽 `executor.IntentLog`와 같은 방식 — 영속화는 `FileIntentLog`가 한다.
    자원마다 단계: `intent`(호출 전) → `created`(클라우드에 반영된 것을 확인, **아직 재확인 전**) → `verified`(생성 뒤 재확인 통과) 또는 `deviated`(재확인에서 계획과 다름).
    확실히 만들어지지 않았으면 `failed`. **재확인을 통과하기 전에는 완료로 적지 않는다** — 재시작 뒤 `created` 자원은 저장해 둔 사양으로 다시 검사한다."""
    entries: list[dict[str, Any]] = field(default_factory=list)
    claim_guard: Callable[[], str | None] | None = field(default=None, compare=False, repr=False)      # `claim`이 시작 등록 직전에 부르는 추가 검사: 막아야 하면 보류 코드, 아니면 None

    def begin(self, plan_id: str, total: int) -> None:
        self.entries.append({"plan_id": plan_id, "index": -1, "kind": "plan", "name": "", "phase": "begin", "total": total, "resource_id": ""})

    def record(self, plan_id: str, index: int, spec: ResourceSpec, at: datetime | None = None) -> None:
        self.entries.append({"plan_id": plan_id, "index": index, "kind": spec.kind, "name": spec.name, "params": copy.deepcopy(spec.params),
                             "phase": "intent", "resource_id": "", "at": at.isoformat() if at is not None else "",
                             "spec_tag": spec.tags.get(SPEC_TAG)})       # `at`: 호출 직전 시각(재시작 뒤 조회 지연과 구분하는 데 쓴다)

    def _entry(self, plan_id: str, index: int) -> dict[str, Any] | None:
        return next((e for e in reversed(self.entries) if e["plan_id"] == plan_id and e["index"] == index), None)

    def _set(self, plan_id: str, index: int, phase: str, **extra: Any) -> None:
        e = self._entry(plan_id, index)
        if e is not None:
            e["phase"] = phase
            e.update(extra)

    def created(self, plan_id: str, index: int, resource_id: str) -> None:
        self._set(plan_id, index, "created", resource_id=resource_id)

    def verified(self, plan_id: str, index: int) -> None:
        self._set(plan_id, index, "verified")

    def deviated(self, plan_id: str, index: int, deviations: list[str]) -> None:
        self._set(plan_id, index, "deviated", deviations=list(deviations))

    def failed(self, plan_id: str, index: int) -> None:
        self._set(plan_id, index, "failed")

    def confirm_pending_failed(self, plan_id: str, confirmed_by: str, confirmed_at: str) -> list[int]:
        """**사람이** 콘솔에서 확인한 뒤, 지금 **여전히 `intent`**(호출만 적고 반영을 모름)인 자원을 "만들어지지 않았다"로 확정한다(누가·언제를 기록에 남긴다). 확정한 자원 인덱스를 돌려준다.
        **판단과 전이를 한 번에 한다**(`FileIntentLog`는 이 전체를 하나의 배타 잠금 안에서): 그 사이 복구가 `created`로 바꾼 자원은 `intent`가 아니므로 건드리지 않는다.
        남은 것이 없을 때만(`intent`·`created`가 하나도 없을 때) 배포를 끝낸 것으로 적는다."""
        done: list[int] = []
        for index in sorted({e["index"] for e in self.entries if e["plan_id"] == plan_id and e["index"] >= 0}):
            e = self._entry(plan_id, index)
            if e is not None and e["phase"] == "intent":
                self._set(plan_id, index, "failed", confirmed_by=confirmed_by, confirmed_at=confirmed_at)
                done.append(index)
        if any(e["plan_id"] == plan_id for e in self.entries) and not any(e["plan_id"] == plan_id and e["phase"] in ("intent", "created") for e in self.entries):
            self._set(plan_id, -1, "finished")                                  # (`self.has`·`self.finish`는 파일 기록에서 다시 읽거나 따로 저장해 이 변경을 덮으므로 쓰지 않는다)
        return done

    def finish(self, plan_id: str) -> None:
        """배포가 **확정됐다**(모든 자원이 확인·판정됐거나 확실히 만들어지지 않았다). 이 전까지 시작한 배포는 "진행 중"이라 새 배포를 막는다."""
        self._set(plan_id, -1, "finished")

    def release(self, plan_id: str) -> bool:
        """시작 등록(`begin`)만 있고 **자원 의도를 하나도 적지 않은** 계획의 등록을 **취소**한다(아무것도 만들지 않았다 → 같은 계획·같은 승인으로 다시 시도할 수 있다). 자원 기록이 하나라도 있으면
        취소하지 않고 False를 돌려준다(생성이 시작됐을 수 있다). 상한 재검사가 일시적 조회 실패(`HOLD`)나 상한 초과(`DENY`)로 멈출 때 쓴다 — `finish`는 계획을 '이미 시작함'으로 남겨 재시도를 막는다."""
        mine = [e for e in self.entries if e["plan_id"] == plan_id]
        if not mine or any(e["index"] != -1 or e["phase"] != "begin" for e in mine):
            return False
        self.entries[:] = [e for e in self.entries if e["plan_id"] != plan_id]
        return True

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """이 안에서는 **다른 실행이 이 기록을 바꾸지 못한다**(복구가 클라우드를 읽고 결과를 적는 동안 사람의 미생성 확정·새 배포 시작이 끼어들지 못하게). 메모리 기록은 하나의 실행만 쓰므로 아무 일도 하지 않는다."""
        yield

    def has(self, plan_id: str) -> bool:
        """이 계획의 기록이 있는가(시작했다면 같은 계획·같은 승인으로 다시 실행하지 않는다)."""
        return any(e["plan_id"] == plan_id for e in self.entries)

    def claim(self, plan_id: str, total: int) -> str | None:
        """**검사와 시작 등록을 한 번에** 한다: 이미 시작한 계획이면 `already_started`, 확정하지 못한 다른 배포가 있으면 `unresolved_deployment`를 돌려주고(등록하지 않음),
        아니면 시작을 등록(`begin`)하고 None을 돌려준다. `FileIntentLog`는 이 전체를 하나의 배타 잠금 안에서 해 두 실행이 동시에 들어와도 하나만 통과한다."""
        if self.has(plan_id):
            return "already_started"
        if self.unresolved(exclude=plan_id):
            return "unresolved_deployment"
        if self.claim_guard is not None:                                        # 호출자가 정한 추가 검사(예: 감사 기록의 끝나지 않은 복구·확정) — `FileIntentLog`에서는 **이 잠금 안에서** 최신 상태로 본다
            blocked = self.claim_guard()
            if blocked is not None:
                return blocked
        self.begin(plan_id, total)
        return None

    def unresolved(self, exclude: str | None = None) -> list[str]:
        """**끝나지 않았거나 확정하지 못한** 배포의 계획 ID(기록 순서, 중복 없음) — 시작만 하고 끝나지 않았거나(`begin`, 실행 중이거나 죽음), 호출만 적고 반영을 모르거나(`intent`), 반영은 알지만 재확인 전(`created`)이다.
        이것이 있으면 새 배포를 시작하지 않는다(서로 다른 계획이 동시에 개수 상한을 함께 넘지 않게)."""
        out: list[str] = []
        for e in self.entries:
            if e["phase"] in ("begin", "intent", "created") and e["plan_id"] != exclude and e["plan_id"] not in out:      # `begin`: 시작은 했지만 아직 끝나지 않은(첫 의도 기록 전 포함) 배포
                out.append(e["plan_id"])
        return out

    def to_list(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self.entries]

    @classmethod
    def from_list(cls, data: list[dict[str, Any]]) -> "CreateIntentLog":
        return cls([copy.deepcopy(e) for e in data])


class IntentLogCorrupt(ValueError):
    """의도 기록 파일을 읽을 수 없다. 무시하고 새로 시작하면 중복 생성을 막을 근거가 사라지므로 **멈춘다**(사람이 확인한다)."""


class FileIntentLog(CreateIntentLog):
    """`CreateIntentLog`를 파일에 **바꿀 때마다** 저장한다(의도는 클라우드 호출 전에 디스크에 있다). 임시 파일에 쓰고 `fsync` 뒤 `os.replace`로 바꿔 쓰다 죽어도 반쯤 쓰인 파일이 남지 않는다.
    **여러 프로세스가 같은 파일을 써도 서로의 기록을 지우지 않는다**: 바꿀 때마다 파일 잠금(`<경로>.lock`, `flock`) 안에서 **최신 내용을 다시 읽고 → 바꾸고 → 저장**하며, 읽을 때도 최신 내용을 본다.
    한 객체는 한 스레드에서만 쓴다(스레드마다 따로 연다). 저장하지 못하면(`OSError`) 예외가 그대로 나가 클라우드를 부르기 전에 멈춘다. 읽을 수 없으면 `IntentLogCorrupt`."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        super().__init__()
        if fcntl is None:
            raise RuntimeError("파일 잠금(fcntl)을 지원하지 않는 환경에서는 FileIntentLog를 쓸 수 없다")
        self.path = Path(path)
        self._lock_path = Path(str(path) + ".lock")
        self._held = False
        self._refresh()

    @contextlib.contextmanager
    def _locked(self, exclusive: bool) -> Iterator[None]:
        if self._held:                                                          # 이미 잠금 안(바꾸는 동안 내부 조회)
            yield
            return
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            self._held = True
            try:
                yield
            finally:
                self._held = False
        finally:
            os.close(fd)                                                        # 닫으면 잠금이 풀린다

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """파일 잠금을 **끝까지 쥔다**: 안에서 하는 읽기·바꾸기는 모두 이 잠금 안에서 일어나고(재진입), 다른 프로세스의 확정·시작 등록·복구는 이 블록이 끝날 때까지 기다린다.
        복구가 클라우드를 읽고 `created`를 적기 전에 사람의 미생성 확정이 끼어들어 계획이 `finished`가 되고 새 배포가 시작되는 틈을 없앤다(자동 리뷰 #53 12차)."""
        with self._locked(True):
            self._load()
            yield

    def _load(self) -> None:
        if not self.path.exists():
            self.entries = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, list) or not all(isinstance(e, dict) and {"plan_id", "index", "phase"} <= set(e) for e in data):
                raise ValueError("목록이 아니거나 항목 모양이 다르다")
        except (OSError, ValueError) as exc:
            raise IntentLogCorrupt(f"의도 기록을 읽을 수 없다: {self.path}") from exc
        self.entries = data

    def _refresh(self) -> None:
        with self._locked(False):
            self._load()

    def _write(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.entries, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _mutating(self, fn: Any, *args: Any) -> None:
        with self._locked(True):
            self._load()                                                        # 다른 프로세스가 쓴 최신 내용 위에서 바꾼다
            fn(*args)
            self._write()

    # 읽기: 항상 최신 파일 내용을 본다
    def _entry(self, plan_id: str, index: int) -> dict[str, Any] | None:
        if not self._held:
            self._refresh()
        return super()._entry(plan_id, index)

    def has(self, plan_id: str) -> bool:
        self._refresh()
        return super().has(plan_id)

    def unresolved(self, exclude: str | None = None) -> list[str]:
        self._refresh()
        return super().unresolved(exclude)

    def to_list(self) -> list[dict[str, Any]]:
        self._refresh()
        return super().to_list()

    # 쓰기: 잠금 안에서 읽고-바꾸고-저장
    def claim(self, plan_id: str, total: int) -> str | None:
        with self._locked(True):                                                # 최신 기록 읽기 → 시작·미확정 검사 → 시작 저장을 **하나의 배타 잠금**으로(다른 실행이 사이에 끼어들 수 없다)
            self._load()
            return super().claim(plan_id, total)

    def begin(self, plan_id: str, total: int) -> None:
        self._mutating(super().begin, plan_id, total)

    def record(self, plan_id: str, index: int, spec: ResourceSpec, at: datetime | None = None) -> None:
        self._mutating(super().record, plan_id, index, spec, at)

    def created(self, plan_id: str, index: int, resource_id: str) -> None:
        self._mutating(super().created, plan_id, index, resource_id)

    def verified(self, plan_id: str, index: int) -> None:
        self._mutating(super().verified, plan_id, index)

    def deviated(self, plan_id: str, index: int, deviations: list[str]) -> None:
        self._mutating(super().deviated, plan_id, index, deviations)

    def failed(self, plan_id: str, index: int) -> None:
        self._mutating(super().failed, plan_id, index)

    def finish(self, plan_id: str) -> None:
        self._mutating(super().finish, plan_id)

    def release(self, plan_id: str) -> bool:
        with self._locked(True):
            self._load()
            changed = super().release(plan_id)
            if changed:
                self._write()
            return changed

    def confirm_pending_failed(self, plan_id: str, confirmed_by: str, confirmed_at: str) -> list[int]:
        with self._locked(True):                                                # 최신 기록 읽기 → 지금도 `intent`인 것만 확정 → 계획 종료 판단 → 저장을 **하나의 배타 잠금**으로
            self._load()
            before = copy.deepcopy(self.entries)
            done = super().confirm_pending_failed(plan_id, confirmed_by, confirmed_at)
            if self.entries != before:
                self._write()
            return done
