"""NCP 읽기 전용 실호출 확인(`check`) — `ncp_cloud`의 ⬜ 가정을 **실제 NCP가 열리는 날** 한 번에 관측해 「확인 / 어긋남 / 관측 못 함」으로 적는다.

계정이 없는 지금은 가짜 전송 시험만 한다(`tests/test_ncp_live.py`). 이 모듈은 **바꾸는 호출을 하나도 하지 않는다**: 목록 읽기(서버·블록 스토리지·스냅샷)와
Resource Manager 조회, 그리고 일부러 틀린 서명·없는 번호로 부르는 읽기 호출뿐이다. 반납 보호·실행 중 거부 등 **바꾸는 호출에서만 드러나는 가정**
(추가 볼륨·공인 IP 서버의 반납 거절 코드, 스냅샷 만들기·복원)은 시험 전용 자원이 생긴 뒤의 별도 단계다 — 여기서는 「관측 못 함」으로 남긴다.

출력에는 자원 이름·번호·계정을 쓰지 않는다 — **필드 이름·건수·형식(숫자를 9로 바꾼 모양)·코드 값**만 남긴다.
공통 가드: `SERVER_GUARD_ALLOW_REAL_NCP=1`, 접근·비밀 키, 한국 리전, 승인 표시 `--approve`.
종료 코드: 0 = 전부 확인(읽기 밖 항목 없음) · 1 = 어긋남 있음 · 2 = 가드·승인 · 3 = 관측 못 함·중단 있음 · 4 = 읽을 수 있는 것은 모두 확인, 읽기 밖 가정이 남음(이 도구에서는 늘 이 경우가 최선이다).
사용: `PYTHONPATH=src python -m server_guard.ncp_live check --approve [--out 결과.json]`

`gate`(S1): **우리 게이트(`evaluate_delete`·`stop_denial`)를 실제 자원에 그대로 돌려 판정 코드만** 본다. 바꾸는 호출은 **두 겹으로 막는다** — 전송층(`read_only_transport`: 읽기 모양의
호출만 지나간다)과 어댑터 껍데기(`_ProbeCloud`: 정지·삭제 등은 `NotSupported`로 돌려주고 시도를 센다). 판정은 두 번 낸다: 실제 태그 그대로, 그리고 「`env=test` 태그가 있다고 치면」(가정, 태그 쓰기가 없어서
태그 뒤의 문을 보려는 것 — 실제 판정이 아니다). 출력은 종류·상태·태그 개수·판정 코드뿐이다(이름·번호 없음)."""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import re
import sys
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone
from dataclasses import asdict, dataclass
from typing import Any

from .backup import BackupVerifier
from .executor import stop_denial
from .gate import Approval, Ledger, evaluate_delete
from .ncp_cloud import (AT_ACTIVITIES, AT_HOST, HOST, NCP, RM_HOST, RM_RESOURCES, RM_TYPES, VSERVER, NcpActivityTracer, NcpCloud, NcpGuardError,
                        NcpResourceTags, NetError, Transport, config_from_env, error_code, http_transport)
from .port import AccessDenied, CloudError, NotSupported

CONFIRMED, CONTRADICTED, UNOBSERVED, INFO, BEYOND_READ = "확인", "어긋남", "관측 못 함", "참고", "읽기 밖"       # 참고 = 사람이 읽고 정할 관측값, 읽기 밖 = 읽기 호출로는 원래 볼 수 없는 것(관측 못 함과 달리 종료 코드에 영향 없음)
_SERVER_EXPECTED = ("serverInstanceNo", "serverName", "serverInstanceStatus", "serverInstanceOperation", "createDate", "isProtectServerTermination",
                    "serverSpecCode", "serverImageNo")                      # `publicIp`는 공인 IP가 없으면 응답에 없다(2026-12-22 실호출) — 아래 별도 판정
_VOLUME_EXPECTED = ("blockStorageInstanceNo", "blockStorageName", "blockStorageInstanceStatus", "createDate", "blockStorageSize", "isReturnProtection")
_TRANSIENT_OPS = frozenset({"OPTMZ", "SHTDN", "TERMT", "START"})            # 2026-12-22 실호출에서 본 일시 작업 코드: 볼륨 생성 직후 `OPTMZ`(90초 뒤 `NULL`), 서버 정지 직후 `SHTDN`·반납 직후 `TERMT`·생성 중 `START`. 본 적 없는 값은 넣지 않는다
_SNAPSHOT_EXPECTED = ("blockStorageSnapshotInstanceNo", "blockStorageSnapshotName", "blockStorageSnapshotInstanceStatus", "createDate",
                      "originalBlockStorageInstanceNo")


@dataclass(frozen=True)
class Finding:
    key: str                  # 가정의 이름(ncp_cloud 문서의 ⬜ 항목)
    assumption: str           # 코드가 믿고 있는 것
    observed: str             # 실제로 본 것(이름·번호 없이)
    verdict: str              # 확인 | 어긋남 | 관측 못 함

    def __post_init__(self) -> None:
        for name, limit in (("key", 200), ("assumption", 600), ("observed", 4000)):
            object.__setattr__(self, name, _clean(getattr(self, name), limit))


_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _clean(text: Any, limit: int) -> str:
    """보고서에 서버가 보낸 값이 줄바꿈·제어 문자(터미널 이스케이프)·짝 없는 서로게이트로 들어와 줄을 위조하거나 출력을 끊지 못하게 한다."""
    t = str(text).encode("utf-8", "backslashreplace").decode("utf-8")
    t = _CTRL.sub(" ", t)
    return t if len(t) <= limit else t[:limit] + "…(잘림)"


_EVENT_TIME = re.compile(r"9999-99-99T99:99:99(\.9{1,9})?[+-]99:99")        # `_shape`가 숫자를 9로 바꾼 뒤의 모양


def _shape(v: Any) -> str:
    """값의 모양만: 문자열은 숫자를 9로, 그 밖은 형 이름. 이름·번호가 결과에 남지 않게 한다."""
    return re.sub(r"[0-9]", "9", v)[:40] if isinstance(v, str) else type(v).__name__


def _rm_by_number(tags: Any, region: str, number: Any, name: Any) -> str:
    """이름으로 못 찾았을 때만 부른다 — 번호만 맞는 항목의 (상품, 유형, 플랫폼)을 후보로 보여 준다. 번호 공간이 종류마다 따로라 겹칠 수 있어 **확인으로 올리지 않는다**.
    이름·번호는 결과에 남기지 않는다."""
    try:
        data = tags.search({"regionCode": region, "resourceId": str(number), "page": 0, "size": 100})
    except CloudError as e:
        return f"번호로만 조회 실패({type(e).__name__}:{e})"
    hits = [i for i in data["items"] if isinstance(i, dict) and str(i.get("resourceId")) == str(number)]
    pairs = sorted({(str(i.get("productName")), str(i.get("resourceType")), str(i.get("platformType"))) for i in hits})
    named = sum(1 for i in hits if i.get("resourceName") == name)
    more = " · 첫 쪽만 읽었다(더 있다)" if data["hasMore"] else ""
    return f"번호만 맞는 것 {pairs or '없음'}(그중 이름도 같은 항목 {named}개){more}"


def _parse_server_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z")                      # 서버 응답의 시각 형식(`+0900`·`+09:00` 둘 다 받는다)


def _age_minutes(value: Any, now: datetime, parse: Any) -> int | None:
    """지금으로부터 몇 분 전인가(음수 = 미래). 읽지 못하거나 오프셋이 없으면 `None` — 값을 짐작하지 않는다."""
    if not isinstance(value, str):
        return None
    try:
        when = parse(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if when.tzinfo is None:
        return None
    try:
        return int((now - when).total_seconds() // 60)
    except OverflowError:
        return None


def _age_text(minutes: int | None) -> str:
    if minutes is None:
        return "읽지 못함"
    return f"{minutes}분 전" if minutes >= 0 else f"시계보다 앞(+{-minutes}분)"


def _sane_size(x: Any) -> bool:
    try:
        return not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(x) and x >= 0
    except OverflowError:                                                                                          # 10**400은 float로 바꿀 수 없다
        return False


def _body_root(op: str, data: dict[str, Any]) -> dict[str, Any]:
    r = data.get(op + "Response") if isinstance(data, dict) else None
    return r if isinstance(r, dict) else {}


def _keys(rows: list[dict[str, Any]]) -> set[str]:
    return set().union(*(r.keys() for r in rows)) if rows else set()


def _c(d: Any, key: str) -> str:
    """`{key: {"code": …}}`의 코드. 모양이 틀리면 빈 문자열 — 응답이 이상해도 도구가 죽지 않는다."""
    v = d.get(key) if isinstance(d, dict) else None
    return str(v.get("code", "")) if isinstance(v, dict) else ""


def _has_code(d: Any, key: str) -> bool:
    """어댑터 `_idle`과 **같은 기준**: `{key: {"code": 비어 있지 않은 문자열}}`. `{"code": null}`·숫자는 어댑터가 `operation_unknown`으로 거부하므로 있다고 보지 않는다."""
    v = d.get(key) if isinstance(d, dict) else None
    return isinstance(v, dict) and isinstance(v.get("code"), str) and bool(v["code"])


def run_check(cloud: NcpCloud, tags: NcpResourceTags, tracer: NcpActivityTracer | None = None, now: float | None = None,
              sink: list[Finding] | None = None) -> list[Finding]:
    """읽기만 한다. 처음 호출(서명·권한)이 실패하면 나머지는 「관측 못 함」으로 두고 거기서 멈춘다. `sink`를 주면 도중에 예외가 나도 그때까지의 판정이 남는다."""
    out: list[Finding] = [] if sink is None else sink
    add = lambda key, assumption, observed, verdict: out.append(Finding(key, assumption, observed, verdict))     # noqa: E731

    # 1. 서명·권한 — 첫 목록 읽기가 되면 문서의 서명 규칙(헤더 이름 `-v2`, 쿼리 포함 URI)이 맞다
    try:
        servers = cloud.raw_rows("instance")
        volumes = cloud.raw_rows("volume")
        snaps = cloud.raw_rows("snapshot")
    except AccessDenied:
        add("서명·권한", "헤더 `x-ncp-apigw-signature-v2`, 서명 URI = 경로+쿼리(문서). SDK는 `-v1`을 쓴다", "401·403 — 서명 형식이 틀렸거나 키 권한이 없다", CONTRADICTED)
        return out
    except (CloudError, NetError) as e:
        add("서명·권한", "목록을 읽을 수 있다", f"읽지 못함({type(e).__name__}:{e})", UNOBSERVED)
        return out
    add("서명·권한", "헤더 `x-ncp-apigw-signature-v2`, 서명 URI = 경로+쿼리(문서). SDK는 `-v1`을 쓴다", "목록 세 종류를 읽었다", CONFIRMED)
    counts = f"서버 {len(servers)}·블록 스토리지 {len(volumes)}·스냅샷 {len(snaps)}"

    # 2. 응답 필드 — 코드가 읽는 필드가 있는가, 그 밖에 어떤 필드가 있는가(마지막 시작 시각 후보를 찾는다)
    for label, rows, expected in (("서버", servers, _SERVER_EXPECTED), ("블록 스토리지", volumes, _VOLUME_EXPECTED), ("스냅샷", snaps, _SNAPSHOT_EXPECTED)):
        if not rows:
            add(f"{label} 필드", "코드가 읽는 필드가 모두 있다", f"{label}가 없어 관측 못 함({counts})", UNOBSERVED)
            continue
        have = _keys(rows)
        missing = [k for k in expected if k not in have]
        extra = sorted(have - set(expected))
        add(f"{label} 필드", "코드가 읽는 필드가 모두 있다", f"빠진 것 {missing or '없음'} · 그 밖의 필드 {extra}", CONTRADICTED if missing else CONFIRMED)
        op_key = {"서버": "serverInstanceOperation", "블록 스토리지": "blockStorageInstanceOperation", "스냅샷": "blockStorageSnapshotInstanceOperation"}[label]
        st_key = op_key.replace("Operation", "Status")
        lacking = sum(1 for r in rows if not _has_code(r, op_key) or not _has_code(r, st_key))                  # 합집합이 아니라 **행마다**, 어댑터와 같은 기준 — 한 행에서만 빠져도 어댑터는 그 자원을 건드리지 않는다
        pairs = sorted({f"{_c(r, st_key) or '?'}/{_c(r, op_key) or '?'}" for r in rows})
        idle_seen = any(_c(r, op_key) == "NULL" for r in rows)                                                   # 어댑터는 `NULL`만 유휴로 본다 — 한 행도 없으면 아무것도 지우지 못한다
        transient_only = all(_c(r, op_key) in _TRANSIENT_OPS for r in rows)                                       # 아래 판정 순서에서만 쓴다(읽지 못한 행·`NULL` 행이 먼저 걸러진다)
        verdict = (CONTRADICTED if lacking                                                                         # 한 행이라도 못 읽으면 어댑터는 그 자원을 건드리지 않는다 — 일시 값이 섞여도 어긋남
                   else CONFIRMED if idle_seen                                                                     # 유휴 값 `NULL`을 한 행이라도 봤다
                   else UNOBSERVED if transient_only                                                               # 모든 행이 관측한 일시 값뿐 — 가정이 틀린 것이 아니라 아직 못 본 것
                   else CONTRADICTED)                                                                              # 본 적 없는 값뿐 — 유휴 값이 `NULL`이 아닐 수 있다
        note = f" — 관측한 일시 상태({sorted({_c(r, op_key) for r in rows})})로만 보였다. 생성·정지·반납 직후일 수 있어 잠시 뒤 다시 읽는다" if verdict == UNOBSERVED else ""
        add(f"{label} 작업 상태 필드", "모든 행에 상태·작업 코드가 있고 유휴 값은 `NULL`이다(어댑터는 `NULL`만 유휴로 읽는다 — 문서 예시 ⬜)",
            f"읽지 못한 행 {lacking}/{len(rows)} · `NULL`인 행 {'있음' if idle_seen else '없음'} · (상태/작업) 값 {pairs}{note}", verdict)
    pub_key = "서버 publicIp 필드"
    pub_want = "공인 IP가 붙은 서버에서는 문자열로 온다. 없는 서버는 빈 문자열·null·필드 없음 중 하나다 — 어댑터는 문자열이 아니면 「모름」으로 읽고 빈 문자열만 「없음」으로 읽는다"
    if not servers:
        add(pub_key, pub_want, "서버가 없어 관측 못 함", UNOBSERVED)
    else:
        shape = Counter("없음" if "publicIp" not in r else "null" if r["publicIp"] is None else ("빈 문자열" if r["publicIp"] == "" else "문자열")
                        if isinstance(r["publicIp"], str) else "그 밖" for r in servers)
        seen = f"문자열 {shape['문자열']} · 빈 문자열 {shape['빈 문자열']} · null {shape['null']} · 없음 {shape['없음']} · 그 밖의 형 {shape['그 밖']}"
        if shape["그 밖"]:
            add(pub_key, pub_want, seen + " — 문자열도 null도 아닌 값이 있다", CONTRADICTED)
        elif shape["문자열"]:
            add(pub_key, pub_want, seen, CONFIRMED)
        else:
            add(pub_key, pub_want, seen + " — 공인 IP가 붙은 서버가 없어 필드 모양을 모른다(없는 서버의 응답에 필드가 없다는 것까지만 안다)", UNOBSERVED)
    if volumes:
        key = "블록 스토리지의 연결 서버 필드"
        want = "볼륨 응답이 연결 서버 번호(`serverInstanceNo`)를 담고, 서버별 필터 조회가 그 서버의 볼륨만 돌려준다 — 어댑터는 번호로 대조한다"
        server_ids = {str(x["serverInstanceNo"]) for x in servers}
        try:
            asked = [str(x["serverInstanceNo"]) for x in servers[:5]]
            filtered = [cloud.raw_rows("volume", {"serverInstanceNo": s}) for s in asked]
            sets = [{str(r.get("blockStorageInstanceNo")) for r in rows} for rows in filtered]
            per_server = [len(x) for x in sets]
            all_ids = {str(v.get("blockStorageInstanceNo")) for v in volumes}
        except CloudError as e:
            add(key, want, f"필터 조회 실패({type(e).__name__}:{e})", UNOBSERVED)
        else:
            attached = [v for v in volumes if _c(v, "blockStorageInstanceStatus") == "ATTAC"]
            owner_missing = sum(1 for v in attached if not str(v.get("serverInstanceNo", "")).isdigit())
            owner_dangling = sum(1 for v in volumes if v.get("serverInstanceNo") not in (None, "") and str(v["serverInstanceNo"]) not in server_ids)   # 상태와 상관없이 번호가 있는 행 전부
            wrong_owner = sum(1 for s, rows in zip(asked, filtered) for r in rows if str(r.get("serverInstanceNo")) != s)
            base = f"붙은(ATTAC) 볼륨 {len(attached)}개 중 번호 없음 {owner_missing}·번호가 서버 목록에 없는 볼륨 {owner_dangling} · 서버별 필터 결과 건수 {per_server} / 전체 {len(volumes)} · 필터 결과 중 조회한 서버와 다른 번호·번호 없음 {wrong_owner}행"
            if owner_missing:
                add(key, want, base + " — 붙은 볼륨의 응답에 연결 서버 번호가 없다(어댑터가 서버에 붙이지 못한다)", CONTRADICTED)
            elif owner_dangling:
                add(key, want, base + " — 서버 목록에 없는 서버를 가리킨다", CONTRADICTED)
            elif wrong_owner:
                add(key, want, base + " — 필터 결과의 연결 서버 번호가 조회한 서버와 다르거나 없다(필터가 무시되거나 응답을 믿을 수 없다)", CONTRADICTED)
            elif len(servers) < 2 or len(volumes) < 2:
                matched = " · 응답의 연결 서버 번호는 서버 번호와 일치한다" if attached else ""
                add(key, want, base + matched + " — 서버·볼륨이 둘 미만이라 필터가 걸러 내는지는 관측 못 함", UNOBSERVED)
            elif all(n == len(volumes) for n in per_server):
                add(key, want, base + " — 서버마다 전체가 돌아오면 필터가 무시된 것이다", CONTRADICTED)
            elif any(x - all_ids for x in sets):
                add(key, want, base + " — 전체 목록에 없는 볼륨이 돌아왔다", CONTRADICTED)
            elif any(a & b for i, a in enumerate(sets) for b in sets[i + 1:]):
                add(key, want, base + " — 한 볼륨이 여러 서버에 붙을 수 없는데 겹친다(필터가 무시되거나 엉뚱하다)", CONTRADICTED)
            elif not any(sets):
                add(key, want, base + " — 어느 서버에도 붙은 볼륨이 없어 필터가 동작하는지 관측 못 함", UNOBSERVED)
            else:
                add(key, want, base + " · 서로 겹치지 않고 전체의 부분집합이고 번호가 모두 조회한 서버와 같다 · 기본(부팅) 볼륨이 목록에 포함되는지는 볼륨 종류 값으로 따로 본다", CONFIRMED)

    # 3. 날짜 형식·`uptime`의 뜻
    if servers:
        shapes = sorted({_shape(s.get("createDate")) for s in servers})
        add("생성 시각 형식", "`2025-06-11T17:00:14+0900` — 콜론 없는 오프셋", f"모양 {shapes}", CONFIRMED if shapes == ["9999-99-99T99:99:99+9999"] else CONTRADICTED)
        t_now = datetime.fromtimestamp(time.time() if now is None else now, tz=timezone.utc)
        entries = []
        for s in servers[:10]:
            if "uptime" not in s:
                entries.append(f"{_c(s, 'serverInstanceStatus') or '?'}: uptime 필드 없음")
                continue
            up = _age_minutes(s.get("uptime"), t_now, _parse_server_time)
            made = _age_minutes(s.get("createDate"), t_now, _parse_server_time)
            entries.append(f"{_c(s, 'serverInstanceStatus') or '?'}: uptime {_age_text(up)} · 모양 {_shape(s.get('uptime'))} "
                           f"(생성 {_age_text(made)})")          # 시각 값은 남기지 않고 지금으로부터의 경과 분만 — 정지·시작 전후를 견줄 수 있다
        more = f" · 그 밖 {len(servers) - 10}대는 생략" if len(servers) > 10 else ""
        add("`uptime`의 뜻", "문서에 정의가 없어 마지막 시작 시각으로 쓰지 않는다 — 2026-12-22 콘솔에서 정지→시작을 한 번 해 본 결과 "
            "정지 중에는 값이 바뀌지 않고 시작하면 0분 전 근처로 리셋됐다(서버 안 재부팅·콘솔 재시작은 시험하지 않았다)",
            f"{entries}{more} — 정지 전후·시작 직후의 경과 분을 견주면 같은 일을 볼 수 있다. 재부팅·재시작과 도구가 직접 일으킨 시작·정지는 따로 해 봐야 안다", BEYOND_READ)
    else:
        add("생성 시각 형식", "`2025-06-11T17:00:14+0900`", "서버가 없어 관측 못 함", UNOBSERVED)

    # 4. 쪽 번호·totalRows — pageSize=1로 쪽을 넘겨 보며 문서의 「0과 1은 같은 쪽」, 「totalRows는 전체 건수」를 본다
    if len(servers) >= 2:
        pages = {}
        for no in (0, 1, 2):
            _, d = cloud.probe("getServerInstanceList", {"pageNo": no, "pageSize": 1})
            r = _body_root("getServerInstanceList", d)
            pages[no] = ([str(x.get("serverInstanceNo")) for x in r.get("serverInstanceList", []) if isinstance(x, dict)], r.get("totalRows"))
        same01 = pages[0][0] == pages[1][0] and bool(pages[0][0])
        add("pageNo 0과 1", "0과 1은 같은 첫 쪽(문서) — 그래서 1부터 센다", f"0과 1이 같다={same01} · 2는 다르다={pages[2][0] != pages[1][0]}",
            CONFIRMED if same01 and pages[2][0] and pages[2][0] != pages[1][0] else CONTRADICTED)
        tot = {t for _, t in pages.values()}
        add("totalRows의 뜻", "전체 건수(문서)", f"쪽 크기 1에서 totalRows={sorted(map(str, tot))}, 실제 서버 수 {len(servers)}",
            CONFIRMED if tot == {len(servers)} else CONTRADICTED)
    else:
        add("pageNo 0과 1", "0과 1은 같은 첫 쪽(문서)", "서버가 2대 미만이라 관측 못 함", UNOBSERVED)
        add("totalRows의 뜻", "전체 건수(문서)", "서버가 2대 미만이라 관측 못 함", UNOBSERVED)
    status, d = cloud.probe("getServerInstanceList", {})                                  # pageNo·pageSize를 안 준 호출
    r = _body_root("getServerInstanceList", d)
    n = len(r.get("serverInstanceList", [])) if status == 200 else -1
    add("pageSize 기본값", "안 주면 1건만 온다(문서)", f"서버 {len(servers)}대일 때 {n}건 받음", CONFIRMED if len(servers) >= 2 and n == 1 else UNOBSERVED)

    # 5. 블록 스토리지 크기 단위
    raw_sizes = [v.get("blockStorageSize") for v in volumes]
    sizes = [x for x in raw_sizes if _sane_size(x)]
    if len(sizes) != len(raw_sizes):                                                                               # 어댑터(`_gb`)와 같은 기준 — 읽을 수 없는 크기가 하나라도 있으면 그 볼륨을 못 읽는다
        add("blockStorageSize 단위", "2^30 이상이면 바이트", f"읽을 수 없는 크기가 {len(raw_sizes) - len(sizes)}/{len(raw_sizes)}개 있다(NaN·Infinity·음수·너무 큰 수·숫자가 아님) — 어댑터는 그 볼륨을 읽지 못한 것으로 다룬다", CONTRADICTED)
    elif sizes:
        m = int(min(sizes))
        add("blockStorageSize 단위", "2^30 이상이면 바이트로 보고 GiB로 바꾼다(문서 예시 10737418240)", f"가장 작은 값 {m}",
            CONFIRMED if m >= (1 << 30) else CONTRADICTED)
    else:
        add("blockStorageSize 단위", "2^30 이상이면 바이트", "블록 스토리지가 없어 관측 못 함", UNOBSERVED)

    # 6. 오류 본문 모양 — 읽기 호출로만: 틀린 서명, 없는 번호
    status, d = cloud.probe("getServerInstanceList", {"pageNo": 1, "pageSize": 1}, secret=cloud.cfg.secret_key[::-1] + "x")
    add("틀린 서명의 응답", "401 + `error.errorCode`(공통 레거시: 200 인증 실패)", f"HTTP {status} · 코드 {error_code(d) or '없음'} · 최상위 키 {sorted(d)[:5]}",
        CONFIRMED if status == 401 else CONTRADICTED)
    status, d = cloud.probe("getServerInstanceList", {"serverInstanceNoList.1": "999999999999", "pageNo": 1, "pageSize": 1})
    r = _body_root("getServerInstanceList", d)
    add("없는 번호로 조회", "오류가 아니라 200 + 빈 목록(어댑터의 삭제 뒤 「사라짐」 확인이 이것에 기댄다 — 4xx면 삭제 뒤 결과가 UNKNOWN으로 남는다)",
        f"HTTP {status} · returnCode {error_code({'x': {'returnCode': r['returnCode']}}) if 'returnCode' in r else (error_code(d) or '없음')} · totalRows {_shape(r.get('totalRows')) if not isinstance(r.get('totalRows'), int) else r.get('totalRows')} · 받은 건수 {len(r['serverInstanceList']) if isinstance(r.get('serverInstanceList'), list) else '—'}",
        CONTRADICTED if status != 200 else (CONFIRMED if r.get("totalRows") == 0 else CONTRADICTED))

    # 7. Resource Manager — 서버 태그 읽기와, 블록 스토리지·스냅샷의 상품·유형 이름
    if servers:
        try:
            got = tags.read("instance", str(servers[0]["serverInstanceNo"]))
            if got is None:
                add("Resource Manager(서버)", "v1 POST로 읽히고 `VPCServer`/`Server`로 맞는다", "응답은 왔지만 그 서버가 조회되지 않았다 — 상품·유형 이름이 다르거나 아직 안 보인다", UNOBSERVED)
            else:
                add("Resource Manager(서버)", "v1 POST로 읽히고 `VPCServer`/`Server`로 맞는다", f"조회됨 — 태그 {len(got)}개(키 이름은 자유 입력이라 적지 않는다)", CONFIRMED)
        except CloudError as e:
            add("Resource Manager(서버)", "v1 POST로 읽히고 `VPCServer`/`Server`로 맞는다", f"읽지 못함({type(e).__name__}:{e}) — 권한·호스트·일시 장애일 수 있어 가정이 틀렸다고 보지 않는다", UNOBSERVED)
    else:
        add("Resource Manager(서버)", "v1 POST로 읽히고 `VPCServer`/`Server`로 맞는다", "서버가 없어 관측 못 함", UNOBSERVED)
    vol_pair = RM_TYPES["volume"]
    vol_want = f"v1 POST로 읽히고 `{vol_pair[0]}`/`{vol_pair[1]}`로 맞는다(어댑터의 매핑)"
    if volumes:
        try:
            got = tags.read("volume", str(volumes[0]["blockStorageInstanceNo"]))
            if got is None:
                add("Resource Manager(블록 스토리지)", vol_want, "응답은 왔지만 그 볼륨이 조회되지 않았다 — 상품·유형 이름이 다르거나 아직 안 보인다(생성 직후에는 늦게 보일 수 있다 — 2026-12-22 실호출)", UNOBSERVED)
            else:
                add("Resource Manager(블록 스토리지)", vol_want, f"조회됨 — 태그 {len(got)}개(키 이름은 자유 입력이라 적지 않는다)", CONFIRMED)
        except CloudError as e:
            add("Resource Manager(블록 스토리지)", vol_want, f"읽지 못함({type(e).__name__}:{e}) — 권한·호스트·일시 장애일 수 있어 가정이 틀렸다고 보지 않는다", UNOBSERVED)
    else:
        add("Resource Manager(블록 스토리지)", vol_want, "블록 스토리지가 없어 관측 못 함", UNOBSERVED)
    for label, kind, rows, no_f, name_f in (("블록 스토리지", "volume", volumes, "blockStorageInstanceNo", "blockStorageName"),
                                            ("스냅샷", "snapshot", snaps, "blockStorageSnapshotInstanceNo", "blockStorageSnapshotName")):
        mapped = RM_TYPES.get(kind)                                                              # 어댑터가 읽는 (상품, 유형) — 스냅샷은 아직 없다
        want = f"어댑터가 `{mapped[0]}`/`{mapped[1]}`로 읽는다" if mapped else "문서에 이름이 없다 → 태그를 읽지 않는다(`{}`)"
        if not rows:
            add(f"Resource Manager 상품·유형({label})", want, f"{label}가 없어 관측 못 함", UNOBSERVED)
            continue
        try:
            data = tags.search({"regionCode": cloud.cfg.region, "resourceName": rows[0][name_f], "page": 0, "size": 100})
            pairs = sorted({(str(i.get("productName")), str(i.get("resourceType")), str(i.get("platformType"))) for i in data["items"]
                            if isinstance(i, dict) and str(i.get("resourceId")) == str(rows[0][no_f]) and i.get("resourceName") == rows[0][name_f]})
            note = "" if len(pairs) == 1 else " · " + _rm_by_number(tags, cloud.cfg.region, rows[0][no_f], rows[0][name_f])    # 이름이 다르면 번호로만 찾아 후보를 보여 준다
            judged = UNOBSERVED if len(pairs) != 1 else (CONFIRMED if mapped is None or pairs[0][:2] == mapped else CONTRADICTED)   # 매핑이 있으면 그것과 같아야 확인이다
            add(f"Resource Manager 상품·유형({label})", want, f"(상품, 유형, 플랫폼) 이름과 번호가 모두 맞는 것 {pairs or '조회되지 않음'}{note}", judged)
        except CloudError as e:
            add(f"Resource Manager 상품·유형({label})", want, f"실패({type(e).__name__}:{e})", UNOBSERVED)

    # 8. Cloud Activity Tracer(읽기) — 이벤트 이름·시각 형식·보관 기간·자원 ID 필터. 서버 마지막 시작 시각과 중지·삭제 기록을 이 이력으로 풀 수 있는지 가늠한다
    out += _activity_findings(cloud, tracer, servers, time.time() if now is None else now)

    # 9. 바꾸는 호출에서만 드러나는 가정 — 여기서는 보지 않는다
    for key, assumption in (("반납 보호·실행 중 거부의 오류 코드(VPC)", "반납 보호 `1101007`·볼륨 작업 중 정지 `3001008`은 2026-12-22 실호출로 관측했다. 추가 볼륨·공인 IP 서버의 반납 거절 코드는 아직 못 봤다 — VPC 문서에 오류 표 없음"),
                            ("스냅샷 만들기·복원 검사", "KVM 구성(zoneCode·볼륨 종류)·비용·태그 부착 순서"),
                            ("서버 마지막 시작 시각", "`uptime`이 시작 시각인지: 2026-12-22 콘솔 정지→시작 한 사이클에서 `uptime`이 활동 이력의 시작 이벤트와 같은 분으로 맞았다 — "
                             "한 번의 관찰이고 재부팅·재시작은 시험하지 않았고 도구가 직접 일으킨 시작도 아니라 읽기 밖으로 둔다"),
                            ("반납한 서버가 목록에서 사라지는지", "어댑터는 목록에서의 부재만 「반납됨」으로 읽는다 — `TERMT` 상태로 계속 보이면 성공한 삭제도 모름(UNKNOWN)으로 남는다"),
                            ("바꾸는 호출의 응답·거절 모양", "접수 응답이 대상 번호를 담는지, 거절이 숫자 코드(HTTP 4xx 또는 200 + `returnCode`≠0)로 오는지 — 거절을 「호출 전 거절」로 읽는 근거")):
        add(key, assumption, "읽기만 하는 이 도구로는 볼 수 없다 — 시험 전용 자원이 생긴 뒤 별도 단계", BEYOND_READ)
    return out


def _activity_findings(cloud: NcpCloud, tracer: NcpActivityTracer | None, servers: list[dict[str, Any]], now: float) -> list[Finding]:
    A = "활동 이력(Cloud Activity Tracer v2 GET /activities)"
    if tracer is None:
        return [Finding(A, "읽을 수 있다", "도구를 받지 못해 관측 못 함", UNOBSERVED)]
    t = datetime.fromtimestamp(now, tz=timezone.utc)
    window = {"fromDateTime": (t - timedelta(days=120)).isoformat(timespec="seconds"), "toDateTime": t.isoformat(timespec="seconds"), "pageNo": 0, "pageSize": 1000}
    try:
        data = tracer.search(window)
    except (CloudError, NetError) as e:
        return [Finding(A, "읽을 수 있다(권한 액션 이름은 문서에 없다)", f"읽지 못함({type(e).__name__}:{e}) — 권한·호스트·경로 중 하나", UNOBSERVED)]
    key, rows = next(((k, v) for k, v in data.items() if isinstance(v, list) and all(isinstance(x, dict) for x in v)), (None, []))
    f = [Finding(A, "응답에서 이력 목록을 찾을 수 있다", f"최상위 키 {sorted(data)} · 목록 키 {key!r} · 120일 구간 첫 쪽 {len(rows)}건 · 항목 필드 {sorted(_keys(rows))}",
                 CONFIRMED if key else CONTRADICTED)]
    if not rows:
        return f + [Finding(f"{A}: 이벤트 이름·시각·보관", "서버 시작·정지·반납 이벤트 이름을 알 수 있다", "이력이 없어 관측 못 함", UNOBSERVED)]
    newest: dict[str, int | None] = {}
    for r in rows:
        key = str(r.get("actionDisplayName"))[:60]
        age = _age_minutes(r.get("eventDateTime"), t, datetime.fromisoformat)
        if key not in newest or (age is not None and (newest[key] is None or age < newest[key])):       # 가장 최근(경과가 가장 짧은) 시각
            newest[key] = age
    names = [(n, c, f"최근 {_age_text(newest.get(n))}") for n, c in Counter(str(r.get("actionDisplayName"))[:60] for r in rows).most_common(40)]
    f.append(Finding(f"{A}: 이벤트 이름", "서버 정지·시작 이벤트 이름은 2026-12-22 콘솔 시험에서 `Shutdown Server Instance`·`Start Server Instance`로 관측됐다. 반납·블록 스토리지 삭제·스냅샷 이벤트 이름은 문서에 없다 → 이름을 보고 정한다",
                     f"actionDisplayName(건수, 가장 최근 이벤트) {names} · actionResultType {sorted({str(r.get('actionResultType')) for r in rows})} · sourceType {sorted({str(r.get('sourceType')) for r in rows})}", INFO))
    shapes = sorted({_shape(r.get("eventDateTime")) for r in rows})
    f.append(Finding(f"{A}: 시각 형식", "ISO 8601, 콜론 있는 오프셋(`+09:00`), 소수 초는 없거나 1~9자리 — 문서 예시 `2020-05-06T14:30:00+09:00`에는 소수 초가 없지만 2026-12-22 실호출은 `.99`·`.999`를 돌려줬다",
                     f"모양 {shapes}", CONFIRMED if shapes and all(_EVENT_TIME.fullmatch(s) for s in shapes) else CONTRADICTED))
    if len(rows) < window["pageSize"]:                          # 한 쪽에 다 담겼을 때만 가장 오래된 이벤트가 진짜 가장 오래된 것이다
        ages = []
        for r in rows:
            try:
                ages.append((t - datetime.fromisoformat(str(r["eventDateTime"]))).days)
            except (KeyError, ValueError, TypeError):                # 오프셋이 없는 시각(naive)은 비교할 수 없다 — 읽지 못한 시각으로 둔다
                pass
        f.append(Finding(f"{A}: 보관 기간", "90일(이 문서들에는 없다 ⬜) — 120일을 물어도 90일 안쪽만 돌아온다",
                         f"가장 오래된 이벤트 {max(ages)}일 전" if ages else "시각을 읽지 못함",
                         UNOBSERVED if not ages or max(ages) < 60 else (CONFIRMED if max(ages) <= 90 else CONTRADICTED)))   # 이력이 짧으면(60일 미만) 보관 기간을 가늠할 수 없다
    else:
        f.append(Finding(f"{A}: 보관 기간", "90일 ⬜", "첫 쪽이 꽉 차서 가장 오래된 이벤트를 모른다", UNOBSERVED))
    if servers:
        rid = str(servers[0]["serverInstanceNo"])
        try:
            one = tracer.search({**window, "resourceId": rid})
            got = next((v for v in one.values() if isinstance(v, list)), [])
            same = [str(x.get("resourceId")) == rid for x in got if isinstance(x, dict)]
            distinct = {str(r.get("resourceId")) for r in rows}                                      # 거르지 않은 첫 쪽에 자원이 둘 이상 있어야 필터가 무시됐는지 가려진다
            judged = UNOBSERVED if not same or len(distinct) < 2 else (CONFIRMED if all(same) else CONTRADICTED)
            note = "" if len(distinct) >= 2 else " · 거르지 않은 이력에 자원이 하나뿐이라 필터가 무시돼도 같은 결과다 — 관측 못 함"
            f.append(Finding(f"{A}: 자원 ID 필터", "`resourceId`로 거르면 그 서버의 이벤트만 온다",
                             f"서버 한 대의 120일 이력 {len(same)}건, 번호가 같은 것 {sum(same)}건(거르지 않은 첫 쪽의 자원 종류 {len(distinct)}) · 이름 {sorted({str(x.get('actionDisplayName'))[:60] for x in got if isinstance(x, dict)})}{note}",
                             judged))
        except (CloudError, NetError) as e:
            f.append(Finding(f"{A}: 자원 ID 필터", "`resourceId`로 거르면 그 서버의 이벤트만 온다", f"읽지 못함({type(e).__name__}:{e})", UNOBSERVED))
    else:
        f.append(Finding(f"{A}: 자원 ID 필터", "`resourceId`로 거른다", "서버가 없어 관측 못 함", UNOBSERVED))
    return f


class ReadOnlyViolation(Exception):
    """읽기 전용 전송층이 읽기 모양이 아닌 호출을 막았다. `CloudError`가 아니다 — 어댑터가 「모름」으로 삼키지 못하고 도구가 멈춘다."""


_READ_OP = re.compile(r"get[A-Za-z]+")


def read_only_transport(inner: Transport) -> Transport:
    """읽기 모양의 호출만 `inner`로 넘긴다: VPC Server `GET /vserver/v2/get…`, Resource Manager `POST /api/v1/resources`(조회), Activity Tracer `GET /api/v2/activities`.
    그 밖(정지·반납·생성 같은 이름, 다른 호스트·경로, 다른 방법)은 네트워크 전에 `ReadOnlyViolation`이다. 메시지에는 방법과 경로(작업 이름)만 쓴다 — 쿼리의 번호는 안 쓴다."""
    def guarded(method: str, url: str, headers: dict[str, str], timeout: float, body: bytes | None = None) -> Any:
        u = urllib.parse.urlsplit(url)
        origin = f"{u.scheme}://{u.netloc}"
        ok = ((method == "GET" and origin == HOST and u.path.startswith(VSERVER + "/") and _READ_OP.fullmatch(u.path[len(VSERVER) + 1:]) is not None)
              or (method == "POST" and origin == RM_HOST and u.path == RM_RESOURCES)
              or (method == "GET" and origin == AT_HOST and u.path == AT_ACTIVITIES))
        if not ok:
            raise ReadOnlyViolation(f"{method} {u.path[:80]}")
        return inner(method, url, headers, timeout, body)
    return guarded


class _ProbeCloud:
    """어댑터를 감싼 읽기 전용 껍데기. 바꾸는 메서드는 부르지 않고 `NotSupported`를 내며 시도를 `blocked`에 적는다(어댑터가 실제로 지원하지 않는 것도 같은 예외라 게이트가 보는 동작은 같다).
    그 밖의 이름은 어댑터에 그대로 넘긴다 — 어댑터에 없는 메서드는 `AttributeError` 그대로다(게이트가 「모름」으로 읽는 예외).
    `extra_tags`를 주면 `get`이 돌려주는 자원에 그 태그를 더한다 — **가정 판정용**이고 실제 태그는 건드리지 않는다."""
    _CHANGING = frozenset({"stop", "start", "delete", "create", "create_snapshot", "set_tag", "start_restore_check", "create_db_snapshot", "start_db_restore_check"})

    def __init__(self, cloud: Any, extra_tags: dict[str, str] | None = None) -> None:
        self._cloud, self._extra, self.blocked = cloud, dict(extra_tags or {}), []

    def get(self, resource_id: str, kind: str | None = None) -> Any:
        res = self._cloud.get(resource_id, kind)
        return dataclasses.replace(res, tags={**res.tags, **self._extra}) if self._extra else res

    def __getattr__(self, name: str) -> Any:
        if name in self._CHANGING:
            def refuse(*_a: Any, **_k: Any) -> Any:
                self.blocked.append(name)
                raise NotSupported(f"read_only_probe:{name}")
            return refuse
        return getattr(self._cloud, name)


@dataclass
class GateRow:
    kind: str
    label: str
    state: str
    tags: int                     # 실제로 읽은 태그 개수(이름은 적지 않는다)
    as_is: str                    # 삭제 게이트의 실제 판정 `판정:코드`
    what_if: str                  # 「`env=test` 태그가 있다고 치면」 판정(가정)
    stop_as_is: str               # 정지 재확인의 거부 코드(`OK` = 거부 없음, `-` = 서버가 아님)
    stop_what_if: str
    blocked: int                  # 이 행에서 바꾸는 호출을 시도해 막힌 횟수


_WHAT_IF_TAGS = {"env": "test"}


def run_gate(cloud: NcpCloud, now: datetime) -> list[GateRow]:
    """모든 서버·볼륨·스냅샷에 삭제 게이트를, 서버에는 정지 재확인을 돌린다. 승인은 이 도구가 만든 가짜(승인자 `probe`)이고 **게이트가 어디서 닫히는지만** 본다."""
    issued, expires = now - timedelta(minutes=5), now + timedelta(hours=1)
    counts: dict[str, int] = {}
    rows: list[GateRow] = []
    for res in cloud.list_inventory(["instance", "volume", "snapshot"]):
        counts[res.kind] = counts.get(res.kind, 0) + 1
        started = res.last_started_at if res.kind == "instance" and res.state == "stopped" else None     # 멈춘 서버를 보고 한 승인처럼(D-099 ①②)
        approval = Approval(request_id=f"probe-{len(rows)}", resource_id=res.id, action="delete", approver="probe", issued_at=issued,
                            expires_at=expires, policy_version="probe", target_started_at=started)
        out: dict[str, str] = {}
        blocked = 0
        for pass_name, extra in (("as_is", None), ("what_if", _WHAT_IF_TAGS)):
            probe = _ProbeCloud(cloud, extra)
            try:
                d = evaluate_delete(cloud=probe, verifier=BackupVerifier(probe, lambda: now), ledger=Ledger(), approval=approval, resource_id=res.id,
                                    action="delete", now=now, policy_version="probe", approvers=frozenset({"probe"}),
                                    max_backup_age=timedelta(hours=24), profile=NCP)
                out[pass_name] = f"{d.verdict.name}:{d.code}"
            except Exception as e:                                                       # noqa: BLE001 — 도구의 경계: 판정을 못 낸 것도 한 줄로 남기고 다음으로 간다
                out[pass_name] = f"예외:{type(e).__name__}"
            stop = "-"
            if res.kind == "instance":
                try:
                    code = stop_denial(probe, resource_id=res.id, approver="probe", approvers=frozenset({"probe"}), req_resource_id=res.id,
                                       req_action="stop", issued_at=issued, expires_at=expires, now=now)
                    stop = code or "OK"
                except Exception as e:                                                   # noqa: BLE001
                    stop = f"예외:{type(e).__name__}"
            out["stop_" + pass_name] = stop
            blocked += len(probe.blocked)
        rows.append(GateRow(res.kind, f"{res.kind} {counts[res.kind]}", res.state, len(res.tags), out["as_is"], out["what_if"],
                            out["stop_as_is"], out["stop_what_if"], blocked))
    return rows


def render_gate(rows: list[GateRow]) -> str:
    lines = ["# NCP 게이트 판정(S1) — 실제 자원에 우리 게이트를 돌려 판정만 본다", "",
             "> 바꾸는 호출은 전송층과 어댑터 껍데기에서 두 겹으로 막았다. 「가정」 열은 `env=test` 태그가 있다고 친 판정이며 실제 판정이 아니다. 이름·번호는 적지 않는다.", "",
             "| 자원 | 상태 | 태그 | 삭제 판정(실제) | 삭제 판정(가정) | 정지 재확인(실제) | 정지 재확인(가정) | 막힌 시도 |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    lines += [f"| {r.label} | {r.state} | {r.tags} | {r.as_is} | {r.what_if} | {r.stop_as_is} | {r.stop_what_if} | {r.blocked} |" for r in rows]
    lines += ["", f"합계: 자원 {len(rows)} · 바꾸는 호출 시도(막힘) {sum(r.blocked for r in rows)}"]
    return "\n".join(lines)


def render(findings: list[Finding]) -> str:
    lines = ["# NCP 읽기 전용 실호출 확인", ""]
    beyond = sum(1 for f in findings if f.verdict == BEYOND_READ)
    if beyond:
        lines += [f"> 읽기 밖 {beyond}건은 이 도구로 검증되지 않았다(바꾸는 호출이 필요) — 종료 코드 0이 「가정 검증 끝」이 아니다.", ""]
    for f in findings:
        lines.append(f"- [{f.verdict}] **{f.key}** — 가정: {f.assumption} / 관측: {f.observed}")
    c = {v: sum(1 for f in findings if f.verdict == v) for v in (CONFIRMED, CONTRADICTED, UNOBSERVED, INFO, BEYOND_READ)}
    lines += ["", f"합계: {CONFIRMED} {c[CONFIRMED]} · {CONTRADICTED} {c[CONTRADICTED]} · {UNOBSERVED} {c[UNOBSERVED]} · {INFO} {c[INFO]} · {BEYOND_READ} {c[BEYOND_READ]}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ncp_live", description="NCP 읽기 전용 실호출 확인")
    ap.add_argument("command", choices=["check", "gate"])
    ap.add_argument("--approve", action="store_true", help="실제 NCP를 읽는 것을 승인한다")
    ap.add_argument("--out", help="결과 JSON 경로(이름·번호·계정 없음)")
    a = ap.parse_args(argv)
    if not a.approve:
        print("실제 NCP를 읽습니다. 확인했으면 --approve를 붙이십시오.", file=sys.stderr)
        return 2
    try:
        cfg = config_from_env()
    except NcpGuardError as e:
        print(f"가드: {e}", file=sys.stderr)
        return 2
    if a.command == "gate":
        return _main_gate(cfg, a.out)
    cloud = NcpCloud(cfg)
    sink: list[Finding] = []
    try:
        run_check(cloud, NcpResourceTags(cfg), NcpActivityTracer(cfg), sink=sink)
    except Exception as e:                                                                                # noqa: BLE001 — 도구의 경계: 어떤 예외든 그때까지의 판정을 남기고 형 이름만 적는다     # 연결 실패·모양이 틀린 응답 — 그때까지의 판정은 남기고 중단을 적는다(키가 든 추적 정보는 내지 않는다)
        sink.append(Finding("검사 중단", "응답이 문서의 모양이다", f"중간에 멈췄다({type(e).__name__}) — 그 뒤 항목은 관측 못 함", UNOBSERVED))
    findings = sink
    print(render(findings))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump({"findings": [asdict(f) for f in findings], "at": int(time.time())}, fh, ensure_ascii=False, indent=2)
    if any(f.verdict == CONTRADICTED for f in findings):
        return 1
    if not findings or any(f.verdict == UNOBSERVED for f in findings):
        return 3                                                                           # 관측이 덜 끝났다(어긋남 없음과 다르다 — 중단도 위의 「검사 중단」 항목이 관측 못 함으로 센다)
    return 4 if any(f.verdict == BEYOND_READ for f in findings) else 0                     # 4 = 읽어서 볼 수 있는 것은 모두 확인했으나 읽기 밖 가정이 남았다(핵심 가정이라 0으로 덮지 않는다)


def _main_gate(cfg: Any, out: str | None) -> int:
    """종료 코드: 0 = 끝까지 돌았고 바꾸는 호출 시도 없음 · 3 = 읽다가 멈춤 · 5 = 게이트 경로가 바꾸는 호출을 시도했다(막았다 — 이상 신호)."""
    ro = read_only_transport(http_transport)
    cloud = NcpCloud(cfg, transport=ro, tag_source=NcpResourceTags(cfg, transport=ro), activity_source=NcpActivityTracer(cfg, transport=ro))   # 접속 신호도 읽기 전용 전송으로
    try:
        rows = run_gate(cloud, datetime.now(timezone.utc))
    except Exception as e:                                                                  # noqa: BLE001 — 도구의 경계: 형 이름만 적는다
        print(f"중간에 멈췄다({type(e).__name__})", file=sys.stderr)
        return 3
    print(render_gate(rows))
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump({"rows": [asdict(r) for r in rows], "at": int(time.time())}, fh, ensure_ascii=False, indent=2)
    return 5 if any(r.blocked for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
