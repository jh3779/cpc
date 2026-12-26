"""NCP 어댑터 시험(탐침 1단계) — 실제 NCP 없이, 가짜 전송(Server(VPC) API의 필요한 부분만 흉내)으로 가드·서명·자원 변환·오류 분류를 확인한다.

가짜 전송은 **서명을 독립적으로 다시 계산해** 어댑터가 보낸 값과 대조한다(보낸 쿼리와 서명한 URI가 다르면 401). 또 `pageSize`를 안 주면 **한 건만** 돌려준다
(문서의 기본값 1 함정을 그대로 재현한다). 사양은 공개 API 문서에서 옮겼고 실제 호출로 확인하지 못했다 — 이 시험이 통과해도 「실제 NCP에서 된다」는 뜻이 아니다.

불변 조건
1. 가드가 하나라도 어긋나면(승인 표시·키·리전) 서명하기 전·전송을 부르기 전에 멈춘다. 키 값은 `repr`·오류 메시지에 나오지 않는다.
2. 모든 호출은 서명이 맞고, 목록 호출에는 항상 `pageNo`·`pageSize`가 있다. 끝까지 읽지 못한 목록은 실패한다.
3. 이름이 `sg-`로 시작하지 않는 자원을 바꾸는 호출은 **바꾸는 API를 부르기 전에** 거부한다.
4. 반납 보호가 켜졌거나 읽지 못한 자원은 지우지 않는다. 정지하지 않은 서버·서버에 붙은 볼륨도 지우지 않는다.
5. 바꾸는 호출의 5xx·429·3xx·응답 유실·읽을 수 없는 성공 본문은 「반영 여부 모름」(`CloudTimeout`)이다.
6. 오류 메시지에 응답 문구·키 값이 들어가지 않는다.
7. 리디렉션을 따라가지 않는다(인증 헤더가 다른 주소로 가지 않는다) — 진짜 로컬 HTTP 서버로 확인.
8. 알 수 없는 것은 「없음」이 아니라 예외다(`delete_calls`·시작·태그 쓰기·스냅샷 만들기는 `NotSupported`)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import threading
import urllib.parse
from datetime import datetime, timezone

import pytest

from server_guard import ncp_cloud
from server_guard.model import Instance, Snapshot, Volume
from server_guard.ncp_cloud import (HOST, NCP, NcpCloud, NcpConfig, NcpGuardError, NotSent, Rejected, config_from_env, sign)
from server_guard.port import (AccessDenied, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound, NotPermitted, NotSupported,
                               ResourceInUse)

AK = "AKTESTACCESS1234"
SK = "SKTESTSECRET1234567890"
ENV = {"SERVER_GUARD_ALLOW_REAL_NCP": "1", "SERVER_GUARD_NCP_ACCESS_KEY": AK, "SERVER_GUARD_NCP_SECRET_KEY": SK}
CLOCK = 1_766_300_000.123          # 고정 시각(초)


def loopback_transport(method, url, *args):
    """로컬 서버 응답 처리 시험에서만 해당 주소 하나를 허용한다."""
    assert url.startswith("http://127.0.0.1:")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ncp_cloud, "_READ_ENDPOINTS", {(method, url)})
        return ncp_cloud.http_transport(method, url, *args)


class SimulatedCloud(NcpCloud):
    """변경 경로는 실제 HTTP를 쓰지 않는 시험에서만 연다."""
    def _require_simulation(self):
        assert self._transport is not ncp_cloud.http_transport


class SimulatedTags(ncp_cloud.NcpResourceTags):
    def _require_simulation(self):
        assert self._transport is not ncp_cloud.http_transport


def _ref_sign(method: str, uri: str, ts: str) -> str:
    """어댑터와 **다른 줄**에서 문서의 규칙을 그대로 옮긴 기준 계산."""
    msg = method + " " + uri + "\n" + ts + "\n" + AK
    return base64.b64encode(hmac.new(SK.encode(), msg.encode(), hashlib.sha256).digest()).decode()


def server(no, name="sg-vm", status="NSTOP", op="NULL", protect=False, created="2025-06-11T17:00:14+0900", **extra):
    d = {"serverInstanceNo": str(no), "serverName": name, "serverInstanceStatus": {"code": status}, "serverInstanceOperation": {"code": op},
         "createDate": created, "serverSpecCode": "c2-g3", "serverImageNo": "100", "publicIp": "", "isProtectServerTermination": protect}
    d.update(extra)
    return d


def storage(no, name="sg-disk", status="CREAT", op="NULL", protect=False, size=10737418240, created="2025-06-20T15:35:25+0900"):
    return {"blockStorageInstanceNo": str(no), "blockStorageName": name, "blockStorageInstanceStatus": {"code": status},
            "blockStorageInstanceOperation": {"code": op}, "createDate": created, "blockStorageSize": size, "isReturnProtection": protect,
            "zoneCode": "KR-1"}


def snapshot(no, name="sg-snap", status="CREAT", volume="500", created="2025-06-21T10:00:00+0900", op="NULL"):
    return {"blockStorageSnapshotInstanceNo": str(no), "blockStorageSnapshotName": name,
            "blockStorageSnapshotInstanceStatus": {"code": status}, "blockStorageSnapshotInstanceOperation": {"code": op},
            "originalBlockStorageInstanceNo": str(volume), "createDate": created}


class FakeNcp:
    """필요한 Server(VPC) 경로만 흉내 낸다. 바꾸는 호출은 접수만 하고 읽을 때 진행된다(NCP도 비동기)."""

    def __init__(self):
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.mutations: list[tuple[str, dict[str, str]]] = []
        self.servers: dict[str, dict] = {}
        self.storages: dict[str, dict] = {}
        self.snaps: dict[str, dict] = {}
        self.attached: dict[str, str] = {}              # 블록 스토리지 번호 → 서버 번호
        self.fail: dict[str, tuple[int, object]] = {}    # 작업 이름 → 응답
        self.raw_ok: dict[str, object] = {}              # 작업 이름 → 200 응답 본문 통째로 바꾸기
        self.net_error: set[str] = set()
        self.never_finishes = False
        self.reads_until_done = 1
        self._pending: dict[tuple[str, str], int] = {}
        self.endless = False
        self.ignore_page_no = False                      # 쪽 번호를 무시하고 늘 첫 쪽을 주는 서비스
        self.flaky_reads = 0                             # 바꾸는 호출 뒤 이만큼의 읽기를 500으로 실패시킨다
        self.fail_after_mutation: dict[str, tuple[int, object]] = {}   # 바꾸는 호출이 한 번이라도 있은 **뒤에만** 이 작업을 이 응답으로 실패시킨다

    # --- 가짜 전송 ---
    def __call__(self, method, url, headers, timeout, body=None):
        assert method == "GET" and body is None and url.startswith(HOST), (method, url)
        rest = url[len(HOST):]
        path, _, qs = rest.partition("?")
        assert headers["x-ncp-apigw-timestamp"] == str(int(CLOCK * 1000)), "서명 시각은 밀리초다(문서)"
        if headers["x-ncp-apigw-signature-v2"] != _ref_sign("GET", rest, headers["x-ncp-apigw-timestamp"]) \
                or headers["x-ncp-iam-access-key"] != AK:
            return 401, {"error": {"errorCode": "200", "message": "Authentication Failed"}}
        params = dict(urllib.parse.parse_qsl(qs, keep_blank_values=True))
        assert params.pop("responseFormatType") == "json" and params["regionCode"] == "KR"
        op = path.rsplit("/", 1)[1]
        self.calls.append((op, params))
        if op.startswith(("start", "stop", "terminate", "delete")):
            self.mutations.append((op, params))
        if self.flaky_reads and self.mutations and op.startswith("get"):
            self.flaky_reads -= 1
            return 500, {}
        if self.mutations and op in self.fail_after_mutation:
            return self.fail_after_mutation[op]
        if op in self.net_error:
            from server_guard.ncp_cloud import NetError
            raise NetError("Timeout")
        if op in self.fail:
            return self.fail[op]
        if op in self.raw_ok:
            return 200, self.raw_ok[op]
        return 200, getattr(self, "_" + op)(params)

    # --- 목록 ---
    def _page(self, op, key, rows, params, ident):
        size = int(params.get("pageSize", 1))           # 함정 재현: 안 주면 1건
        no = max(int(params.get("pageNo", 0)), 1) - 1   # 문서: 첫 쪽은 0 또는 1 — 0과 1이 같은 쪽이다(0부터 세면 건이 겹친다)
        if self.ignore_page_no:
            no = 0
        if self.endless:
            page = [{**rows[0], ident: str(100_000 + no * size + i)} for i in range(size)]    # 끝나지 않는 목록(번호는 모두 다르다)
        else:
            page = rows[no * size:(no + 1) * size]
        return {op + "Response": {"totalRows": len(rows), key: page, "requestId": "r", "returnCode": "0", "returnMessage": "success"}}

    def _advance(self, kind, store, no):
        k = (kind, no)
        if k in self._pending and not self.never_finishes:
            self._pending[k] -= 1
            if self._pending[k] <= 0:
                del self._pending[k]
                store.pop(no, None)

    def _getServerInstanceList(self, p):
        for no in list(self.servers):
            self._advance("s", self.servers, no)
        rows = [v for v in self.servers.values() if "serverInstanceNoList.1" not in p or v["serverInstanceNo"] == p["serverInstanceNoList.1"]]
        return self._page("getServerInstanceList", "serverInstanceList", rows, p, "serverInstanceNo")

    def _getBlockStorageInstanceList(self, p):
        for no in list(self.storages):
            self._advance("v", self.storages, no)
        rows = [v for v in self.storages.values()
                if ("blockStorageInstanceNoList.1" not in p or v["blockStorageInstanceNo"] == p["blockStorageInstanceNoList.1"])
                and ("serverInstanceNo" not in p or self.attached.get(v["blockStorageInstanceNo"]) == p["serverInstanceNo"])]
        rows = [({**v, "serverInstanceNo": self.attached[v["blockStorageInstanceNo"]]} if v["blockStorageInstanceNo"] in self.attached else v)
                for v in rows]                           # 붙은 볼륨의 응답에는 연결 서버 번호가 있다(2026-12-22 실호출)
        return self._page("getBlockStorageInstanceList", "blockStorageInstanceList", rows, p, "blockStorageInstanceNo")

    def _getBlockStorageSnapshotInstanceList(self, p):
        for no in list(self.snaps):
            self._advance("n", self.snaps, no)
        rows = [v for v in self.snaps.values()
                if "blockStorageSnapshotInstanceNoList.1" not in p or v["blockStorageSnapshotInstanceNo"] == p["blockStorageSnapshotInstanceNoList.1"]]
        return self._page("getBlockStorageSnapshotInstanceList", "blockStorageSnapshotInstanceList", rows, p, "blockStorageSnapshotInstanceNo")

    # --- 바꾸는 호출 ---
    def _ok(self, op):
        return {op + "Response": {"totalRows": 1, "requestId": "r", "returnCode": "0", "returnMessage": "success"}}

    def _stopServerInstances(self, p):
        s = self.servers[p["serverInstanceNoList.1"]]
        if not self.never_finishes:
            s["serverInstanceStatus"], s["serverInstanceOperation"] = {"code": "NSTOP"}, {"code": "NULL"}
        else:
            s["serverInstanceOperation"] = {"code": "SHTDN"}
        return self._ok("stopServerInstances")

    def _startServerInstances(self, p):
        s = self.servers[p["serverInstanceNoList.1"]]
        if not self.never_finishes:
            s["serverInstanceStatus"], s["serverInstanceOperation"] = {"code": "RUN"}, {"code": "NULL"}
        else:
            s["serverInstanceOperation"] = {"code": "START"}
        return self._ok("startServerInstances")

    def _terminateServerInstances(self, p):
        s = self.servers[p["serverInstanceNoList.1"]]
        s["serverInstanceOperation"] = {"code": "TERMT"}
        self._pending[("s", s["serverInstanceNo"])] = self.reads_until_done
        return self._ok("terminateServerInstances")

    def _deleteBlockStorageSnapshotInstances(self, p):
        s = self.snaps[p["blockStorageSnapshotInstanceNoList.1"]]
        s["blockStorageSnapshotInstanceOperation"] = {"code": "TERMT"}
        self._pending[("n", s["blockStorageSnapshotInstanceNo"])] = self.reads_until_done
        return self._ok("deleteBlockStorageSnapshotInstances")

    def _deleteBlockStorageInstances(self, p):
        s = self.storages[p["blockStorageInstanceNoList.1"]]
        s["blockStorageInstanceOperation"] = {"code": "TERMT"}
        self._pending[("v", s["blockStorageInstanceNo"])] = self.reads_until_done
        return self._ok("deleteBlockStorageInstances")


class Time:
    def __init__(self):
        self.t = 0.0
        self.sleeps = 0

    def sleep(self, s):
        self.t += s
        self.sleeps += 1

    def now(self):
        return self.t


def make(fake=None, **kw):
    fake = fake or FakeNcp()
    tm = Time()
    cloud = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, sleep=tm.sleep, monotonic=tm.now, **kw)
    return cloud, fake, tm


def mutated(fake):
    return [op for op, _ in fake.mutations]


# ---- 1. 가드 ------------------------------------------------------------------------------------
@pytest.mark.parametrize("env, why", [
    ({}, "승인 표시 없음"),
    ({**ENV, "SERVER_GUARD_ALLOW_REAL_NCP": "0"}, "승인 표시가 1이 아님"),
    ({**ENV, "SERVER_GUARD_NCP_ACCESS_KEY": ""}, "접근 키 없음"),
    ({**ENV, "SERVER_GUARD_NCP_SECRET_KEY": "short"}, "비밀 키 너무 짧음"),
    ({**ENV, "SERVER_GUARD_NCP_SECRET_KEY": "has space in key"}, "공백 포함"),
    ({**ENV, "SERVER_GUARD_NCP_REGION": "JP"}, "승인하지 않은 리전"),
])
def test_the_guard_stops_before_anything_is_signed_or_sent(env, why):
    with pytest.raises(NcpGuardError) as e:
        config_from_env(env)
    assert SK not in str(e.value) and AK not in str(e.value), why
    for v in env.values():                                                                 # 잘못 입력한 값 자체도 메시지에 없어야 한다
        if len(v) > 4:
            assert v not in str(e.value), why


def test_a_hand_made_config_does_not_work_and_keys_never_appear_in_repr():
    with pytest.raises(NcpGuardError):
        NcpCloud(NcpConfig(access_key=AK, secret_key=SK))
    cloud, _, _ = make()
    for text in (repr(cloud), repr(cloud.cfg), str(cloud.cfg)):
        assert AK not in text and SK not in text


# ---- 2. 서명·목록 -------------------------------------------------------------------------------
def test_the_signature_follows_the_documented_rule_and_is_pinned():
    uri = "/vserver/v2/getServerInstanceList?regionCode=KR&pageNo=0&pageSize=1000&responseFormatType=json"
    got = sign("GET", uri, "1766300000123", AK, SK)
    assert got == _ref_sign("GET", uri, "1766300000123")
    assert got == "lMYQcy6K0WT1V1QDF0KdwWsZUkSvKU9lFyTx7eDH8Zc="          # 문서의 규칙대로 따로 계산해 고정한 회귀 기준 — NCP 공식 시험 값이 아니다 ⬜
    assert sign("GET", uri + "x", "1766300000123", AK, SK) != got        # 쿼리가 다르면 서명이 다르다
    assert sign("GET", uri, "1766300000124", AK, SK) != got              # 시각이 다르면 서명이 다르다


def test_every_call_is_signed_in_milliseconds_and_the_fake_rejects_a_wrong_signature():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    cloud.list_inventory(["instance"])
    assert fake.calls                                              # 가짜가 서명을 독립적으로 검증했다(틀리면 401로 위 호출이 실패한다)

    class Tamper(FakeNcp):
        def __call__(self, method, url, headers, timeout):
            return super().__call__(method, url + "&extra=1", headers, timeout)         # 서명한 뒤 쿼리가 바뀌었다
    c2, f2, _ = make(Tamper())
    with pytest.raises(AccessDenied):
        c2.list_inventory(["instance"])


def test_list_calls_always_send_page_number_and_page_size():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.servers["2"] = server(2, name="sg-two")
    got = cloud.list_inventory(["instance"])
    assert [r.id for r in got] == ["1", "2"]                       # pageSize를 안 주면 가짜는 한 건만 준다 — 둘 다 읽었다면 명시한 것이다
    for op, p in fake.calls:
        if op.startswith("get"):
            assert p["pageSize"] == "1000" and p["pageNo"] == "1", (op, p)      # 1부터 센다(0은 1과 같은 쪽이라 겹칠 수 있다)


def test_a_full_page_makes_the_adapter_read_the_next_page(monkeypatch):
    monkeypatch.setattr(ncp_cloud, "PAGE_SIZE", 2)
    cloud, fake, _ = make()
    for i in range(1, 6):
        fake.servers[str(i)] = server(i, name=f"sg-vm{i}")
    assert sorted(r.id for r in cloud.list_inventory(["instance"])) == ["1", "2", "3", "4", "5"]
    pages = [p["pageNo"] for op, p in fake.calls if op == "getServerInstanceList"]
    assert pages == ["1", "2", "3"]


def test_a_list_that_never_ends_or_is_cut_short_fails_instead_of_being_used_as_complete(monkeypatch):
    monkeypatch.setattr(ncp_cloud, "PAGE_SIZE", 2)
    cloud, fake, _ = make()
    for i in range(1, 4):
        fake.servers[str(i)] = server(i)
    fake.endless = True
    with pytest.raises(CloudUnavailable, match="list_truncated"):
        cloud.list_inventory(["instance"])
    fake.endless = False
    fake.ignore_page_no = True                                                       # 쪽 번호를 무시하면 같은 건이 다시 온다 — 겹침으로 실패한다
    with pytest.raises(CloudUnavailable, match="list_duplicate"):
        cloud.list_inventory(["instance"])
    monkeypatch.undo()
    cloud2, f2, _ = make()
    f2.servers["1"] = server(1)
    f2.raw_ok["getServerInstanceList"] = {"getServerInstanceListResponse": {"totalRows": 5, "serverInstanceList": [server(1)], "returnCode": "0"}}
    with pytest.raises(CloudUnavailable, match="list_truncated"):                  # 건수는 5인데 1건만 왔다
        cloud2.list_inventory(["instance"])


# ---- 3. 자원 변환 -------------------------------------------------------------------------------
def test_resources_are_converted_with_protection_state_and_attached_volumes():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status="RUN", protect=True, publicIp="1.2.3.4")
    fake.servers["2"] = server(2, name="sg-two", status="NSTOP", protect=False)
    fake.servers["3"] = server(3, name="sg-three", status="RUN", op="SHTDN", protect=False)
    fake.storages["500"] = storage(500, status="ATTAC")
    fake.storages["501"] = storage(501, name="sg-free", protect=True)
    fake.attached["500"] = "1"
    fake.snaps["900"] = snapshot(900, volume=500)
    got = {r.id: r for r in cloud.list_inventory()}
    a, b, c = got["1"], got["2"], got["3"]
    assert isinstance(a, Instance) and a.state == "running" and a.termination_protection is True and a.public_ip is True
    assert a.volume_ids == ["500"] and b.volume_ids == [] and b.state == "stopped" and b.termination_protection is False
    assert c.state == "stopping"
    assert a.created_at == datetime(2025, 6, 11, 8, 0, 14, tzinfo=timezone.utc)      # +0900을 UTC로
    assert a.tags == {} and a.last_activity_at is None and a.stop_protection is None
    v = got["500"]
    assert isinstance(v, Volume) and v.state == "in-use" and v.size_gb == 10 and v.attached_to == "1" and v.az == "KR-1"      # 연결 서버 번호는 응답의 `serverInstanceNo`(2026-12-22 실호출)
    assert got["501"].state == "available"
    s = got["900"]
    assert isinstance(s, Snapshot) and s.state == "completed" and s.volume_id == "500"


def test_a_server_whose_volumes_cannot_be_read_is_not_read_as_having_none():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail["getBlockStorageInstanceList"] = (500, {})
    with pytest.raises(CloudUnavailable):
        cloud.list_inventory(["instance"])


def test_an_unreadable_creation_time_fails_instead_of_looking_old():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, created="not-a-date")
    with pytest.raises(CloudUnavailable, match="created_at_unreadable"):
        cloud.list_inventory(["instance"])


def test_unknown_protection_and_missing_public_ip_are_unknown_not_false():
    cloud, fake, _ = make()
    d = server(1)
    d.pop("isProtectServerTermination"), d.pop("publicIp")
    fake.servers["1"] = d
    i = cloud.get("1", "instance")
    assert i.termination_protection is None and i.public_ip is None


def test_get_rejects_ids_that_could_change_the_query_and_reports_ambiguity():
    cloud, fake, _ = make()
    for bad in ("", "1&x=2", "1/2", "../1", "abc", "1 2"):
        with pytest.raises(NotFound):
            cloud.get(bad)
    assert not fake.calls
    fake.servers["7"] = server(7)
    fake.storages["7"] = storage(7)
    with pytest.raises(AmbiguousResource):
        cloud.get("7")
    assert cloud.get("7", "instance").kind == "instance" and cloud.get("7", "volume").kind == "volume"
    with pytest.raises(NotFound):
        cloud.get("8")


def test_bad_ids_are_refused_on_every_path_that_reaches_the_service():
    """`get(id)`뿐 아니라 종류를 준 `get`·`stop`·`delete`도 형식이 틀린 ID로는 **호출을 만들지 않는다**(쿼리 인코딩에만 기대지 않는다)."""
    cloud, fake, _ = make()
    for bad in ("", "1&x=2", "1/2", "abc", "1 2", "١٢٣"):                       # 아랍-인도 숫자도 거른다
        for call in (lambda: cloud.get(bad, "instance"), lambda: cloud.get(bad, "volume")):
            with pytest.raises(NotFound):
                call()
        for call in (lambda: cloud.stop(bad), lambda: cloud.delete(bad, "instance"), lambda: cloud.delete(bad, "volume")):
            with pytest.raises(NotSent):                                              # 바꾸는 쪽은 「호출 안 나감」(승인을 풀 수 있다)
                call()
    assert not fake.calls


def test_a_filter_that_the_service_ignores_never_returns_a_different_resource():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.servers["2"] = server(2)

    class Ignore(FakeNcp):
        def _getServerInstanceList(self, p):
            p = {k: v for k, v in p.items() if k != "serverInstanceNoList.1"}
            return super()._getServerInstanceList(p)
    c2, f2, _ = make(Ignore())
    f2.servers.update(fake.servers)
    with pytest.raises(CloudUnavailable, match="filter_ignored"):
        c2.get("1", "instance")


def _two_servers_two_volumes(fake):
    fake.servers["1"] = server(1)
    fake.servers["2"] = server(2)
    fake.storages["10"] = storage(10, status="ATTAC")
    fake.storages["11"] = storage(11, status="ATTAC")
    fake.attached.update({"10": "1", "11": "2"})
    return fake


def _strip_owner(fake_cls):
    """볼륨 응답에서 연결 서버 번호를 빼는 가짜 — 실제로는 서비스가 번호를 안 줄 때."""
    class NoOwner(fake_cls):
        def _getBlockStorageInstanceList(self, p):
            body = super()._getBlockStorageInstanceList(p)
            for r in body["getBlockStorageInstanceListResponse"]["blockStorageInstanceList"]:
                r.pop("serverInstanceNo", None)
            return body
    return NoOwner


def test_a_server_volume_filter_the_service_ignores_never_gives_a_server_another_servers_volume():
    class IgnoresServerFilter(FakeNcp):
        def _getBlockStorageInstanceList(self, p):
            return super()._getBlockStorageInstanceList({k: v for k, v in p.items() if k != "serverInstanceNo"})
    cloud, fake, _ = make(IgnoresServerFilter())
    _two_servers_two_volumes(fake)
    with pytest.raises(CloudUnavailable, match="filter_ignored"):
        cloud.get("1", "instance")                          # 서버 1의 볼륨 목록에 서버 2의 볼륨(11)이 섞여 온다
    with pytest.raises(CloudUnavailable, match="filter_ignored"):
        cloud.list_inventory()                              # 목록 경로도 같다


def test_a_volume_row_that_does_not_name_its_server_is_unknown_not_assumed_to_belong_to_the_filtered_server():
    cloud, fake, _ = make(_strip_owner(FakeNcp)())
    _two_servers_two_volumes(fake)
    with pytest.raises(CloudUnavailable, match="filter_ignored"):
        cloud.get("1", "instance")                          # 번호가 없으면 어느 서버의 것인지 모른다 — 필터만 믿고 붙이지 않는다


def test_a_volume_knows_the_server_it_is_attached_to():
    cloud, fake, _ = make()
    _two_servers_two_volumes(fake)
    fake.storages["12"] = storage(12, name="sg-free")
    got = {r.id: r for r in cloud.list_inventory() if isinstance(r, Volume)}
    assert got["10"].attached_to == "1" and got["11"].attached_to == "2"
    assert got["12"].attached_to is None                    # 붙지 않은 볼륨
    assert cloud.get("10", "volume").attached_to == "1"
    assert cloud.get("1", "instance").volume_ids == ["10"] and cloud.get("2", "instance").volume_ids == ["11"]


@pytest.mark.parametrize("owner", ["abc", "1; DROP", "1.5", "-1", " 1", "9" * 21, True, [], {}])
def test_an_unreadable_attached_server_number_is_a_bad_response_not_none(owner):
    cloud, fake, _ = make()
    _two_servers_two_volumes(fake)
    fake.attached["10"] = owner
    with pytest.raises(CloudUnavailable, match="bad_response"):
        cloud.get("10", "volume")                           # 「붙은 서버를 모름」(None)과 「응답이 깨짐」을 구분한다


def test_unsupported_kinds_are_empty_lists_and_unknown_kinds_are_errors():
    cloud, fake, _ = make()
    assert cloud.list_inventory(["db_instance", "log_group", "function", "role"]) == []
    assert cloud.list_db_snapshots() == []
    with pytest.raises(NotSupported):
        cloud.get("1", "db_instance")


# ---- 4. 바꾸는 호출 -----------------------------------------------------------------------------
def test_a_stopped_unprotected_sg_server_is_terminated_and_the_adapter_waits_until_it_is_gone():
    cloud, fake, tm = make()
    fake.servers["1"] = server(1)
    fake.reads_until_done = 3
    cloud.delete("1")
    assert mutated(fake) == ["terminateServerInstances"] and "1" not in fake.servers and tm.sleeps >= 1


def test_stop_waits_for_the_stopped_state_and_a_stopped_server_is_not_called_again():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status="RUN")
    cloud.stop("1")
    assert mutated(fake) == ["stopServerInstances"] and fake.servers["1"]["serverInstanceStatus"]["code"] == "NSTOP"
    cloud.stop("1")
    assert mutated(fake) == ["stopServerInstances"]               # 이미 멈춘 서버에는 다시 부르지 않는다


def test_a_non_sg_name_is_refused_before_any_changing_api_is_called():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, name="prod-db")
    fake.servers["2"] = server(2, name="SG-upper")
    fake.servers["3"] = server(3, name="sg")                     # 접두어 `sg-`가 아니다
    fake.storages["5"] = storage(5, name="data")
    for call in (lambda: cloud.stop("1"), lambda: cloud.start("1"), lambda: cloud.start("2"), lambda: cloud.start("3"), lambda: cloud.delete("1"),
                 lambda: cloud.delete("2"), lambda: cloud.delete("3"), lambda: cloud.delete("5")):
        with pytest.raises(AccessDenied, match="name_guard"):
            call()
    assert not fake.mutations


def test_protected_or_unknown_protection_is_never_deleted():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, protect=True)
    unknown = server(2, name="sg-two")
    unknown.pop("isProtectServerTermination")
    fake.servers["2"] = unknown
    fake.storages["5"] = storage(5, protect=True)
    bare = storage(6, name="sg-bare")
    bare.pop("isReturnProtection")
    fake.storages["6"] = bare
    for call in (lambda: cloud.delete("1", "instance"), lambda: cloud.delete("2", "instance"), lambda: cloud.delete("5", "volume"),
                 lambda: cloud.delete("6", "volume")):
        with pytest.raises(NotPermitted):
            call()
    assert not fake.mutations


def test_a_running_server_and_an_attached_volume_are_not_deleted():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status="RUN")
    fake.servers["2"] = server(2, name="sg-two", status="NSTOP", op="SHTDN")
    fake.storages["5"] = storage(5, status="ATTAC")
    for call in (lambda: cloud.delete("1", "instance"), lambda: cloud.delete("2", "instance"), lambda: cloud.delete("5", "volume")):
        with pytest.raises(ResourceInUse):
            call()
    assert not fake.mutations


def test_an_unprotected_free_volume_is_deleted():
    cloud, fake, _ = make()
    fake.storages["5"] = storage(5)
    cloud.delete("5")
    assert mutated(fake) == ["deleteBlockStorageInstances"] and "5" not in fake.storages


def test_a_delete_that_never_finishes_is_an_unknown_outcome_not_a_success():
    cloud, fake, _ = make(op_timeout=10.0)
    fake.servers["1"] = server(1)
    fake.never_finishes = True
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.delete("1")
    assert mutated(fake) == ["terminateServerInstances"]


def test_a_stop_that_never_finishes_is_an_unknown_outcome():
    cloud, fake, _ = make(op_timeout=10.0)
    fake.servers["1"] = server(1, status="RUN")
    fake.never_finishes = True
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.stop("1")


def test_read_failures_while_waiting_are_retried_and_never_counted_as_gone():
    """기다리는 동안 읽기가 실패하면 「사라졌다」로 읽지 않고 시간 안에서 다시 묻는다."""
    cloud, fake, tm = make(op_timeout=60.0)
    fake.servers["1"] = server(1)
    fake.reads_until_done = 1
    fake.flaky_reads = 3                                         # 바꾸는 호출 **뒤** 처음 읽기 3번이 500이다
    cloud.delete("1")
    assert "1" not in fake.servers and tm.sleeps >= 3 and fake.flaky_reads == 0


def test_a_wait_that_can_only_read_errors_ends_as_an_unknown_outcome():
    cloud, fake, _ = make(op_timeout=10.0)
    fake.servers["1"] = server(1)
    fake.flaky_reads = 10_000
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.delete("1")


# ---- 5. 오류 분류 -------------------------------------------------------------------------------
@pytest.mark.parametrize("status, body, mutating, exc", [
    (401, {"error": {"errorCode": "210", "message": "Permission Denied"}}, False, AccessDenied),
    (403, {}, True, AccessDenied),                                         # 서비스의 권한 거부 — 호출 전 거절(`NotSent`)과 다른 클래스로 와야 한다
    (404, {"error": {"errorCode": "300"}}, False, CloudUnavailable),       # 읽기의 404는 「자원 없음」이 아니다(경로·게이트웨이 문제일 수 있다)
    (500, {}, False, CloudUnavailable),
    (429, {"error": {"errorCode": "410"}}, False, CloudUnavailable),
    (500, {}, True, CloudTimeout),
    (429, {"error": {"errorCode": "410"}}, True, CloudTimeout),
    (302, {}, True, CloudTimeout),
    (400, {"responseError": {"returnCode": "1101007", "returnMessage": "return protection status is set"}}, True, NotPermitted),   # 2026-12-22 실호출: 반납 보호(실행 중·정지 모두)
    (400, {"responseError": {"returnCode": "3001008"}}, True, ResourceInUse),                                                    # 2026-12-22 실호출: 스토리지를 조작하는 중
    (400, {"terminateServerInstancesResponse": {"returnCode": "1101007"}}, True, NotPermitted),                                  # 코드가 응답 이름 아래에 와도 같다
    (400, {"responseError": {"returnCode": "21001"}}, True, Rejected),                    # Classic 문서의 코드 — VPC에서는 다른 뜻일 수 있어 특별 취급하지 않는다(일반 거절)
    (400, {"responseError": {"returnCode": "24073"}}, True, Rejected),
    (400, {"responseError": {"returnCode": "10501"}}, True, Rejected),
    (400, {"responseError": {"returnCode": "1101064"}}, True, Rejected),                  # 관측: Micro를 시간 요금제로 생성 — 반납과 무관한 거절은 일반 거절
    (400, {"responseError": {"returnCode": "1101006"}}, True, Rejected),                  # 관측: 이미 같은 반납 보호 상태
    (400, {"responseError": {"returnCode": "99999"}}, True, Rejected),              # 읽을 수 있는 숫자 코드로 거절 — 반영되지 않았다(성공도 「모름」도 아니다)
    (400, {}, True, CloudTimeout),
    (404, {"error": {"errorCode": "5"}}, True, CloudTimeout),
    (408, {"error": {"errorCode": "5"}}, True, CloudTimeout),
])
def test_http_responses_are_classified_into_port_errors(status, body, mutating, exc):
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    op = "terminateServerInstances" if mutating else "getServerInstanceList"
    if mutating:
        cloud.get("1", "instance")                               # 이름·상태 확인(읽기)은 통과시키고 바꾸는 호출만 실패시킨다
    fake.fail[op] = (status, body)
    with pytest.raises(exc) as e:
        cloud.delete("1") if mutating else cloud.list_inventory(["instance"])
    assert type(e.value) is exc                                  # 하위 클래스(`NotSent`·`Rejected`)로 바뀌어도 통과하던 `AccessDenied` 사례를 막는다
    if mutating:
        assert mutated(fake) == ["terminateServerInstances"]     # 바꾸는 호출이 실제로 나갔다 — 호출 전 거절이 아니다


def test_a_success_status_with_an_error_code_or_an_unreadable_body():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.raw_ok["terminateServerInstances"] = {"terminateServerInstancesResponse": {"returnCode": "1101007"}}
    with pytest.raises(NotPermitted):                            # 200이어도 returnCode가 0이 아니면 실패다
        cloud.delete("1")
    fake.raw_ok["terminateServerInstances"] = {"unexpected": True}
    with pytest.raises(CloudTimeout, match="bad_response"):      # 성공 코드인데 읽을 수 없다 — 반영 여부 모름
        cloud.delete("1")
    fake.raw_ok["getServerInstanceList"] = {"unexpected": True}
    with pytest.raises(CloudUnavailable, match="bad_response"):  # 읽기에서는 그냥 실패다
        cloud.list_inventory(["instance"])


def test_a_lost_response_to_a_changing_call_is_an_unknown_outcome_but_a_lost_read_is_a_plain_failure():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.net_error.add("terminateServerInstances")
    with pytest.raises(CloudTimeout):
        cloud.delete("1")
    fake.net_error.clear()
    fake.net_error.add("getServerInstanceList")
    with pytest.raises(CloudTimeout):                            # 읽기의 유실도 같은 예외지만 바꾸는 호출은 아니다
        cloud.list_inventory(["instance"])


def test_error_messages_never_carry_response_text_or_keys():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    secret_text = "SECRET-RESOURCE-NAME-IN-RESPONSE"
    fake.fail["getServerInstanceList"] = (400, {"responseError": {"returnCode": "123", "returnMessage": secret_text},
                                                "error": {"errorCode": "123", "message": secret_text}})
    with pytest.raises(CloudUnavailable) as e:
        cloud.list_inventory(["instance"])
    assert secret_text not in str(e.value) and AK not in str(e.value) and SK not in str(e.value)


# ---- 6. 지원하지 않는 것 -------------------------------------------------------------------------
def test_what_the_adapter_cannot_do_is_an_error_not_an_empty_answer():
    cloud, fake, _ = make()
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    for call in (lambda: cloud.set_tag("1", "k", "v"), lambda: cloud.create(object()),
                 lambda: cloud.lookup_events(now), lambda: cloud.attach_events("1", now),
                 lambda: cloud.delete_calls("1", "instance", now), lambda: cloud.recycle_bin_rules(),
                 lambda: cloud.create_db_snapshot("x"), lambda: cloud.start_db_restore_check("x")):
        with pytest.raises(NotSupported):
            call()
    assert not fake.mutations


def test_the_port_methods_are_all_present():
    from server_guard.port import METHODS
    cloud, _, _ = make()
    assert all(callable(getattr(cloud, m, None)) for m in METHODS), [m for m in METHODS if not hasattr(cloud, m)]


def test_the_provider_profile_turns_off_aws_only_safety_nets_and_reports_unknown_identity_users():
    assert NCP.name == "ncp" and NCP.volume_safety_nets is False
    with pytest.raises(CloudUnavailable):
        NCP.identity_users(None, "role")


# ---- 7. 리디렉션 --------------------------------------------------------------------------------
def test_redirects_are_not_followed_so_credentials_do_not_travel():
    hits: list[tuple[str, dict]] = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append((self.path, dict(self.headers)))
            self.send_response(200), self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):  # noqa: D401
            pass

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)
    target_url = f"http://127.0.0.1:{target.server_address[1]}/stolen"

    class Redirect(Target):
        def do_GET(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", target_url)
            self.end_headers()

    origin = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (target, origin)]
    [t.start() for t in threads]
    try:
        status, body = loopback_transport("GET", f"http://127.0.0.1:{origin.server_address[1]}/x", {"x-ncp-iam-access-key": AK}, 5.0)
    finally:
        for s in (target, origin):
            s.shutdown()
            s.server_close()
    assert status == 302 and body == {} and hits == []


def test_a_network_failure_is_reported_as_lost_response():
    cloud, fake, _ = make()
    cloud._transport = lambda *a, **k: (_ for _ in ()).throw(ncp_cloud.NetError("x"))
    with pytest.raises(CloudTimeout):
        cloud.list_inventory(["instance"])


# ---- 8. 태그 이음매 ------------------------------------------------------------------------------
def test_the_tag_source_fills_tags_and_its_failure_is_never_read_as_no_tags():
    fake = FakeNcp()
    fake.servers["1"] = server(1)
    fake.storages["5"] = storage(5)
    seen = []
    cloud = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=lambda k, n: seen.append((k, n)) or {"env": "test"})
    got = {r.id: r.tags for r in cloud.list_inventory()}
    assert got == {"1": {"env": "test"}, "5": {"env": "test"}} and ("instance", "1") in seen

    def broken(kind, no):
        raise CloudUnavailable("tags_unreadable")
    c2 = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=broken)
    with pytest.raises(CloudUnavailable):
        c2.list_inventory(["instance"])


# ---- 9. 고치지 않은 게이트·실행기가 이 어댑터 위에서 어떻게 판정하는가 ----------------------------------------
# 지금의 NCP 어댑터로는 삭제가 **끝까지 가지 못한다** — 아래가 막히는 지점이다. 모두 닫힌 쪽(거부·보류)이고 바꾸는 호출은 한 번도 없다.
# 풀어야 할 것: ① 태그(읽기는 `NcpResourceTags`로 풀었다 — 실호출 확인 ⬜) ② 서버 마지막 시작 시각(`uptime`으로 풀었다 — 한 사이클 관찰, 접속 기록 `access_events`는 아직 못 읽는다)
# ③ 스냅샷 만들기(만들 때 태그를 못 싣는다 — 태그 쓰기 ⬜) ④ 복원 검사 방법(KVM 구성·비용 ⬜).
from dataclasses import replace                                  # noqa: E402
from datetime import timedelta                                   # noqa: E402

from server_guard.backup import BackupVerifier                   # noqa: E402
from server_guard.executor import IntentLog, execute_delete, execute_stop, stop_denial   # noqa: E402
from server_guard.gate import Approval, Ledger, Verdict, evaluate_delete                  # noqa: E402

NOW = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)


def _approval(rid, action="delete"):
    return Approval(request_id=f"req-{rid}", resource_id=rid, action=action, approver="owner", issued_at=NOW - timedelta(minutes=5),
                    expires_at=NOW + timedelta(hours=1), policy_version="v03")


def _gate(cloud, rid, verifier=None):
    return evaluate_delete(cloud=cloud, verifier=verifier or BackupVerifier(cloud, lambda: NOW), ledger=Ledger(), approval=_approval(rid),
                           resource_id=rid, action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}),
                           max_backup_age=timedelta(hours=24), profile=NCP)


def _tagged(fake):
    return SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=lambda kind, no: {"env": "test"})


def test_without_tags_the_unchanged_gate_denies_everything_as_out_of_scope_and_changes_nothing():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.storages["6"] = storage(6, name="sg-free")
    for rid in ("1", "6"):
        d = _gate(cloud, rid)
        assert (d.verdict, d.code) == (Verdict.DENY, "out_of_scope"), rid
    r = execute_delete(cloud=cloud, ledger=Ledger(), intents=IntentLog(), verifier=BackupVerifier(cloud, lambda: NOW), approval=_approval("6"),
                       resource_id="6", action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}),
                       max_backup_age=timedelta(hours=24), profile=NCP)
    assert (r.status, r.decision.code) == ("DENIED", "out_of_scope") and not fake.mutations and "6" in fake.storages


def test_with_tags_the_gate_still_stops_where_the_adapter_cannot_help_and_never_deletes():
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.servers["1"] = server(1)
    fake.servers["2"] = server(2, name="sg-prot-vm", protect=True)
    fake.storages["6"] = storage(6, name="sg-free")
    d1, d2, d6 = _gate(cloud, "1"), _gate(cloud, "2"), _gate(cloud, "6")
    assert (d2.verdict, d2.code) == (Verdict.HOLD, "protected_from_termination")      # 반납 보호는 게이트가 본다(서버)
    assert (d1.verdict, d1.code) == (Verdict.HOLD, "start_time_unknown")              # 이 서버 응답에는 `uptime`이 없다 — 모름
    assert (d6.verdict, d6.code) == (Verdict.DENY, "no_backup")                       # 백업이 없다
    assert not fake.mutations


# ---- 서버 마지막 시작 시각(`uptime`) ----------------------------------------------------------------------------
# 2026-12-22 실호출(콘솔 정지→시작 한 사이클): 정지 중 값 불변, 시작하면 시작 이벤트와 같은 분으로 리셋. 읽지 못하거나 말이 안 되는 값은 「모름」(None)이다
# — 게이트가 `start_time_unknown`으로 보류한다. 값을 잘못 채우는 쪽이 위험하다: 승인 뒤에 켠 서버를 못 알아보면 지워서는 안 되는 서버를 지운다.
BOOT = "2026-12-20T09:30:15+0900"
BOOT_UTC = datetime(2026, 12, 20, 0, 30, 15, tzinfo=timezone.utc)


def _read_server(**fields):
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, **fields)
    return cloud.get("1", "instance")


@pytest.mark.parametrize("status,state", [("NSTOP", "stopped"), ("RUN", "running")])
def test_the_start_time_is_read_from_uptime_in_a_settled_server(status, state):
    inst = _read_server(status=status, uptime=BOOT)
    assert inst.state == state and inst.last_started_at == BOOT_UTC


@pytest.mark.parametrize("uptime", [
    "MISSING", None, "", 0, 1_766_300_000, True, ["x"], {}, "not-a-time", "2026-12-20T09:30:15",       # 필드 없음·형이 다름·읽지 못함·오프셋 없음
    "2026-12-20 09:30:15+0900", "0001-01-01T00:00:00+0900", "2025-06-11T17:00:13+0900"])               # 모양이 다름·UTC 범위 밖·생성 시각보다 앞(불가능)
def test_an_unreadable_or_impossible_uptime_is_unknown_not_a_guess(uptime):
    fields = {} if uptime == "MISSING" else {"uptime": uptime}
    inst = _read_server(status="NSTOP", **fields)
    assert inst.last_started_at is None                                              # 목록은 실패하지 않는다(생성 시각과 달리) — 이 서버만 「모름」


def test_the_start_time_equal_to_the_creation_time_is_allowed():
    inst = _read_server(status="NSTOP", created="2025-06-11T17:00:14+0900", uptime="2025-06-11T17:00:14+0900")
    assert inst.last_started_at == datetime(2025, 6, 11, 8, 0, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize("status,op", [("INIT", "NULL"), ("CREAT", "NULL"), ("RUN", "SHTDN"), ("NSTOP", "TERMT"), ("WEIRD", "NULL"), ("RUN", "STOP"), ("RUN", "RESTA"), ("NSTOP", "START")])
def test_a_server_in_the_middle_of_a_change_has_no_start_time(status, op):
    inst = _read_server(status=status, op=op, uptime=BOOT)
    assert inst.last_started_at is None                                              # 바뀌는 중에는 관측한 적 없는 값이다


def test_a_bad_uptime_in_one_server_does_not_hide_the_others():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, name="sg-a", uptime="garbage")
    fake.servers["2"] = server(2, name="sg-b", uptime=BOOT)
    got = {i.id: i.last_started_at for i in cloud.list_inventory(["instance"])}
    assert got == {"1": None, "2": BOOT_UTC}


def test_a_start_after_the_approval_denies_a_stopped_server_and_an_unchanged_one_goes_on_to_the_next_check():
    """승인을 받을 때 멈춰 있던 서버를 그 뒤에 한 번 켜면 `uptime`이 바뀌어 게이트가 알아본다(D-099 ②). 같으면 다음 검사(접속 기록)로 간다."""
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.servers["1"] = server(1, status="NSTOP", uptime=BOOT)
    at_approval = cloud.get("1", "instance").last_started_at
    same = evaluate_delete(cloud=cloud, verifier=BackupVerifier(cloud, lambda: NOW), ledger=Ledger(), approval=replace(_approval("1"), target_started_at=at_approval),
                           resource_id="1", action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}),
                           max_backup_age=timedelta(hours=24), profile=NCP)
    assert (same.verdict, same.code) == (Verdict.HOLD, "activity_unknown")            # 접속 기록을 읽지 못하는 어댑터 — 보류로 닫힌다
    fake.servers["1"]["uptime"] = "2026-12-21T10:00:00+0900"                         # 승인 뒤에 한 번 켰다 껐다
    moved = evaluate_delete(cloud=cloud, verifier=BackupVerifier(cloud, lambda: NOW), ledger=Ledger(), approval=replace(_approval("1"), target_started_at=at_approval),
                            resource_id="1", action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}),
                            max_backup_age=timedelta(hours=24), profile=NCP)
    assert (moved.verdict, moved.code) == (Verdict.DENY, "activity_after_approval")
    assert not fake.mutations


def test_a_backup_that_cannot_be_restore_checked_does_not_let_the_delete_through():
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.storages["6"] = storage(6, name="sg-free")
    fake.snaps["900"] = snapshot(900, name="sg-snap", volume=6, created="2026-12-21T11:50:00+0900")      # 콘솔에서 미리 만든 스냅샷 — 하이퍼바이저·볼륨 유형·크기 정보가 없다
    v = BackupVerifier(cloud, lambda: NOW)
    assert v.request("6") == "900"                                                  # 복원 확인은 시작되지만, 확인할 수 없는 스냅샷은 만들지 않고 실패로 끝난다
    d = _gate(cloud, "6", v)
    assert d.verdict is Verdict.DENY and d.code == "restore_failed" and not fake.mutations      # 복원 검사 실패 = 삭제 거부, 바꾸는 호출은 한 번도 나가지 않았다


def test_a_volume_return_protection_is_invisible_to_the_gate_but_the_adapter_still_refuses():
    """`Volume` 모델에 보호 필드가 없어 게이트는 블록 스토리지의 반납 보호를 못 본다 — 어댑터의 `delete`가 마지막 방어선이다."""
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.storages["7"] = storage(7, name="sg-prot", protect=True)
    assert _gate(cloud, "7").code == "no_backup"                                    # 보호 때문이 아니라 백업이 없어서 거부된다
    with pytest.raises(NotPermitted):
        cloud.delete("7", "volume")
    assert not fake.mutations


def test_the_stop_precheck_holds_without_activity_signals_but_a_direct_stop_works():
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.servers["1"] = server(1, status="RUN")
    denial = stop_denial(cloud, resource_id="1", approver="owner", approvers=frozenset({"owner"}), req_resource_id="1", req_action="stop",
                         issued_at=NOW - timedelta(minutes=5), expires_at=NOW + timedelta(hours=1), now=NOW)
    assert denial == "activity_unknown" and not fake.mutations                      # 활동 신호를 읽지 않으니 사전 확인이 보류한다
    assert execute_stop(cloud, "1") == "EXECUTED" and fake.servers["1"]["serverInstanceStatus"]["code"] == "NSTOP"


# ---- 10. 스냅샷 삭제 · 오류 본문 모양 ---------------------------------------------------------------
def test_a_completed_sg_snapshot_is_deleted_and_the_adapter_waits_until_it_is_gone():
    cloud, fake, tm = make()
    fake.snaps["9"] = snapshot(9)
    fake.reads_until_done = 3                                        # 처음 두 번 읽을 때는 아직 지우는 중이다
    cloud.delete("9", "snapshot")
    assert mutated(fake) == ["deleteBlockStorageSnapshotInstances"] and "9" not in fake.snaps and tm.sleeps >= 1


def test_a_snapshot_that_is_not_ours_or_not_finished_is_not_deleted():
    cloud, fake, _ = make()
    fake.snaps["9"] = snapshot(9, name="prod-backup")
    fake.snaps["10"] = snapshot(10, status="INIT")                   # 만드는 중
    with pytest.raises(AccessDenied, match="name_guard"):
        cloud.delete("9", "snapshot")
    with pytest.raises(ResourceInUse, match="snapshot_busy"):
        cloud.delete("10", "snapshot")
    assert not fake.mutations


def test_a_snapshot_delete_that_never_finishes_is_an_unknown_outcome():
    cloud, fake, _ = make()
    fake.snaps["9"] = snapshot(9)
    fake.never_finishes = True
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.delete("9", "snapshot")


@pytest.mark.parametrize("body, exc", [
    ({"status": {"code": "210", "message": "Permission Denied"}}, CloudUnavailable),          # 공통 레거시 모양도 읽는다(코드만 — 문구는 안 읽는다)
    ({"error": {"errorCode": "210"}}, CloudUnavailable),
])
def test_all_three_documented_error_body_shapes_yield_a_code_and_never_a_success(body, exc):
    from server_guard.ncp_cloud import error_code
    assert error_code(body) == "210"
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail["getServerInstanceList"] = (400, body)
    with pytest.raises(exc):
        cloud.list_inventory(["instance"])


# ---- 11. Resource Manager 태그 읽기(POST) -------------------------------------------------------------
import json                                                      # noqa: E402

from server_guard.ncp_cloud import RM_HOST, RM_RESOURCES, NcpResourceTags   # noqa: E402


def rm_item(rid, tags=None, product="VPCServer", rtype="Server", **extra):
    d = {"nrn": f"nrn:PUB:VPC::acct:{rtype}/{rid}", "platformType": "VPC", "productName": product, "resourceType": rtype,
         "resourceId": str(rid), "resourceName": "x", "tag": [{"tagKey": k, "tagValue": v} for k, v in (tags or {}).items()]}
    d.update(extra)
    return d


class FakeRM:
    """Resource Manager v1 `POST /api/v1/resources`만 흉내 낸다. 서명은 독립 계산으로 대조하고, 본문이 서명에 들어가지 않는다는 해석 그대로 둔다."""

    def __init__(self, items=None):
        self.items = items or []
        self.requests: list[dict] = []
        self.ignore_filters = False                      # 필터를 무시하고 전부 주는 서비스
        self.status = 200
        self.raw: dict | None = None
        self.net_error = False

    def __call__(self, method, url, headers, timeout, body=None):
        assert method == "POST" and url == RM_HOST + RM_RESOURCES and body is not None, (method, url)
        assert headers["x-ncp-apigw-timestamp"] == str(int(CLOCK * 1000)), "서명 시각은 밀리초다(문서)"
        if headers["x-ncp-apigw-signature-v2"] != _ref_sign("POST", RM_RESOURCES, headers["x-ncp-apigw-timestamp"]) \
                or headers["x-ncp-iam-access-key"] != AK or headers["Content-Type"] != "application/json":
            return 401, {"error": {"errorCode": "200"}}
        req = json.loads(body)
        self.requests.append(req)
        if self.net_error:
            from server_guard.ncp_cloud import NetError
            raise NetError("Timeout")
        if self.status != 200:
            return self.status, {}
        if self.raw is not None:
            return 200, self.raw
        rows = self.items if self.ignore_filters else [i for i in self.items if i["resourceId"] == req.get("resourceId")]
        size, page = req["size"], req["page"]
        return 200, {"page": page, "size": size, "itemCount": len(rows[page * size:(page + 1) * size]),
                     "hasMore": (page + 1) * size < len(rows), "items": rows[page * size:(page + 1) * size]}


def rm(fake, **kw):
    return NcpResourceTags(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, **kw)


def test_resource_manager_tags_are_read_with_a_signed_post_and_exact_filters():
    f = FakeRM([rm_item(1, {"env": "test", "owner": "team-a"}), rm_item(2, {"env": "prod"})])
    assert rm(f)("instance", "1") == {"env": "test", "owner": "team-a"}
    assert f.requests == [{"regionCode": "KR", "productName": "VPCServer", "resourceType": "Server", "resourceId": "1", "page": 0, "size": 100}]
    f.raw = None


def test_a_service_that_ignores_filters_never_leaks_another_resources_tags():
    f = FakeRM([rm_item(2, {"env": "test"}), rm_item(1, {"keep": "yes"}), rm_item(1, {"env": "test"}, rtype="Subnet", product="VPCNetwork")])
    f.ignore_filters = True
    assert rm(f)("instance", "1") == {"keep": "yes"}             # 번호가 같아도 유형·상품이 다른 항목(서브넷)은 쓰지 않는다


def test_pages_are_followed_until_the_service_says_there_is_no_more(monkeypatch):
    monkeypatch.setattr(ncp_cloud, "RM_PAGE_SIZE", 2)
    f = FakeRM([rm_item(i, {"env": "test"}) for i in (7, 8, 9)] + [rm_item(1, {"env": "test"})])
    f.ignore_filters = True
    assert rm(f)("instance", "1") == {"env": "test"}
    assert [r["page"] for r in f.requests] == [0, 1]


def test_a_list_that_never_ends_fails_instead_of_returning_partial_tags(monkeypatch):
    monkeypatch.setattr(ncp_cloud, "RM_PAGE_SIZE", 1)
    f = FakeRM()
    f.raw = {"items": [], "hasMore": True}
    with pytest.raises(CloudUnavailable, match="tags_truncated"):
        rm(f)("instance", "1")


def test_ambiguous_conflicting_or_unreadable_tags_fail_and_are_never_read_as_empty():
    f = FakeRM([rm_item(1, {"env": "test"}), rm_item(1, {"env": "prod"})])
    with pytest.raises(CloudUnavailable, match="tags_ambiguous"):
        rm(f)("instance", "1")
    f2 = FakeRM([rm_item(1)])
    f2.items[0]["tag"] = [{"tagKey": "Env", "tagValue": "test"}, {"tagKey": "env", "tagValue": "prod"}]   # NCP는 대소문자를 구분하지 않는다
    with pytest.raises(CloudUnavailable, match="tags_conflict"):
        rm(f2)("instance", "1")
    for bad in ({"items": "x", "hasMore": False}, {"items": [], "hasMore": "no"}, {}, {"unexpected": 1}):
        f3 = FakeRM()
        f3.raw = bad
        with pytest.raises(CloudUnavailable, match="bad_response"):
            rm(f3)("instance", "1")
    f4 = FakeRM([rm_item(1)])
    f4.items[0]["tag"] = [{"tagKey": "env"}]                                                                # 값이 없는 태그
    with pytest.raises(CloudUnavailable, match="bad_response"):
        rm(f4)("instance", "1")


def test_unknown_kinds_and_resources_not_yet_listed_have_no_tags_which_is_the_closed_direction():
    f = FakeRM([rm_item(1, {"env": "test"})])
    assert rm(f)("snapshot", "5") == {} and not f.requests       # 상품·유형 이름을 모르는 종류(스냅샷)는 부르지도 않는다
    assert rm(f)("instance", "99") == {}                         # 아직 안 보이는 자원 — 태그 없음 = 범위 밖
    assert rm(f)("volume", "99") == {}                           # 블록 스토리지도 같다 — 생성 직후에는 늦게 보인다(2026-12-22 실호출)
    assert rm(f, types={"snapshot": ("VPCBlockStorage", "Snapshot")})("snapshot", "5") == {}    # 이름을 주입해도 같은 규칙


def test_block_storage_tags_are_read_with_the_product_and_type_seen_in_the_real_resource_list():
    from server_guard.ncp_cloud import RM_TYPES
    assert RM_TYPES["volume"] == ("VPCServer", "Storage") and RM_TYPES["instance"] == ("VPCServer", "Server") and "snapshot" not in RM_TYPES
    f = FakeRM([rm_item(5, {"env": "test", "owner": "a"}, product="VPCServer", rtype="Storage"),
                rm_item(5, {"env": "prod"}, product="VPCServer", rtype="Server")])                  # 번호 공간이 종류마다 따로라 같은 번호의 서버가 있을 수 있다
    f.ignore_filters = True
    assert rm(f)("volume", "5") == {"env": "test", "owner": "a"}
    assert rm(f)("instance", "5") == {"env": "prod"}
    g = FakeRM([rm_item(5, {"env": "test"}, product="VPCServer", rtype="Storage")])
    rm(g)("volume", "5")
    assert g.requests[0]["productName"] == "VPCServer" and g.requests[0]["resourceType"] == "Storage" and g.requests[0]["resourceId"] == "5"
    only_server = FakeRM([rm_item(5, {"env": "test"}, product="VPCServer", rtype="Server")])
    only_server.ignore_filters = True
    assert rm(only_server)("volume", "5") == {}                                                   # 유형이 다른 항목의 태그를 볼륨 것으로 읽지 않는다


def test_a_volume_that_resource_manager_does_not_list_yet_stays_out_of_scope():
    c = SimulatedCloud(config_from_env(ENV), transport=(fk := FakeNcp()), clock=lambda: CLOCK, tag_source=rm(FakeRM([])))
    fk.storages["5"] = storage(5)
    assert c.get("5", "volume").tags == {}                                                        # 안 보이면 태그 없음 = 범위 밖(닫힌 쪽)
    c2 = SimulatedCloud(config_from_env(ENV), transport=fk, clock=lambda: CLOCK,
                  tag_source=rm(FakeRM([rm_item(5, {"env": "test"}, product="VPCServer", rtype="Storage")])))
    assert c2.get("5", "volume").tags == {"env": "test"}


def test_http_failures_are_classified_and_a_bad_id_never_reaches_the_service():
    for status, exc in ((401, AccessDenied), (500, CloudUnavailable), (404, CloudUnavailable)):          # 404도 「자원 없음」이 아니다
        f = FakeRM()
        f.status = status
        with pytest.raises(exc):
            rm(f)("instance", "1")
    f = FakeRM()
    f.net_error = True
    with pytest.raises(CloudTimeout):
        rm(f)("instance", "1")
    f2 = FakeRM()
    with pytest.raises(CloudUnavailable, match="bad_id"):
        rm(f2)("instance", "1&x=2")
    assert not f2.requests
    with pytest.raises(NcpGuardError):
        NcpResourceTags(NcpConfig(access_key=AK, secret_key=SK))
    assert AK not in repr(rm(FakeRM())) and SK not in repr(rm(FakeRM()))


def test_resource_manager_tags_open_the_gate_scope_but_nothing_else():
    """실제 태그 읽기를 이음매에 꽂은 어댑터 위에서 **고치지 않은** 게이트가 어떻게 판정하는가 — 범위는 열리지만 시작 시각·복원 검사가 여전히 막는다."""
    fake = FakeNcp()
    fake.servers["1"] = server(1)
    fake.servers["2"] = server(2, name="sg-other")
    fake.storages["6"] = storage(6, name="sg-free")
    tags = FakeRM([rm_item(1, {"env": "test"})])                  # 서버 1만 태그가 있다(서버 2는 태그 없음, 볼륨은 이름을 모르는 종류)
    cloud = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=rm(tags))
    assert {r.id: r.tags for r in cloud.list_inventory()} == {"1": {"env": "test"}, "2": {}, "6": {}}
    d1, d2 = _gate(cloud, "1"), _gate(cloud, "2")
    assert (d1.verdict, d1.code) == (Verdict.HOLD, "start_time_unknown")     # 범위 안으로 들어왔고, 다음 관문(시작 시각 ⬜)에서 보류
    assert (d2.verdict, d2.code) == (Verdict.DENY, "out_of_scope")           # 태그 없음 = 범위 밖
    assert not fake.mutations


# ---- 13. 독립 검토(2026-12-21)가 찾은 「모르면 지우지 않는다」 위반 경로의 반례 -------------------------------------
def test_a_read_404_is_never_read_as_the_resource_being_gone_after_a_delete_call():
    """404는 경로·게이트웨이 문제일 수 있다. `NotFound`는 200 응답의 빈 목록에서만 나와야 한다 — 아니면 삭제 못 한 것을 삭제했다고 보고한다."""
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail_after_mutation["getServerInstanceList"] = (404, {})
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.delete("1")
    assert "1" in fake.servers and mutated(fake) == ["terminateServerInstances"]       # 서버는 그대로이고 어댑터는 「모름」으로 끝났다


def test_a_404_from_the_tag_source_or_one_kind_cannot_turn_an_existing_resource_into_not_found_or_hide_an_ambiguity():
    fake = FakeNcp()
    fake.servers["1"] = server(1)
    rmf = FakeRM()
    rmf.status = 404
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=NcpResourceTags(config_from_env(ENV), transport=rmf, clock=lambda: CLOCK))
    with pytest.raises(CloudUnavailable):                                              # 태그를 못 읽은 것이지 서버가 없는 것이 아니다
        c.get("1")

    def gone(kind, no):
        raise NotFound("x")                                                            # 이음매가 NotFound를 내도 자원의 부재로 읽히지 않는다
    c2 = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=gone)
    with pytest.raises(CloudUnavailable, match="tag_source_not_found"):
        c2.get("1")
    both = FakeNcp()
    both.servers["7"] = server(7)
    both.storages["7"] = storage(7)
    both.fail["getBlockStorageInstanceList"] = (404, {})                               # 볼륨 쪽 읽기만 404 — 모호성 검사를 우회하면 안 된다
    c3, _, _ = make(both)
    with pytest.raises(CloudUnavailable):
        c3.get("7")


def test_a_missing_or_malformed_operation_field_means_unknown_so_nothing_is_changed():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    del fake.servers["1"]["serverInstanceOperation"]
    fake.storages["5"] = storage(5)
    del fake.storages["5"]["blockStorageInstanceOperation"]
    fake.snaps["9"] = snapshot(9)
    fake.snaps["9"]["blockStorageSnapshotInstanceOperation"] = "NULL"                    # dict가 아니다
    for call in (lambda: cloud.delete("1"), lambda: cloud.delete("5"), lambda: cloud.delete("9", "snapshot")):
        with pytest.raises(AccessDenied, match="operation_unknown"):                         # 호출 전 거절 — `NotSent`(AccessDenied 계열)
            call()
    fake.servers["2"] = server(2, name="sg-stopped")
    del fake.servers["2"]["serverInstanceOperation"]
    with pytest.raises(AccessDenied, match="operation_unknown"):                         # 이미 멈췄는지도 모른다 — 다시 부르지도 않는다
        cloud.stop("2")
    assert not fake.mutations


def test_a_volume_with_a_running_operation_is_not_deleted_even_if_its_status_looks_free():
    cloud, fake, _ = make()
    fake.storages["5"] = storage(5, op="ATTAC")                                          # 붙이는 중
    with pytest.raises(ResourceInUse):
        cloud.delete("5")
    fake.snaps["9"] = snapshot(9, op="TERMT")                                            # 이미 지우는 중
    with pytest.raises(ResourceInUse):
        cloud.delete("9", "snapshot")
    assert not fake.mutations


def test_only_the_protective_keep_mark_ignores_case_while_scope_keys_keep_their_exact_spelling():
    """보존 표시를 놓치면 지우면 안 되는 것을 지울 수 있다(열린 쪽) → `Keep`도 `keep`으로 본다. 범위 키(`env`)를 소문자로 합치면 `ENV=test`가 정리 범위로 들어온다(범위가 넓어진다) → 그대로 둔다."""
    f = FakeRM([rm_item(1, {"Keep": "true", "ENV": "test", "Owner": "team-a"})])
    assert rm(f)("instance", "1") == {"keep": "true", "ENV": "test", "Owner": "team-a"}
    f2 = FakeRM([rm_item(1, {"KEEP": "true", "keep": "true"})])                       # 같은 키가 대소문자만 달리 겹치면 여전히 실패
    with pytest.raises(CloudUnavailable, match="tags_conflict"):
        rm(f2)("instance", "1")


def test_codes_from_the_response_that_do_not_look_like_codes_never_reach_messages():
    from server_guard.ncp_cloud import error_code
    for body in ({"error": {"errorCode": "server sg-secret-name 777000 not found AKTESTACCESS1234"}},
                 {"responseError": {"returnCode": {"id": "777000", "name": "sg-x"}}},
                 {"error": {"errorCode": "9" * 40}}):
        assert error_code(body) == "unparsable"
    assert error_code({"error": {"errorCode": "210"}}) == "210" and error_code({}) == ""
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail["getServerInstanceList"] = (400, {"error": {"errorCode": "server sg-secret-name 777000 AKTESTACCESS1234"}})
    with pytest.raises(CloudUnavailable) as e:
        cloud.list_inventory(["instance"])
    assert "sg-secret-name" not in str(e.value) and "777000" not in str(e.value) and AK not in str(e.value)


def test_a_size_or_public_ip_that_cannot_be_read_is_unknown_not_zero_or_absent():
    for bad in (None, "10 GB", True, -5):
        cloud, fake, _ = make()
        fake.storages["5"] = storage(5, size=bad)
        with pytest.raises(CloudUnavailable, match="bad_response"):                      # 크기 0으로 읽거나 ValueError로 새지 않는다
            cloud.list_inventory(["volume"])
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.servers["1"]["publicIp"] = None
    assert cloud.get("1", "instance").public_ip is None                                  # null은 「없음」이 아니라 「모름」
    fake.servers["1"]["publicIp"] = ""
    assert cloud.get("1", "instance").public_ip is False


def test_a_stop_is_not_finished_while_the_operation_state_cannot_be_read_after_the_call():
    class DropsOperation(FakeNcp):
        def _stopServerInstances(self, p):
            r = super()._stopServerInstances(p)
            del self.servers[p["serverInstanceNoList.1"]]["serverInstanceOperation"]     # 멈춘 것처럼 보이지만 작업 상태를 모른다
            return r
    cloud, fake, _ = make(DropsOperation())
    fake.servers["1"] = server(1, status="RUN")
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.stop("1")


# ---- 14. 2차 독립 검토(2026-12-21): 직전 수정이 만든·덜 막은 경로 ------------------------------------------------


def test_a_refusal_before_the_changing_call_is_reported_as_not_sent_so_the_executor_can_release_the_approval():
    """실행기는 `CloudUnavailable`을 「호출이 나갔을 수 있음」으로 닫아 사람이 못 푼다(이 어댑터에는 호출 기록 조회가 없다). 호출 전 거절은 `AccessDenied` 계열이어야 승인이 풀린다."""
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    del fake.servers["1"]["serverInstanceOperation"]                                       # 작업 상태를 모른다
    fake.storages["5"] = storage(5)
    fake.snaps["9"] = snapshot(9)
    fake.storages["6"] = storage(6, name="sg-gone")
    for call in (lambda: cloud.delete("1"), lambda: cloud.delete("99", "instance")):       # 모름 / 사라짐
        with pytest.raises(NotSent) as e:
            call()
        assert isinstance(e.value, AccessDenied)
    fake.fail["getBlockStorageInstanceList"] = (503, {})                                   # 확인 단계의 읽기 실패 한 번
    with pytest.raises(NotSent):
        cloud.delete("5")
    fake.fail.clear()
    fake.fail["getBlockStorageSnapshotInstanceList"] = (500, {})
    with pytest.raises(NotSent):
        cloud.delete("9", "snapshot")
    assert not fake.mutations                                                              # 호출은 나가지 않았다


def test_the_unchanged_executor_releases_the_approval_after_a_refusal_before_the_call_instead_of_locking_the_resource(monkeypatch):
    """게이트가 ALLOW라고 가정하고 **고치지 않은 실행기**의 호출 전·후 처리를 본다 — `CloudUnavailable`이었다면 `UNKNOWN`이 되고 같은 대상의 새 승인이 `call_outcome_unknown`으로 막혔다."""
    from server_guard import executor
    from server_guard.gate import Decision
    monkeypatch.setattr(executor, "evaluate_delete", lambda **k: Decision(Verdict.ALLOW, "ok", ()))
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.storages["6"] = storage(6, name="sg-free")
    saved = fake.storages["6"].pop("blockStorageInstanceOperation")                          # 작업 상태를 모른다
    intents, ledger = IntentLog(), Ledger()
    kw = dict(cloud=cloud, ledger=ledger, intents=intents, verifier=BackupVerifier(cloud, lambda: NOW), resource_id="6", action="delete", now=NOW,
              policy_version="v03", approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24), profile=NCP)
    r1 = execute_delete(approval=_approval("6"), **kw)
    assert (r1.status, r1.decision.code) == ("DENIED", "access_denied") and not fake.mutations      # 호출 전 거절 — `UNKNOWN`이 아니다
    fake.storages["6"]["blockStorageInstanceOperation"] = saved                                       # 필드가 정상으로 돌아오면
    r2 = execute_delete(approval=Approval(request_id="req-6b", resource_id="6", action="delete", approver="owner", issued_at=NOW - timedelta(minutes=5),
                                          expires_at=NOW + timedelta(hours=1), policy_version="v03"), **kw)
    assert r2.status == "EXECUTED" and mutated(fake) == ["deleteBlockStorageInstances"]               # 새 승인이 교착으로 막히지 않고 실제로 지워진다


def test_stop_refuses_before_the_call_when_the_operation_state_is_unknown_or_busy_even_if_the_server_is_running():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status="RUN")
    del fake.servers["1"]["serverInstanceOperation"]
    fake.servers["2"] = server(2, name="sg-busy", status="RUN", op="CHNG")
    fake.servers["3"] = server(3, name="sg-odd", status="RUN")
    fake.servers["3"]["serverInstanceOperation"] = "TERMT"                                 # dict가 아니다
    for rid in ("1", "2", "3"):
        with pytest.raises(NotSent):
            cloud.stop(rid)
    del fake.servers["1"]["serverInstanceStatus"]                                          # 상태 코드 자체가 없다
    fake.servers["1"]["serverInstanceOperation"] = {"code": "NULL"}
    with pytest.raises(NotSent):
        cloud.stop("1")
    assert not fake.mutations


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), 1e999])
def test_a_non_finite_size_is_unknown_not_an_exception_that_escapes_the_port(bad):
    cloud, fake, _ = make()
    fake.storages["5"] = storage(5, size=bad)
    with pytest.raises(CloudUnavailable, match="bad_response"):
        cloud.list_inventory(["volume"])


def test_nan_and_infinity_literals_in_a_response_body_are_not_parsed_as_numbers():
    import json as _json, threading, http.server
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"getBlockStorageInstanceListResponse": {"totalRows": NaN, "returnCode": "0"}}'
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        status, data = loopback_transport("GET", f"http://127.0.0.1:{srv.server_address[1]}/x", {}, 5.0)
    finally:
        srv.shutdown(); srv.server_close(); th.join(2)
    assert status == 200 and data == {}                                                    # 읽을 수 없는 본문 — 상위가 `bad_response`로 다룬다
    assert _json.loads("1") == 1


def test_error_codes_are_digits_only_so_short_resource_names_cannot_ride_through():
    from server_guard.ncp_cloud import error_code
    for leaked in ("sg-prod-db-01", "ABC", "a.b", "12345678901"):
        assert error_code({"error": {"errorCode": leaked}}) == "unparsable", leaked
    for ok in ("0", "210", "20000", "21001"):
        assert error_code({"error": {"errorCode": ok}}) == ok
    assert error_code({"error": {"errorCode": 210}}) == "210"                              # 숫자로 온 코드도 문자열로 읽는다


def test_a_protective_key_with_padding_is_still_the_protective_key():
    f = FakeRM([rm_item(1, {" Keep ": "true"})])
    assert rm(f)("instance", "1") == {"keep": "true"}


# ---- 15. 시험 검토가 찾은 공백(변조해도 통과하던 곳) --------------------------------------------------------------
_MUT_CASES = [
    # (이름, 세팅, 호출, 바꾸는 작업, 그 뒤 읽는 작업)
    ("terminate", lambda f: f.servers.update({"1": server(1)}), lambda c: c.delete("1"), "terminateServerInstances", "getServerInstanceList"),
    ("stop", lambda f: f.servers.update({"1": server(1, status="RUN")}), lambda c: c.stop("1"), "stopServerInstances", "getServerInstanceList"),
    ("start", lambda f: f.servers.update({"1": server(1)}), lambda c: c.start("1"), "startServerInstances", "getServerInstanceList"),
    ("volume", lambda f: f.storages.update({"5": storage(5)}), lambda c: c.delete("5"), "deleteBlockStorageInstances", "getBlockStorageInstanceList"),
    ("snapshot", lambda f: f.snaps.update({"9": snapshot(9)}), lambda c: c.delete("9", "snapshot"), "deleteBlockStorageSnapshotInstances",
     "getBlockStorageSnapshotInstanceList"),
]
_IDS = [c[0] for c in _MUT_CASES]


@pytest.mark.parametrize("name, setup, call, mut_op, read_op", _MUT_CASES, ids=_IDS)
@pytest.mark.parametrize("status", [401, 403])
def test_an_auth_failure_while_waiting_after_the_call_is_an_unknown_outcome_not_a_denial(name, setup, call, mut_op, read_op, status):
    """호출은 이미 접수됐다 — 이 뒤 읽기가 401·403이어도 `AccessDenied`로 새면 실행기가 「삭제가 일어나지 않았음」으로 승인을 풀어 준다."""
    cloud, fake, _ = make()
    setup(fake)
    fake.fail_after_mutation[read_op] = (status, {})
    with pytest.raises(CloudTimeout, match="operation_unreadable"):
        call(cloud)
    assert mutated(fake) == [mut_op]


@pytest.mark.parametrize("name, setup, call, mut_op, read_op", _MUT_CASES, ids=_IDS)
@pytest.mark.parametrize("failure", [(500, {}), (502, {}), (503, {}), (504, {}), (429, {}), (302, {}), "net", "bad"])
def test_every_changing_call_treats_an_unreadable_outcome_as_unknown(name, setup, call, mut_op, read_op, failure):
    cloud, fake, _ = make()
    setup(fake)
    if failure == "net":
        fake.net_error.add(mut_op)
    elif failure == "bad":
        fake.raw_ok[mut_op] = {"unexpected": True}
    else:
        fake.fail[mut_op] = failure
    with pytest.raises(CloudTimeout):                                                   # 반영 여부 모름 — `CloudUnavailable`(「반영 안 됨 → 재시도」)이면 안 된다
        call(cloud)


def test_a_stop_that_was_accepted_but_changed_nothing_is_not_a_success():
    class NoEffect(FakeNcp):
        def _stopServerInstances(self, p):
            return self._ok("stopServerInstances")                                      # 접수만 하고 상태는 그대로 RUN/NULL
    cloud, fake, _ = make(NoEffect())
    fake.servers["1"] = server(1, status="RUN")
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.stop("1")


def test_a_volume_delete_waits_until_the_volume_is_gone_and_never_finishing_is_unknown():
    cloud, fake, tm = make()
    fake.storages["5"] = storage(5)
    fake.reads_until_done = 3
    cloud.delete("5")
    assert "5" not in fake.storages and tm.sleeps >= 1                                  # 처음 두 번 읽을 때는 아직 지우는 중이다
    cloud2, fake2, _ = make()
    fake2.storages["5"] = storage(5)
    fake2.never_finishes = True
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud2.delete("5")


def test_snapshots_are_filtered_by_volume_and_only_finished_ones_count_as_completed():
    cloud, fake, _ = make()
    fake.snaps["900"] = snapshot(900, volume=6)
    fake.snaps["901"] = snapshot(901, volume=7)                                         # 다른 볼륨
    fake.snaps["902"] = snapshot(902, volume=6, status="INIT")                          # 만드는 중
    fake.snaps["903"] = snapshot(903, volume=6, status="WEIRD")                         # 모르는 상태
    got = {s.id: s.state for s in cloud.list_snapshots("6")}
    assert got == {"900": "completed", "902": "pending", "903": "error"}                # 백업으로 인정되는 것은 완료뿐이다
    assert {s.id for s in cloud.list_snapshots()} == {"900", "901", "902", "903"}


def test_status_and_operation_codes_map_to_states_without_defaulting_to_a_safe_looking_one():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status="NSTOP", op="TERMT")
    fake.servers["2"] = server(2, name="sg-w", status="WEIRD")
    fake.servers["3"] = server(3, name="sg-sd", status="RUN", op="SHTDN")
    fake.storages["5"] = storage(5, status="CREAT", op="TERMT")
    fake.storages["6"] = storage(6, name="sg-w", status="WEIRD")
    assert cloud.get("1", "instance").state == "terminating"                            # 삭제 중인 서버가 「stopped」로 읽히면 게이트 문턱이 풀린다
    assert cloud.get("2", "instance").state == "weird" and cloud.get("3", "instance").state == "stopping"
    assert cloud.get("5", "volume").state == "terminating"
    assert cloud.get("6", "volume").state == "weird"                                    # 「available」로 읽지 않는다


@pytest.mark.parametrize("bad", [{"code": ""}, {"code": None}, {"code": 5}, {"code": "null"}, {"code": " NULL"}])
def test_only_the_exact_idle_code_counts_as_idle(bad):
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.servers["1"]["serverInstanceOperation"] = bad
    with pytest.raises((NotSent, ResourceInUse)):                                       # 모름(NotSent) 또는 바쁨(ResourceInUse) — 어느 쪽이든 호출은 없다
        cloud.delete("1")
    assert not fake.mutations


@pytest.mark.parametrize("name", ["prod-sg-db", "xsg-vm", "sg-Upper", "sg-a b", "sg-" + "a" * 61, "sg-", "SG-vm", " sg-vm", "sg-vm\n"])
def test_the_name_guard_rejects_names_that_merely_contain_or_resemble_the_prefix(name):
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, name=name, status="RUN")
    for call in (lambda: cloud.stop("1"), lambda: cloud.delete("1", "instance")):
        with pytest.raises(AccessDenied, match="name_guard"):
            call()
    assert not fake.mutations
    ok, f2, _ = make()
    f2.servers["1"] = server(1, name="sg-" + "a" * 60, status="RUN")                    # 63자는 통과한다
    ok.stop("1")
    assert mutated(f2) == ["stopServerInstances"]


def test_a_resource_manager_entry_must_match_product_and_type_each():
    only_product = rm_item(1, {"env": "test"}, product="Other", rtype="Server")
    only_type = rm_item(1, {"env": "test"}, product="VPCServer", rtype="Subnet")
    assert rm(FakeRM([only_product]))("instance", "1") == {} and rm(FakeRM([only_type]))("instance", "1") == {}
    assert rm(FakeRM([only_product]), types={"instance": ("VPCServer", "Server")}).read("instance", "1") is None
    assert rm(FakeRM([rm_item(1, {"env": "test"})]))("instance", "1") == {"env": "test"}


@pytest.mark.parametrize("body, why", [
    ({"getServerInstanceListResponse": {"serverInstanceList": [], "returnCode": "0"}}, "totalRows 없음"),
    ({"getServerInstanceListResponse": {"totalRows": "5", "serverInstanceList": [], "returnCode": "0"}}, "totalRows가 문자열"),
    ({"getServerInstanceListResponse": {"totalRows": True, "serverInstanceList": [], "returnCode": "0"}}, "totalRows가 bool"),
    ({"getServerInstanceListResponse": {"totalRows": 0, "serverInstanceList": "x", "returnCode": "0"}}, "목록이 list가 아님"),
    ({"getServerInstanceListResponse": {"totalRows": 1, "serverInstanceList": [server(1)]}}, "returnCode 없음"),
])
def test_a_malformed_list_body_fails_instead_of_being_read_as_an_empty_or_complete_list(body, why):
    cloud, fake, _ = make()
    fake.raw_ok["getServerInstanceList"] = body
    with pytest.raises(CloudUnavailable):
        cloud.list_inventory(["instance"])


def test_duplicate_or_malformed_numbers_inside_one_page_fail():
    cloud, fake, _ = make()
    fake.raw_ok["getServerInstanceList"] = {"getServerInstanceListResponse": {"totalRows": 2, "serverInstanceList": [server(1), server(1)], "returnCode": "0"}}
    with pytest.raises(CloudUnavailable, match="list_duplicate"):
        cloud.list_inventory(["instance"])
    bad = server(2)
    bad["serverInstanceNo"] = "abc"
    fake.raw_ok["getServerInstanceList"] = {"getServerInstanceListResponse": {"totalRows": 1, "serverInstanceList": [bad], "returnCode": "0"}}
    with pytest.raises(CloudUnavailable, match="bad_response"):
        cloud.list_inventory(["instance"])


def test_the_activity_tracer_needs_a_guarded_config_and_rejects_an_empty_body():
    from server_guard.ncp_cloud import NcpActivityTracer
    with pytest.raises(NcpGuardError):
        NcpActivityTracer(NcpConfig(access_key=AK, secret_key=SK))
    t = NcpActivityTracer(config_from_env(ENV), transport=lambda *a, **k: (200, {}), clock=lambda: CLOCK)       # JSON이 아닌 200 본문은 `{}`가 된다
    with pytest.raises(CloudUnavailable, match="bad_response"):
        t.search({})


# ---- 16. 3차 독립 검토 반영(실패 경로·보안·시험) ---------------------------------------------------------------
def _serve(handler_body):
    """로컬 HTTP 서버를 띄우고 (url, 종료 함수)를 돌려준다. `handler_body(self)`가 응답을 쓴다 — 실제 urllib 경로를 탄다."""
    import threading, http.server
    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def do_GET(self):
            handler_body(self)
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    def close():
        srv.shutdown(); srv.server_close(); th.join(2)
    return f"http://127.0.0.1:{srv.server_address[1]}/x", close


@pytest.mark.parametrize("kind", ["bad_status_line", "truncated_chunked", "slow_trickle"])
def test_a_broken_or_endless_response_is_a_net_error_never_a_raw_exception(kind):
    """`BadStatusLine`·`IncompleteRead`는 OSError가 아니다 — 그대로 새면 실행기가 날 예외로 중단되고 의도가 `dispatching`으로 남는다. 느리게 흘리는 응답은 전체 시간에 상한이 있어야 한다."""
    import time as _t
    from server_guard.ncp_cloud import NetError
    def body(h):
        if kind == "bad_status_line":
            h.wfile.write(b"GARBAGE\r\n\r\n"); h.wfile.flush(); h.close_connection = True
        elif kind == "truncated_chunked":
            h.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n"); h.wfile.flush(); h.close_connection = True
        else:
            h.send_response(200); h.send_header("Content-Length", "100"); h.end_headers()
            for _ in range(100):
                try:
                    h.wfile.write(b" "); h.wfile.flush()
                except OSError:
                    return
                _t.sleep(0.2)
    url, stop = _serve(body)
    started = _t.monotonic()
    try:
        with pytest.raises(NetError):
            loopback_transport("GET", url, {}, 1.0)
    finally:
        stop()
    assert _t.monotonic() - started < 5.0                                                  # 느린 응답이 20초 동안 붙잡지 못한다


def test_a_deeply_nested_json_body_is_an_unreadable_body_not_a_recursion_error():
    def body(h):
        data = b"[" * 200000
        h.send_response(200); h.send_header("Content-Length", str(len(data))); h.end_headers(); h.wfile.write(data)
    url, stop = _serve(body)
    try:
        status, parsed = loopback_transport("GET", url, {}, 5.0)
    finally:
        stop()
    assert status == 200 and parsed == {}


def test_a_transport_failure_after_the_changing_call_is_unknown_not_a_raw_exception():
    from http.client import IncompleteRead
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    real = cloud._transport
    def flaky(method, url, headers, timeout, body=None):
        if "terminateServerInstances" in url:
            raise IncompleteRead(b"")
        return real(method, url, headers, timeout, body)
    from server_guard.ncp_cloud import NetError
    def wrapped(*a, **k):
        try:
            return flaky(*a, **k)
        except IncompleteRead:
            raise NetError("IncompleteRead") from None                                     # 실제 전송층이 하는 변환
    cloud._transport = wrapped
    with pytest.raises(CloudTimeout):
        cloud.delete("1")


@pytest.mark.parametrize("failure", [(400, {"responseError": {"returnCode": "1500001"}}), (422, {"error": {"errorCode": "7"}}),
                                     (200, {"terminateServerInstancesResponse": {"returnCode": "1500001", "returnMessage": "x"}})])
def test_a_definite_refusal_with_a_readable_numeric_code_is_a_refusal_before_the_effect_not_an_unknown_outcome(failure):
    """서비스가 숫자 코드로 확실히 거절했다 — `CloudUnavailable`이면 실행기가 의도를 `dispatching`으로 남겨 그 자원이 영영 잠긴다(`delete_calls`가 없어 풀 수 없다)."""
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail["terminateServerInstances" if failure[0] != 200 else "terminateServerInstances"] = failure
    if failure[0] == 200:
        del fake.fail["terminateServerInstances"]
        fake.raw_ok["terminateServerInstances"] = failure[1]
    with pytest.raises(Rejected):
        cloud.delete("1")
    assert isinstance(Rejected("x"), NotSent) and isinstance(Rejected("x"), AccessDenied)


@pytest.mark.parametrize("failure", [(400, {}), (400, {"responseError": {"returnCode": "sg-prod-db"}}), (404, {"error": {"errorCode": "5"}}),
                                     (408, {"error": {"errorCode": "5"}}), (429, {"error": {"errorCode": "5"}}), (500, {"error": {"errorCode": "5"}}),
                                     (302, {})])
def test_an_unreadable_or_transient_answer_is_never_read_as_a_refusal(failure):
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail["terminateServerInstances"] = failure
    with pytest.raises(CloudTimeout) as e:
        cloud.delete("1")
    assert not isinstance(e.value, Rejected)


def test_an_unmapped_code_on_a_read_is_not_a_refusal():
    cloud, fake, _ = make()
    fake.fail["getServerInstanceList"] = (400, {"responseError": {"returnCode": "1500001"}})
    with pytest.raises(CloudUnavailable) as e:
        cloud.list_inventory(["instance"])
    assert not isinstance(e.value, Rejected)


def test_the_unchanged_executor_releases_the_approval_after_a_definite_refusal_so_the_resource_is_not_locked(monkeypatch):
    from server_guard import executor
    from server_guard.gate import Decision
    monkeypatch.setattr(executor, "evaluate_delete", lambda **k: Decision(Verdict.ALLOW, "ok", ()))
    fake = FakeNcp()
    cloud = _tagged(fake)
    fake.storages["6"] = storage(6, name="sg-free")
    fake.fail["deleteBlockStorageInstances"] = (400, {"responseError": {"returnCode": "1500001"}})
    intents, ledger = IntentLog(), Ledger()
    kw = dict(cloud=cloud, ledger=ledger, intents=intents, verifier=BackupVerifier(cloud, lambda: NOW), resource_id="6", action="delete", now=NOW,
              policy_version="v03", approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24), profile=NCP)
    r1 = execute_delete(approval=_approval("6"), **kw)
    assert r1.status == "DENIED" and r1.status != "UNKNOWN"
    fake.fail.clear()
    r2 = execute_delete(approval=Approval(request_id="req-6b", resource_id="6", action="delete", approver="owner", issued_at=NOW - timedelta(minutes=5),
                                          expires_at=NOW + timedelta(hours=1), policy_version="v03"), **kw)
    assert r2.status == "EXECUTED"                                                                    # 잠기지 않고 다시 승인받아 실행된다


def test_out_of_range_numbers_and_dates_are_unreadable_not_overflow_errors():
    cloud, fake, _ = make()
    fake.storages["5"] = storage(5)
    fake.storages["5"]["blockStorageSize"] = 10 ** 400
    with pytest.raises(CloudUnavailable, match="bad_response"):
        cloud.list_inventory(["volume"])
    cloud2, fake2, _ = make()
    fake2.servers["1"] = server(1, created="0001-01-01T00:00:00+0900")
    with pytest.raises(CloudUnavailable, match="created_at_unreadable"):
        cloud2.list_inventory(["instance"])
    with pytest.raises(CloudUnavailable):
        cloud2.get("1", "instance")


def test_a_list_row_that_is_not_an_object_fails_instead_of_shrinking_the_list():
    cloud, fake, _ = make()
    fake.raw_ok["getServerInstanceList"] = {"getServerInstanceListResponse": {"totalRows": 0, "serverInstanceList": ["ghost"], "returnCode": "0"}}
    with pytest.raises(CloudUnavailable, match="bad_response"):
        cloud.list_inventory(["instance"])                                                 # 「0건」으로 읽으면 삭제 뒤 「사라짐」이 거짓으로 확인된다


def test_a_copied_guard_cannot_widen_the_region_and_params_cannot_override_it():
    import dataclasses
    from server_guard.ncp_cloud import NcpActivityTracer
    cfg = config_from_env(ENV)
    bad = dataclasses.replace(cfg, region="JPN")                                           # 가드 표식은 복사된다
    for ctor in (NcpCloud, NcpResourceTags, NcpActivityTracer):
        with pytest.raises(NcpGuardError):
            ctor(bad)
    cloud, fake, _ = make()
    cloud.probe("getServerInstanceList", {"regionCode": "JPN", "pageNo": 1, "pageSize": 1})
    assert fake.calls[-1][1]["regionCode"] == "KR"                                         # 호출자의 값이 리전을 덮어쓰지 못한다
    seen = []
    tracer = NcpActivityTracer(cfg, transport=lambda m, u, h, t, body=None: (seen.append(u) or (200, {"activities": []})), clock=lambda: CLOCK)
    tracer.search({"regionCode": "JPN"})
    assert "regionCode=KR" in seen[0] and "JPN" not in seen[0]


def test_total_rows_false_is_not_read_as_zero():
    cloud, fake, _ = make()
    fake.raw_ok["getServerInstanceList"] = {"getServerInstanceListResponse": {"totalRows": False, "serverInstanceList": [], "returnCode": "0"}}
    with pytest.raises(CloudUnavailable, match="bad_response"):
        cloud.list_inventory(["instance"])                                                 # `False == 0`이라 형을 보지 않으면 「0건」으로 읽힌다


def test_tracer_read_errors_are_classified_as_reads():
    from server_guard.ncp_cloud import NcpActivityTracer
    for status, exc in ((401, AccessDenied), (403, AccessDenied), (404, CloudUnavailable), (429, CloudUnavailable), (500, CloudUnavailable)):
        t = NcpActivityTracer(config_from_env(ENV), transport=lambda m, u, h, to, body=None, s=status: (s, {}), clock=lambda: CLOCK)
        with pytest.raises(exc) as e:
            t.search({})
        assert type(e.value) is exc, status                                                # 읽기는 응답이 불확실해도 `CloudTimeout`(반영 여부 모름)이 아니다


# ---- 진짜 전송(`http_transport`)을 로컬 서버로 시험한다 — 가짜 전송은 이 경로를 건너뛴다 -------------------------------------------
def _echo_server(status=200, reply=b"{}"):
    import threading, http.server
    seen = []
    class H(http.server.BaseHTTPRequestHandler):
        def _go(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append({"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": self.rfile.read(n)})
            self.send_response(status); self.send_header("Content-Length", str(len(reply))); self.end_headers(); self.wfile.write(reply)
        do_GET = do_POST = _go
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    def close():
        srv.shutdown(); srv.server_close(); th.join(2)
    return f"http://127.0.0.1:{srv.server_address[1]}", seen, close


def test_the_real_transport_sends_the_signature_headers_and_the_post_body_and_reads_error_bodies():
    url, seen, close = _echo_server(400, b'{"responseError": {"returnCode": "21001"}}')
    try:
        headers = {"x-ncp-apigw-timestamp": "1", "x-ncp-iam-access-key": AK, "x-ncp-apigw-signature-v2": "SIG", "Accept": "application/json"}
        status, data = loopback_transport("POST", url + "/api/v1/resources", headers, 5.0, b'{"page": 0}')
    finally:
        close()
    assert status == 400 and data == {"responseError": {"returnCode": "21001"}}            # 4xx 본문도 읽어 분류에 쓴다
    got = seen[0]
    assert got["method"] == "POST" and got["body"] == b'{"page": 0}'
    assert got["headers"]["x-ncp-iam-access-key"] == AK and got["headers"]["x-ncp-apigw-signature-v2"] == "SIG" and got["headers"]["x-ncp-apigw-timestamp"] == "1"


def test_the_real_transport_turns_a_refused_connection_into_a_net_error_and_a_non_object_body_into_empty():
    from server_guard.ncp_cloud import NetError
    import socket
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()    # 아무도 듣지 않는 포트
    with pytest.raises(NetError):
        loopback_transport("GET", f"http://127.0.0.1:{port}/x", {}, 2.0)
    url, _, close = _echo_server(200, b"[1, 2, 3]")
    try:
        assert loopback_transport("GET", url + "/x", {}, 5.0) == (200, {})                      # JSON이어도 객체가 아니면 읽을 수 없는 본문이다
    finally:
        close()


def test_the_real_transport_refuses_a_body_over_the_cap(monkeypatch):
    from server_guard import ncp_cloud
    monkeypatch.setattr(ncp_cloud, "MAX_BODY", 1000)
    url, _, close = _echo_server(200, b'{"a": "' + b"x" * 5000 + b'"}')
    try:
        assert loopback_transport("GET", url + "/x", {}, 5.0) == (502, {})                      # 잘라 읽은 본문으로 판정하지 않는다
    finally:
        close()


def test_a_stop_refused_because_the_volume_is_still_being_worked_on_is_read_as_in_use_not_as_a_plain_rejection():
    # 2026-12-22 실호출: 생성 직후(볼륨 `OPTMZ`) 정지가 HTTP 400·코드 3001008로 거절됐다 — 지금은 안 되고 나중에 다시 해야 하는 거절이다
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status="RUN")                  # 켜진 서버(이미 멈춘 서버는 호출 없이 끝난다)
    fake.fail["stopServerInstances"] = (400, {"responseError": {"returnCode": "3001008", "returnMessage": "storage is being manipulated"}})
    with pytest.raises(ResourceInUse) as e:
        cloud.stop("1")
    assert type(e.value) is ResourceInUse and mutated(fake) == ["stopServerInstances"]       # 호출은 나갔고 서비스가 거절했다


def test_the_classic_codes_are_not_special_in_vpc():
    from server_guard import ncp_cloud
    assert ncp_cloud._PROTECTED_CODES == frozenset({"1101007"}) and ncp_cloud._IN_USE_CODES == frozenset({"3001008"})


# ---- 16. 서버 시작(2026-12-22(화) 시작 시험 준비) ----------------------------------------------------------------
def test_start_calls_once_waits_for_running_and_a_running_server_is_not_called_again():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)                                                      # NSTOP/NULL
    cloud.start("1")
    assert mutated(fake) == ["startServerInstances"]
    assert fake.servers["1"]["serverInstanceStatus"]["code"] == "RUN" and fake.servers["1"]["serverInstanceOperation"]["code"] == "NULL"
    cloud.start("1")
    assert mutated(fake) == ["startServerInstances"]                                   # 이미 켜져 있으면 다시 부르지 않는다


def test_start_sends_only_the_target_number():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.servers["2"] = server(2, name="sg-other")
    cloud.start("1")
    assert fake.mutations == [("startServerInstances", {"regionCode": "KR", "serverInstanceNoList.1": "1"})]
    assert fake.servers["2"]["serverInstanceStatus"]["code"] == "NSTOP"                # 다른 서버는 건드리지 않는다


def test_start_refuses_before_the_call_when_the_operation_or_status_is_unknown_or_busy():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    del fake.servers["1"]["serverInstanceOperation"]
    fake.servers["2"] = server(2, name="sg-busy", op="CHNG")
    fake.servers["3"] = server(3, name="sg-odd")
    fake.servers["3"]["serverInstanceOperation"] = "TERMT"                             # dict가 아니다
    fake.servers["4"] = server(4, name="sg-nostatus")
    del fake.servers["4"]["serverInstanceStatus"]
    for rid in ("1", "2", "3", "4"):
        with pytest.raises(NotSent):
            cloud.start(rid)
    assert not fake.mutations


@pytest.mark.parametrize("status", ["INIT", "CREAT", "SHTDN", "TERMT", "NEW"])
def test_start_is_refused_before_the_call_unless_the_server_is_stopped_or_already_running(status):
    cloud, fake, _ = make()
    fake.servers["1"] = server(1, status=status)
    with pytest.raises(ResourceInUse, match="not_stopped"):
        cloud.start("1")
    assert not fake.mutations


def test_a_start_that_never_finishes_or_changed_nothing_is_an_unknown_outcome():
    cloud, fake, _ = make(op_timeout=10.0)
    fake.servers["1"] = server(1)
    fake.never_finishes = True
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.start("1")

    class NoEffect(FakeNcp):
        def _startServerInstances(self, p):
            return self._ok("startServerInstances")                                    # 접수만 하고 상태는 그대로 NSTOP
    cloud2, fake2, _ = make(NoEffect(), op_timeout=10.0)
    fake2.servers["1"] = server(1)
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud2.start("1")
    assert mutated(fake2) == ["startServerInstances"]


def test_a_start_is_not_finished_while_the_operation_state_cannot_be_read_after_the_call():
    class DropsOperation(FakeNcp):
        def _startServerInstances(self, p):
            r = super()._startServerInstances(p)
            del self.servers[p["serverInstanceNoList.1"]]["serverInstanceOperation"]   # 켜진 것처럼 보이지만 작업 상태를 모른다
            return r
    cloud, fake, _ = make(DropsOperation(), op_timeout=10.0)
    fake.servers["1"] = server(1)
    with pytest.raises(CloudTimeout, match="operation_timeout"):
        cloud.start("1")


def test_a_start_refused_by_the_service_is_read_by_its_code_and_the_call_counts_as_sent():
    cloud, fake, _ = make()
    fake.servers["1"] = server(1)
    fake.fail["startServerInstances"] = (400, {"responseError": {"returnCode": "3001008", "returnMessage": "storage is being manipulated"}})
    with pytest.raises(ResourceInUse):
        cloud.start("1")
    assert mutated(fake) == ["startServerInstances"]                                   # 호출은 나갔고 서비스가 거절했다


def test_start_of_an_unknown_or_missing_server_is_refused_before_the_call():
    cloud, fake, _ = make()
    with pytest.raises(NotSent):
        cloud.start("99")
    with pytest.raises(NotSent):
        cloud.start("not-a-number")
    assert not fake.mutations


def test_a_start_is_not_finished_while_the_server_is_in_a_state_that_is_neither_stopped_nor_running():
    """정지도 켜짐도 아닌 중간 상태(`INIT` 등)를 「시작됨」으로 읽지 않는다 — 켜짐(`RUN`)+작업 없음을 읽을 때까지 기다린다."""
    class Transitional(FakeNcp):
        def __init__(self):
            super().__init__()
            self.started, self.reads_after_start = False, 0

        def _startServerInstances(self, p):
            self.started = True
            return self._ok("startServerInstances")                                     # 접수만 한다 — 상태는 읽을 때 바뀐다

        def _getServerInstanceList(self, p):
            if self.started:
                self.reads_after_start += 1
                s = self.servers["1"]
                s["serverInstanceStatus"] = {"code": "INIT" if self.reads_after_start == 1 else "RUN"}
                s["serverInstanceOperation"] = {"code": "NULL"}
            return super()._getServerInstanceList(p)
    cloud, fake, tm = make(Transitional(), op_timeout=60.0)
    fake.servers["1"] = server(1)
    cloud.start("1")
    assert fake.servers["1"]["serverInstanceStatus"]["code"] == "RUN" and fake.reads_after_start >= 2 and tm.sleeps >= 1


@pytest.mark.parametrize("injected", [False, True])
@pytest.mark.parametrize("operation,args", [
    ("stop", ("1",)), ("start", ("1",)), ("delete", ("1",)),
    ("create_snapshot", ("6",)), ("start_restore_check", ("900",)),
    ("set_tag", ("1", "env", "test")), ("attach", ("nrn", "env", "test")),
])
def test_unverified_account_blocks_changes_before_any_lookup(monkeypatch, injected, operation, args):
    def fail(*args, **kwargs):
        pytest.fail("unexpected network or injected transport call")
    monkeypatch.setattr(ncp_cloud._OPENER, "open", fail)
    cls = NcpResourceTags if operation == "attach" else NcpCloud
    adapter = cls(config_from_env(ENV), transport=fail if injected else None)
    with pytest.raises(NotSupported, match="account_not_verified"):
        getattr(adapter, operation)(*args)


@pytest.mark.parametrize("method,endpoint", [
    ("GET", HOST + ncp_cloud.VSERVER + "/getServerInstanceList"),
    ("GET", HOST + ncp_cloud.VSERVER + "/getBlockStorageInstanceList"),
    ("GET", HOST + ncp_cloud.VSERVER + "/getBlockStorageSnapshotInstanceList"),
    ("POST", RM_HOST + RM_RESOURCES),
    ("GET", ncp_cloud.AT_HOST + ncp_cloud.AT_ACTIVITIES),
])
def test_http_transport_only_allows_the_exact_read_endpoints(monkeypatch, method, endpoint):
    calls = []

    def observe(request, **kwargs):
        calls.append(request.full_url)
        raise TimeoutError

    monkeypatch.setattr(ncp_cloud._OPENER, "open", observe)
    with pytest.raises(ncp_cloud.NetError):
        ncp_cloud.http_transport(method, endpoint + "?regionCode=KR", {}, 1)
    with pytest.raises(NotSent):
        ncp_cloud.http_transport("POST" if method == "GET" else "GET", endpoint, {}, 1)
    with pytest.raises(NotSent):
        ncp_cloud.http_transport(method, endpoint + "/other", {}, 1)
    assert len(calls) == 1
