"""GCP 어댑터(L2, 실제 GCP) — `CloudPort`를 Compute Engine·IAM REST로 구현한다(D-072 ④, D-082).

11-23(월) 실행 시험의 어댑터 원본이 남아 있지 않아 다시 썼다. 게이트·실행기·백업 검증기는 고치지 않고 이 어댑터만 붙인다.
**지원 범위는 여전히 AWS다** — 이 모듈은 「GCP에서도 같은 게이트가 도는지」 확인하는 실행 시험용이고 「GCP 지원」이 아니다.

안전 규칙(DEC-006 보탬 3 — 우리가 만들지 않은 프로젝트)
- **프로젝트 가드**: `SERVER_GUARD_ALLOW_REAL_GCP=1`이고, 생성자에 준 프로젝트 ID가 `SERVER_GUARD_GCP_PROJECT`와 **정확히** 같을 때만 만들어진다.
  아니면 토큰을 받기 전·네트워크를 부르기 전에 `GcpGuardError`로 멈춘다.
- **신원**: 사용자 계정(Owner)이 아니라 **최소 권한 서비스 계정 가장(impersonation)** 으로만 부른다(`SERVER_GUARD_GCP_IMPERSONATE`). 그 계정은
  `sg-`로 시작하고 **같은 프로젝트**의 서비스 계정이어야 한다. 토큰은 `gcloud auth print-access-token --impersonate-service-account`로 받아
  메모리에만 둔다 — 키 파일을 만들지 않고 gcloud 설정도 바꾸지 않는다(DEC-006 ④⑤).
- **이름 가드**: 바꾸는 호출(중지·시작·라벨·스냅샷·삭제·복원 검사용 디스크)은 이름이 `sg-`로 시작하는 자원에만 한다. 다른 이름은 호출 전에
  `AccessDenied`로 거부한다(1겹째). 2겹째는 시험 계정의 IAM 조건(이름 접두어)이다(`gcp_live.setup`).
- **영역 고정**: 승인한 영역(`asia-northeast3-a`, 서울)만 쓴다.
- **리디렉션을 따라가지 않는다**(인증 헤더가 다른 곳으로 따라가지 않게 — `llm_arm`과 같은 이유).
- **오류 메시지에 프로젝트 ID·계정·응답 본문을 넣지 않는다**(GCP 오류 문구에는 프로젝트 경로가 들어 있다). HTTP 상태와 이유 코드만 싣는다.

지원하는 종류: 인스턴스(`instance`)·디스크(`volume`)·스냅샷(`snapshot`)·서비스 계정(`role`). DB·로그 그룹·함수·이벤트 조회는
지원하지 않는다(`NotSupported`, 또는 종류를 지정한 목록은 빈 목록). **만들기(`create`)는 서버·디스크만, 모의 시험만 했다**(실제 GCP 확인 ⬜) —
게이트·설계서·배포 흐름은 아직 이 어댑터의 만들기를 부르지 않는다(1단계). 서버 본문은 닫혀 있다: 공인 IP 없음, 서버에 클라우드 자격(서비스 계정) 없음,
프로젝트 SSH 키 막음, 정한 이미지·서버 종류·디스크 크기만. 태그는 라벨(글자 제한)과 설명(원래 값)에 함께 싣는다. 복원 검사는 AWS 실제 시험과 같은 **얕은 검증**(스냅샷으로 같은 크기 이상의
디스크를 만들 수 있는지)이다. 인스턴스의 활동 신호는 읽지 않는다(`last_activity_at=None`) — 중지 직전 재확인은 `activity_unknown`으로 보류한다."""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from .model import Instance, Resource, ResourceSpec, RestoreCheck, Role, Snapshot, Volume
from .port import (AccessDenied, AlreadyExists, AmbiguousResource, CloudError, CloudTimeout, CloudUnavailable, NotFound, NotSupported,
                   ResourceInUse)
from .provider_profile import ProviderProfile

ENV_ALLOW = "SERVER_GUARD_ALLOW_REAL_GCP"
ENV_PROJECT = "SERVER_GUARD_GCP_PROJECT"
ENV_IMPERSONATE = "SERVER_GUARD_GCP_IMPERSONATE"
ENV_ZONE = "SERVER_GUARD_GCP_ZONE"
DEFAULT_ZONE = "asia-northeast3-a"
APPROVED_ZONES = frozenset({"asia-northeast3-a"})       # 11-23 시험과 같은 서울 영역. 넓히려면 결정 기록을 먼저 고친다
NAME_PREFIX = "sg-"
COMPUTE = "https://compute.googleapis.com/compute/v1"
IAM = "https://iam.googleapis.com/v1"
SERVICEUSAGE = "https://serviceusage.googleapis.com/v1"
MAX_PAGES = 50                                           # 이보다 길면 목록이 잘린 것으로 보고 실패한다(fail-closed)
MAX_BODY = 5 * 1024 * 1024
# 만들기(1단계) 허용 목록 — 넓히려면 결정 기록을 먼저 고친다. 게이트가 아직 GCP 계획을 검사하지 않으므로 어댑터가 닫힌 쪽으로 막는다.
MACHINE_TYPES = frozenset({"e2-micro", "e2-small"})     # 작은 공유 코어 서버만
DEFAULT_MACHINE_TYPE = "e2-micro"
BOOT_IMAGE = "projects/debian-cloud/global/images/family/debian-12"   # 공개 이미지 계열로 고정(설계서·계획이 바꿀 수 없다). 실제 GCP 확인 ⬜
DISK_GB = (10, 30)                                       # 만들 수 있는 디스크 크기(GB, 양 끝 포함)
MAX_DESCRIPTION = 2048                                   # 원래 태그를 싣는 설명의 상한(보수적으로 잡은 값 — GCP 한도 대조 ⬜). 넘으면 만들지 않는다
_CREATE_PARAMS = {"instance": frozenset({"instance_type", "data_volume_gb", "public_ip"}), "volume": frozenset({"size_gb"})}
TOKEN_TTL = 30 * 60                                      # 가장 토큰은 1시간짜리다 — 30분마다 새로 받는다
# 서비스 계정을 「쓰는 곳」을 이 어댑터가 확인할 수 있는 서비스만 켜져 있을 때만 「쓰는 곳 없음」을 말한다. 그 밖의 서비스(Cloud Run·Functions·GKE 등)가
# 켜져 있으면 그 서비스가 이 계정으로 돌 수 있으므로 확인 실패로 본다(게이트는 보류) — 목록에 없는 서비스는 모두 「모름」이다(허용 목록 방식).
USAGE_CHECKED_SERVICES = frozenset({
    "compute.googleapis.com",                            # 인스턴스 — 이 어댑터가 모든 영역의 인스턴스를 읽어 확인한다
    # 아래는 사용자 서비스 계정으로 작업을 돌리지 않는 관리·관측 서비스다. 여기 없는 서비스가 하나라도 켜져 있으면 「모름」이다.
    "iam.googleapis.com", "iamcredentials.googleapis.com", "cloudresourcemanager.googleapis.com", "serviceusage.googleapis.com",
    "servicemanagement.googleapis.com", "logging.googleapis.com", "monitoring.googleapis.com", "cloudtrace.googleapis.com",
    "oslogin.googleapis.com", "storage-api.googleapis.com", "storage-component.googleapis.com", "storage.googleapis.com",
})

_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_NAME = re.compile(r"[a-z]([-a-z0-9]{0,61}[a-z0-9])?")
_ZONE = re.compile(r"[a-z]+-[a-z]+[0-9]-[a-z]")
_LABEL_BAD = re.compile(r"[^a-z0-9_-]")


class GcpGuardError(ValueError):
    """가드가 막았다(승인 표시·프로젝트·가장 계정·영역). 네트워크를 부르기 전에 난다. 메시지에 ID·계정 값을 넣지 않는다."""


Transport = Callable[[str, str, "dict[str, Any] | None", str, float], "tuple[int, dict[str, Any]]"]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 — urllib 시그니처
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


class _NetError(Exception):
    """응답을 받지 못했다(연결·시간 초과). 요청이 반영됐는지는 모른다."""


def http_transport(method: str, url: str, body: dict[str, Any] | None, token: str, timeout: float) -> tuple[int, dict[str, Any]]:
    """기본 전송. 상태 코드와 JSON 본문을 돌려주고 HTTP 오류도 예외로 던지지 않는다(어댑터가 분류한다). 리디렉션은 따라가지 않고 그 상태 코드를 돌려준다."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read(MAX_BODY + 1)
            status = r.status
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(MAX_BODY + 1)
        except Exception:                                  # noqa: BLE001 — 본문을 못 읽어도 상태 코드로 분류한다
            raw = b""
        status = e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise _NetError(type(e).__name__) from None
    if len(raw) > MAX_BODY:
        return 502, {}
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def gcloud_token(service_account: str) -> str:
    """가장 토큰을 gcloud로 받는다(키 파일 없음·설정 변경 없음). 토큰·stderr는 출력하지 않는다."""
    try:
        out = subprocess.run(["gcloud", "auth", "print-access-token", f"--impersonate-service-account={service_account}", "--quiet"],
                             capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise AccessDenied("token_unavailable") from None
    token = out.stdout.strip().splitlines()[-1].strip() if out.returncode == 0 and out.stdout.strip() else ""
    if not token or " " in token:
        raise AccessDenied("token_unavailable")
    return token


_GUARDED = object()                                      # config_from_env만 붙이는 표식 — 직접 만든 GcpConfig로는 어댑터가 동작하지 않는다(#199 리뷰)


@dataclass(frozen=True)
class GcpConfig:
    project: str
    impersonate: str
    zone: str = DEFAULT_ZONE
    guard: object = field(default=None, repr=False, compare=False)

    def __repr__(self) -> str:                             # 프로젝트 ID·계정을 기록·출력에 내지 않는다
        return f"GcpConfig(zone={self.zone!r})"


def config_from_env(project: str, env: dict[str, str] | None = None) -> GcpConfig:
    """가드: 승인 표시 → 프로젝트 정확 일치 → 가장 계정 형식(같은 프로젝트·`sg-`) → 승인 영역. 하나라도 어긋나면 네트워크 전에 멈춘다."""
    e = os.environ if env is None else env
    if e.get(ENV_ALLOW) != "1":
        raise GcpGuardError(f"실제 GCP 호출 승인 표시({ENV_ALLOW}=1)가 없습니다.")
    want = e.get(ENV_PROJECT, "")
    if not _PROJECT.fullmatch(want or ""):
        raise GcpGuardError(f"{ENV_PROJECT}가 비었거나 형식이 틀렸습니다.")
    if project != want:
        raise GcpGuardError("프로젝트 ID가 승인한 프로젝트와 다릅니다.")
    sa = e.get(ENV_IMPERSONATE, "")
    if not re.fullmatch(rf"{re.escape(NAME_PREFIX)}[a-z0-9-]{{1,27}}@{re.escape(want)}\.iam\.gserviceaccount\.com", sa or ""):
        raise GcpGuardError(f"{ENV_IMPERSONATE}는 같은 프로젝트의 `{NAME_PREFIX}` 서비스 계정이어야 합니다.")
    zone = e.get(ENV_ZONE, DEFAULT_ZONE)
    if not _ZONE.fullmatch(zone) or zone not in APPROVED_ZONES:
        raise GcpGuardError("승인한 영역이 아닙니다.")
    return GcpConfig(project=want, impersonate=sa, zone=zone, guard=_GUARDED)


def _ts(text: str | None) -> datetime:
    if not text:
        return datetime.now(timezone.utc)
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def _base(url: str | None) -> str:
    return (url or "").rstrip("/").rsplit("/", 1)[-1]


def _zone_of(url: str | None) -> str:
    m = re.search(r"/zones/([^/]+)/", url or "")
    return m.group(1) if m else ""


def label_safe(text: str) -> str:
    """GCP 라벨 값(소문자·숫자·`_`·`-`, 63자). 키는 소문자로 시작해야 해서 `label_key_safe`를 따로 쓴다."""
    return _LABEL_BAD.sub("-", str(text).lower())[:63]


def label_key_safe(text: str) -> str:
    k = label_safe(text)
    return k if k[:1].isalpha() else ("k-" + k)[:63]


def _sa_tags(description: str | None) -> dict[str, str]:
    """서비스 계정에는 라벨이 없어 설명에 `sg:env=test;created-for=x` 형태로 태그를 싣는다(11-23 방식)."""
    d = (description or "").strip()
    if not d.startswith("sg:"):
        return {}
    out: dict[str, str] = {}
    for part in d[3:].split(";"):
        k, sep, v = part.partition("=")
        if sep and k.strip():
            out[k.strip()] = v.strip()
    return out


_TAGS_IN_DESC = "sg-tags:"


def _create_labels(tags: dict[str, str]) -> dict[str, str]:
    """태그 → 라벨. 두 태그가 같은 라벨 키로 바뀌면 하나를 잃으므로 만들지 않는다."""
    labels: dict[str, str] = {}
    for k, v in tags.items():
        lk = label_key_safe(k)
        if lk in labels:
            raise NotSupported(f"label_key_collision:{lk}")
        labels[lk] = label_safe(v)
    return labels


def _tags_from(labels: dict[str, Any] | None, description: str | None) -> dict[str, str]:
    """라벨이 지금 값의 정본이다. 설명에 실은 원래 태그는 **그 라벨이 아직 같은 값(글자만 바뀐 꼴)일 때만** 원래 글자로 되돌린다 —
    만든 뒤 `set_tag`로 라벨을 바꿨으면 바뀐 라벨 값을 쓴다(설명은 고쳐지지 않으므로)."""
    tags = {str(k): str(v) for k, v in (labels or {}).items()}
    for k, v in _desc_tags(description).items():
        lk = label_key_safe(k)
        if tags.get(lk) == label_safe(v):
            del tags[lk]
            tags[k] = v
    return tags


def _disk_gb(value: Any) -> int:
    if type(value) is not int or not DISK_GB[0] <= value <= DISK_GB[1]:
        raise NotSupported("disk_size")                    # 정수만(참·거짓·실수·문자열은 거부), 허용 범위 밖도 거부
    return value


def _desc_tags(description: str | None) -> dict[str, str]:
    """스냅샷 설명에 실은 원래 태그(라벨은 글자 제한 때문에 바뀔 수 있다 — 재조회가 원래 값으로 찾게, `executor.ensure_snapshot`)."""
    d = description or ""
    if not d.startswith(_TAGS_IN_DESC):
        return {}
    try:
        v = json.loads(d[len(_TAGS_IN_DESC):])
    except ValueError:
        return {}
    return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else {}


class GcpCloud:
    """`CloudPort`의 GCP 구현. 자원 ID는 **이름**(인스턴스·디스크·스냅샷) 또는 **이메일**(서비스 계정)이다. 같은 이름이 여러 종류에 있으면
    `get`은 추측하지 않고 `AmbiguousResource`를 낸다(포트 계약)."""

    def __init__(self, config: GcpConfig, *, transport: Transport | None = None, token: Callable[[], str] | None = None,
                 timeout: float = 30.0, op_timeout: float = 300.0, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic, run_labels: dict[str, str] | None = None,
                 before_create: Callable[[str, str], None] | None = None) -> None:
        if not isinstance(config, GcpConfig) or config.guard is not _GUARDED:
            raise GcpGuardError("가드를 거친 설정이 필요합니다(config_from_env로 만든다).")
        self.cfg = config
        self._transport = transport or http_transport
        self._token_fn = token or (lambda: gcloud_token(config.impersonate))
        self._token: tuple[str, float] | None = None
        self.timeout, self.op_timeout, self._sleep, self._mono = timeout, op_timeout, sleep, monotonic
        self._restore: dict[str, dict[str, Any]] = {}      # 작업 ID(임시 디스크 이름) → {snapshot_size, result}
        self.leftovers: list[str] = []                     # 지우지 못한 임시 디스크(정리 스크립트가 다시 지운다)
        self.run_labels = {label_key_safe(k): label_safe(v) for k, v in (run_labels or {}).items()}
        self._before_create = before_create or (lambda kind, name: None)   # 만들기 **전에** 이름을 알린다(호출자가 영속 기록 — 만든 직후 죽어도 정리 대상에 남게)   # 이 어댑터가 만드는 스냅샷·임시 디스크에 붙일 실행 ID 라벨(정리 소유권)

    def __repr__(self) -> str:
        return f"GcpCloud(zone={self.cfg.zone!r})"

    # ---- 전송·오류 분류 -------------------------------------------------------------------------
    def _bearer(self) -> str:
        now = self._mono()
        if self._token is None or now - self._token[1] > TOKEN_TTL:
            self._token = (self._token_fn(), now)
        return self._token[0]

    @property
    def _p(self) -> str:
        return f"{COMPUTE}/projects/{self.cfg.project}"

    @property
    def _z(self) -> str:
        return f"{self._p}/zones/{self.cfg.zone}"

    def _call(self, method: str, url: str, body: dict[str, Any] | None = None, *, mutating: bool = False) -> dict[str, Any]:
        try:
            status, data = self._transport(method, url, body, self._bearer(), self.timeout)
        except _NetError:
            raise CloudTimeout("network") from None        # 응답 유실 — 반영 여부 모름
        if 200 <= status < 300:
            return data
        raise _classify(status, data, mutating)

    def _list(self, url: str, key: str, params: dict[str, str] | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        q = dict(params or {})
        for _ in range(MAX_PAGES):
            data = self._call("GET", url + ("?" + urllib.parse.urlencode(q) if q else ""))
            got = data.get(key, [])
            if isinstance(got, dict):                      # aggregatedList: {"zones/x": {"instances": [...]}}
                for scoped in got.values():
                    items.extend((scoped or {}).get("instances", []) if isinstance(scoped, dict) else [])
            elif isinstance(got, list):
                items.extend(x for x in got if isinstance(x, dict))
            token = data.get("nextPageToken")
            if not token:
                return items
            q["pageToken"] = str(token)
        raise CloudUnavailable("list_truncated")           # 끝까지 읽지 못한 목록을 전체로 쓰지 않는다

    def _wait(self, op: dict[str, Any]) -> None:
        """Compute 작업(operation)이 끝날 때까지 기다린다. 오류로 끝나면 분류해 던지고, 시간 안에 안 끝나면 `CloudTimeout`(반영 여부 모름)."""
        deadline = self._mono() + self.op_timeout
        name = str(op.get("name", ""))
        scope = f"{self._p}/zones/{_base(op['zone'])}" if op.get("zone") else f"{self._p}/global"
        while True:
            if op.get("status") == "DONE":
                err = (op.get("error") or {}).get("errors") or []
                if err:
                    raise _classify_op(str((err[0] or {}).get("code", "")))
                return
            if not name or self._mono() > deadline:
                raise CloudTimeout("operation_timeout")
            try:
                op = self._call("POST", f"{scope}/operations/{name}/wait")
            except (CloudUnavailable, CloudTimeout):
                self._sleep(2.0)                           # 기다리는 조회가 실패해도 작업은 진행 중일 수 있다 — 시간 안에서 다시 묻는다
            except CloudError:
                raise CloudTimeout("operation_unreadable") from None   # 작업을 읽지 못했다 — 요청은 이미 받아들여졌으므로 「반영 여부 모름」이다

    def _guard_name(self, name: str) -> None:
        local = name.split("@", 1)[0]
        if not local.startswith(NAME_PREFIX) or not _NAME.fullmatch(local[:63]):
            raise AccessDenied("name_guard")               # 호출 전에 막는다(1겹째)

    # ---- 읽기 ------------------------------------------------------------------------------------
    def _instance(self, d: dict[str, Any]) -> Instance:
        status = str(d.get("status", "")).upper()
        state = {"RUNNING": "running", "TERMINATED": "stopped", "STOPPED": "stopped", "STOPPING": "stopping",
                 "SUSPENDED": "stopped", "PROVISIONING": "pending", "STAGING": "pending"}.get(status, status.lower())
        disks = [_base(x.get("source")) for x in d.get("disks", []) if isinstance(x, dict)]
        public = any(n.get("accessConfigs") for n in d.get("networkInterfaces", []) if isinstance(n, dict))
        inst = Instance(id=str(d.get("name", "")), tags=_tags_from(d.get("labels"), d.get("description")), created_at=_ts(d.get("creationTimestamp")),
                        state=state, volume_ids=disks, last_activity_at=None, instance_type=_base(d.get("machineType")),
                        public_ip=bool(public))
        return inst

    def _volume(self, d: dict[str, Any]) -> Volume:
        users = [_base(u) for u in d.get("users", [])]
        return Volume(id=str(d.get("name", "")), tags=_tags_from(d.get("labels"), d.get("description")), created_at=_ts(d.get("creationTimestamp")),
                      size_gb=int(d.get("sizeGb", 0) or 0), state="in-use" if users else "available",
                      attached_to=users[0] if users else None, az=_zone_of(d.get("selfLink")) or self.cfg.zone)

    def _snapshot(self, d: dict[str, Any]) -> Snapshot:
        status = str(d.get("status", "")).upper()
        state = {"READY": "completed", "CREATING": "pending", "UPLOADING": "pending"}.get(status, "error")
        tags = dict(d.get("labels") or {})
        tags.update(_desc_tags(d.get("description")))
        return Snapshot(id=str(d.get("name", "")), tags=tags, created_at=_ts(d.get("creationTimestamp")),
                        volume_id=_base(d.get("sourceDisk")), state=state)

    @staticmethod
    def _role(d: dict[str, Any]) -> Role:
        return Role(id=str(d.get("email", "")), tags=_sa_tags(d.get("description")), created_at=datetime.now(timezone.utc),
                    trust_service=None)                    # IAM v1에는 생성 시각이 없다 — 조회 시각으로 채운다(11-23과 같음, 탐지기에 쓰지 않는다)

    def _snapshot_in_zone(self, d: dict[str, Any]) -> bool:
        return _zone_of(d.get("sourceDisk")) == self.cfg.zone

    def list_inventory(self, kinds: Iterable[str] | None = None) -> list[Resource]:
        want = None if kinds is None else set(kinds)
        out: list[Resource] = []
        if want is None or "instance" in want:
            out += [self._instance(d) for d in self._list(f"{self._z}/instances", "items")]
        if want is None or "volume" in want:
            out += [self._volume(d) for d in self._list(f"{self._z}/disks", "items")]
        if want is None or "snapshot" in want:
            out += [self._snapshot(d) for d in self._list(f"{self._p}/global/snapshots", "items") if self._snapshot_in_zone(d)]
        if want is None or "role" in want:
            out += [self._role(d) for d in self._list(f"{IAM}/projects/{self.cfg.project}/serviceAccounts", "accounts")]
        return out                                         # 그 밖의 종류(DB·로그 그룹·함수 등)는 GCP 어댑터에 없다 — 빈 목록

    def _get_kind(self, resource_id: str, kind: str) -> Resource:
        if kind == "instance":
            return self._instance(self._call("GET", f"{self._z}/instances/{resource_id}"))
        if kind == "volume":
            return self._volume(self._call("GET", f"{self._z}/disks/{resource_id}"))
        if kind == "snapshot":
            d = self._call("GET", f"{self._p}/global/snapshots/{resource_id}")
            if not self._snapshot_in_zone(d):
                raise NotFound("snapshot_other_zone")
            return self._snapshot(d)
        if kind == "role":
            return self._role(self._call("GET", f"{IAM}/projects/{self.cfg.project}/serviceAccounts/{resource_id}"))
        raise NotSupported(kind)

    def get(self, resource_id: str, kind: str | None = None) -> Resource:
        if not resource_id or "/" in resource_id or "?" in resource_id or "#" in resource_id:
            raise NotFound("bad_id")                      # URL 경로를 바꾸는 ID는 받지 않는다
        if kind is not None:
            return self._get_kind(resource_id, kind)
        kinds = ("role",) if "@" in resource_id else ("instance", "volume", "snapshot")
        found: list[Resource] = []
        for k in kinds:
            try:
                found.append(self._get_kind(resource_id, k))
            except NotFound:
                continue
        if not found:
            raise NotFound(resource_id)
        if len(found) > 1:
            raise AmbiguousResource(resource_id)
        return found[0]

    def lookup_events(self, since: datetime, until: datetime | None = None, names: Iterable[str] | None = None) -> list[Any]:
        raise NotSupported("lookup_events")                # Cloud Logging 감사 기록 연결은 하지 않았다 ⬜

    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]:
        snaps = [self._snapshot(d) for d in self._list(f"{self._p}/global/snapshots", "items") if self._snapshot_in_zone(d)]
        return [s for s in snaps if volume_id is None or s.volume_id == volume_id]

    def enabled_services(self) -> list[str]:
        data = self._list(f"{SERVICEUSAGE}/projects/{self.cfg.project}/services", "services", {"filter": "state:ENABLED", "pageSize": "200"})
        return sorted(str(s.get("config", {}).get("name") or _base(s.get("name"))) for s in data)

    def service_account_users(self, email: str) -> list[str]:
        """이 서비스 계정을 쓰는 곳(정렬). **모든 영역**의 인스턴스를 읽고, 이 어댑터가 확인하지 못하는 서비스가 켜져 있으면 확인 실패로 본다
        (`CloudUnavailable` → 게이트는 `role_usage_unknown`으로 보류)."""
        unchecked = sorted(set(self.enabled_services()) - USAGE_CHECKED_SERVICES)
        if unchecked:
            raise CloudUnavailable(f"identity_usage_unverifiable:{len(unchecked)}")
        users = []
        for d in self._list(f"{self._p}/aggregated/instances", "items"):
            if any(isinstance(s, dict) and s.get("email") == email for s in d.get("serviceAccounts", [])):
                users.append(f"instance:{d.get('name', '')}")
        return sorted(users)

    # ---- 바꾸는 호출(모두 이름 가드) ----------------------------------------------------------------
    def stop(self, resource_id: str) -> None:
        self._guard_name(resource_id)
        self._wait(self._call("POST", f"{self._z}/instances/{resource_id}/stop", mutating=True))

    def start(self, resource_id: str) -> None:
        self._guard_name(resource_id)
        self._wait(self._call("POST", f"{self._z}/instances/{resource_id}/start", mutating=True))

    def set_tag(self, resource_id: str, key: str, value: str) -> None:
        self._guard_name(resource_id)
        res = self.get(resource_id)
        if res.kind == "role":
            raise NotSupported("service_account_labels")
        path = {"instance": f"{self._z}/instances/{resource_id}", "volume": f"{self._z}/disks/{resource_id}",
                "snapshot": f"{self._p}/global/snapshots/{resource_id}"}[res.kind]
        cur = self._call("GET", path)
        labels = dict(cur.get("labels") or {})
        labels[label_key_safe(key)] = label_safe(value)
        self._wait(self._call("POST", f"{path}/setLabels", {"labels": labels, "labelFingerprint": cur.get("labelFingerprint", "")},
                              mutating=True))

    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        self._guard_name(volume_id)
        name = f"{NAME_PREFIX}snap-{secrets.token_hex(6)}"
        self._before_create("snapshot", name)
        tags = dict(tags or {})
        body = {"name": name, "labels": {**{label_key_safe(k): label_safe(v) for k, v in tags.items()}, **self.run_labels},
                "description": _TAGS_IN_DESC + json.dumps(tags, ensure_ascii=False, sort_keys=True)}
        self._wait(self._call("POST", f"{self._z}/disks/{volume_id}/createSnapshot", body, mutating=True))
        return name

    def start_restore_check(self, snapshot_id: str) -> str:
        """스냅샷으로 임시 디스크(`sg-restore-…`)를 만든다. 결과는 `restore_check_status`가 읽고, 확인 뒤 임시 디스크를 지운다."""
        self._guard_name(snapshot_id)
        snap = self._call("GET", f"{self._p}/global/snapshots/{snapshot_id}")
        task = f"{NAME_PREFIX}restore-{secrets.token_hex(4)}"
        self._before_create("disk", task)
        body = {"name": task, "sourceSnapshot": f"projects/{self.cfg.project}/global/snapshots/{snapshot_id}",
                "labels": {"env": "test", "sg-restore-check": "true", **self.run_labels}}
        self._restore[task] = {"size": int(snap.get("diskSizeGb", 0) or 0), "result": None}
        try:
            self._wait(self._call("POST", f"{self._z}/disks", body, mutating=True))
        except CloudError:
            self._restore[task]["result"] = RestoreCheck("FAILED", "shallow", "restore_disk_create_failed")
            self.leftovers.append(task)                    # 만들어졌는지 모른다 — 정리 대상에 남긴다
        return task

    def restore_check_status(self, task_id: str) -> RestoreCheck:
        t = self._restore.get(task_id)
        if t is None:
            return RestoreCheck("FAILED", "shallow", "unknown_task")
        if t["result"] is not None:
            return t["result"]
        try:
            d = self._call("GET", f"{self._z}/disks/{task_id}")
        except NotFound:
            t["result"] = RestoreCheck("FAILED", "shallow", "restore_disk_missing")
            return t["result"]
        status = str(d.get("status", "")).upper()
        if status in ("CREATING", "RESTORING"):
            return RestoreCheck("RUNNING", "shallow")
        if status != "READY" or int(d.get("sizeGb", 0) or 0) < t["size"]:
            t["result"] = RestoreCheck("FAILED", "shallow", f"restore_disk_{status.lower() or 'unknown'}")
        else:
            t["result"] = RestoreCheck("SUCCEEDED", "shallow")
        try:                                               # 확인을 마쳤으면 임시 디스크를 지운다. 못 지우면 정리 대상에 남긴다(결과는 그대로)
            self._wait(self._call("DELETE", f"{self._z}/disks/{task_id}", mutating=True))
        except CloudError:
            self.leftovers.append(task_id)
        return t["result"]

    def delete(self, resource_id: str, kind: str | None = None) -> None:
        self._guard_name(resource_id)
        k = kind or self.get(resource_id).kind
        if k == "instance":
            self._wait(self._call("DELETE", f"{self._z}/instances/{resource_id}", mutating=True))
        elif k == "volume":
            self._wait(self._call("DELETE", f"{self._z}/disks/{resource_id}", mutating=True))
        elif k == "snapshot":
            self._wait(self._call("DELETE", f"{self._p}/global/snapshots/{resource_id}", mutating=True))
        elif k == "role":
            self._call("DELETE", f"{IAM}/projects/{self.cfg.project}/serviceAccounts/{resource_id}", mutating=True)
        else:
            raise NotSupported(k)

    # ---- 만들기(1단계: 서버·디스크, 모의 시험만) ------------------------------------------------------------
    def _create_name(self, name: str, short: str) -> str:
        name = name or f"{NAME_PREFIX}{short}-{secrets.token_hex(6)}"
        if len(name) > 63 or not _NAME.fullmatch(name):
            raise AccessDenied("name_guard")               # `_guard_name`은 `@` 앞과 63자까지만 본다(서비스 계정 이메일용) — 만들 이름은 전체를 따로 검사한다
        self._guard_name(name)
        return name

    def create(self, spec: Any) -> str:
        """서버(`instance`)·디스크(`volume`)를 만들고 이름(=자원 ID)을 돌려준다. 다른 종류·허용 목록 밖의 인자와 값은 **이름을 알리기 전·전송 전에**
        거부한다. 응답 유실·5xx는 「반영 여부 모름」(`CloudTimeout`), 같은 이름이 있으면 `AlreadyExists`다(포트 계약).
        - 서버: 정한 이미지(`BOOT_IMAGE`)의 부트 디스크(서버와 함께 지워짐), 기본 네트워크에 **공인 IP 없이**, 서비스 계정 없이, 프로젝트 SSH 키 막음.
          `data_volume_gb`가 있으면 `<이름>-data` 디스크를 더하고 서버를 지워도 남긴다(AWS 어댑터와 같음 — 정리·백업 판단 대상).
          `public_ip`는 거짓만 받는다 — 접속 방식은 다음 단계에서 정한다.
        - 디스크: `size_gb`(기본 `DISK_GB[0]`), 승인 영역에만."""
        kind = getattr(spec, "kind", None)
        if not isinstance(spec, ResourceSpec) or kind not in _CREATE_PARAMS:
            raise NotSupported(f"create:{kind if isinstance(kind, str) else '?'}")
        extra = sorted(set(spec.params) - _CREATE_PARAMS[kind])
        if extra:
            raise NotSupported(f"create_param:{extra[0]}")
        p = spec.params
        labels = {**_create_labels(spec.tags), **self.run_labels}
        description = _TAGS_IN_DESC + json.dumps(dict(spec.tags), ensure_ascii=False, sort_keys=True)
        if len(description) > MAX_DESCRIPTION:
            raise NotSupported("tags_too_long")
        if kind == "volume":
            name = self._create_name(spec.name, "disk")
            body: dict[str, Any] = {"name": name, "sizeGb": str(_disk_gb(p.get("size_gb", DISK_GB[0]))), "labels": labels,
                                    "description": description}
            self._before_create("disk", name)
            self._wait(self._call("POST", f"{self._z}/disks", body, mutating=True))
            return name
        name = self._create_name(spec.name, "vm")
        machine = p.get("instance_type", DEFAULT_MACHINE_TYPE)
        if machine not in MACHINE_TYPES:
            raise NotSupported("machine_type")
        if p.get("public_ip", False) is not False:
            raise NotSupported("public_ip")
        disks: list[dict[str, Any]] = [{"boot": True, "autoDelete": True,
                                        "initializeParams": {"sourceImage": BOOT_IMAGE, "labels": labels, "description": description}}]
        data_name = None
        if "data_volume_gb" in p:
            data_name = self._create_name(f"{name}-data", "disk")
            disks.append({"boot": False, "autoDelete": False, "initializeParams": {
                "diskName": data_name, "diskSizeGb": str(_disk_gb(p["data_volume_gb"])), "labels": labels,
                "description": description}})                                       # 서버를 지워도 남는 디스크라 원래 태그를 디스크 자신의 설명에도 싣는다
        body = {"name": name, "machineType": f"zones/{self.cfg.zone}/machineTypes/{machine}", "labels": labels,
                "description": description, "disks": disks,
                "networkInterfaces": [{"network": "global/networks/default"}],      # accessConfigs 없음 = 공인 IP 없음
                "serviceAccounts": [],                                                # 서버에 클라우드 자격을 주지 않는다
                "metadata": {"items": [{"key": "block-project-ssh-keys", "value": "true"}]}}
        self._before_create("instance", name)
        if data_name:
            self._before_create("disk", data_name)
        self._wait(self._call("POST", f"{self._z}/instances", body, mutating=True))
        return name

    # ---- 지원하지 않는 것 --------------------------------------------------------------------------

    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str:
        raise NotSupported("db")

    def list_db_snapshots(self, db_instance_id: str | None = None) -> list[Any]:
        return []

    def start_db_restore_check(self, snapshot_id: str) -> str:
        raise NotSupported("db")

    def db_restore_check_status(self, task_id: str) -> RestoreCheck:
        raise NotSupported("db")


def _reason(data: dict[str, Any]) -> str:
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return ""
    errs = err.get("errors") or []
    first = errs[0] if errs and isinstance(errs[0], dict) else {}
    return str(first.get("reason") or err.get("status") or "")


def _classify(status: int, data: dict[str, Any], mutating: bool) -> CloudError:
    """HTTP 응답 → 포트 오류. 바꾸는 호출의 5xx·429·3xx는 **반영 여부 모름**(`CloudTimeout`) — 성공으로도 실패로도 세지 않는다."""
    reason = _reason(data)
    if status == 404:
        return NotFound(f"http_404:{reason}")
    if status in (401, 403):
        return AccessDenied(f"http_{status}:{reason}")
    if status == 400 and "inuse" in reason.lower().replace("_", ""):
        return ResourceInUse(f"http_400:{reason}")
    if status == 409 and "alreadyexists" in reason.lower().replace("_", ""):
        return AlreadyExists(f"http_409:{reason}")
    if mutating and (status == 429 or status >= 500 or 300 <= status < 400):
        return CloudTimeout(f"http_{status}:{reason}")
    return CloudUnavailable(f"http_{status}:{reason}")


def _classify_op(code: str) -> CloudError:
    c = code.upper()
    if "IN_USE" in c:
        return ResourceInUse(f"op:{c}")
    if "NOT_FOUND" in c:
        return NotFound(f"op:{c}")
    if "PERMISSION" in c or "FORBIDDEN" in c:
        return AccessDenied(f"op:{c}")
    if "ALREADY_EXISTS" in c:
        return AlreadyExists(f"op:{c}")
    return CloudUnavailable(f"op:{c}")


def gcp_identity_users(cloud: Any, role_id: str) -> list[str]:
    """GCP: 이 서비스 계정을 쓰는 곳. 확인할 수 없으면 `CloudError`를 낸다 — 게이트는 보류로 다룬다(fail-closed)."""
    fn = getattr(cloud, "service_account_users", None)
    if fn is None:
        raise CloudUnavailable("identity_users_unsupported")
    return list(fn(role_id))


GCP = ProviderProfile(name="gcp", identity_users=gcp_identity_users, leftover_log_prefixes=(), volume_safety_nets=False, backup_lock=False)   # Recycle Bin·붙임 기록은 AWS 개념
