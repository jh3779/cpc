"""NCP 어댑터의 두 신호 — ① 접속 신호 `access_events`(Cloud Activity Tracer) ② 태그 쓰기 `set_tag`(Resource Manager) — 시험.

불변 조건
1. **접속 신호는 이름 목록이 아니라 「출처가 SYSTEM이 아닌 이벤트가 하나라도 있는가」로 본다.** 접속 이벤트의 이름 목록이 문서에 없다(실호출로 본 것은 콘솔 접속 하나뿐) —
   이름으로 고르면 빠뜨린 이름만큼 구멍이 난다. 읽지 못하거나 필터가 무시되거나 잘렸으면 「접속 없음」이 아니라 오류(게이트는 보류)다.
2. **태그 쓰기는 더하기만 한다.** 이미 있는 키를 다른 값으로 덮어쓰지 않고(범위 키 `env`가 옮겨 가면 정리 범위가 넓어진다), 떼지 않는다. 보존 표시 `keep=true`로 덮는 것만 허용한다(더 안전한 쪽).
3. 쓰기는 **이름 가드(`sg-`)·입력 검사·Resource Manager 조회(NRN 확인)를 모두 통과한 뒤에만** 나가고, 나간 뒤에는 다시 읽어 확인한다. 확인하지 못하면 성공이 아니다.
"""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import ncp_cloud
from server_guard.backup import BackupVerifier
from server_guard.gate import Ledger, Verdict, evaluate_delete
from server_guard.ncp_cloud import (AT_ACTIVITIES, AT_HOST, NCP, NcpActivityTracer, NetError, NotSent, Rejected,
                                    config_from_env)
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotSupported
from test_ncp_cloud import SimulatedCloud, SimulatedTags, AK, CLOCK, ENV, FakeNcp, FakeRM, Time, _approval, _ref_sign, rm_item, server, storage

RM_TAGS = "/api/v1/resource-tags"
T0 = datetime.fromtimestamp(CLOCK, tz=timezone.utc)
SINCE = T0 - timedelta(minutes=30)


# ---- 가짜 Activity Tracer(쪽 넘김·필터·상태·출처) -----------------------------------------------------------------
class PagedAT:
    def __init__(self, rows=None, page_size_cap=None):
        self.rows = rows or []
        self.requests: list[dict] = []
        self.ignore_filter = False
        self.status = 200
        self.raw: dict | None = None
        self.net_error = False
        self.cap = page_size_cap                          # 서비스가 쪽 크기를 줄여 주는 경우

    def __call__(self, method, url, headers, timeout, body=None):
        assert method == "GET" and body is None and url.startswith(AT_HOST + AT_ACTIVITIES), (method, url)
        rest = url[len(AT_HOST):]
        if headers["x-ncp-apigw-signature-v2"] != _ref_sign("GET", rest, headers["x-ncp-apigw-timestamp"]) or headers["x-ncp-iam-access-key"] != AK:
            return 401, {"error": {"errorCode": "200"}}
        q = dict(urllib.parse.parse_qsl(rest.partition("?")[2]))
        self.requests.append(q)
        if self.net_error:
            raise NetError("Timeout")
        if self.status != 200:
            return self.status, {}
        if self.raw is not None:
            return 200, self.raw
        rows = [r for r in self.rows if self.ignore_filter or r.get("resourceId") == q.get("resourceId")]
        size = min(int(q["pageSize"]), self.cap or 10**9)
        page = int(q["pageNo"])
        return 200, {"pageNo": page, "pageSize": size, "totalElements": len(rows), "totalPages": max(1, -(-len(rows) // size)),
                     "activities": rows[page * size:(page + 1) * size]}


def ev(rid, when, name="Access Server Connect Console", source="CONSOLE", user="CUSTOMER", result="SUCCESS", **extra):
    return {"historyId": "h", "nrn": "n", "eventDateTime": when.astimezone(timezone(timedelta(hours=9))).isoformat(timespec="milliseconds"),
            "productName": "VPCServer", "resourceType": "Server", "resourceId": str(rid), "resourceName": "x", "actionDisplayName": name,
            "actionResultType": result, "sourceType": source, "actionUserType": user, **extra}


def tracer(fake):
    return NcpActivityTracer(config_from_env(ENV), transport=fake, clock=lambda: CLOCK)


def cloud_with(at=None, fake=None, **kw):
    fake = fake or FakeNcp()
    tm = Time()
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, sleep=tm.sleep, monotonic=tm.now,
                 activity_source=tracer(at) if at is not None else None, **kw)
    return c, fake, tm


# ================================ ① 접속 신호 ================================================================
def test_a_console_event_after_the_approval_is_access_and_the_request_is_exact():
    at = PagedAT([ev(1, SINCE + timedelta(minutes=5))])
    c, _, _ = cloud_with(at)
    got = c.access_events("1", SINCE)
    assert [(e.name, e.resource_id) for e in got] == [("Access Server Connect Console", "1")]
    q = at.requests[0]
    assert q["resourceId"] == "1" and q["regionCode"] == "KR" and q["pageNo"] == "0" and q["pageSize"] == "1000"
    assert datetime.fromisoformat(q["fromDateTime"]) == SINCE.replace(microsecond=0)                 # 승인 시각부터(초 단위)
    assert datetime.fromisoformat(q["toDateTime"]) >= T0                                           # 지금까지


def test_events_come_back_oldest_first_whatever_order_the_service_used():
    at = PagedAT([ev(1, SINCE + timedelta(minutes=9), name="B"), ev(1, SINCE + timedelta(minutes=2), name="A"), ev(1, SINCE + timedelta(minutes=5), name="C")])
    c, _, _ = cloud_with(at)
    assert [e.name for e in c.access_events("1", SINCE)] == ["A", "C", "B"]


def test_nothing_after_the_approval_is_no_access():
    c, _, _ = cloud_with(PagedAT([ev(1, SINCE - timedelta(minutes=5))]))                          # 승인 전의 접속은 이 질문의 답이 아니다
    assert c.access_events("1", SINCE) == []
    c2, _, _ = cloud_with(PagedAT([]))
    assert c2.access_events("1", SINCE) == []


def test_system_events_are_not_access_but_any_other_source_is_even_if_its_name_is_unknown():
    at = PagedAT([ev(1, SINCE + timedelta(minutes=1), name="Attach Network Interface (Complete)", source="SYSTEM", user="SYSTEM")])
    c, _, _ = cloud_with(at)
    assert c.access_events("1", SINCE) == []
    for name, source in (("Some Future Action Name", "CONSOLE"), ("Another One", "API"), ("Start Server Instance", "CONSOLE")):
        c2, _, _ = cloud_with(PagedAT([ev(1, SINCE + timedelta(minutes=1), name=name, source=source)]))
        assert len(c2.access_events("1", SINCE)) == 1, (name, source)                           # 이름을 몰라도 사람·도구가 낸 이벤트는 활동이다


@pytest.mark.parametrize("bad", [None, 5, "", "system"])
def test_an_event_whose_source_cannot_be_classified_counts_as_access(bad):
    row = ev(1, SINCE + timedelta(minutes=1))
    row["sourceType"] = bad                                                                       # SYSTEM이라고 읽을 수 없으면 활동으로 센다(닫힌 쪽)
    c, _, _ = cloud_with(PagedAT([row]))
    assert len(c.access_events("1", SINCE)) == 1


def test_a_missing_source_field_counts_as_access():
    row = ev(1, SINCE + timedelta(minutes=1))
    del row["sourceType"]
    c, _, _ = cloud_with(PagedAT([row]))
    assert len(c.access_events("1", SINCE)) == 1


def test_a_filter_the_service_ignores_never_turns_another_servers_events_into_an_answer():
    at = PagedAT([ev(2, SINCE + timedelta(minutes=1))])
    at.ignore_filter = True
    c, _, _ = cloud_with(at)
    with pytest.raises(CloudUnavailable, match="filter_ignored"):                                 # 남의 이벤트로 「접속 있음」이라 해도, 「없음」이라 해도 믿을 수 없다
        c.access_events("1", SINCE)


@pytest.mark.parametrize("bad_time", [None, 5, "", "yesterday", "2026-12-22T10:00:00"])          # 마지막은 오프셋이 없는 시각(비교할 수 없다)
def test_an_unreadable_event_time_is_an_error_not_a_miss(bad_time):
    row = ev(1, SINCE + timedelta(minutes=1))
    row["eventDateTime"] = bad_time
    c, _, _ = cloud_with(PagedAT([row]))
    with pytest.raises(CloudUnavailable, match="bad_response"):
        c.access_events("1", SINCE)


@pytest.mark.parametrize("raw", [{}, {"activities": "x"}, {"activities": [1]}, {"unexpected": []}, {"activities": [], "totalElements": "3"},
                                 {"activities": [], "totalElements": False}])                        # 건수가 숫자가 아니다(`False`는 0과 같아 보이지만 숫자가 아니다)
def test_an_unreadable_response_is_an_error_not_no_access(raw):
    at = PagedAT()
    at.raw = raw
    c, _, _ = cloud_with(at)
    with pytest.raises(CloudUnavailable):
        c.access_events("1", SINCE)


def test_pages_are_followed_and_a_list_that_cannot_be_read_to_the_end_is_an_error(monkeypatch):
    monkeypatch.setattr(ncp_cloud, "MAX_PAGES", 3)
    rows = [ev(1, SINCE + timedelta(seconds=i + 1), source="SYSTEM") for i in range(5)] + [ev(1, SINCE + timedelta(minutes=9))]
    at = PagedAT(rows, page_size_cap=2)                                                           # 쪽마다 2건 — 사람의 이벤트는 마지막 쪽에 있다
    c, _, _ = cloud_with(at)
    assert len(c.access_events("1", SINCE)) == 1 and [r["pageNo"] for r in at.requests] == ["0", "1", "2"]
    at2 = PagedAT(rows, page_size_cap=1)                                                          # 쪽이 너무 많다 — 끝까지 못 읽은 이력은 「없음」이 아니다
    c2, _, _ = cloud_with(at2)
    with pytest.raises(CloudUnavailable, match="history_truncated"):
        c2.access_events("1", SINCE)
    at3 = PagedAT(rows)
    c3, _, _ = cloud_with(at3)
    at3.raw = {"pageNo": 0, "pageSize": 1000, "totalElements": 7, "totalPages": 1, "activities": rows}       # 건수와 받은 수가 다르다
    with pytest.raises(CloudUnavailable, match="history_truncated"):
        c3.access_events("1", SINCE)


def test_a_history_older_than_the_retention_window_cannot_prove_no_access():
    c, _, _ = cloud_with(PagedAT([]))
    with pytest.raises(CloudUnavailable, match="history_window"):
        c.access_events("1", T0 - timedelta(days=89, hours=1))                                    # 보관 90일 — 앞쪽이 잘려 있으면 「없음」이라 못 한다
    assert c.access_events("1", T0 - timedelta(days=60)) == []


def test_a_naive_since_and_a_bad_id_are_errors():
    c, _, _ = cloud_with(PagedAT([]))
    with pytest.raises(CloudUnavailable):
        c.access_events("1", datetime(2026, 12, 22, 10, 0))
    for bad in ("", "1&x=2", "abc", None):
        with pytest.raises(CloudUnavailable, match="bad_id"):
            c.access_events(bad, SINCE)                                                           # 쿼리를 바꿀 수 있는 ID는 보내지 않는다


def test_without_a_tracer_the_answer_is_an_error_and_nothing_is_sent():
    c, fake, _ = cloud_with(None)
    with pytest.raises(CloudUnavailable, match="activity_source_missing"):
        c.access_events("1", SINCE)
    assert not fake.mutations


@pytest.mark.parametrize("status, exc", [(401, AccessDenied), (403, AccessDenied), (500, CloudUnavailable), (404, CloudUnavailable)])
def test_http_failures_are_ports_errors_not_no_access(status, exc):
    at = PagedAT()
    at.status = status
    c, _, _ = cloud_with(at)
    with pytest.raises(exc):
        c.access_events("1", SINCE)


def test_a_lost_response_is_a_timeout_error():
    at = PagedAT()
    at.net_error = True
    c, _, _ = cloud_with(at)
    with pytest.raises(CloudTimeout):
        c.access_events("1", SINCE)


# ---- 고치지 않은 게이트 위에서 -------------------------------------------------------------------------------
BOOT = "2026-12-20T09:30:15+0900"
BOOT_UTC = datetime(2026, 12, 20, 0, 30, 15, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)
ISSUED = NOW - timedelta(minutes=5)


def _gate_world(at, tags=None):
    fake = FakeNcp()
    fake.servers["1"] = server(1, uptime=BOOT)
    fake.storages["6"] = storage(6, name="sg-boot")
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, activity_source=tracer(at) if at is not None else None,
                 tag_source=lambda kind, no: tags if tags is not None else {"env": "test"})
    return c, fake


def _gate(c, rid="1"):
    appr = _approval(rid)
    from dataclasses import replace
    appr = replace(appr, target_started_at=BOOT_UTC)
    return evaluate_delete(cloud=c, verifier=BackupVerifier(c, lambda: NOW), ledger=Ledger(), approval=appr, resource_id=rid, action="delete",
                           now=NOW, policy_version="v03", approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24), profile=NCP)


def test_the_gate_passes_the_access_check_when_nothing_happened_and_stops_at_the_next_one():
    c, fake = _gate_world(PagedAT([ev(1, ISSUED - timedelta(hours=1))]))                          # 승인 전 접속만 있다
    d = _gate(c)
    assert d.code != "activity_unknown" and d.code != "activity_after_approval", d                 # 접속 검사는 지났다 — 다음 검사(백업)에서 선다
    assert (d.verdict, d.code) in {(Verdict.DENY, "no_backup"), (Verdict.HOLD, "restore_pending")}, d
    assert not fake.mutations


def test_the_gate_denies_when_a_person_touched_the_server_after_the_approval():
    c, _ = _gate_world(PagedAT([ev(1, ISSUED + timedelta(minutes=1))]))
    d = _gate(c)
    assert (d.verdict, d.code) == (Verdict.DENY, "activity_after_approval")


def test_the_gate_holds_when_the_activity_history_cannot_be_read():
    at = PagedAT()
    at.status = 500
    c, _ = _gate_world(at)
    assert (_gate(c).verdict, _gate(c).code) == (Verdict.HOLD, "activity_unknown")
    c2, _ = _gate_world(None)                                                                      # 이력 읽기 도구가 없는 구성도 보류
    assert (_gate(c2).verdict, _gate(c2).code) == (Verdict.HOLD, "activity_unknown")


# ================================ ② 태그 쓰기 =================================================================
class WritableRM(FakeRM):
    """`FakeRM`(읽기)에 `POST /api/v1/resource-tags`(부착)를 더한 것. 서명은 경로만(본문은 서명하지 않는다 — 읽기와 같은 해석)."""

    def __init__(self, items=None):
        super().__init__(items)
        self.attaches: list[dict] = []
        self.attach_status = 200
        self.attach_body: dict | None = None
        self.attach_net_error = False
        self.visible = True                                   # 부착이 바로 읽기에 보이는가(False면 색인이 늦다)
        self.stored_value: str | None = None                  # 서비스가 받은 값과 다르게 저장한다(있으면 그 값으로)
        self.success_value: object = True                     # 부착 응답의 `success` 값(문서 예시는 문자열 "true")
        self.break_reads_after_attach: int | bool = False     # 부착 뒤에는 읽기가 이 상태 코드로 실패한다(True는 500)

    def __call__(self, method, url, headers, timeout, body=None):
        if url.endswith(RM_TAGS):
            assert method == "POST" and body is not None
            if headers["x-ncp-apigw-signature-v2"] != _ref_sign("POST", RM_TAGS, headers["x-ncp-apigw-timestamp"]) or headers["x-ncp-iam-access-key"] != AK \
                    or headers["Content-Type"] != "application/json":
                return 401, {"error": {"errorCode": "200"}}
            req = json.loads(body)
            self.attaches.append(req)
            nrns = req.get("nrnList")
            if not isinstance(nrns, list) or not nrns or any(not isinstance(n, str) for n in nrns):   # 문서 curl 예시는 문자열 배열이다 — 필드 표처럼 객체로 보내면 서비스가 못 읽는다
                return 400, {"error": {"errorCode": "400", "message": " 'nrnList' cannot be empty."}}
            if self.attach_net_error:
                raise NetError("Timeout")
            if self.attach_status != 200:
                return self.attach_status, {"responseError": {"returnCode": "1101999", "returnMessage": "no"}}
            if self.attach_body is not None:
                return 200, self.attach_body
            if self.visible:
                for entry in req["nrnList"]:
                    for item in self.items:
                        if item["nrn"] == entry:
                            value = self.stored_value if self.stored_value is not None else req["tagValue"]
                            item["tag"] = [t for t in item["tag"] if t["tagKey"].lower() != req["tagKey"].lower()] + [{"tagKey": req["tagKey"], "tagValue": value}]
            return 200, {"success": self.success_value}
        if self.break_reads_after_attach and self.attaches:
            return (500 if self.break_reads_after_attach is True else self.break_reads_after_attach), {}
        return super().__call__(method, url, headers, timeout, body)


def tag_cloud(items=None, fake=None, **kw):
    fake = fake or FakeNcp()
    fake.servers.setdefault("1", server(1))
    fake.storages.setdefault("6", storage(6, name="sg-disk"))
    wrm = WritableRM(items if items is not None else [rm_item(1, {}), rm_item(6, {}, product="VPCServer", rtype="Storage")])
    reader = SimulatedTags(config_from_env(ENV), transport=wrm, clock=lambda: CLOCK)
    tm = Time()
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, sleep=tm.sleep, monotonic=tm.now, tag_source=reader, tag_writer=reader, **kw)
    return c, fake, wrm, tm


def test_a_new_tag_is_attached_with_an_exact_signed_post_and_verified_by_reading_it_back():
    c, fake, wrm, _ = tag_cloud()
    c.set_tag("1", "env", "test")
    assert wrm.attaches == [{"nrnList": ["nrn:PUB:VPC::acct:Server/1"], "tagKey": "env", "tagValue": "test"}]
    assert c.get("1").tags == {"env": "test"}
    assert not fake.mutations                                                   # 서버 쪽 바꾸는 호출은 하나도 없다


def test_a_volume_can_be_tagged_too():
    c, _, wrm, _ = tag_cloud()
    c.set_tag("6", "env", "test")
    assert wrm.attaches[0]["nrnList"] == ["nrn:PUB:VPC::acct:Storage/6"] and c.get("6").tags == {"env": "test"}


def test_the_same_tag_again_sends_nothing():
    c, _, wrm, _ = tag_cloud([rm_item(1, {"env": "test"})])
    c.set_tag("1", "env", "test")
    assert wrm.attaches == []


@pytest.mark.parametrize("existing_key", ["env", "ENV", "Env"])
def test_an_existing_key_is_never_overwritten_with_a_different_value(existing_key):
    c, _, wrm, _ = tag_cloud([rm_item(1, {existing_key: "prod"})])
    with pytest.raises(NotSent, match="tag_conflict"):                           # 범위 키를 옮기면 정리 범위가 넓어진다 — NCP는 키 대소문자를 구분하지 않는다
        c.set_tag("1", "env", "test")
    assert wrm.attaches == []


def test_a_value_of_true_does_not_make_another_key_overwritable():
    c, _, wrm, _ = tag_cloud([rm_item(1, {"env": "prod"})])
    with pytest.raises(NotSent, match="tag_conflict"):                           # 「true」라는 값이 아니라 `keep`이라는 키만 덮어쓸 수 있다
        c.set_tag("1", "env", "true")
    assert wrm.attaches == []


def test_only_the_protective_keep_tag_may_overwrite_and_only_toward_true():
    c, _, wrm, _ = tag_cloud([rm_item(1, {"keep": "false"})])
    c.set_tag("1", "keep", "true")
    assert len(wrm.attaches) == 1 and c.get("1").tags == {"keep": "true"}
    c2, _, wrm2, _ = tag_cloud([rm_item(1, {"keep": "true"})])
    with pytest.raises(NotSent, match="tag_conflict"):                           # 보존 표시를 풀어 주는 쓰기는 하지 않는다
        c2.set_tag("1", "keep", "false")
    assert wrm2.attaches == []
    c3, _, wrm3, _ = tag_cloud([rm_item(1, {"KEEP": "false"})])                  # 보존 표시만 대소문자를 무시한다(읽기 쪽 규칙과 같다)
    c3.set_tag("1", "keep", "true")
    assert len(wrm3.attaches) == 1


def test_a_name_that_is_not_ours_is_refused_before_anything_is_sent():
    fake = FakeNcp()
    fake.servers["1"] = server(1, name="someone-elses-vm")
    c, _, wrm, _ = tag_cloud(fake=fake)
    with pytest.raises(AccessDenied, match="name_guard"):
        c.set_tag("1", "env", "test")
    assert wrm.attaches == []


@pytest.mark.parametrize("key, value", [("", "x"), ("env", ""), ("a b", "x"), ("env\n", "x"), ("k" * 129, "x"), ("env", "v" * 257), ("한글", "x"),
                                       ("env", "line\nbreak"), ("env", "tab\tchar"), ("env", "x\x00")])
def test_bad_tag_inputs_are_refused_before_anything_is_sent(key, value):
    c, _, wrm, _ = tag_cloud()
    with pytest.raises(NotSent, match="bad_tag"):
        c.set_tag("1", key, value)
    assert wrm.attaches == []


def test_the_limits_are_inclusive():
    c, _, wrm, _ = tag_cloud()
    c.set_tag("1", "k" * 128, "v" * 256)
    assert len(wrm.attaches) == 1


def test_a_resource_not_yet_listed_by_resource_manager_is_refused_not_guessed():
    c, _, wrm, _ = tag_cloud([])                                                 # 생성 직후 색인 지연 — NRN을 모르니 만들어 쓰지 않는다
    with pytest.raises(NotSent, match="not_indexed"):
        c.set_tag("1", "env", "test")
    assert wrm.attaches == []


def test_an_item_without_a_readable_nrn_is_refused():
    for bad in (None, "", 5, "not-an-nrn"):
        item = rm_item(1, {})
        item["nrn"] = bad
        c, _, wrm, _ = tag_cloud([item])
        with pytest.raises(NotSent, match="bad_nrn"):
            c.set_tag("1", "env", "test")
        assert wrm.attaches == []


def test_an_unknown_or_ambiguous_resource_is_refused_before_sending():
    c, _, wrm, _ = tag_cloud()
    for rid in ("999", "x1", ""):
        with pytest.raises(NotSent):
            c.set_tag(rid, "env", "test")
    fake = FakeNcp()
    fake.servers["7"] = server(7)
    fake.storages["7"] = storage(7, name="sg-disk")                               # 번호 공간이 종류마다 따로다 — 추측하지 않는다
    c2, _, wrm2, _ = tag_cloud(fake=fake)
    with pytest.raises(NotSent):
        c2.set_tag("7", "env", "test")
    assert wrm.attaches == [] and wrm2.attaches == []


def test_a_snapshot_cannot_be_tagged_because_its_resource_manager_names_are_unknown():
    from test_ncp_cloud import snapshot
    fake = FakeNcp()
    fake.snaps["9"] = snapshot(9, name="sg-snap")
    c, _, wrm, _ = tag_cloud(fake=fake)
    with pytest.raises(NotSent, match="unsupported_kind"):
        c.set_tag("9", "env", "test")
    assert wrm.attaches == []


def test_a_rejected_write_is_a_known_refusal_and_an_unclear_one_is_an_unknown_outcome():
    c, _, wrm, _ = tag_cloud()
    wrm.attach_status = 400
    with pytest.raises(Rejected):                                                # 읽을 수 있는 숫자 코드의 4xx — 반영되지 않았다
        c.set_tag("1", "env", "test")
    for status in (500, 502, 429):
        c2, _, wrm2, _ = tag_cloud()
        wrm2.attach_status = status
        with pytest.raises(CloudTimeout):                                        # 반영 여부 모름
            c2.set_tag("1", "env", "test")
    c3, _, wrm3, _ = tag_cloud()
    wrm3.attach_net_error = True
    with pytest.raises(CloudTimeout):
        c3.set_tag("1", "env", "test")
    for bad in ({}, {"success": False}, {"success": "false"}, {"success": "True"}, {"success": 1}, {"success": None}, {"unexpected": 1}):
        c4, _, wrm4, _ = tag_cloud()
        wrm4.attach_body = bad
        with pytest.raises(CloudTimeout, match="bad_response"):                  # 2xx인데 성공이라고 말하지 않았다 — 읽어서 확인하기 전에 성공으로 읽지 않는다
            c4.set_tag("1", "env", "test")


def test_a_write_that_never_shows_up_when_read_back_is_not_a_success():
    c, _, wrm, tm = tag_cloud()
    wrm.visible = False
    with pytest.raises(CloudTimeout, match="tag_unverified"):
        c.set_tag("1", "env", "test")
    assert len(wrm.attaches) == 1 and tm.t >= c.op_timeout                        # 시간 안에 다시 읽다가 「모름」으로 끝난다 — 다시 보내지 않는다


def test_a_value_that_reads_back_different_is_not_a_success():
    c, _, wrm, tm = tag_cloud()
    wrm.stored_value = "something-else"                                          # 키는 보이는데 값이 다르다 — 우리가 쓴 것이 아니다
    with pytest.raises(CloudTimeout, match="tag_unverified"):
        c.set_tag("1", "env", "test")
    assert len(wrm.attaches) == 1


def test_a_read_back_that_keeps_failing_is_not_a_success():
    c, _, wrm, tm = tag_cloud()
    wrm.break_reads_after_attach = True                                          # 읽지 못한 것은 확인한 것이 아니다 — 시간 안에서 다시 묻다가 「모름」으로 끝난다
    with pytest.raises(CloudTimeout, match="tag_unverified"):
        c.set_tag("1", "env", "test")
    assert len(wrm.attaches) == 1 and tm.sleeps >= 1


@pytest.mark.parametrize("status", [401, 403])
def test_a_read_back_refused_after_the_send_is_an_unknown_outcome_not_a_call_that_never_happened(status):
    c, _, wrm, _ = tag_cloud()
    wrm.break_reads_after_attach = status                                         # `AccessDenied`가 그대로 나가면 실행기는 「호출이 일어나지 않았다」로 읽는다 — 이미 보냈다
    with pytest.raises(CloudTimeout, match="tag_unreadable"):
        c.set_tag("1", "env", "test")
    assert len(wrm.attaches) == 1


def test_a_write_that_becomes_visible_later_succeeds_without_a_second_send():
    c, _, wrm, tm = tag_cloud()
    wrm.visible = False
    real = wrm.__call__
    state = {"reads": 0}

    def lagging(method, url, headers, timeout, body=None):
        if not url.endswith(RM_TAGS):
            state["reads"] += 1
            if state["reads"] >= 6:                                               # 읽기 몇 번 뒤에 보이기 시작한다(색인 지연)
                for item in wrm.items:
                    if item["resourceId"] == "1" and item["resourceType"] == "Server":
                        item["tag"] = [{"tagKey": "env", "tagValue": "test"}]
        return real(method, url, headers, timeout, body)
    reader = SimulatedTags(config_from_env(ENV), transport=lagging, clock=lambda: CLOCK)
    tm2 = Time()
    c2 = SimulatedCloud(config_from_env(ENV), transport=c._transport, clock=lambda: CLOCK, sleep=tm2.sleep, monotonic=tm2.now, tag_source=reader, tag_writer=reader)
    c2.set_tag("1", "env", "test")
    assert len(wrm.attaches) == 1 and tm2.sleeps >= 1


def test_without_a_tag_writer_tagging_is_not_supported_and_nothing_is_sent():
    fake = FakeNcp()
    fake.servers["1"] = server(1)
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK)
    with pytest.raises(NotSupported):
        c.set_tag("1", "env", "test")
    assert not fake.mutations


def test_tag_writing_never_removes_a_tag_and_never_touches_the_server_apis():
    c, fake, wrm, _ = tag_cloud([rm_item(1, {"keep": "true", "owner": "team-a"})])
    c.set_tag("1", "env", "test")
    assert c.get("1").tags == {"keep": "true", "owner": "team-a", "env": "test"}
    assert not fake.mutations and all(set(a) == {"nrnList", "tagKey", "tagValue"} for a in wrm.attaches)


def test_the_resource_tags_writer_signs_only_the_path_and_sends_the_nrn_it_was_given():
    wrm = WritableRM([rm_item(1, {})])
    reader = SimulatedTags(config_from_env(ENV), transport=wrm, clock=lambda: CLOCK)
    reader.attach("nrn:PUB:VPC::acct:Server/1", "env", "test")
    assert wrm.attaches == [{"nrnList": ["nrn:PUB:VPC::acct:Server/1"], "tagKey": "env", "tagValue": "test"}]
    assert ncp_cloud.RM_TAGS == RM_TAGS


def test_tagging_a_server_makes_the_gate_see_it_in_scope():
    fake = FakeNcp()
    fake.servers["1"] = server(1, uptime=BOOT)
    wrm = WritableRM([rm_item(1, {})])
    reader = SimulatedTags(config_from_env(ENV), transport=wrm, clock=lambda: CLOCK)
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, tag_source=reader, tag_writer=reader, activity_source=tracer(PagedAT([])))
    assert _gate(c).code == "out_of_scope"                                        # 태그가 없다 — 범위 밖
    c.set_tag("1", "env", "test")
    assert _gate(c).code != "out_of_scope"                                        # 태그를 붙이면 범위 안 — 이제 다른 검사가 판정한다


# ---- 거절 본문 진단(`last_error`) — 예외 메시지는 그대로 두고, 라이브 도구만 읽는 가린 요약 ------------------------------
def _attacher(status, body):
    tags = SimulatedTags(config_from_env(ENV), transport=lambda m, u, h, t, b=None: (status, body), clock=lambda: CLOCK)
    return tags


def test_a_refused_attach_leaves_a_masked_summary_of_the_response_body_for_the_live_tool_but_not_in_the_exception():
    body = {"error": {"errorCode": "400", "message": "Invalid nrn Server/123456789 for acct 98765432", "details": "tagKey is required"}}
    tags = _attacher(400, body)
    with pytest.raises(Rejected) as ei:
        tags.attach("nrn:PUB:VPC::acct:Server/123456789", "env", "test")
    assert str(ei.value) == "http_400:400"                                      # 예외 메시지는 코드뿐(실행기·기록에 자원 이름이 새지 않는다)
    seen = tags.last_error
    assert seen.startswith("HTTP 400")
    assert "errorCode" in seen and "tagKey is required" in seen and "Invalid nrn" in seen   # 모양과 문장은 보인다
    assert "123456789" not in seen and "98765432" not in seen                    # 긴 숫자는 가린다
    assert "123456789" not in repr(tags) and "tagKey is required" not in repr(tags)


def test_an_unreadable_success_body_is_summarized_too_and_a_good_attach_clears_it():
    tags = _attacher(200, {"unexpected": [1, 2]})
    with pytest.raises(CloudTimeout):
        tags.attach("nrn:x", "env", "test")
    assert tags.last_error.startswith("HTTP 200") and "unexpected" in tags.last_error
    tags._transport = lambda m, u, h, t, b=None: (200, {"success": True})
    tags.attach("nrn:x", "env", "test")
    assert tags.last_error == ""


def test_a_network_failure_leaves_no_body_summary():
    def boom(*a, **k):
        raise NetError("Timeout")
    tags = SimulatedTags(config_from_env(ENV), transport=boom, clock=lambda: CLOCK)
    with pytest.raises(CloudTimeout):
        tags.attach("nrn:x", "env", "test")
    assert tags.last_error == "network"


@pytest.mark.parametrize("secret", [AK, "A" * 40, "abcdEFGH1234abcdEFGH1234"])
def test_the_summary_never_carries_long_tokens_such_as_a_key_the_service_might_echo(secret):
    tags = _attacher(400, {"error": {"errorCode": "400", "message": f"bad key {secret} here"}})
    with pytest.raises(Rejected):
        tags.attach("nrn:x", "env", "test")
    assert secret not in tags.last_error and "bad key" in tags.last_error


def test_the_summary_is_bounded_and_printable_whatever_the_service_sends():
    huge = {"error": {"errorCode": "400", "message": "x" * 5000 + "\x00\x1b[31m\nline2", "list": list(range(500)),
                      "deep": {"a": {"b": {"c": {"d": {"e": "too deep"}}}}}, ("k" * 300): "long key"}}
    tags = _attacher(400, huge)
    with pytest.raises(Rejected):
        tags.attach("nrn:x", "env", "test")
    s = tags.last_error
    assert len(s) <= 800 and s.isprintable() and "\x1b" not in s and "\n" not in s
    assert "too deep" not in s                                                  # 깊이 제한


def test_a_non_dict_or_empty_body_is_summarized_as_such():
    from server_guard.port import CloudError
    for body in ({}, []):
        tags = _attacher(400, body)
        with pytest.raises(CloudError):
            tags.attach("nrn:x", "env", "test")
        assert tags.last_error.startswith("HTTP 400") and "빈 본문" in tags.last_error


def _shape_of(body):
    from server_guard.port import CloudError
    tags = _attacher(400, body)
    with pytest.raises(CloudError):
        tags.attach("nrn:x", "env", "test")
    return tags.last_error


def test_every_bound_of_the_summary_holds_on_its_own():
    words = ("word " * 100).strip()                                              # 긴 토큰이 아니라 공백 낀 긴 문장 — 값 길이 한도만 걸린다
    one = _shape_of({"error": {"errorCode": "400", "message": words}})
    assert 'message: "' + words[:160] + '"' in one and words[:161] not in one
    keys = _shape_of({f"k{i:02d}": "v" for i in range(20)})
    assert "k11" in keys and "k12" not in keys                                   # 키는 12개까지
    items = _shape_of({"list": ["a", "b", "c", "d", "e", "f"]})
    assert '"c"' in items and '"d"' not in items and "(+3건)" in items          # 목록은 3건까지, 나머지는 건수만
    wide = _shape_of({f"k{i:02d}": ("w " * 75).strip() for i in range(12)})      # 12 × 150자 — 전체 한도만 걸린다
    assert len(wide) == 800 and wide.endswith("…")
    odd = _shape_of({"bad key\n\x1b[": "v", "k" * 300: "v"})
    assert "bad?key???:" in odd and "k" * 61 not in odd and odd.isprintable()    # 키는 안전한 글자 60자까지


def test_null_and_boolean_values_are_shown_as_themselves_not_as_text():
    s = _shape_of({"a": None, "b": True, "c": 7})
    assert "a: None" in s and "b: True" in s and "c: 7" in s and 'a: "None"' not in s
    assert "<번호>" in _shape_of({"n": 1234567890}) and "1234567890" not in _shape_of({"n": 1234567890})   # 긴 숫자는 숫자여도 가린다



def test_the_documents_own_success_example_is_a_string_true_and_is_read_as_success_once_the_tag_reads_back():
    c, _, wrm, _ = tag_cloud()
    wrm.success_value = "true"                                                   # 문서 예시: "success": "true"
    c.set_tag("1", "env", "test")
    assert c.get("1").tags == {"env": "test"}


def test_a_string_true_without_the_tag_ever_reading_back_is_still_not_a_success():
    c, _, wrm, _ = tag_cloud()
    wrm.success_value = "true"
    wrm.visible = False
    with pytest.raises(CloudTimeout, match="tag_unverified"):                    # 응답 모양이 아니라 다시 읽은 값이 성공을 정한다
        c.set_tag("1", "env", "test")


def test_the_nrn_list_is_a_list_of_plain_strings_as_in_the_documents_curl_example_never_objects():
    c, _, wrm, _ = tag_cloud()
    c.set_tag("1", "env", "test")
    c.set_tag("6", "env", "test")
    assert all(isinstance(n, str) for a in wrm.attaches for n in a["nrnList"]) and len(wrm.attaches) == 2
