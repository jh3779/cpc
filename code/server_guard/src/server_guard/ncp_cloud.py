"""NCP 탐침 — Server(VPC) API로 서버·블록 스토리지·스냅샷을 조회한다. 제품 지원 범위는 AWS다.

2026-12-22 시험 계정에서 조회와 서버 정지·시작·반납, 태그 추가, 스냅샷 생성·삭제, 임시 볼륨을 이용한 얕은 복원 확인을 관측했다.
근거는 docs/06_qa-release/NCP-실행시험-기록-20261222.md 0·6·7절이다. 비용·최소 권한·접속 신호의 범위는 8절에 남아 있다.
현재 승인 계정과 키 소유자를 독립적으로 대조할 수 없어 변경 메서드는 전송 전 거부한다. 아래 변경 절차는 시험 대역에서만 검증한다.
스냅샷 만들기·복원의 API 이름·파라미터는 문서에 있다(`createBlockStorageSnapshotInstance`·`createBlockStorageInstance`의 `blockStorageSnapshotInstanceNo`),
**스냅샷에는 태그를 만들 때 지정할 수 없어** 백업 증명은 설명 필드에 싣고(`_proof_encode`), 복원 확인은 KVM만 한다(XEN은 서버 번호가 필수) — 판정 깊이는 `shallow`이고 비용은 확인되지 않았다 ⬜. 게이트는 만드는 쪽에 항상 태그를 싣는다.
태그를 쓰는 호출은 정리 범위(`env=test`)를 정하므로 잘못 붙이면 범위가 넓어진다 — 그래서 더하기만 하고 덮어쓰지 않는다(아래 알려진 한계).

안전 규칙(GCP 어댑터와 같은 구조, DEC-006 보탬 3 — 우리가 만들지 않은 계정)
- **실행 범위**: 승인 계정을 독립적으로 대조할 수 없어 기본 HTTP 전송은 조회 전용이다. 변경 시험은 전송 대역에서만 수행한다.
- **가드**: `SERVER_GUARD_ALLOW_REAL_NCP=1`이고 접근 키·비밀 키가 있고 승인한 리전일 때만 만들어진다. 아니면 서명하기 전·네트워크를 부르기 전에 `NcpGuardError`.
  키 값은 `repr`·오류 메시지·기록 어디에도 내지 않는다.
- **Server API는 GET만 쓴다**: 문서가 가이드를 GET 기준으로 적었다. 바꾸는 호출도 문서가 허용한 GET을 쓴다 — 응답이 유실되면 반영 여부를 모른다(`CloudTimeout`).
  Resource Manager(`NcpResourceTags`)만 POST(JSON)다 — 서명 문자열에는 본문이 들어가지 않고 URI에는 쿼리가 없다(문서·SDK에서 읽은 해석 ⬜).
- **이름 가드**: 바꾸는 호출은 자원의 **이름**이 `sg-`로 시작할 때만 한다. NCP 자원 ID는 숫자라서 이름을 먼저 읽어 확인한다(호출 전 거부, 1겹째).
- **반납 보호**: 서버의 `isProtectServerTermination`·블록 스토리지의 `isReturnProtection`이 **거짓이 아니면**(켜짐·읽지 못함) 지우지 않는다(`NotPermitted`) — 이 어댑터는 보호를 켜지도 풀지도 않는다.
- **끝까지 읽지 못한 목록을 전체로 쓰지 않는다**: NCP 목록은 `pageSize` 기본값이 1이라 안 주면 한 건만 온다 — 항상 명시하고, 전체 건수에 못 미치면 실패한다.
  문서가 `pageNo`를 「첫 쪽은 0 또는 1」이라 적었으므로 **1부터** 센다(0으로 시작하면 1쪽이 첫 쪽과 같아 건이 겹칠 수 있다). 쪽 사이에 같은 번호가 다시 나오면 실패한다.
- **리디렉션을 따라가지 않는다**(인증 헤더가 다른 곳으로 가지 않게).

- **`NotFound`는 200 응답의 빈 목록에서만 난다**: 읽기의 HTTP 404는 `CloudUnavailable`이다(경로·게이트웨이 문제일 수 있다 — 「자원 없음」으로 읽으면 삭제 못 한 것을 삭제했다고 보고한다).
- **작업 상태(`…Operation`)를 모르면 건드리지 않는다**: 필드가 없거나 모양이 틀리면 `operation_unknown`. 유휴 값은 `NULL`(문서 예시)만 인정한다 ⬜(실제 값은 `ncp_live`가 관측).
- 오류 본문의 코드 칸은 **숫자 1~8자리**일 때만 쓴다(문서의 코드는 모두 숫자) — 아니면 `unparsable`(서버가 넣은 자원 이름·번호가 메시지에 새지 않게). 응답 본문의 `NaN`·`Infinity`는 읽을 수 없는 본문이다.
- **호출 전 거절은 `NotSent`(`AccessDenied`의 하위)로 낸다**: 이름 가드·반납 보호·작업 상태 모름·확인 단계 읽기 실패·자원 없음. 실행기는 `AccessDenied`를 「호출이 일어나지 않았다」로 읽어 승인을 풀고,
  `CloudUnavailable`은 「나갔을 수 있다」로 닫는다 — 이 어댑터는 호출 기록 조회가 없어(`delete_calls`는 `NotSupported`) 후자는 사람이 풀 수 없다. 핵심에 「호출 전 거절」 전용 예외가 생기면 바꾼다(소유자 결정 ⬜).
  바꾸는 호출을 **보낸 뒤**의 실패(읽기 실패 포함)는 모두 `CloudTimeout`(반영 여부 모름)이다. `stop`도 같은 확인 단계를 거친 뒤에만 호출한다.
- **확실한 거절은 `Rejected`(`NotSent`의 하위)**: 바꾸는 호출에 서비스가 **읽을 수 있는 숫자 코드**로 답했고(HTTP 4xx(404·408·429 제외) 또는 200 + `returnCode`≠0) 코드표에 없는 값이어도 반영되지 않았다고 본다 —
  `CloudUnavailable`로 내면 실행기가 의도를 `dispatching`으로 남겨 그 자원이 영영 잠긴다. 5xx·429·408·3xx·코드를 읽을 수 없는 4xx·404는 그대로 「모름」이다.
  서비스가 비동기 처리 뒤에 4xx를 낼 수 있는지·접수 응답이 대상 번호를 담는지·반납된 서버가 목록에서 사라지는지는 문서에 없다 ⬜(`ncp_live`의 「읽기 밖」 항목).
- **전송층**: 응답 전체에 시간 상한이 있다(소켓 읽기마다가 아니다). 상태 줄이 깨졌거나 본문이 잘린 응답(`http.client.HTTPException`)은 `NetError`, 너무 깊게 중첩된 JSON은 읽을 수 없는 본문이다.
  가드를 거친 설정이라도 리전은 생성자에서 다시 확인하고, 호출자의 `params`는 `regionCode`를 덮어쓰지 못한다. 읽을 수 없는 행(객체가 아님)이 있는 목록은 실패한다(버리면 「0건」으로 읽힌다).
- 태그 키: NCP는 대소문자를 구분하지 않는다(문서)지만 **보존 표시(`keep`)만** 대소문자를 무시하고 합친다 — 놓치면 지우면 안 되는 것을 지울 수 있다. 범위 키(`env`)는 철자 그대로다:
  소문자로 합치면 `ENV=test`가 정리 범위로 들어와 **범위가 넓어진다**(어긋나면 범위 밖 = 닫힌 쪽). 값의 대소문자는 그대로다 — `keep=True`를 보존 표시로 칠지는 소유자 결정 ⬜.

알려진 한계(게이트가 닫힌 쪽으로 읽는다)
- 호출 전 거절(`NotSent`·`Rejected`)이 감사 기록에서는 고정 코드 `access_denied`로 보이고 사유(`precheck:…`·서비스 코드)가 남지 않는다 — 실행기(`executor.py`)의 고정 `Decision` 때문이며 핵심에 「호출 전 거절」 전용 예외가 생길 때 함께 풀린다(소유자 결정 ⬜).
- 실행기는 `stop` 호출 전에 `called=True`를 세운다 — 어댑터가 사전 확인에서 이미 `NSTOP`이라 호출 없이 돌아오면 그 사이 남이 멈춘 서버를 우리가 멈춘 것으로 기록할 수 있다. 현재 실제 중지·시작은 모두 차단한다.
- 서버 반납(`delete`)은 붙은 추가 블록 스토리지를 어댑터 안에서 확인하지 않는다 — 서비스의 거부에 기댄다(그 거절 코드는 아직 못 봤다 ⬜ — 일반 거절 `Rejected`로 읽힌다). 부팅 볼륨도 목록에 나오는지 몰라 「볼륨이 있으면 거부」로 막지 못했다(모두 막힌다). 게이트 경로는 `volume_ids`로 백업을 검사한다.
- 목록 응답에 **태그가 없다** → 기본은 `tags={}`. `NcpResourceTags`를 `tag_source`로 넘기면 Resource Manager(v1, POST)에서 읽어 합친다 —
  서버(`VPCServer`/`Server`)와 블록 스토리지(`VPCServer`/`Storage`, 2026-12-22 실호출)만 이름을 알아 스냅샷은 `{}`(= 범위 밖, 닫힌 쪽)다 ⬜.
  자원을 만든 직후에는 Resource Manager에 늦게 보여(관측) 그동안도 `{}`다 — 같은 닫힌 쪽.
- 서버 응답에는 블록 스토리지 번호가 없다 → 서버의 `volume_ids`는 서버마다 **필터 조회를 한 번 더** 해서 채우고(실패하면 목록이 실패 — 「볼륨 없음」으로 읽지 않는다),
  필터 결과의 각 행이 그 서버의 번호(`serverInstanceNo`)를 담고 있는지 대조한다(다르거나 없으면 `filter_ignored`). 붙은 볼륨 응답에는 연결 서버 번호가 있다(2026-12-22 실호출, Micro 서버 1대) —
  볼륨의 `attached_to`는 그 번호다(없으면 `None` = 붙지 않았거나 모름, 숫자가 아니면 `bad_response`). 필터가 실제로 걸러 내는지는 서버·볼륨이 둘 이상일 때만 가려진다 ⬜.
- 서버의 활동 신호는 읽지 않는다(`last_activity_at=None`) — 중지 직전 재확인은 `activity_unknown`으로 보류한다.
- 블록 스토리지의 반납 보호는 모델(`Volume`)에 필드가 없어 **게이트가 보지 못한다** — 어댑터의 `delete`가 직접 거부한다(핵심 모델 변경 ⬜).
- `totalRows`는 문서가 「페이징 처리 요청의 경우 전체 개수」라 적었다(확정, 실호출 ⬜) — 쪽이 꽉 찼으면 다음 쪽을 읽고, 짧은 쪽이 오면 `totalRows`와 맞는지 확인한다.
- 서버의 `uptime`은 문서가 「업타임」이라고만 적고 뜻을 정의하지 않는다(예시에서 `createDate`보다 뒤). 2026-12-22 콘솔에서 정지→시작을 한 번 해 본 결과 정지 중에는 값이 바뀌지 않고
  시작하면 활동 이력의 시작 이벤트와 같은 분으로 리셋됐다 — 그래서 `last_started_at`으로 읽는다(안정된 `running`·`stopped`일 때만). 읽지 못하거나 생성 시각보다 앞선 값, 바뀌는 중인
  서버는 `None`(모름 → 게이트 `start_time_unknown` 보류)이다. 한 사이클뿐인 관찰이고 서버 안 재부팅·콘솔 재시작은 시험하지 않았다 ⬜.
  게이트는 이 값으로 「승인 뒤에 켠 적 없음」을 보고, 접속 신호(`access_events`)는 활동 이력 읽기 도구(`activity_source`)를 받았을 때만 읽는다 — 이름 목록이 아니라 출처가 `SYSTEM`이 아닌 이벤트를
  모두 센다(아래 `access_events`). 도구가 없으면 서버 삭제는 `activity_unknown`으로 보류된다. 서버 안 SSH는 이 이력에 없다.
- **대역 시험의 태그 쓰기(`set_tag`)**는 `tag_writer`(Resource Manager `POST /api/v1/resource-tags`, 2026-12-22 시험 기록 6절)를 받았을 때만 된다: 더하기만 하고 이미 있는 키를 다른 값으로 덮어쓰지 않으며(`keep=true`로 덮는 것만 허용),
  이름 가드(`sg-`)·Resource Manager 항목(NRN) 확인을 거치고, 보낸 뒤 다시 읽어 확인한다. 만들 때 태그를 싣는 방법은 VPC 생성 API에 없다(만든 뒤에 붙인다).
- 블록 스토리지 `blockStorageSize`의 단위를 문서가 말하지 않는다(예시 값 10737418240) ⬜ — 2^30 이상이면 바이트로 보고 GiB로 바꾼다."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import threading
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from .model import Event, Instance, Resource, RestoreCheck, Snapshot, Volume
from .port import (AccessDenied, AmbiguousResource, CloudError, CloudTimeout, CloudUnavailable, NotFound, NotPermitted, NotSupported,
                   ResourceInUse)
from .provider_profile import ProviderProfile
from .stop_proof import INSTANCE_TAG, STARTED_TAG

ENV_ALLOW = "SERVER_GUARD_ALLOW_REAL_NCP"
ENV_ACCESS_KEY = "SERVER_GUARD_NCP_ACCESS_KEY"
ENV_SECRET_KEY = "SERVER_GUARD_NCP_SECRET_KEY"
ENV_REGION = "SERVER_GUARD_NCP_REGION"
DEFAULT_REGION = "KR"
APPROVED_REGIONS = frozenset({"KR"})                    # 한국 리전만. 넓히려면 결정 기록을 먼저 고친다
NAME_PREFIX = "sg-"
HOST = "https://ncloud.apigw.ntruss.com"
VSERVER = "/vserver/v2"
PAGE_SIZE = 1000                                        # 문서가 허용하는 최대(1~1000). 기본값이 1이라 항상 명시한다
MAX_PAGES = 50                                          # 이보다 길면 목록이 잘린 것으로 보고 실패한다(fail-closed)
MAX_BODY = 5 * 1024 * 1024

# 응답 코드 → 포트 오류. **실계정(VPC)에서 관측한 코드만** 매핑한다(2026-12-22): 반납 보호가 켜진 서버의 반납(실행 중·정지 모두) `1101007`,
# 생성 직후 볼륨 작업(`OPTMZ`) 중의 정지 `3001008`. Classic 문서의 `21001`·`24073`·`10501`은 VPC에서 다른 뜻일 수 있어 매핑하지 않는다 — 일반 거절(`Rejected`)이다.
# 추가 볼륨·공인 IP가 붙은 서버의 반납 거절 코드는 아직 보지 못했다 ⬜. 그 밖의 숫자 코드(예 `1101064` Micro를 시간 요금제로 생성, `1101006` 이미 같은 보호 상태)도 일반 거절이다.
# 모르는 코드는 「실패」로 둔다(성공으로 읽지 않는다).
_PROTECTED_CODES = frozenset({"1101007"})               # 반납 보호가 켜져 있어 반납하지 못함(관측)
_IN_USE_CODES = frozenset({"3001008"})                  # 스토리지를 조작하는 중이라 지금은 못 함(관측: 생성 직후 정지) — 나중에 다시
_NAME_OK = re.compile(r"[a-z0-9-]{3,63}")
_ID = re.compile(r"[0-9]{1,20}")


class NotSent(AccessDenied):
    """바꾸는 호출을 **보내기 전에** 멈췄다(확인 단계의 읽기 실패·작업 상태 모름·자원 없음). 실행기는 `AccessDenied`를 「호출이 일어나지 않았다」로 읽어 승인을 풀어 준다.
    `CloudUnavailable`로 내면 「나갔을 수 있다」로 닫혀 사람이 풀 수 없다(이 어댑터에는 호출 기록 조회가 없다). 핵심 쪽에 「호출 전 거절」 예외가 생기면 그것으로 바꾼다 ⬜."""


class Rejected(NotSent):
    """바꾸는 호출에 서비스가 **읽을 수 있는 숫자 오류 코드로 거절**했다(HTTP 4xx(404·408·429 제외) 또는 200 + `returnCode`≠0). 호출은 반영되지 않았다고 본다 —
    이것을 `CloudUnavailable`(「나갔을 수 있다」)로 내면 실행기가 의도를 `dispatching`으로 남겨 그 자원이 영영 잠긴다(이 어댑터는 호출 기록 조회가 없다).
    서비스가 비동기 처리 뒤에 4xx를 낼 수 있는지는 문서에 없다 ⬜ — 다시 승인받아도 같은 거절이 나오고, 삭제는 되풀이해도 `NotFound`로 끝나 해롭지 않다."""


class NcpGuardError(ValueError):
    """가드가 막았다(승인 표시·키·리전). 네트워크를 부르기 전에 난다. 메시지에 키 값을 넣지 않는다."""


Transport = Callable[..., "tuple[int, dict[str, Any]]"]      # (method, url, headers, timeout[, body]) — 본문은 POST(Resource Manager)에서만 넘긴다


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 — urllib 시그니처
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


class NetError(Exception):
    """응답을 받지 못했다(연결·시간 초과). 요청이 반영됐는지는 모른다."""


def _no_constant(name: str) -> Any:
    raise ValueError(name)                                 # `NaN`·`Infinity` 리터럴은 숫자가 아니다 — 읽을 수 없는 본문으로 다룬다


def _read_capped(resp: Any, deadline: float) -> bytes:
    """본문을 `MAX_BODY + 1`바이트까지, `deadline`(monotonic) 안에서만 읽는다. 넘으면 `NetError`(응답을 다 받지 못했다)."""
    chunks: list[bytes] = []
    got = 0
    while got <= MAX_BODY:
        if time.monotonic() > deadline:
            raise NetError("Timeout")
        chunk = getattr(resp, "read1", resp.read)(min(65536, MAX_BODY + 1 - got))      # `read(n)`은 n바이트가 찰 때까지 막힌다 — 한 번에 온 만큼만 받고 시계를 다시 본다
        if not chunk:
            break
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


_READ_OPERATIONS = frozenset({"getServerInstanceList", "getBlockStorageInstanceList",
                              "getBlockStorageSnapshotInstanceList"})


def http_transport(method: str, url: str, headers: dict[str, str], timeout: float, body: bytes | None = None) -> tuple[int, dict[str, Any]]:
    """기본 전송. 상태 코드와 JSON 본문을 돌려주고 HTTP 오류도 예외로 던지지 않는다(어댑터가 분류한다). 리디렉션은 따라가지 않고 그 상태 코드를 돌려준다."""
    if (method, url.partition("?")[0]) not in _READ_ENDPOINTS:
        raise NotSent("account_not_verified")
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    deadline = time.monotonic() + timeout                  # 소켓 시간 제한은 읽기 한 번마다라 바이트를 천천히 흘리면 끝나지 않는다 — 응답 전체에 상한을 둔다
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = _read_capped(r, deadline)
            status = r.status
    except urllib.error.HTTPError as e:
        try:
            raw = _read_capped(e, deadline)
        except NetError:
            raise
        except Exception:                                  # noqa: BLE001 — 본문을 못 읽어도 상태 코드로 분류한다
            raw = b""
        status = e.code
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:     # 상태 줄이 깨졌거나(BadStatusLine) 본문이 잘린(IncompleteRead) 응답은 OSError가 아니다
        raise NetError(type(e).__name__) from None
    if len(raw) > MAX_BODY:
        return 502, {}
    try:
        parsed = json.loads(raw, parse_constant=_no_constant) if raw else {}
    except (ValueError, RecursionError):
        parsed = {}                                        # XML 등 JSON이 아닌 본문, 너무 깊게 중첩된 본문 — 어댑터는 항상 JSON을 요청한다
    return status, parsed if isinstance(parsed, dict) else {}


def sign(method: str, uri: str, timestamp_ms: str, access_key: str, secret_key: str) -> str:
    """`x-ncp-apigw-signature-v2` 값. 문서: `METHOD + " " + URI + "\\n" + TIMESTAMP + "\\n" + ACCESS_KEY`를 비밀 키로 HmacSHA256한 뒤 Base64.
    `uri`는 **호스트를 뺀 경로 + 쿼리 문자열**이다(문서 예시에서 읽은 해석 ⬜ — 실제 호출로 확인하지 못했다). 보낸 쿼리와 정확히 같아야 한다."""
    message = f"{method} {uri}\n{timestamp_ms}\n{access_key}"
    digest = hmac.new(secret_key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


_GUARDED = object()                                      # config_from_env만 붙이는 표식 — 직접 만든 NcpConfig로는 어댑터가 동작하지 않는다


@dataclass(frozen=True)
class NcpConfig:
    region: str = DEFAULT_REGION
    access_key: str = field(default="", repr=False)
    secret_key: str = field(default="", repr=False)
    guard: object = field(default=None, repr=False, compare=False)

    def __repr__(self) -> str:                             # 키를 기록·출력에 내지 않는다
        return f"NcpConfig(region={self.region!r})"


def _check_config(config: Any) -> None:
    """가드를 거친 설정만 받는다. `dataclasses.replace`는 가드 표식을 그대로 복사하므로 승인 리전을 다시 확인한다."""
    if not isinstance(config, NcpConfig) or config.guard is not _GUARDED or config.region not in APPROVED_REGIONS:
        raise NcpGuardError("가드를 거친 설정이 필요합니다(config_from_env로 만든다).")


def config_from_env(env: dict[str, str] | None = None) -> NcpConfig:
    """가드: 승인 표시 → 키 두 개 → 승인 리전. 하나라도 어긋나면 네트워크 전에 멈춘다."""
    e = os.environ if env is None else env
    if e.get(ENV_ALLOW) != "1":
        raise NcpGuardError(f"실제 NCP 호출 승인 표시({ENV_ALLOW}=1)가 없습니다.")
    ak, sk = e.get(ENV_ACCESS_KEY, ""), e.get(ENV_SECRET_KEY, "")
    if not re.fullmatch(r"\S{8,128}", ak) or not re.fullmatch(r"\S{8,128}", sk):
        raise NcpGuardError(f"{ENV_ACCESS_KEY}·{ENV_SECRET_KEY}가 비었거나 형식이 틀렸습니다.")
    region = e.get(ENV_REGION, DEFAULT_REGION)
    if region not in APPROVED_REGIONS:
        raise NcpGuardError("승인한 리전이 아닙니다.")
    return NcpConfig(region=region, access_key=ak, secret_key=sk, guard=_GUARDED)


def _ts(text: Any) -> datetime:
    """`2025-06-11T17:00:14+0900`(오프셋에 콜론 없음). 읽지 못하면 실패한다 — 생성 시각을 모르는 자원을 「오래됨」으로 읽으면 안 된다."""
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):         # 0001-01-01처럼 UTC로 바꾸면 범위를 벗어나는 시각도 읽지 못한 시각이다
        raise CloudUnavailable("created_at_unreadable") from None


def _started_at(d: dict[str, Any], created: datetime, state: str, op: str) -> datetime | None:
    """서버의 마지막 시작 시각 — `uptime`(2026-12-22 콘솔 정지→시작 한 사이클: 정지 중 불변, 시작하면 시작 이벤트와 같은 분으로 리셋). 모르면 `None` —
    게이트가 `start_time_unknown`으로 보류한다. 값을 잘못 채우는 쪽이 위험하다(승인 뒤에 켠 서버를 못 알아본다).
    읽지 못하거나 말이 안 되는 값(생성 시각보다 앞)과, 관측한 적 없는 바뀌는 중의 상태(작업 코드가 유휴 `NULL`이 아닌 것 포함 — 재시작 중처럼 상태 이름은 그대로인 작업이 있다)는
    모두 「모름」이다. 한 서버의 값이 나빠도 목록은 실패하지 않는다."""
    if state not in ("running", "stopped") or op != "NULL":
        return None
    try:
        started = _ts(d.get("uptime"))
    except CloudUnavailable:
        return None
    return started if started >= created else None


def _code(d: dict[str, Any], key: str) -> str:
    v = d.get(key)
    return str(v.get("code", "")) if isinstance(v, dict) else ""


def _idle(d: dict[str, Any], key: str) -> bool:
    """작업 상태가 「없음(`NULL`)」인가. 필드가 없거나 모양이 틀리면 **모른다** → 예외 — 「작업 중 아님」으로 읽으면 연결·삭제 중인 자원을 건드린다."""
    v = d.get(key)
    if not isinstance(v, dict) or not isinstance(v.get("code"), str) or not v["code"]:
        raise CloudUnavailable("operation_unknown")
    return v["code"] == "NULL"


def _gb(value: Any) -> int:
    try:
        ok = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value >= 0
    except OverflowError:                                  # 10**400은 float로 바꿀 수 없다
        ok = False
    if not ok:
        raise CloudUnavailable("bad_response")             # 크기를 모르는 볼륨을 0GB로 읽지 않는다(ValueError로 새지도 않는다)
    n = int(value)
    return n // (1 << 30) if n >= (1 << 30) else n        # 단위 ⬜ — 모듈 설명 참고


_SAFE_CODE = re.compile(r"[0-9]{1,8}")                  # 문서의 코드(0·210·20000·21001)는 모두 숫자다 — 문자가 섞이면 자원 이름일 수 있다(코드가 문자를 쓰면 `unparsable`로 보이지만 어댑터는 숫자 코드만 매핑하므로 닫힌 쪽)


def error_code(data: Any) -> str:
    """오류 코드. 코드처럼 생기지 않은 값(긴 문장·객체)은 `unparsable`로 바꾼다 — 서버가 코드 칸에 넣은 자원 이름·번호가 메시지·출력에 새지 않게."""
    c = _error_code(data)
    return c if c == "" or _SAFE_CODE.fullmatch(c) else "unparsable"


def _error_code(data: Any) -> str:
    """오류 본문의 코드. 문서마다 모양이 셋이다 — `error.errorCode`(공통 오류 문서)·`responseError.returnCode`·`…Response.returnCode`(Server)·`status.code`(공통 레거시). 메시지는 읽지 않는다."""
    if not isinstance(data, dict):
        return ""
    err = data.get("error")
    if isinstance(err, dict):
        return str(err.get("errorCode", ""))
    resp = data.get("responseError")
    if isinstance(resp, dict):
        return str(resp.get("returnCode", ""))
    st = data.get("status")                                # 공통 레거시 응답 모양(`status.code` — 성공 예시가 20000)
    if isinstance(st, dict) and "code" in st:
        return str(st["code"])
    for v in data.values():
        if isinstance(v, dict) and "returnCode" in v:
            return str(v["returnCode"])
    return ""


_LONG_NUMBER = re.compile(r"[0-9]{6,}")                   # 자원·계정 번호
_LONG_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{16,}")        # 키·토큰·긴 이름 — 서비스가 되돌려 보내는 값이 출력에 새지 않게
SHAPE_MAX = 800


def _shape_key(k: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "?", str(k))[:60]


def _shape(v: Any, depth: int) -> str:
    if isinstance(v, dict):
        if depth >= 3:
            return "{…}"
        return "{" + ", ".join(f"{_shape_key(k)}: {_shape(x, depth + 1)}" for k, x in list(v.items())[:12]) + "}"
    if isinstance(v, list):
        if depth >= 3:
            return "[…]"
        return "[" + ", ".join(_shape(x, depth + 1) for x in v[:3]) + (f", …(+{len(v) - 3}건)" if len(v) > 3 else "") + "]"
    if isinstance(v, (bool, int, float)) or v is None:
        return _LONG_NUMBER.sub("<번호>", str(v))                  # 숫자·참거짓·없음은 따옴표 없이(문장과 구별)
    text = "".join(ch if ch.isprintable() else " " for ch in str(v))
    return '"' + _LONG_TOKEN.sub("<긴값>", _LONG_NUMBER.sub("<번호>", text))[:160] + '"'


def error_shape(status: int, data: Any) -> str:
    """거절·이상 응답의 **가린 요약** — 라이브 시험 도구가 원인을 볼 수 있게 한다(어댑터의 예외 메시지에는 쓰지 않는다: 메시지에는 자원 이름이 섞일 수 있고 실행기·기록이 읽는다).
    모양(키)과 문장은 보이되 긴 숫자·긴 토큰은 가리고, 제어 문자는 공백으로, 깊이 3·길이 `SHAPE_MAX`로 자른다."""
    body = _shape(data, 0) if isinstance(data, dict) and data else "빈 본문"
    out = f"HTTP {status}: {body}"
    return out if len(out) <= SHAPE_MAX else out[:SHAPE_MAX - 1] + "…"


# 스냅샷 설명 필드의 증명. NCP 스냅샷 만들기에는 태그 파라미터가 없고 스냅샷의 Resource Manager 태그 지원도 문서에 없다 — 코어가 스냅샷에 붙이는 태그 중
# 백업 증명(`stop_proof`)과 중복 생성 방지(`executor.ensure_snapshot`의 요청 태그)에 쓰는 것만 **설명(0~1000바이트)** 에 JSON으로 싣고, `list_snapshots`가 그 키만 되읽는다.
# 범위 키(`env`)·보존 표시(`keep`)는 되읽지 않는다 — 설명은 콘솔에서 고칠 수 있어, 읽으면 정리 범위를 설명 한 줄로 넓힐 수 있다.
_PROOF_VERSION = 1
_PROOF_KEYS = frozenset({INSTANCE_TAG, STARTED_TAG, "cleanup-request-id"})
_PROOF_VALUE_MAX = 128
_DESC_MAX_BYTES = 900                                    # 문서: 0~1000바이트 — 여유를 둔다
SNAPSHOT_NAME_PREFIX = "sg-bk-"
RESTORE_NAME_PREFIX = "sg-rc-"                           # 복원 확인의 임시 볼륨 이름(`sg-` 가드를 통과해야 우리가 다시 지울 수 있다)
_ZONE_OK = re.compile(r"[A-Za-z0-9-]{2,20}")
_VOLUME_TYPES = frozenset({"SSD", "HDD", "CB1", "FB1"})
STOP_EVENT_NAME = "Shutdown Server Instance"             # 2026-12-22 관측: 콘솔·API가 같은 이름이다. 서버 안에서 끈 경우에는 기록이 없다


def _printable_text(v: Any, limit: int) -> bool:
    return isinstance(v, str) and 0 < len(v) <= limit and v.isprintable()


def _proof_encode(tags: Any) -> str | None:
    """코어가 준 태그를 설명 문자열로. 모양이 틀리거나 너무 길면 `None`(호출하지 않는다) — 일부만 싣지 않는다."""
    if not isinstance(tags, dict) or not tags:
        return None
    if not all(_printable_text(k, 128) and _printable_text(v, 256) for k, v in tags.items()):
        return None
    text = json.dumps({"cpc-proof": _PROOF_VERSION, "tags": tags}, separators=(",", ":"), sort_keys=True)     # ASCII로 이스케이프 — 바이트 수가 글자 수와 같다
    return text if len(text.encode("utf-8")) <= _DESC_MAX_BYTES else None


def _proof_decode(description: Any) -> dict[str, str]:
    """설명에서 우리 증명 키만 되읽는다. 우리 모양이 아니면 빈 사전(= 증명 없음, 닫힌 쪽)."""
    if not isinstance(description, str) or not description.startswith("{"):
        return {}
    try:
        data = json.loads(description, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return {}
    version = data.get("cpc-proof") if isinstance(data, dict) else None
    tags = data.get("tags") if isinstance(data, dict) else None
    if isinstance(version, bool) or version != _PROOF_VERSION or not isinstance(tags, dict):
        return {}
    return {k: v for k, v in tags.items() if k in _PROOF_KEYS and _printable_text(v, _PROOF_VALUE_MAX)}


def _classify(status: int, data: Any, mutating: bool) -> CloudError:
    """HTTP 응답 → 포트 오류. 바꾸는 호출의 404·408·429·5xx·3xx와 해석 불가 응답은 **반영 여부 모름**(`CloudTimeout`) — 성공으로도 실패로도 세지 않는다."""
    code = error_code(data)
    if status in (401, 403):
        return AccessDenied(f"http_{status}:{code}")
    if status == 404 and not mutating:                     # 경로·게이트웨이 문제일 수 있다 — 「자원 없음」으로 읽으면 삭제 못 한 것을 삭제했다고 보고한다.
        return CloudUnavailable(f"http_404:{code}")        # `NotFound`는 200 응답의 빈 목록에서만 낸다(`_raw`)
    if mutating and (status in (404, 408, 429) or status >= 500 or 300 <= status < 400):
        return CloudTimeout(f"http_{status}:{code}")
    if code in _PROTECTED_CODES:
        return NotPermitted(f"code_{code}")
    if code in _IN_USE_CODES:
        return ResourceInUse(f"code_{code}")
    if mutating and code.isdigit() and 400 <= status < 500:
        return Rejected(f"http_{status}:{code}")           # 읽을 수 있는 숫자 코드로 확실히 거절 — 반영되지 않았다
    return (CloudTimeout if mutating else CloudUnavailable)(f"http_{status}:{code}")


def _tag_value_ok(value: Any) -> bool:
    """태그 값: 1~256자, 눈에 보이는 문자만(제어 문자·줄바꿈·탭 없음). 허용 문자는 문서에 없어 좁게 잡는다."""
    return isinstance(value, str) and 1 <= len(value) <= _TAG_VALUE_MAX and all(c.isprintable() for c in value)


def _event_time(text: Any) -> datetime:
    """활동 이력의 시각(ISO 8601, 콜론 있는 오프셋, 소수 초 가능). 오프셋이 없으면 비교할 수 없다."""
    if not isinstance(text, str):
        raise CloudUnavailable("bad_response")
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        raise CloudUnavailable("bad_response") from None
    if when.tzinfo is None:
        raise CloudUnavailable("bad_response")
    return when


class _ReadOnlyProbe:
    def _require_simulation(self) -> None:
        """전송 함수를 주입해도 쓰기를 허용하지 않는다. 시험 전용 하위 클래스만 이 검사를 대체한다."""
        raise NotSupported("account_not_verified")


class NcpCloud(_ReadOnlyProbe):
    """`CloudPort`의 NCP(VPC) 구현. 자원 ID는 **숫자 번호**(서버·블록 스토리지·스냅샷)다. 번호 공간이 종류마다 따로라 같은 번호가 여러 종류에 있을 수 있어
    `get`은 추측하지 않고 `AmbiguousResource`를 낸다(포트 계약)."""

    def __init__(self, config: NcpConfig, *, transport: Transport | None = None, clock: Callable[[], float] = time.time,
                 timeout: float = 30.0, op_timeout: float = 300.0, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic,
                 tag_source: Callable[[str, str], dict[str, str]] | None = None, tag_writer: Any | None = None,
                 activity_source: Any | None = None, snapshot_journal: Any | None = None) -> None:
        """`tag_source(종류, 번호)`: 목록 응답에 없는 태그를 채우는 이음매(`NcpResourceTags`가 Resource Manager에서 읽는다). 없으면 태그는 비어 있다.
        읽지 못하면 **예외를 내야 한다** — 빈 사전을 돌려주면 「태그 없음」으로 읽힌다.
        `tag_writer`: 태그를 붙이는 이음매(`NcpResourceTags`의 `item`·`tags_of`·`attach`). 없으면 `set_tag`는 지원하지 않는다.
        `activity_source`: 활동 이력 읽기(`NcpActivityTracer.search`). 없으면 `access_events`는 「모름」(오류)이다."""
        _check_config(config)
        self.cfg = config
        self._transport = transport or http_transport
        self._clock, self.timeout, self.op_timeout, self._sleep, self._mono = clock, timeout, op_timeout, sleep, monotonic
        self._tag_source = tag_source
        self._tag_writer = tag_writer
        self._activity_source = activity_source
        self._snapshot_journal = snapshot_journal
        self._create_lock = threading.Lock()
        self._pending_snapshots: dict[str, str | None] = {}  # None은 진행 중이거나 대조할 요청 ID가 없음
        self._pending_restores: set[str] = set()
        self._checks: dict[str, RestoreCheck] = {}         # 복원 확인 결과(이 객체 안에서만 산다 — AWS 어댑터와 같다)
        self._leftovers: list[str] = []

    @property
    def restore_leftovers(self) -> list[str]:
        """복원 확인에서 정리를 확인하지 못한 번호 또는 생성 여부가 불명인 `name:<이름>` 단서. 이름만으로 삭제하지 않는다.
        비어 있지 않으면 해당 확인은 성공이 아니라 실패로 끝났다. 복사본을 돌려준다."""
        return list(self._leftovers)

    def __repr__(self) -> str:
        return f"NcpCloud(region={self.cfg.region!r})"

    # ---- 전송·오류 분류 -------------------------------------------------------------------------
    def _get_body(self, op: str, root: str, params: dict[str, Any] | None = None, *, mutating: bool = False) -> dict[str, Any]:
        """`GET /vserver/v2/<op>`를 서명해 부르고 `<root>` 아래 본문을 돌려준다. 보낸 쿼리와 서명한 URI는 같은 문자열이다."""
        if mutating:
            self._require_simulation()
        elif op not in _READ_OPERATIONS:
            raise NotSent("probe_read_only")
        query = {**(params or {}), "regionCode": self.cfg.region, "responseFormatType": "json"}       # 호출자의 params가 리전을 덮어쓰지 못하게 뒤에 둔다
        uri = f"{VSERVER}/{op}?{urllib.parse.urlencode(query)}"
        ts = str(int(self._clock() * 1000))
        headers = {"x-ncp-apigw-timestamp": ts, "x-ncp-iam-access-key": self.cfg.access_key,
                   "x-ncp-apigw-signature-v2": sign("GET", uri, ts, self.cfg.access_key, self.cfg.secret_key),
                   "Accept": "application/json"}
        try:
            status, data = self._transport("GET", HOST + uri, headers, self.timeout)
        except NetError:
            raise CloudTimeout("network") from None        # 응답 유실 — 반영 여부 모름
        if not 200 <= status < 300:
            raise _classify(status, data, mutating)
        body = data.get(root) if isinstance(data, dict) else None
        if not isinstance(body, dict):                     # 성공 코드인데 읽을 수 없는 본문 — 바꾸는 호출이면 반영 여부 모름
            raise (CloudTimeout if mutating else CloudUnavailable)("bad_response")
        if str(body.get("returnCode", "")) != "0":         # 문서의 성공 예시는 returnCode "0"이다. 없거나 다르면 성공으로 읽지 않는다
            raise _classify(400, {"responseError": {"returnCode": body.get("returnCode", "")}}, mutating)
        return body

    def _list(self, op: str, root: str, key: str, params: dict[str, Any] | None = None, ident: str | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for page in range(1, MAX_PAGES + 1):               # 1부터: 문서가 「첫 쪽은 0 또는 1」이라 0으로 시작하면 1쪽이 겹칠 수 있다
            body = self._get_body(op, root, {**(params or {}), "pageNo": page, "pageSize": PAGE_SIZE})
            got = body.get(key, [])
            total = body.get("totalRows")
            if not isinstance(got, list) or not isinstance(total, int) or isinstance(total, bool):
                raise CloudUnavailable("bad_response")
            rows = [x for x in got if isinstance(x, dict)]
            if len(rows) != len(got):
                raise CloudUnavailable("bad_response")     # 읽을 수 없는 행을 버리면 건수가 줄어 「없음」으로 읽힌다
            if ident is not None:
                ids = [str(x.get(ident, "")) for x in rows]
                if len(set(ids)) != len(ids) or seen & set(ids):
                    raise CloudUnavailable("list_duplicate")   # 쪽이 겹쳤거나 쪽 번호를 무시했다 — 건수를 믿을 수 없다
                seen.update(ids)
            items.extend(rows)
            if len(got) < PAGE_SIZE:                       # 짧은 쪽 = 마지막 쪽. 전체 건수에 못 미치면 잘린 것이다
                if len(items) < total:
                    raise CloudUnavailable("list_truncated")
                return items
        raise CloudUnavailable("list_truncated")           # 끝까지 읽지 못한 목록을 전체로 쓰지 않는다

    # ---- 진단용(읽기 전용 실호출 확인 `ncp_live`이 쓴다) ----------------------------------------------------
    def probe(self, op: str, params: dict[str, Any] | None = None, *, secret: str | None = None) -> tuple[int, dict[str, Any]]:
        """`GET /vserver/v2/<op>` 한 번의 **응답 코드와 본문 그대로**(분류·검증 없음). `secret`을 주면 일부러 틀린 서명으로 부른다. 읽기 호출에만 쓴다."""
        if op not in _READ_OPERATIONS:
            raise NotSent("probe_read_only")
        query = {**(params or {}), "regionCode": self.cfg.region, "responseFormatType": "json"}       # 호출자의 params가 리전을 덮어쓰지 못하게 뒤에 둔다
        uri = f"{VSERVER}/{op}?{urllib.parse.urlencode(query)}"
        ts = str(int(self._clock() * 1000))
        headers = {"x-ncp-apigw-timestamp": ts, "x-ncp-iam-access-key": self.cfg.access_key,
                   "x-ncp-apigw-signature-v2": sign("GET", uri, ts, self.cfg.access_key, secret if secret is not None else self.cfg.secret_key),
                   "Accept": "application/json"}
        try:
            return self._transport("GET", HOST + uri, headers, self.timeout)
        except NetError:
            raise CloudTimeout("network") from None

    def raw_rows(self, kind: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """목록의 원본 기록(변환 전). 끝까지 읽지 못하면 실패한다 — `list_inventory`와 같은 규칙."""
        return self._raw_list(kind, params)

    # ---- 원본 읽기 -------------------------------------------------------------------------------
    _KINDS: dict[str, tuple[str, str, str, str, str, str]] = {
        # 종류 → (목록 API, 응답 루트, 목록 키, 번호 필드, 번호 필터, 이름 필드)
        "instance": ("getServerInstanceList", "getServerInstanceListResponse", "serverInstanceList",
                     "serverInstanceNo", "serverInstanceNoList.1", "serverName"),
        "volume": ("getBlockStorageInstanceList", "getBlockStorageInstanceListResponse", "blockStorageInstanceList",
                   "blockStorageInstanceNo", "blockStorageInstanceNoList.1", "blockStorageName"),
        "snapshot": ("getBlockStorageSnapshotInstanceList", "getBlockStorageSnapshotInstanceListResponse", "blockStorageSnapshotInstanceList",
                     "blockStorageSnapshotInstanceNo", "blockStorageSnapshotInstanceNoList.1", "blockStorageSnapshotName"),
    }

    def _raw_list(self, kind: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        op, root, key, num, _flt, _name = self._KINDS[kind]
        rows = self._list(op, root, key, params, ident=num)
        if any(not _ID.fullmatch(str(r.get(num, ""))) for r in rows):
            raise CloudUnavailable("bad_response")         # 번호를 읽을 수 없는 자원은 어느 자원을 가리키는지 모른다
        return rows

    def _raw(self, kind: str, resource_id: str) -> dict[str, Any]:
        """번호 하나의 원본 기록. 없으면 `NotFound`. 필터가 안 먹고 다른 자원이 오면 실패한다(엉뚱한 자원을 돌려주지 않는다)."""
        if not _ID.fullmatch(resource_id or ""):
            raise NotFound("bad_id")                       # 쿼리를 바꾸는 ID는 받지 않는다
        flt = self._KINDS[kind][4]
        rows = self._raw_list(kind, {flt: resource_id})
        mine = [r for r in rows if str(r.get(self._KINDS[kind][3])) == resource_id]
        if len(mine) != len(rows):
            raise CloudUnavailable("filter_ignored")
        if not mine:
            raise NotFound(resource_id)
        return mine[0]

    def _server_volume_ids(self, server_no: str) -> list[str]:
        rows = self._raw_list("volume", {"serverInstanceNo": server_no})
        if any(str(r.get("serverInstanceNo")) != server_no for r in rows):
            raise CloudUnavailable("filter_ignored")       # 필터가 무시됐거나 응답이 어느 서버 것인지 말하지 않는다 — 남의 볼륨을 이 서버 것으로 읽지 않는다
        return sorted(str(r["blockStorageInstanceNo"]) for r in rows)

    # ---- 자원 변환 -------------------------------------------------------------------------------
    def _instance(self, d: dict[str, Any]) -> Instance:
        status, op = _code(d, "serverInstanceStatus"), _code(d, "serverInstanceOperation")
        state = {"RUN": "running", "NSTOP": "stopped", "INIT": "pending", "CREAT": "pending"}.get(status, status.lower())
        if op == "SHTDN":
            state = "stopping"
        elif op == "TERMT":
            state = "terminating"
        no = str(d["serverInstanceNo"])
        prot = d.get("isProtectServerTermination")
        created = _ts(d.get("createDate"))
        return Instance(id=no, tags={}, created_at=created, state=state, volume_ids=self._server_volume_ids(no),
                        last_started_at=_started_at(d, created, state, op), last_activity_at=None, instance_type=str(d.get("serverSpecCode", "") or ""), image_id=str(d.get("serverImageNo", "") or ""),
                        public_ip=bool(d["publicIp"]) if isinstance(d.get("publicIp"), str) else None,   # null·누락은 「모름」(없음이 아니다)
                        termination_protection=prot if isinstance(prot, bool) else None)

    @staticmethod
    def _volume(d: dict[str, Any]) -> Volume:
        status, op = _code(d, "blockStorageInstanceStatus"), _code(d, "blockStorageInstanceOperation")
        state = {"CREAT": "available", "ATTAC": "in-use", "INIT": "pending"}.get(status, status.lower())
        if op == "TERMT":
            state = "terminating"
        owner = d.get("serverInstanceNo")                  # 붙은 볼륨 응답에만 있다(2026-12-22 실호출). 없으면 붙지 않았거나 모른다 → None
        if owner is None or owner == "":
            attached = None
        elif _ID.fullmatch(str(owner)):                     # `True` 같은 값은 문자열이 `True`라 여기서 걸러진다
            attached = str(owner)
        else:
            raise CloudUnavailable("bad_response")         # 읽을 수 없는 서버 번호를 「붙은 서버를 모름」으로 넘기지 않는다
        return Volume(id=str(d["blockStorageInstanceNo"]), tags={}, created_at=_ts(d.get("createDate")), size_gb=_gb(d.get("blockStorageSize")),
                      state=state, attached_to=attached, az=str(d.get("zoneCode", "") or ""))

    @staticmethod
    def _snapshot(d: dict[str, Any]) -> Snapshot:
        status, op = _code(d, "blockStorageSnapshotInstanceStatus"), _code(d, "blockStorageSnapshotInstanceOperation")
        if status == "CREAT" and op == "NULL":             # 완료 = 「사용 가능」이고 작업이 없다. 삭제 중(`CREAT`+`TERMT`)·작업 상태를 모르는 것은 백업으로 치지 않는다
            state = "completed"
        elif status in ("CREAT", "INIT"):
            state = "pending"
        else:
            state = "error"
        return Snapshot(id=str(d["blockStorageSnapshotInstanceNo"]), tags=_proof_decode(d.get("blockStorageSnapshotDescription")),
                        created_at=_ts(d.get("createDate")), volume_id=str(d.get("originalBlockStorageInstanceNo", "") or ""), state=state)

    def _build(self, kind: str, d: dict[str, Any]) -> Resource:
        res = {"instance": self._instance, "volume": self._volume, "snapshot": self._snapshot}[kind](d)
        if kind == "snapshot":
            res.tags = {}                                  # 설명의 증명은 `list_snapshots`만 읽는다 — 범위·보존 판단은 Resource Manager 태그(스냅샷은 아직 `{}`)로만
        if self._tag_source is not None:
            try:
                res.tags = {str(k): str(v) for k, v in self._tag_source(kind, res.id).items()}
            except NotFound:
                raise CloudUnavailable("tag_source_not_found") from None     # 태그를 못 읽은 것이 자원의 부재가 되면 안 된다
        return res

    # ---- 읽기 ------------------------------------------------------------------------------------
    def list_inventory(self, kinds: Iterable[str] | None = None) -> list[Resource]:
        want = None if kinds is None else set(kinds)
        out: list[Resource] = []
        for kind in self._KINDS:
            if want is None or kind in want:
                out += [self._build(kind, d) for d in self._raw_list(kind)]
        return out                                         # 그 밖의 종류(공인 IP·NIC·NAS·DB·로그 그룹·함수 등)는 이 어댑터에 없다 — 빈 목록

    def get(self, resource_id: str, kind: str | None = None) -> Resource:
        if kind is not None:
            if kind not in self._KINDS:
                raise NotSupported(kind)
            return self._build(kind, self._raw(kind, resource_id))
        if not _ID.fullmatch(resource_id or ""):
            raise NotFound("bad_id")
        found: list[tuple[str, dict[str, Any]]] = []
        for k in self._KINDS:
            try:
                found.append((k, self._raw(k, resource_id)))   # 읽기 실패는 그대로 올린다 — 한 종류를 못 읽었다고 「없음」으로 세지 않는다
            except NotFound:
                continue
        if not found:
            raise NotFound(resource_id)
        if len(found) > 1:
            raise AmbiguousResource(resource_id)           # 번호 공간이 종류마다 따로다 — 추측하지 않는다
        return self._build(*found[0])                      # 태그 읽기는 `NotFound`를 삼키는 반복문 **밖**에서 한다

    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]:
        snaps = [self._snapshot(d) for d in self._raw_list("snapshot")]
        return [s for s in snaps if volume_id is None or s.volume_id == volume_id]

    # ---- 바꾸는 호출(이름 가드 → 반납 보호 → 상태 확인 → 호출 → 끝날 때까지 기다림) -------------------------------
    def _guarded(self, kind: str, resource_id: str) -> dict[str, Any]:
        d = self._raw(kind, resource_id)
        name = str(d.get(self._KINDS[kind][5], ""))
        if not name.startswith(NAME_PREFIX) or len(name) <= len(NAME_PREFIX) or not _NAME_OK.fullmatch(name):   # 접두어만(`sg-`)인 이름도 막는다
            raise AccessDenied("name_guard")               # 바꾸는 호출 전에 막는다(1겹째)
        return d

    def _wait(self, kind: str, resource_id: str, done: Callable[[dict[str, Any] | None], bool]) -> None:
        """NCP 호출은 접수만 하고 비동기로 진행한다. `done(원본 기록 또는 None=사라짐)`이 참일 때까지 기다린다. 시간 안에 안 끝나면 `CloudTimeout`(반영 여부 모름)."""
        deadline = self._mono() + self.op_timeout
        while True:
            try:
                d: dict[str, Any] | None = self._raw(kind, resource_id)
            except NotFound:
                d = None
            except (CloudUnavailable, CloudTimeout):
                d = {}                                     # 읽지 못했다 — 끝났다고 보지 않고 시간 안에서 다시 묻는다
            except CloudError:
                raise CloudTimeout("operation_unreadable") from None   # 요청은 이미 받아들여졌으므로 「반영 여부 모름」이다
            if d != {} and done(d):
                return
            if self._mono() > deadline:
                raise CloudTimeout("operation_timeout")
            self._sleep(2.0)

    def stop(self, resource_id: str) -> None:
        self._require_simulation()
        try:
            d = self._guarded("instance", resource_id)
            idle = _idle(d, "serverInstanceOperation")     # 작업 상태를 모르면 예외 — 실행 중인 서버라도 모르는 채로 멈추지 않는다
            status = _code(d, "serverInstanceStatus")
            if not status:
                raise CloudUnavailable("status_unknown")
            if not idle:
                raise CloudUnavailable("operation_in_progress")   # 켜는·끄는·바꾸는 중에는 다시 부르지 않는다
        except (CloudUnavailable, CloudTimeout, NotFound, AmbiguousResource) as e:
            raise NotSent(f"precheck:{e}") from None       # 호출 전 거절 — 실행기가 승인을 풀 수 있게 한다
        if status == "NSTOP":
            return                                         # 이미 멈춰 있다
        self._get_body("stopServerInstances", "stopServerInstancesResponse", {"serverInstanceNoList.1": resource_id}, mutating=True)
        self._wait("instance", resource_id, lambda r: r is not None and _code(r, "serverInstanceStatus") == "NSTOP"
                   and _code(r, "serverInstanceOperation") == "NULL")     # 모르면 끝난 것이 아니다 — 시간 안에 다시 묻다가 「모름」으로 끝난다

    def delete(self, resource_id: str, kind: str | None = None) -> None:
        self._require_simulation()
        try:                                               # ① 확인 단계 — 여기서 멈추면 호출은 나가지 않았다(`NotSent`·`AccessDenied`·`NotPermitted`·`ResourceInUse`)
            k = kind or self.get(resource_id).kind
            if k == "instance":
                d = self._guarded("instance", resource_id)
                if d.get("isProtectServerTermination") is not False:   # 켜짐 또는 읽지 못함 — 모르면 지우지 않는다
                    raise NotPermitted("termination_protection")
                if _code(d, "serverInstanceStatus") != "NSTOP" or not _idle(d, "serverInstanceOperation"):
                    raise ResourceInUse("not_stopped")     # 문서: 반납은 정지 상태 서버만
            elif k == "volume":
                d = self._guarded("volume", resource_id)
                if d.get("isReturnProtection") is not False:
                    raise NotPermitted("return_protection")
                if _code(d, "blockStorageInstanceStatus") != "CREAT" or not _idle(d, "blockStorageInstanceOperation"):
                    raise ResourceInUse("attached_or_busy")    # 서버에 붙어 있거나(ATTAC)·만드는 중(INIT)·붙이거나 지우는 작업 중이면 지우지 않는다
            elif k == "snapshot":
                d = self._guarded("snapshot", resource_id)     # 스냅샷에는 반납 보호가 없다(문서에 없음) — 이름 가드와 완료 상태만 본다
                if _code(d, "blockStorageSnapshotInstanceStatus") != "CREAT" or not _idle(d, "blockStorageSnapshotInstanceOperation"):
                    raise ResourceInUse("snapshot_busy")       # 만드는 중(INIT)·지우는 중이면 건드리지 않는다
            else:
                raise NotSupported(k)
        except (CloudUnavailable, CloudTimeout, NotFound, AmbiguousResource) as e:
            raise NotSent(f"precheck:{e}") from None
        if k == "instance":                                # ② 바꾸는 호출 — 여기서부터의 실패는 「반영 여부 모름」이다(`CloudTimeout`)
            self._get_body("terminateServerInstances", "terminateServerInstancesResponse", {"serverInstanceNoList.1": resource_id}, mutating=True)
        elif k == "volume":
            self._get_body("deleteBlockStorageInstances", "deleteBlockStorageInstancesResponse", {"blockStorageInstanceNoList.1": resource_id},
                           mutating=True)
        else:
            self._get_body("deleteBlockStorageSnapshotInstances", "deleteBlockStorageSnapshotInstancesResponse",
                           {"blockStorageSnapshotInstanceNoList.1": resource_id}, mutating=True)   # 서버 이미지에 쓰인 KVM 스냅샷은 서비스가 거부한다(문서) — 오류 코드로 실패한다
        self._wait(k, resource_id, lambda r: r is None)

    # ---- 태그 쓰기 · 접속 신호 -----------------------------------------------------------------------------
    def set_tag(self, resource_id: str, key: str, value: str) -> None:
        """Resource Manager로 태그를 **더한다**(2026-12-22 시험 기록 6절). 태그를 쓰면 정리 범위가 바뀌므로 아래를 모두 통과한 뒤에만 보낸다:
        입력 검사 → 자원 확인(번호 공간 모호·없음 불가) → 이름 가드(`sg-`) → Resource Manager 항목과 NRN 확인 → 이미 있는 키 검사.
        이미 같은 값이면 보내지 않고, **다른 값이면 덮어쓰지 않는다**(범위 키 `env`가 옮겨 가면 정리 범위가 넓어진다 — 보존 표시 `keep=true`로 덮는 것만 허용). 떼는 호출은 없다.
        보낸 뒤에는 다시 읽어 확인한다 — 시간 안에 보이지 않으면 `CloudTimeout`(반영 여부 모름, 다시 보내지 않는다)."""
        self._require_simulation()
        writer = self._tag_writer
        if writer is None:
            raise NotSupported("tags")
        if not isinstance(key, str) or not _TAG_KEY.fullmatch(key) or not _tag_value_ok(value):
            raise NotSent("bad_tag")
        try:
            res = self.get(resource_id)                    # 번호 공간이 종류마다 따로다 — 모호하면 추측하지 않는다
            if res.kind not in ("instance", "volume"):
                raise NotSent("unsupported_kind")          # 스냅샷의 Resource Manager 상품·유형 이름을 모른다
            self._guarded(res.kind, resource_id)
            item = writer.item(res.kind, resource_id)
            if item is None:
                raise CloudUnavailable("not_indexed")      # 생성 직후에는 늦게 보인다(약 3분) — NRN을 지어내지 않는다
            nrn = item.get("nrn")
            if not isinstance(nrn, str) or not nrn.startswith("nrn:"):
                raise CloudUnavailable("bad_nrn")
            current = writer.tags_of(item)
        except (CloudUnavailable, CloudTimeout, NotFound, AmbiguousResource) as e:
            raise NotSent(f"precheck:{e}") from None
        same = {k: v for k, v in current.items() if k.lower() == key.lower()}
        if value in same.values():
            return                                         # 이미 있다
        if same and not (key.lower() in _PROTECTIVE_KEYS and value == "true"):
            raise NotSent("tag_conflict")
        writer.attach(nrn, key, value)                     # 여기서부터의 실패는 「반영 여부 모름」이거나 확실한 거절(`Rejected`)이다
        deadline = self._mono() + self.op_timeout
        while True:
            try:
                item2 = writer.item(res.kind, resource_id)
                seen = writer.tags_of(item2) if item2 is not None else {}
            except (CloudUnavailable, CloudTimeout):
                seen = {}                                  # 읽지 못했다 — 확인된 것이 아니니 시간 안에서 다시 묻는다
            except CloudError:
                raise CloudTimeout("tag_unreadable") from None   # 권한 거부 등 — 호출은 이미 나갔다. `AccessDenied`로 두면 실행기가 「호출이 없었다」로 읽는다(`_wait`와 같은 규칙)
            if any(k.lower() == key.lower() and v == value for k, v in seen.items()):
                return
            if self._mono() > deadline:
                raise CloudTimeout("tag_unverified")
            self._sleep(2.0)

    def _activity_rows(self, resource_id: str, since: datetime) -> list[dict[str, Any]]:
        """이 자원의 활동 이력 행을 **끝까지** 읽어 돌려준다(접속 신호·중지 기록이 함께 쓴다). 읽지 못하거나 필터가 무시됐거나 끝까지 못 읽었거나 보관 기간(90일)에 걸치면 오류다."""
        src = self._activity_source
        if src is None:
            raise CloudUnavailable("activity_source_missing")
        if not _ID.fullmatch(resource_id or ""):
            raise CloudUnavailable("bad_id")
        if not isinstance(since, datetime) or since.tzinfo is None:
            raise CloudUnavailable("bad_time")
        now = datetime.fromtimestamp(self._clock(), tz=timezone.utc)
        if now - since > ACTIVITY_WINDOW:
            raise CloudUnavailable("history_window")
        window = {"resourceId": resource_id, "fromDateTime": since.astimezone(timezone.utc).isoformat(timespec="seconds"),
                  "toDateTime": (now + timedelta(minutes=5)).isoformat(timespec="seconds"), "pageSize": PAGE_SIZE}   # 시계 어긋남을 조금 덮는다
        rows: list[dict[str, Any]] = []
        for page in range(MAX_PAGES):
            data = src.search({**window, "pageNo": page})
            got = data.get("activities")
            if not isinstance(got, list) or any(not isinstance(r, dict) for r in got):
                raise CloudUnavailable("bad_response")
            rows += got
            pages, total = data.get("totalPages"), data.get("totalElements")
            last = page + 1 >= pages if isinstance(pages, int) and not isinstance(pages, bool) else len(got) < PAGE_SIZE
            if last:
                if total is not None and (not isinstance(total, int) or isinstance(total, bool)):
                    raise CloudUnavailable("bad_response")
                if total is not None and total != len(rows):
                    raise CloudUnavailable("history_truncated")       # 건수와 받은 수가 다르다 — 일부만 읽었다
                break
        else:
            raise CloudUnavailable("history_truncated")               # 끝까지 읽지 못한 이력을 「없음」으로 쓰지 않는다
        for r in rows:
            if str(r.get("resourceId", "")) != resource_id:
                raise CloudUnavailable("filter_ignored")              # 필터가 무시됐다 — 남의 이벤트로는 어느 쪽 답도 믿을 수 없다
        return rows

    def access_events(self, resource_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 서버에 **사람이나 도구가 낸** 활동 이벤트(Cloud Activity Tracer). 접속 이벤트의 이름 목록이 문서에 없고 실호출로 본 것은 콘솔 접속 하나뿐이라,
        이름으로 고르지 않는다 — 출처(`sourceType`)가 정확히 `SYSTEM`인 것만 빼고 모두 센다(출처를 읽을 수 없어도 센다: 닫힌 쪽). 정지한 서버에 승인 뒤 생길 수 있는
        사람의 활동은 시작(`uptime`이 따로 막는다)과 콘솔 접속 정도다. **서버 안 SSH는 이 이력에 없다**(AWS CloudTrail도 같다).
        읽지 못하거나 필터가 무시됐거나 끝까지 못 읽었거나 보관 기간(90일)에 걸치면 「없음」이 아니라 오류다 — 게이트는 보류한다.
        이 이력이 몇 분 늦게 보이는지는 못 쟀다 ⬜(승인 직후의 활동이 안 보일 수 있다)."""
        out: list[Event] = []
        for r in self._activity_rows(resource_id, since):
            when = _event_time(r.get("eventDateTime"))
            if when < since or r.get("sourceType") == "SYSTEM":
                continue
            name = r.get("actionDisplayName") or r.get("actionName") or "unknown"
            actor = r.get("actionUserType")
            out.append(Event(when, str(name)[:80], resource_id, actor if isinstance(actor, str) else ""))
        return sorted(out, key=lambda e: e.time)

    # ---- 지원하지 않는 것 --------------------------------------------------------------------------
    def start(self, resource_id: str) -> None:
        """정지한 서버를 시작한다(`startServerInstances` — 문서: 정지 상태 서버만, 요청·응답 모양은 정지와 같다). 호출 전에 이름 가드·작업 상태·상태 코드를 읽고
        하나라도 모르면 부르지 않는다(`NotSent`). 이미 켜져 있으면 다시 부르지 않고, 정지도 켜짐도 아닌 상태(만드는 중·반납 중 등)에는 부르지 않는다(`ResourceInUse`).
        호출 뒤에는 켜짐(`RUN`)+작업 없음을 읽을 때까지 기다리고, 시간 안에 못 읽으면 `CloudTimeout`(반영 여부 모름)이다. 실계정 확인은 시작 시험 전까지 ⬜."""
        self._require_simulation()
        try:
            d = self._guarded("instance", resource_id)
            idle = _idle(d, "serverInstanceOperation")     # 작업 상태를 모르면 예외 — 정지 서버라도 모르는 채로 켜지 않는다
            status = _code(d, "serverInstanceStatus")
            if not status:
                raise CloudUnavailable("status_unknown")
            if not idle:
                raise CloudUnavailable("operation_in_progress")   # 켜는·끄는·바꾸는 중에는 다시 부르지 않는다
        except (CloudUnavailable, CloudTimeout, NotFound, AmbiguousResource) as e:
            raise NotSent(f"precheck:{e}") from None       # 호출 전 거절 — 실행기가 승인을 풀 수 있게 한다
        if status == "RUN":
            return                                         # 이미 켜져 있다
        if status != "NSTOP":
            raise ResourceInUse("not_stopped")             # 문서: 시작은 정지 상태 서버만 — 만드는 중(INIT·CREAT)·끄는 중·반납 중이면 부르지 않는다
        self._get_body("startServerInstances", "startServerInstancesResponse", {"serverInstanceNoList.1": resource_id}, mutating=True)
        self._wait("instance", resource_id, lambda r: r is not None and _code(r, "serverInstanceStatus") == "RUN"
                   and _code(r, "serverInstanceOperation") == "NULL")     # 모르면 끝난 것이 아니다 — 시간 안에 다시 묻다가 「모름」으로 끝난다

    def create(self, spec: Any) -> str:
        raise NotSupported("create")

    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        """볼륨의 스냅샷을 **요청**하고 번호를 돌려준다(완료는 기다리지 않는다 — 검증기가 `completed`를 본다). 2026-12-22 시험 기록 6절 참조.
        태그는 만들 때 한 번에 설명 필드에 싣는다(`_proof_encode`) — 스냅샷 만들기에는 태그 파라미터가 없다. 보내기 전: 번호 모양 → 태그 모양 → 이름 가드(`sg-`) → 볼륨 작업 중 아님.
        보낸 뒤의 이상 응답(접수 응답에 우리 스냅샷이 하나로 보이지 않음)은 반영 여부 모름이다 — 코어가 요청 태그로 다시 찾는다."""
        self._require_simulation()
        if not isinstance(volume_id, str) or not _ID.fullmatch(volume_id):
            raise NotSent("bad_id")
        description = None
        if tags:
            description = _proof_encode(tags)
            if description is None:
                raise NotSent("bad_tags")
        elif tags is not None and not isinstance(tags, dict):
            raise NotSent("bad_tags")
        try:
            d = self._guarded("volume", volume_id)
            if not _idle(d, "blockStorageInstanceOperation"):
                raise CloudUnavailable("operation_in_progress")      # 문서: 볼륨을 조작하는 중에는 스냅샷도 만들 수 없다
        except (CloudUnavailable, CloudTimeout, NotFound, AmbiguousResource) as e:
            raise NotSent(f"precheck:{e}") from None
        stamp = datetime.fromtimestamp(self._clock(), tz=timezone.utc).strftime("%y%m%d%H%M%S")
        params: dict[str, Any] = {"originalBlockStorageInstanceNo": volume_id, "blockStorageSnapshotName": f"{SNAPSHOT_NAME_PREFIX}{volume_id[-8:]}-{stamp}"}   # 문서: 3~30자, 영문자로 시작·영문자나 숫자로 끝
        if description is not None:
            params["blockStorageSnapshotDescription"] = description
        request_id = (tags or {}).get("cleanup-request-id")
        journal = self._snapshot_journal
        if journal is not None:
            journal.reserve(volume_id, request_id)
        else:
            self._reserve_snapshot(volume_id, request_id)
        try:
            no = self._create_snapshot_once(volume_id, params)
        except (AccessDenied, NotPermitted, ResourceInUse):
            if journal is not None:
                journal.finish(volume_id, request_id)
            else:
                with self._create_lock:
                    del self._pending_snapshots[volume_id]
            raise
        except CloudTimeout:
            if journal is None:
                with self._create_lock:
                    self._pending_snapshots[volume_id] = request_id
            raise
        if journal is not None:
            journal.finish(volume_id, request_id, receipt=no)
        else:
            with self._create_lock:
                del self._pending_snapshots[volume_id]
        return no

    def _reserve_snapshot(self, volume_id: str, request_id: str | None) -> None:
        """새 요청은 같은 볼륨의 미확정 요청이 유일한 스냅샷으로 확인된 경우에만 진행한다."""
        with self._create_lock:
            if volume_id not in self._pending_snapshots:
                self._pending_snapshots[volume_id] = None
                return
            previous = self._pending_snapshots[volume_id]
            if not previous or not request_id or previous == request_id:
                raise CloudTimeout("previous_create_unknown")
        # 목록을 읽는 동안 다른 요청이 선점하거나 종료했을 수 있다. 읽기 중에는 잠금을 잡지 않는다.
        try:
            matches = sum(s.tags.get("cleanup-request-id") == previous for s in self.list_snapshots(volume_id))
        except CloudError:
            raise CloudTimeout("previous_create_unknown") from None
        with self._create_lock:
            if matches != 1 or self._pending_snapshots.get(volume_id) != previous:
                raise CloudTimeout("previous_create_unknown")
            self._pending_snapshots[volume_id] = None

    def _create_snapshot_once(self, volume_id: str, params: dict[str, Any]) -> str:
        body = self._get_body("createBlockStorageSnapshotInstance", "createBlockStorageSnapshotInstanceResponse", params, mutating=True)
        rows = body.get("blockStorageSnapshotInstanceList")
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise CloudTimeout("bad_response")
        no, orig = rows[0].get("blockStorageSnapshotInstanceNo"), rows[0].get("originalBlockStorageInstanceNo")
        if isinstance(no, bool) or not isinstance(no, (str, int)) or not _ID.fullmatch(str(no)):
            raise CloudTimeout("bad_response")
        if orig not in (None, "") and str(orig) != volume_id:
            raise CloudTimeout("target_mismatch")                    # 다른 볼륨의 스냅샷으로 답했다 — 성공으로 읽지 않는다
        return str(no)

    def start_restore_check(self, snapshot_id: str) -> str:
        """얕은 복원 확인(`shallow`, 2026-12-22 시험 기록 6절): 완료된 스냅샷에서 **서버에 붙이지 않는 임시 볼륨**을 만들어 보고, 만들어지면 지우고, 사라진 것까지 확인한다.
        끝까지 이 호출 안에서 한다(AWS 어댑터와 같다) — 지우지 못한 임시 볼륨이 남는 길을 줄이려는 것이다. 결과는 `restore_check_status`로 읽는다.
        확인할 수 없는 것이 하나라도 있으면(스냅샷 상태·이름·하이퍼바이저·볼륨 유형·크기·원본 볼륨의 존) **만들지 않고** 실패로 돌린다. 내용 검사는 하지 않는다 — 판정 깊이는 `shallow`다."""
        self._require_simulation()
        with self._create_lock:
            tid = f"ncp-rc-{len(self._checks) + 1}"
            if snapshot_id in self._pending_restores:
                self._checks[tid] = RestoreCheck("FAILED", "shallow", "create_unknown")
                return tid
            self._pending_restores.add(snapshot_id)
            self._checks[tid] = RestoreCheck("FAILED", "shallow", "create_unknown")
        check = self._restore_check(snapshot_id)
        with self._create_lock:
            self._checks[tid] = check
            if check.reason not in ("create_unknown", "temp_volume_left"):
                self._pending_restores.discard(snapshot_id)
        return tid

    def restore_check_status(self, task_id: str) -> RestoreCheck:
        if task_id not in self._checks:
            raise NotFound(task_id)
        return self._checks[task_id]

    def _restore_check(self, snapshot_id: str) -> RestoreCheck:
        def fail(reason: str) -> RestoreCheck:
            return RestoreCheck("FAILED", "shallow", reason)

        # ① 만들기 전 확인 — 모두 읽기다. 하나라도 모르면 만들지 않는다.
        try:
            d = self._guarded("snapshot", snapshot_id)
        except NotFound:
            return fail("snapshot_missing")
        except AccessDenied:
            return fail("snapshot_name_guard")
        except CloudError:
            return fail("snapshot_unreadable")
        if _code(d, "blockStorageSnapshotInstanceStatus") != "CREAT" or _code(d, "blockStorageSnapshotInstanceOperation") != "NULL":
            return fail("snapshot_not_completed")
        if _code(d, "hypervisorType") != "KVM":
            return fail("hypervisor_unsupported")                  # XEN은 만들 때 서버 번호가 필수라 붙이지 않는 확인을 할 수 없다(문서)
        vtype = _code(d, "blockStorageVolumeType")
        if vtype not in _VOLUME_TYPES:
            return fail("volume_type_unknown")
        try:
            raw = d.get("blockStorageSnapshotVolumeSize")
            _gb(raw)                                               # 모양 검사(숫자·유한·음수 아님)
            size_bytes = int(raw)
        except (CloudError, TypeError, ValueError):
            return fail("size_unknown")
        if size_bytes <= 0:
            return fail("size_unknown")
        gib = -(-size_bytes // (1 << 30)) if size_bytes >= (1 << 30) else 1       # 문서: 바이트. 올림해 스냅샷 이상으로 잡는다(`_gb`의 단위 ⬜는 여기서 피한다)
        size = max(10, -(-gib // 10) * 10)                         # 문서: 10GB 단위
        original = str(d.get("originalBlockStorageInstanceNo", "") or "")
        try:
            zone = str(self._raw("volume", original).get("zoneCode", "") or "")
        except CloudError:
            return fail("zone_unknown")                            # 존을 원본 볼륨에서 읽는다 — 없으면 어디에 만들지 모른다
        if not _ZONE_OK.fullmatch(zone):
            return fail("zone_unknown")

        # ② 임시 볼륨 만들기 — 여기서부터는 만든 것을 지우려 한다
        stamp = datetime.fromtimestamp(self._clock(), tz=timezone.utc).strftime("%y%m%d%H%M%S")
        name = f"{RESTORE_NAME_PREFIX}{snapshot_id[-8:]}-{stamp}"  # 문서: 3~30자 — 6+8+1+12=27
        params = {"zoneCode": zone, "blockStorageName": name, "blockStorageVolumeTypeCode": vtype, "blockStorageSize": size,
                  "blockStorageSnapshotInstanceNo": snapshot_id, "blockStorageDescription": "cpc restore check"}
        reason = ""
        vid = None
        try:
            body = self._get_body("createBlockStorageInstance", "createBlockStorageInstanceResponse", params, mutating=True)
        except (AccessDenied, NotPermitted, ResourceInUse):
            return fail("create_rejected")                         # 서비스가 읽을 수 있는 코드로 거절했다 — 만들어지지 않았다
        except CloudError:
            body = None                                            # 나갔을 수 있다 — 사람이 대조할 단서만 남긴다
        if body is not None:
            rows = body.get("blockStorageInstanceList")
            row = rows[0] if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else {}
            no = row.get("blockStorageInstanceNo")
            if isinstance(no, str) and _ID.fullmatch(no) and row.get("blockStorageName") == name:
                vid = no
        if vid is None or vid == original:
            # 이름은 사람이 대조할 단서일 뿐, 이 실행이 생성했다는 증거가 아니다.
            self._leftovers.append(f"name:{name}")
            return fail("create_unknown")

        # ③ 생성 응답에서 확인한 임시 볼륨 한 개만 정리한다.
        try:
            self._wait("volume", vid, self._temp_volume_ready)
        except CloudError:
            reason = "restore_timeout"
        if not self._discard_temp_volume(vid):
            self._leftovers.append(vid)
            return fail("temp_volume_left")
        return fail(reason) if reason else RestoreCheck("SUCCEEDED", "shallow", "")

    @staticmethod
    def _temp_volume_ready(d: dict[str, Any] | None) -> bool:
        try:
            return d is not None and _code(d, "blockStorageInstanceStatus") == "CREAT" and _idle(d, "blockStorageInstanceOperation")
        except CloudUnavailable:
            return False

    def _discard_temp_volume(self, vid: str) -> bool:
        """임시 볼륨을 지우고 사라진 것을 확인하면 참. 지우는 호출은 한 번만 보내고 다시 보내지 않는다(`delete`가 보호·상태를 먼저 확인한다)."""
        gone = False

        def deletable(d: dict[str, Any] | None) -> bool:
            nonlocal gone
            if d is None:
                gone = True
                return True
            return self._temp_volume_ready(d)

        try:
            self._wait("volume", vid, deletable)                   # 만드는 중에는 지우지 않는다(문서: 진행 중 작업이 있으면 조작 불가)
            if not gone:
                self.delete(vid, "volume")
        except CloudError:
            return False
        return True

    def lookup_events(self, since: datetime, until: datetime | None = None, names: Iterable[str] | None = None) -> list[Any]:
        raise NotSupported("lookup_events")                # Cloud Activity Tracer 연결은 하지 않았다 ⬜

    def stop_events(self, resource_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 서버가 **멈췄다는** 활동 이력(`Shutdown Server Instance`, 결과가 정확히 `SUCCESS`). 콘솔·API·시스템 모두 센다 — 「멈췄다」의 증거이므로 출처를 가리지 않는다.
        읽는 쪽 오류는 `access_events`와 같다(읽지 못하면 오류 — 증명 쪽이 보류한다). 서버 안에서 끈 경우(OS 종료)는 기록이 없다."""
        out = []
        for r in self._activity_rows(resource_id, since):
            when = _event_time(r.get("eventDateTime"))
            if when < since or r.get("actionDisplayName") != STOP_EVENT_NAME or r.get("actionResultType") != "SUCCESS":
                continue
            actor = r.get("actionUserType")
            out.append(Event(when, STOP_EVENT_NAME, resource_id, actor if isinstance(actor, str) else ""))
        return sorted(out, key=lambda e: e.time)

    def attach_events(self, volume_id: str, since: datetime) -> list[Any]:
        raise NotSupported("attach_events")

    def delete_calls(self, resource_id: str, kind: str | None, since: datetime) -> list[Any]:
        raise NotSupported("delete_calls")                 # 「기록 없음」으로 읽히면 안 되므로 빈 목록이 아니라 예외다(포트 계약)

    def recycle_bin_rules(self) -> list[dict[str, Any]]:
        raise NotSupported("recycle_bin_rules")            # NCP에 대응 기능이 문서에 없다

    def oldest_log_event(self, group: str) -> Any:
        raise NotSupported("log_groups")

    def set_log_retention(self, group: str, days: int) -> None:
        raise NotSupported("log_groups")

    def lock_snapshot(self, snapshot_id: str, days: int) -> None:
        raise NotSupported("snapshot_lock")

    def snapshot_lock(self, snapshot_id: str) -> Any:
        raise NotSupported("snapshot_lock")                # 「잠기지 않음」으로 읽히지 않게 None이 아니라 예외다

    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str:
        raise NotSupported("db")

    def list_db_snapshots(self, db_instance_id: str | None = None) -> list[Any]:
        return []

    def start_db_restore_check(self, snapshot_id: str) -> str:
        raise NotSupported("db")

    def db_restore_check_status(self, task_id: str) -> RestoreCheck:
        raise NotSupported("db")


# ---- Resource Manager 태그 읽기(POST) ----------------------------------------------------------------
RM_HOST = "https://resourcemanager.apigw.ntruss.com"
RM_RESOURCES = "/api/v1/resources"                       # v1(운영 호스트). v2는 문서 예시가 beta 호스트뿐이라 쓰지 않았다 ⬜
RM_PAGE_SIZE = 100                                       # v1 문서 1~100
RM_TAGS = "/api/v1/resource-tags"                        # v1 태그 부착(문서: `nrnList`(문자열 배열)·`tagKey`·`tagValue`, 같은 키는 값만 갱신, 응답 `success`) — 첫 실호출은 객체 모양 `[{"nrn":…}]`으로 400(2026-12-22), 문서 예시의 문자열 배열로 바꿈 ⬜ 재확인
_TAG_KEY = re.compile(r"[A-Za-z0-9_./=+@-]{1,128}")      # 문서: 1~128자, 특수 문자 `_ . / = + - @`
_TAG_VALUE_MAX = 256                                     # 문서: 1~256자(허용 문자는 문서에 없다 — 눈에 보이는 문자만 보낸다)
ACTIVITY_WINDOW = timedelta(days=89)                     # 이력 보관은 최대 90일(문서). 승인이 이보다 오래됐으면 앞쪽이 잘려 있어 「접속 없음」을 말할 수 없다
_PROTECTIVE_KEYS = frozenset({"keep"})                    # 지우지 말라는 표시 — 정리 쪽이 소문자 `keep`만 본다(`gate.py`·`executor.py`·`detectors.py`)
RM_TYPES: dict[str, tuple[str, str]] = {"instance": ("VPCServer", "Server"),
                                        "volume": ("VPCServer", "Storage")}     # 종류 → (상품, 유형). 서버는 문서 예시, 블록 스토리지는 2026-12-22 실호출(이름·번호로 하나) — 스냅샷은 ⬜(없으면 태그 `{}`)


class NcpResourceTags(_ReadOnlyProbe):
    """`NcpCloud(tag_source=…)`에 넘기는 태그 읽기. 번호 하나의 태그를 Resource Manager에서 **그때그때** 읽는다(캐시 없음 — 태그를 지운 직후의 오래된 값으로 판정하지 않는다).

    - 상품·유형·번호가 **모두** 맞는 항목만 쓴다(필터를 서비스가 무시해도 엉뚱한 자원의 태그를 읽지 않는다). 번호 공간이 종류마다 따로라 유형까지 맞춰야 한다.
    - 같은 자원이 둘 이상이거나 같은 태그 키(대소문자 무시, NCP가 구분하지 않는다)가 겹치면 실패한다. 끝까지 읽지 못해도 실패한다.
    - 이름을 모르는 종류, 또는 Resource Manager에 아직 안 보이는 자원은 `{}`다 — 태그 없음 = 범위 밖이라 **닫힌 쪽**이다(삭제는 `env` 태그가 있어야 열린다).
    - 읽기만 한다. 태그를 붙이거나 지우지 않는다."""

    def __init__(self, config: NcpConfig, *, transport: Transport | None = None, clock: Callable[[], float] = time.time, timeout: float = 30.0,
                 types: dict[str, tuple[str, str]] | None = None) -> None:
        _check_config(config)
        self.cfg, self._transport, self._clock, self.timeout = config, transport or http_transport, clock, timeout
        self._types = dict(RM_TYPES if types is None else types)
        self.last_error = ""                                  # 마지막 부착이 거절·이상이었을 때의 가린 응답 요약(`error_shape`) — 진단용, 예외 메시지에는 안 쓴다

    def __repr__(self) -> str:
        return f"NcpResourceTags(region={self.cfg.region!r})"

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        ts = str(int(self._clock() * 1000))
        headers = {"x-ncp-apigw-timestamp": ts, "x-ncp-iam-access-key": self.cfg.access_key,
                   "x-ncp-apigw-signature-v2": sign("POST", RM_RESOURCES, ts, self.cfg.access_key, self.cfg.secret_key),   # 쿼리 없음·본문은 서명하지 않는다
                   "Accept": "application/json", "Content-Type": "application/json"}
        try:
            status, data = self._transport("POST", RM_HOST + RM_RESOURCES, headers, self.timeout, json.dumps(payload).encode("utf-8"))
        except NetError:
            raise CloudTimeout("network") from None
        if not 200 <= status < 300:
            raise _classify(status, data, False)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list) or not isinstance(data.get("hasMore"), bool):
            raise CloudUnavailable("bad_response")
        return data

    def search(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Resource Manager 조회 한 쪽의 본문(`items`·`hasMore` 확인만 한다). 진단용 — 상품·유형 이름을 찾을 때 쓴다."""
        return self._post(payload)

    def __call__(self, kind: str, resource_id: str) -> dict[str, str]:
        return self.read(kind, resource_id) or {}          # 조회되지 않은 자원·이름을 모르는 종류는 태그 없음 = 범위 밖(닫힌 쪽)

    def read(self, kind: str, resource_id: str) -> dict[str, str] | None:
        """태그. **Resource Manager에서 그 자원이 조회되지 않았거나 이 종류의 상품·유형 이름을 모르면 `None`**(태그가 0개인 `{}`와 구분한다 — 관측 도구가 쓴다)."""
        item = self.item(kind, resource_id)
        return None if item is None else self.tags_of(item)

    def item(self, kind: str, resource_id: str) -> dict[str, Any] | None:
        """Resource Manager의 그 자원 **항목 하나**(NRN·태그가 든 원본). 상품·유형·번호가 모두 맞는 것만 쓰고, 둘 이상이거나 끝까지 못 읽으면 실패한다. 없으면 `None`."""
        wanted = self._types.get(kind)
        if wanted is None:
            return None
        if not _ID.fullmatch(resource_id or ""):
            raise CloudUnavailable("bad_id")
        product, rtype = wanted
        mine: list[dict[str, Any]] = []
        for page in range(MAX_PAGES):
            data = self._post({"regionCode": self.cfg.region, "productName": product, "resourceType": rtype, "resourceId": resource_id,
                               "page": page, "size": RM_PAGE_SIZE})
            mine += [i for i in data["items"] if isinstance(i, dict) and str(i.get("resourceId", "")) == resource_id
                     and i.get("productName") == product and i.get("resourceType") == rtype]
            if not data["hasMore"]:
                break
        else:
            raise CloudUnavailable("tags_truncated")
        if len(mine) > 1:
            raise CloudUnavailable("tags_ambiguous")
        return mine[0] if mine else None

    @staticmethod
    def tags_of(item: dict[str, Any]) -> dict[str, str]:
        """항목의 태그. 읽을 수 없는 모양이나 대소문자만 다른 같은 키는 실패한다(빈 사전으로 읽지 않는다)."""
        raw = item.get("tag", [])
        if not isinstance(raw, list):
            raise CloudUnavailable("bad_response")
        tags: dict[str, str] = {}
        seen: set[str] = set()
        for t in raw:
            if not isinstance(t, dict) or not isinstance(t.get("tagKey"), str) or not isinstance(t.get("tagValue"), str):
                raise CloudUnavailable("bad_response")
            norm = t["tagKey"].strip().lower()
            if norm in seen:
                raise CloudUnavailable("tags_conflict")
            seen.add(norm)
            k = t["tagKey"]
            tags["keep" if k.strip().lower() in _PROTECTIVE_KEYS else k] = t["tagValue"]   # 보존 표시만 대소문자를 무시한다(놓치면 열린 쪽). 범위 키(`env`)는 철자 그대로(합치면 `ENV=test`가 범위로 들어와 넓어진다). 값은 바꾸지 않는다
        return tags

    def attach(self, nrn: str, key: str, value: str) -> None:
        """`POST /api/v1/resource-tags` — 태그 하나를 NRN 하나에 **더한다**(본문의 `nrnList`는 NRN **문자열**의 배열)(같은 키는 값만 갱신, 떼는 호출은 이 클래스에 없다). 서명은 경로만(읽기와 같은 해석, 본문은 서명하지 않는다).
        실패 분류는 바꾸는 호출의 규칙: 404·408·429를 제외한 숫자 코드의 4xx는 거절로, 404·408·429·5xx·응답 유실은 `CloudTimeout`(반영 여부 모름), 2xx인데 `{"success": true}`가 아니면 성공으로 읽지 않는다.
        입력 검사·이름 가드는 부르는 쪽(`NcpCloud.set_tag`)이 한다."""
        self._require_simulation()
        ts = str(int(self._clock() * 1000))
        headers = {"x-ncp-apigw-timestamp": ts, "x-ncp-iam-access-key": self.cfg.access_key,
                   "x-ncp-apigw-signature-v2": sign("POST", RM_TAGS, ts, self.cfg.access_key, self.cfg.secret_key),
                   "Accept": "application/json", "Content-Type": "application/json"}
        body = json.dumps({"nrnList": [nrn], "tagKey": key, "tagValue": value}).encode("utf-8")      # 문자열 배열 — 문서 curl 예시(필드 표는 객체처럼 읽히지만 예시가 실제 모양이다)
        self.last_error = ""
        try:
            status, data = self._transport("POST", RM_HOST + RM_TAGS, headers, self.timeout, body)
        except NetError:
            self.last_error = "network"
            raise CloudTimeout("network") from None
        if not 200 <= status < 300:
            self.last_error = error_shape(status, data)
            raise _classify(status, data, True)
        ok = isinstance(data, dict) and (data.get("success") is True or (isinstance(data.get("success"), str) and data["success"] == "true"))   # 문서 예시는 문자열 "true"
        if not ok:
            self.last_error = error_shape(status, data)
            raise CloudTimeout("bad_response")


# ---- Cloud Activity Tracer 읽기(진단용) -----------------------------------------------------------------
AT_HOST = "https://cloudactivitytracer.apigw.ntruss.com"
AT_ACTIVITIES = "/api/v2/activities"                     # v2 GET(문서). v1은 POST `/api/v1/activities` — 두 문서가 상충하고 v1 폐기 여부는 문서에 없다 ⬜


_READ_ENDPOINTS = frozenset({
    *(("GET", HOST + VSERVER + "/" + op) for op in _READ_OPERATIONS),
    ("POST", RM_HOST + RM_RESOURCES),
    ("GET", AT_HOST + AT_ACTIVITIES),
})


class NcpActivityTracer:
    """활동 이력 한 쪽의 **본문 그대로**를 읽는다(해석하지 않는다). 이벤트 이름 목록·보관 기간·기록 지연·필요한 권한 이름이 문서에 없어(⬜) 서버 마지막 시작 시각·
    중지·삭제 기록으로 쓰지 않는다 — `ncp_live check`가 실제 계정에서 이름과 모양을 관측하는 용도다. 읽기 호출만 한다."""

    def __init__(self, config: NcpConfig, *, transport: Transport | None = None, clock: Callable[[], float] = time.time, timeout: float = 30.0) -> None:
        _check_config(config)
        self.cfg, self._transport, self._clock, self.timeout = config, transport or http_transport, clock, timeout

    def __repr__(self) -> str:
        return f"NcpActivityTracer(region={self.cfg.region!r})"

    def search(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = f"{AT_ACTIVITIES}?{urllib.parse.urlencode({**params, 'regionCode': self.cfg.region})}"
        ts = str(int(self._clock() * 1000))
        headers = {"x-ncp-apigw-timestamp": ts, "x-ncp-iam-access-key": self.cfg.access_key,
                   "x-ncp-apigw-signature-v2": sign("GET", uri, ts, self.cfg.access_key, self.cfg.secret_key), "Accept": "application/json"}
        try:
            status, data = self._transport("GET", AT_HOST + uri, headers, self.timeout)
        except NetError:
            raise CloudTimeout("network") from None
        if not 200 <= status < 300:
            raise _classify(status, data, False)
        if not isinstance(data, dict) or not data:
            raise CloudUnavailable("bad_response")
        return data


def ncp_identity_users(cloud: Any, role_id: str) -> list[str]:
    """NCP: 이 신원을 쓰는 곳은 확인하는 방법을 읽지 못했다 — `CloudUnavailable`을 내면 게이트는 보류로 다룬다(fail-closed)."""
    raise CloudUnavailable("identity_users_unsupported")


NCP = ProviderProfile(name="ncp", identity_users=ncp_identity_users, leftover_log_prefixes=(), volume_safety_nets=False, backup_lock=False)   # Recycle Bin은 AWS 개념
