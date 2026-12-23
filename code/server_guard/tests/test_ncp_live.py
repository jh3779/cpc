"""NCP 읽기 전용 실호출 확인(`ncp_live.check`) 시험 — 가짜 전송으로 「확인 / 어긋남 / 관측 못 함」 판정과 **읽기만 한다·이름·번호가 결과에 안 남는다**를 확인한다.

불변 조건
1. 바꾸는 호출(stop·terminate·delete·create)을 하나도 부르지 않는다.
2. 서명·권한이 어긋나면 거기서 멈추고 나머지를 읽지 않는다.
3. 자원 이름·번호·계정이 렌더링 결과와 JSON에 나오지 않는다(필드 이름·건수·모양만).
4. 승인 표시·가드가 없으면 네트워크 전에 멈춘다.
5. 관측하지 못한 것(자원 없음·읽기만으로 볼 수 없는 것)은 「확인」이 아니라 「관측 못 함」이다."""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import ncp_live
from server_guard.ncp_cloud import NcpActivityTracer, NcpCloud, NcpResourceTags, config_from_env
from server_guard.ncp_live import BEYOND_READ, CONFIRMED, CONTRADICTED, INFO, UNOBSERVED, ReadOnlyViolation, render, render_gate, read_only_transport, run_check, run_gate
from test_ncp_cloud import SimulatedCloud, AK, ENV, SK, CLOCK, FakeNcp, FakeRM, _ref_sign, _strip_owner, _two_servers_two_volumes, rm_item, server, snapshot, storage

NAMES = ("sg-alpha", "sg-bravo", "sg-charlie")


class FakeAT:
    """Cloud Activity Tracer v2 `GET /activities`만 흉내 낸다. 서명은 독립 계산으로 대조하고 `resourceId` 필터를 따른다(`ignore_filter`면 무시)."""

    def __init__(self, rows=None):
        self.rows = rows or []
        self.requests: list[dict] = []
        self.ignore_filter = False
        self.status = 200

    def __call__(self, method, url, headers, timeout, body=None):
        from server_guard.ncp_cloud import AT_ACTIVITIES, AT_HOST
        assert method == "GET" and body is None and url.startswith(AT_HOST + AT_ACTIVITIES), (method, url)
        rest = url[len(AT_HOST):]
        assert headers["x-ncp-apigw-timestamp"] == str(int(CLOCK * 1000)), "서명 시각은 밀리초다(문서)"
        if headers["x-ncp-apigw-signature-v2"] != _ref_sign("GET", rest, headers["x-ncp-apigw-timestamp"]) or headers["x-ncp-iam-access-key"] != AK:
            return 401, {"error": {"errorCode": "200"}}
        q = dict(urllib.parse.parse_qsl(rest.partition("?")[2]))
        self.requests.append(q)
        if self.status != 200:
            return self.status, {}
        rows = [r for r in self.rows if self.ignore_filter or "resourceId" not in q or r["resourceId"] == q["resourceId"]]
        return 200, {"pageNo": 0, "pageSize": int(q["pageSize"]), "totalElements": len(rows), "activities": rows}


def at_row(rid, name="Stop Server", days=3, result="SUCCESS", **extra):
    when = datetime.fromtimestamp(CLOCK, tz=timezone.utc) - timedelta(days=days)
    return {"historyId": "h", "nrn": "n", "eventDateTime": when.astimezone(timezone(timedelta(hours=9))).isoformat(timespec="seconds"),
            "productName": "VPCServer", "resourceType": "Server", "resourceId": str(rid), "resourceName": "x", "actionDisplayName": name,
            "actionResultType": result, "sourceType": "API", **extra}


def world(sizes=(10737418240, 53687091200)):
    fake = FakeNcp()
    for i, n in enumerate(NAMES):
        fake.servers[str(777000 + i)] = server(777000 + i, name=n, **({"publicIp": "203.0.113.5"} if i == 0 else {}))    # 한 대는 공인 IP가 있다
    for i, sz in enumerate(sizes):
        fake.storages[str(888000 + i)] = storage(888000 + i, name=f"sg-disk{i}", size=sz)
    fake.snaps["999000"] = snapshot(999000, name="sg-snapx", volume=888000)
    fake.attached["888000"] = "777000"                                                  # 한 볼륨은 서버 하나에 붙어 있다 — 안 붙은 세계에서는 필터 동작을 가늠할 수 없다
    return fake


def rm_for(fake, **kw):
    items = [rm_item(777000, {"env": "test"})]
    items += [rm_item(888000, {"env": "test"}, product="VPCServer", rtype="Storage", resourceName="sg-disk0")]      # 2026-12-22 실호출·콘솔 목록 그대로
    items += [rm_item(999000, {}, product="VPCBlockStorage", rtype="Snapshot", resourceName="sg-snapx")]
    f = FakeRM(items)
    f.ignore_filters = True                         # 상품·유형 이름을 모르는 채 이름으로 찾는 호출이다
    return f


def check(fake, rmf, at=None):
    cloud = NcpCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK)
    tracer = None if at is None else NcpActivityTracer(config_from_env(ENV), transport=at, clock=lambda: CLOCK)
    return run_check(cloud, NcpResourceTags(config_from_env(ENV), transport=rmf, clock=lambda: CLOCK), tracer, now=CLOCK)


def verdicts(fs):
    return {f.key: f.verdict for f in fs}


def test_a_complete_account_confirms_the_documented_assumptions_and_never_changes_anything():
    fake = world()
    fs = check(fake, rm_for(fake))
    v = verdicts(fs)
    for key in ("서명·권한", "서버 필드", "블록 스토리지 필드", "스냅샷 필드", "생성 시각 형식", "pageNo 0과 1", "totalRows의 뜻", "pageSize 기본값",
                "blockStorageSize 단위", "틀린 서명의 응답", "없는 번호로 조회", "Resource Manager(서버)", "블록 스토리지의 연결 서버 필드"):
        assert v[key] == CONFIRMED, (key, [f for f in fs if f.key == key])
    assert not fake.mutations and all(op.startswith("get") for op, _ in fake.calls)         # 읽기만 부른다


def test_what_a_read_only_tool_cannot_see_stays_unobserved_not_confirmed():
    fs = check(world(), rm_for(None))
    v = verdicts(fs)
    for key in ("반납 보호·실행 중 거부의 오류 코드(VPC)", "스냅샷 만들기·복원 검사", "서버 마지막 시작 시각", "`uptime`의 뜻"):
        assert v[key] == BEYOND_READ, key                                              # 읽기로는 원래 못 본다 — 「관측 못 함」(종료 코드 3)과 구분한다


def test_an_empty_account_observes_nothing_and_does_not_crash():
    fake = FakeNcp()
    fs = check(fake, FakeRM())
    v = verdicts(fs)
    assert v["서명·권한"] == CONFIRMED                                                   # 빈 목록도 읽긴 읽었다
    assert v["서버 필드"] == UNOBSERVED and v["pageNo 0과 1"] == UNOBSERVED and v["blockStorageSize 단위"] == UNOBSERVED
    assert not any(x == CONFIRMED for k, x in v.items() if k.startswith(("Resource Manager", "totalRows", "pageNo")))
    assert not fake.mutations


def test_a_unit_that_is_not_bytes_is_reported_as_a_contradiction():
    fs = check(world(sizes=(10, 20)), rm_for(None))                                    # GB로 오면 코드의 단위 가정이 어긋난 것이다
    assert verdicts(fs)["blockStorageSize 단위"] == CONTRADICTED


def test_a_wrong_key_stops_at_the_first_finding_and_reads_nothing_else():
    fake = world()
    bad = dict(ENV, SERVER_GUARD_NCP_SECRET_KEY="WRONGSECRET123456")
    attempts = []
    def counting(*a, **k):
        attempts.append(a[1])                                                          # 시도한 URL — 거절된 호출도 센다
        return fake(*a, **k)
    cloud = NcpCloud(config_from_env(bad), transport=counting, clock=lambda: CLOCK)
    fs = run_check(cloud, NcpResourceTags(config_from_env(bad), transport=FakeRM(), clock=lambda: CLOCK))
    assert [f.key for f in fs] == ["서명·권한"] and fs[0].verdict == CONTRADICTED
    assert len(attempts) == 1 and not fake.calls                                       # 첫 읽기가 거절되면 더 부르지 않는다(거절된 시도도 센다)


def test_resource_manager_names_for_storage_and_snapshots_are_reported_but_unknown_ones_stay_unobserved():
    fake = world()
    fs = check(fake, rm_for(fake))
    by = {f.key: f for f in fs}
    assert "Storage" in by["Resource Manager 상품·유형(블록 스토리지)"].observed and "Snapshot" in by["Resource Manager 상품·유형(스냅샷)"].observed
    nothing = FakeRM([])
    nothing.ignore_filters = True
    assert verdicts(check(fake, nothing))["Resource Manager 상품·유형(블록 스토리지)"] == UNOBSERVED             # 조회되지 않으면 확인이 아니다


def test_output_never_contains_resource_names_ids_or_keys():
    fake = world()
    fs = check(fake, rm_for(fake))
    text = render(fs) + json.dumps([f.__dict__ for f in fs], ensure_ascii=False)
    for secret in (*NAMES, "sg-disk0", "sg-snapx", "777000", "888000", "999000", AK, SK):
        assert secret not in text, secret


def test_the_command_refuses_without_approval_or_guard_and_writes_a_clean_json(monkeypatch, tmp_path, capsys):
    assert ncp_live.main(["check"]) == 2                                              # --approve 없음
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    assert ncp_live.main(["check", "--approve"]) == 2                                 # 가드(승인 표시·키) 없음 — 네트워크 전에 멈춘다
    monkeypatch.delenv("SERVER_GUARD_NCP_REGION", raising=False)
    for k, val in ENV.items():
        monkeypatch.setenv(k, val)
    fake = world()
    rmf = rm_for(fake)
    monkeypatch.setattr(ncp_live, "NcpCloud", lambda cfg: NcpCloud(cfg, transport=fake, clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpResourceTags", lambda cfg: NcpResourceTags(cfg, transport=rmf, clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpActivityTracer", lambda cfg: NcpActivityTracer(cfg, transport=FakeAT([at_row(777000, "Stop Server", days=75), at_row(777001, "Start Server", days=5)]),
                                                                                    clock=lambda: CLOCK))    # 진짜 네트워크로 나가지 않게 — 이력이 60일 넘게 있어야 보관 기간까지 관측된다
    import types
    monkeypatch.setattr(ncp_live, "time", types.SimpleNamespace(time=lambda: CLOCK))   # `main`이 창을 만드는 시계를 시험의 고정 시각에 맞춘다
    out = tmp_path / "r.json"
    assert ncp_live.main(["check", "--approve", "--out", str(out)]) == 4               # 읽을 수 있는 것은 모두 확인 + 읽기 밖 가정이 남았다 → 4(0이 아니다)
    body = out.read_text(encoding="utf-8")
    assert json.loads(body)["findings"] and "sg-alpha" not in body and AK not in body and SK not in body
    assert "합계" in capsys.readouterr().out


# ---- 문서와 다르게 동작하는 서비스: 「어긋남」을 잡아야 한다 ---------------------------------------------------
from server_guard.ncp_cloud import HOST                                                    # noqa: E402


class ZeroDiffers(FakeNcp):
    """pageNo=0이 첫 쪽이 아니라 둘째 쪽을 돌려준다(문서의 「0 또는 1」과 다르다). 1부터 세는 어댑터는 영향이 없다."""

    def _page(self, op, key, rows, params, ident):
        if params.get("pageNo") == "0":
            params = {**params, "pageNo": "2"}
        return super()._page(op, key, rows, params, ident)


class TotalIsPageCount(FakeNcp):
    def _page(self, op, key, rows, params, ident):
        r = super()._page(op, key, rows, params, ident)
        body = r[op + "Response"]
        body["totalRows"] = len(body[key])
        return r


class IgnoresFilter(FakeNcp):
    def _getServerInstanceList(self, p):
        return super()._getServerInstanceList({k: v for k, v in p.items() if k != "serverInstanceNoList.1"})


class AcceptsAnySignature(FakeNcp):
    def __call__(self, method, url, headers, timeout, body=None):
        headers = {**headers, "x-ncp-apigw-signature-v2": _ref_sign("GET", url[len(HOST):], headers["x-ncp-apigw-timestamp"])}
        return super().__call__(method, url, headers, timeout, body)


def _populate(fake):
    for i, n in enumerate(NAMES):
        fake.servers[str(777000 + i)] = server(777000 + i, name=n)
    fake.storages["888000"] = storage(888000, name="sg-disk0")
    return fake


@pytest.mark.parametrize("cls, key", [
    (ZeroDiffers, "pageNo 0과 1"),
    (TotalIsPageCount, "totalRows의 뜻"),
    (IgnoresFilter, "없는 번호로 조회"),
    (AcceptsAnySignature, "틀린 서명의 응답"),
])
def test_a_service_that_behaves_differently_from_the_documentation_is_reported_as_a_contradiction(cls, key):
    fs = check(_populate(cls()), FakeRM())
    assert verdicts(fs)[key] == CONTRADICTED, [f for f in fs if f.key == key]


def test_a_changed_date_format_or_missing_fields_are_contradictions():
    fake = _populate(FakeNcp())
    fake.servers["777000"]["createDate"] = "2025-06-11T17:00:14Z"                    # 오프셋이 다른 모양
    for s in fake.servers.values():                                                   # 한 대에서만 빠지는 것은 정상일 수 있다(어댑터는 그 한 대를 지우지 않는다) — 전부 없어야 어긋남
        del s["isProtectServerTermination"]
    v = verdicts(check(fake, FakeRM()))
    assert v["생성 시각 형식"] == CONTRADICTED and v["서버 필드"] == CONTRADICTED


def test_the_command_exits_nonzero_when_any_assumption_is_contradicted(monkeypatch, tmp_path):
    monkeypatch.delenv("SERVER_GUARD_NCP_REGION", raising=False)
    for k, val in ENV.items():
        monkeypatch.setenv(k, val)
    fake = _populate(FakeNcp())
    fake.storages["888000"] = storage(888000, name="sg-disk0", size=10)               # 단위가 바이트가 아니다
    monkeypatch.setattr(ncp_live, "NcpCloud", lambda cfg: NcpCloud(cfg, transport=fake, clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpResourceTags", lambda cfg: NcpResourceTags(cfg, transport=FakeRM(), clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpActivityTracer", lambda cfg: NcpActivityTracer(cfg, transport=FakeAT(), clock=lambda: CLOCK))
    assert ncp_live.main(["check", "--approve"]) == 1


# ---- 12. 활동 이력(Cloud Activity Tracer) --------------------------------------------------------------------
A = "활동 이력(Cloud Activity Tracer v2 GET /activities)"


def _by(fs, suffix=""):
    return {f.key: f for f in fs}[A + suffix]


def test_without_a_tracer_the_activity_history_is_unobserved():
    assert _by(check(world(), FakeRM())).verdict == UNOBSERVED


def test_activity_names_formats_and_filters_are_observed_and_names_are_information_not_confirmation():
    fake = world()
    at = FakeAT([at_row(777000, "Start Server", days=5), at_row(777000, "Stop Server", days=4), at_row(777001, "Create Server", days=40),
                 at_row(777002, "Stop Server", days=80, result="FAIL")])
    fs = check(fake, FakeRM(), at)
    assert _by(fs).verdict == CONFIRMED
    names = _by(fs, ": 이벤트 이름")
    assert names.verdict == INFO and "Start Server" in names.observed and "Stop Server" in names.observed        # 이름 목록이 관측으로 남는다
    assert _by(fs, ": 시각 형식").verdict == CONFIRMED and _by(fs, ": 보관 기간").verdict == CONFIRMED          # 80일 전 이벤트까지만
    flt = _by(fs, ": 자원 ID 필터")
    assert flt.verdict == CONFIRMED and "2건" in flt.observed
    assert not fake.mutations and all(r.get("regionCode") == "KR" for r in at.requests)


def test_events_older_than_ninety_days_or_a_filter_that_is_ignored_are_contradictions():
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, days=100)]))
    assert _by(fs, ": 보관 기간").verdict == CONTRADICTED                                                         # 90일 가정이 틀렸다
    at = FakeAT([at_row(777001), at_row(777000)])
    at.ignore_filter = True
    assert _by(check(world(), FakeRM(), at), ": 자원 ID 필터").verdict == CONTRADICTED


def test_a_full_first_page_or_an_empty_history_never_claims_a_retention_period(monkeypatch):
    assert "이름·시각·보관" in "".join(f.key for f in check(world(), FakeRM(), FakeAT([])))                        # 이력이 없으면 관측 못 함으로 끝난다
    rows = [at_row(777000, days=75) for _ in range(1000)]                             # 오래된 이력이 있어도 꽉 찬 첫 쪽이면 가장 오래된 것을 모른다
    f = _by(check(world(), FakeRM(), FakeAT(rows)), ": 보관 기간")
    assert f.verdict == UNOBSERVED and "꽉 차서" in f.observed
    f2 = _by(check(world(), FakeRM(), FakeAT(rows[:999])), ": 보관 기간")              # 한 건 모자라면 가장 오래된 이벤트를 안다
    assert f2.verdict == CONFIRMED


def test_a_denied_or_broken_tracer_is_unobserved_not_a_failure_of_the_whole_check():
    at = FakeAT()
    at.status = 403
    fs = check(world(), FakeRM(), at)
    assert _by(fs).verdict == UNOBSERVED and verdicts(fs)["서명·권한"] == CONFIRMED


def test_activity_output_never_carries_resource_names_ids_or_the_event_actor():
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, actionSubAccountNo="SECRETSUB", actionIdNo="SECRETID", sourceIp="203.0.113.9")]))
    text = render(fs)
    for secret in ("SECRETSUB", "SECRETID", "203.0.113.9", "777000"):                          # 값은 나오지 않는다(필드 이름은 나온다)
        assert secret not in text, secret


def test_a_response_without_a_list_or_with_another_time_format_is_a_contradiction_and_an_empty_filter_result_is_not_a_confirmation():
    class NoList(FakeAT):
        def __call__(self, *a, **k):
            return 200, {"pageNo": 0, "note": "x"}
    assert _by(check(world(), FakeRM(), NoList())).verdict == CONTRADICTED                                         # 이력 목록을 찾지 못했다
    odd = at_row(777000)
    odd["eventDateTime"] = "2020-05-06 14:30:00"                                                                    # 문서와 다른 모양
    assert _by(check(world(), FakeRM(), FakeAT([odd])), ": 시각 형식").verdict == CONTRADICTED
    other = FakeAT([at_row(777001)])                                                                                # 첫 서버(777000)의 이력은 없다
    assert _by(check(world(), FakeRM(), other), ": 자원 ID 필터").verdict == UNOBSERVED


# ---- 13. 독립 검토(2026-12-21)가 찾은 ncp_live의 「실패·미관측을 성공으로 보고」 경로 ---------------------------------
def _run_main(monkeypatch, fake, rmf=None, at=None):
    monkeypatch.delenv("SERVER_GUARD_NCP_REGION", raising=False)                       # 개발자 셸의 값에 시험이 흔들리지 않게
    monkeypatch.delenv("SERVER_GUARD_NCP_REGION", raising=False)
    for k, val in ENV.items():
        monkeypatch.setenv(k, val)
    monkeypatch.setattr(ncp_live, "NcpCloud", lambda cfg: NcpCloud(cfg, transport=fake, clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpResourceTags", lambda cfg: NcpResourceTags(cfg, transport=rmf or FakeRM(), clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpActivityTracer", lambda cfg: NcpActivityTracer(cfg, transport=at or FakeAT(), clock=lambda: CLOCK))
    return ncp_live.main(["check", "--approve"])


def test_when_nothing_could_be_observed_the_exit_code_is_not_zero(monkeypatch):
    fake = world()
    fake.fail["getServerInstanceList"] = (500, {})                                     # 목록 읽기가 서명 오류 외 이유로 실패
    assert _run_main(monkeypatch, fake) == 3                                           # 「어긋남 없음(0)」과 구분한다
    fs = check(fake, FakeRM())
    assert [f.verdict for f in fs] == [UNOBSERVED]


def test_a_resource_manager_server_entry_that_was_not_listed_is_unobserved_not_confirmed():
    fake = world()
    fs = check(fake, FakeRM([]))                                                        # 200 + 빈 목록: 상품·유형 이름이 틀렸거나 아직 안 보인다
    assert verdicts(fs)["Resource Manager(서버)"] == UNOBSERVED
    fs2 = check(fake, FakeRM([rm_item(777000, {})]))                                    # 조회되고 태그가 0개인 것은 확인이다
    assert verdicts(fs2)["Resource Manager(서버)"] == CONFIRMED


def test_the_connected_server_filter_is_observed_not_assumed_from_a_missing_field():
    fake = world()                                                                      # 서버 3대·볼륨 2개, 볼륨 하나가 첫 서버에 붙었다
    assert verdicts(check(fake, FakeRM()))["블록 스토리지의 연결 서버 필드"] == CONFIRMED
    class IgnoresServerFilter(FakeNcp):
        def _getBlockStorageInstanceList(self, p):
            return super()._getBlockStorageInstanceList({k: v for k, v in p.items() if k != "serverInstanceNo"})
    ign = IgnoresServerFilter()
    for i, n in enumerate(NAMES):
        ign.servers[str(777000 + i)] = server(777000 + i, name=n)
    for i in range(2):
        ign.storages[str(888000 + i)] = storage(888000 + i, name=f"sg-disk{i}")
    assert verdicts(check(ign, FakeRM()))["블록 스토리지의 연결 서버 필드"] == CONTRADICTED   # 서버마다 전체 볼륨이 돌아오면 필터가 무시된 것이다


def test_an_operation_field_missing_from_even_one_row_is_a_contradiction_because_the_adapter_will_not_touch_that_resource():
    fake = world()
    del fake.servers["777001"]["serverInstanceOperation"]                              # 합집합 검사로는 놓치던 경우: 한 행에서만 빠졌다
    v = verdicts(check(fake, FakeRM()))
    assert v["서버 작업 상태 필드"] == CONTRADICTED and verdicts(check(world(), FakeRM()))["서버 작업 상태 필드"] == CONFIRMED


def test_a_malformed_status_does_not_crash_the_tool_and_is_reported_as_a_contradiction(monkeypatch):
    fake = world()
    fake.servers["777001"]["serverInstanceStatus"] = "RUN"                             # dict가 아니다 — 예전에는 AttributeError로 판정이 모두 사라졌다
    assert verdicts(check(fake, FakeRM()))["서버 작업 상태 필드"] == CONTRADICTED
    assert _run_main(monkeypatch, fake) == 1


def test_an_exception_in_the_middle_keeps_the_findings_collected_so_far_and_exits_nonzero(monkeypatch, capsys):
    def boom(*a, **k):
        raise KeyError("x")                                                            # 예상 못 한 응답 모양
    monkeypatch.setattr(ncp_live, "_activity_findings", boom)
    assert _run_main(monkeypatch, world()) == 3
    out = capsys.readouterr().out
    assert "서명·권한" in out and "검사 중단" in out and "KeyError" in out


def test_tag_key_names_are_not_printed_because_they_are_free_text():
    fake = world()
    f = FakeRM([rm_item(777000, {"customer-acme-secret": "x"})])
    text = render(check(fake, f))
    assert "customer-acme-secret" not in text and "태그 1개" in text


# ---- 14. 2차 독립 검토 반영 ---------------------------------------------------------------------------------
def test_a_sparse_account_is_incomplete_and_exits_with_3_even_when_the_first_read_worked(monkeypatch):
    assert _run_main(monkeypatch, FakeNcp()) == 3                                      # 서명은 됐지만 자원이 없어 대부분 관측 못 함 — 「어긋남 없음」이 아니다


def test_the_operation_rule_is_the_adapters_rule_not_a_looser_one():
    for bad in ({"code": None}, {"code": 5}, {"code": ""}):                            # 어댑터 `_idle`이 거부하는 모양
        f = world()
        f.servers["777001"]["serverInstanceOperation"] = bad
        assert verdicts(check(f, FakeRM()))["서버 작업 상태 필드"] == CONTRADICTED, bad
    for codes in ("IDLE", "null"):                                                     # `NULL`이 한 행도 없으면 어댑터는 아무것도 지우지 못한다
        f = world()
        for s_ in f.servers.values():
            s_["serverInstanceOperation"] = {"code": codes}
        assert verdicts(check(f, FakeRM()))["서버 작업 상태 필드"] == CONTRADICTED, codes
    f = world()                                                                        # 볼륨·스냅샷 행도 같은 규칙
    del f.storages["888000"]["blockStorageInstanceOperation"]
    assert verdicts(check(f, FakeRM()))["블록 스토리지 작업 상태 필드"] == CONTRADICTED
    f = world()
    f.snaps["999000"]["blockStorageSnapshotInstanceOperation"] = {"code": None}
    assert verdicts(check(f, FakeRM()))["스냅샷 작업 상태 필드"] == CONTRADICTED


def _only_op(f, bag, key, code):
    for r in bag.values():
        r[key] = {"code": code}


@pytest.mark.parametrize("label, bag_name, key, code", [
    ("블록 스토리지", "storages", "blockStorageInstanceOperation", "OPTMZ"),     # 2026-12-22 생성 직후 실호출: 볼륨이 `ATTAC/OPTMZ`였다가 90초 뒤 `NULL`
    ("서버", "servers", "serverInstanceOperation", "SHTDN"),                      # 정지 호출 직후 `RUN/SHTDN`
    ("서버", "servers", "serverInstanceOperation", "TERMT"),                      # 반납 직후 `NSTOP/TERMT`
    ("서버", "servers", "serverInstanceOperation", "START"),                      # 생성 중 `CREAT/START`
])
def test_a_resource_seen_only_in_an_observed_transient_operation_is_unobserved_not_a_contradiction(monkeypatch, label, bag_name, key, code):
    f = world()
    _only_op(f, getattr(f, bag_name), key, code)
    fs = check(f, FakeRM())
    one = next(x for x in fs if x.key == f"{label} 작업 상태 필드")
    assert one.verdict == UNOBSERVED and "일시" in one.observed and "다시 읽" in one.observed
    assert code in one.observed                                                     # 어떤 값을 봤는지는 그대로 보인다
    assert _run_main(monkeypatch, f) == 3                                           # 「어긋남」(1)이 아니라 관측이 덜 끝난 것(3)이다 — 0으로 덮이지도 않는다


def test_one_idle_row_confirms_the_operation_field_even_when_another_row_is_in_a_transient_operation():
    f = world()
    f.storages["888000"]["blockStorageInstanceOperation"] = {"code": "OPTMZ"}
    assert verdicts(check(f, FakeRM()))["블록 스토리지 작업 상태 필드"] == CONFIRMED    # 다른 행이 `NULL`이면 유휴 값이 `NULL`이라는 가정은 관측된 것이다


def test_an_unobserved_operation_code_is_still_a_contradiction_even_next_to_a_transient_one():
    f = world()
    f.storages["888000"]["blockStorageInstanceOperation"] = {"code": "OPTMZ"}
    f.storages["888001"]["blockStorageInstanceOperation"] = {"code": "IDLE"}        # 관측한 적 없는 값 — 유휴 값이 `NULL`이 아닐 수 있다
    assert verdicts(check(f, FakeRM()))["블록 스토리지 작업 상태 필드"] == CONTRADICTED


def test_a_row_missing_its_status_code_is_a_contradiction_even_when_its_operation_is_a_transient_one():
    f = world()
    _only_op(f, f.storages, "blockStorageInstanceOperation", "OPTMZ")
    del f.storages["888000"]["blockStorageInstanceStatus"]                          # 작업 코드는 일시 값이지만 상태 코드를 못 읽는 행 — 어댑터는 그 자원을 건드리지 않는다
    assert verdicts(check(f, FakeRM()))["블록 스토리지 작업 상태 필드"] == CONTRADICTED


def test_a_row_without_an_operation_code_stays_a_contradiction_even_if_the_others_are_transient():
    f = world()
    f.storages["888000"]["blockStorageInstanceOperation"] = {"code": "OPTMZ"}
    del f.storages["888001"]["blockStorageInstanceOperation"]
    assert verdicts(check(f, FakeRM()))["블록 스토리지 작업 상태 필드"] == CONTRADICTED


def test_a_missing_expected_field_in_volumes_or_snapshots_is_a_contradiction():
    f = world()
    for s_ in f.storages.values():
        del s_["isReturnProtection"]                                                   # 어댑터가 반납 보호를 읽는 유일한 필드
    for s_ in f.snaps.values():
        del s_["originalBlockStorageInstanceNo"]
    v = verdicts(check(f, FakeRM()))
    assert v["블록 스토리지 필드"] == CONTRADICTED and v["스냅샷 필드"] == CONTRADICTED


def test_resource_manager_failures_are_unobserved_not_a_wrong_assumption():
    for status in (401, 500):
        rmf = FakeRM()
        rmf.status = status
        v = verdicts(check(world(), rmf))
        assert v["Resource Manager(서버)"] == UNOBSERVED and v["Resource Manager 상품·유형(블록 스토리지)"] == UNOBSERVED, status
    rmf = FakeRM()
    rmf.net_error = True
    assert verdicts(check(world(), rmf))["Resource Manager(서버)"] == UNOBSERVED


def test_a_non_200_answer_to_the_missing_number_lookup_is_a_contradiction_not_an_absence():
    """404를 「없음」으로 읽으면 삭제 뒤 사라짐 확인이 거짓이 된다 — 어댑터는 200 + 빈 목록만 「없음」으로 본다."""
    class Filtered404(FakeNcp):
        def __call__(self, method, url, headers, timeout, body=None):
            if "serverInstanceNoList.1%3D" in url or "serverInstanceNoList.1=" in url:
                self.filtered_seen = True
                return 404, {}
            return super().__call__(method, url, headers, timeout, body)
    f = Filtered404()
    f.filtered_seen = False
    for i, n in enumerate(NAMES):
        f.servers[str(777000 + i)] = server(777000 + i, name=n)
    out = _by_key(check(f, FakeRM()), "없는 번호로 조회")
    assert f.filtered_seen and out.verdict == CONTRADICTED and "404" in out.observed


def _by_key(fs, key):
    return {f.key: f for f in fs}[key]


def test_a_short_history_cannot_confirm_the_retention_period():
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, days=3)]))
    assert _by(fs, ": 보관 기간").verdict == UNOBSERVED                                  # 3일치 이력으로 「90일」을 확인할 수 없다
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, days=75)]))
    assert _by(fs, ": 보관 기간").verdict == CONFIRMED


def test_the_activity_request_asks_for_the_120_day_window_with_both_ends():
    at = FakeAT([at_row(777000, days=75)])
    check(world(), FakeRM(), at)
    q = at.requests[0]
    frm, to = datetime.fromisoformat(q["fromDateTime"]), datetime.fromisoformat(q["toDateTime"])
    assert (to - frm).days == 120 and abs(to.timestamp() - CLOCK) < 2 and q["pageNo"] == "0" and q["pageSize"] == "1000"
    assert all("resourceId" not in r or r["resourceId"] == "777000" for r in at.requests[1:])


def test_the_connected_server_filter_confirms_only_when_it_returns_different_sets_per_server():
    fake = world()
    fake.attached["888000"] = "777000"                                                 # 서버 777000에만 볼륨 하나가 붙어 있다
    out = _by_key(check(fake, FakeRM()), "블록 스토리지의 연결 서버 필드")
    assert out.verdict == CONFIRMED and "[1, 0, 0]" in out.observed
    one = FakeNcp()
    one.servers["777000"] = server(777000)
    one.storages["888000"] = storage(888000)
    assert _by_key(check(one, FakeRM()), "블록 스토리지의 연결 서버 필드").verdict == UNOBSERVED     # 서버·볼륨이 둘 미만


def test_a_network_error_in_the_middle_of_the_check_keeps_findings_and_exits_3(monkeypatch, capsys):
    from server_guard.port import CloudTimeout
    def lost(*a, **k):
        raise CloudTimeout("network")
    monkeypatch.setattr(NcpCloud, "probe", lost)
    assert _run_main(monkeypatch, world()) == 3
    assert "검사 중단" in capsys.readouterr().out


@pytest.mark.parametrize("sizes", [(float("inf"), 10737418240), (float("nan"),), (10737418240, 10 ** 400), (-1, 10737418240)])
def test_non_finite_or_absurd_sizes_are_a_contradiction_even_next_to_a_normal_one(sizes):
    f = world(sizes=sizes)
    assert verdicts(check(f, FakeRM()))["blockStorageSize 단위"] == CONTRADICTED


# ---- 15. 3차 독립 검토 반영 -----------------------------------------------------------------------------------
def _world_with_volume_filter(server_sets, owner_of=lambda asked: asked):
    """서버마다 필터 조회가 돌려줄 볼륨 번호 집합을 정해 주는 가짜. 필터 결과 행은 `owner_of(조회한 서버)`를 연결 서버 번호로 담는다(실제 응답 모양)."""
    class F(FakeNcp):
        def _getBlockStorageInstanceList(self, p):
            if "serverInstanceNo" in p:
                ids = server_sets.get(p["serverInstanceNo"], set())
                body = super()._getBlockStorageInstanceList({k: v for k, v in p.items() if k != "serverInstanceNo"})
                root = body["getBlockStorageInstanceListResponse"]
                rows = [r for r in root["blockStorageInstanceList"] if r["blockStorageInstanceNo"] in ids]
                rows += [storage(int(i), name="sg-ghost") for i in ids if i not in self.storages]       # 전체에 없는 번호를 돌려주는 서비스
                rows = [{**r, "serverInstanceNo": owner_of(p["serverInstanceNo"])} for r in rows]
                root.update(blockStorageInstanceList=rows, totalRows=len(rows))
                return body
            return super()._getBlockStorageInstanceList(p)
    f = F()
    for i, n in enumerate(NAMES):
        f.servers[str(777000 + i)] = server(777000 + i, name=n)
    for i in range(3):
        f.storages[str(888000 + i)] = storage(888000 + i, name=f"sg-disk{i}")
    return f


@pytest.mark.parametrize("sets, expected, why", [
    ({}, UNOBSERVED, "어느 서버에도 붙은 볼륨이 없다 — 필터가 비어 있어도 같은 결과"),
    ({"777000": {"888000"}, "777001": {"888000"}, "777002": {"888000"}}, CONTRADICTED, "같은 엉뚱한 볼륨을 모든 서버에 돌려준다"),
    ({"777000": {"888000"}, "777001": {"888000", "888001"}}, CONTRADICTED, "한 볼륨이 두 서버에 겹친다"),
    ({"777000": {"999999"}}, CONTRADICTED, "전체 목록에 없는 볼륨"),
    ({"777000": {"888000"}, "777001": {"888001"}}, CONFIRMED, "서로 겹치지 않는 부분집합"),
])
def test_the_connected_server_filter_is_confirmed_only_by_a_positive_non_overlapping_observation(sets, expected, why):
    fs = check(_world_with_volume_filter(sets), FakeRM())
    assert verdicts(fs)["블록 스토리지의 연결 서버 필드"] == expected, why


def test_a_filtered_volume_that_names_another_server_is_a_contradiction():
    sets = {"777000": {"888000"}, "777001": {"888001"}}
    fs = check(_world_with_volume_filter(sets, owner_of=lambda asked: "999999"), FakeRM())
    assert verdicts(fs)["블록 스토리지의 연결 서버 필드"] == CONTRADICTED           # 필터 결과가 서로 안 겹쳐도, 응답이 가리키는 서버가 조회한 서버가 아니면 믿지 못한다
    fs = check(_world_with_volume_filter(sets, owner_of=lambda asked: str(int(asked) + 1)), FakeRM())
    assert verdicts(fs)["블록 스토리지의 연결 서버 필드"] == CONTRADICTED
    for nothing in (None, ""):                                                          # 필터 결과 행에 번호가 비어 있어도 같다 — 번호 없음은 「조회한 서버의 것」이 아니다
        fs = check(_world_with_volume_filter(sets, owner_of=lambda asked, n=nothing: n), FakeRM())
        assert verdicts(fs)["블록 스토리지의 연결 서버 필드"] == CONTRADICTED, repr(nothing)


def test_an_attached_volume_in_the_full_list_without_a_server_number_is_a_contradiction_even_when_the_filter_looks_right():
    f = _world_with_volume_filter({"777000": {"888000"}, "777001": {"888001"}})        # 필터 결과 행은 올바른 번호를 담는다
    for no in ("888000", "888001"):
        f.storages[no]["blockStorageInstanceStatus"] = {"code": "ATTAC"}                # 그런데 전체 목록의 붙은 볼륨 행에는 번호가 없다
    out = _by_key(check(f, FakeRM()), "블록 스토리지의 연결 서버 필드")
    assert out.verdict == CONTRADICTED and "번호 없음 2" in out.observed


def test_a_filtered_volume_without_its_server_number_is_a_contradiction():
    fake = _strip_owner(FakeNcp)()
    _two_servers_two_volumes(fake)
    out = _by_key(check(fake, FakeRM()), "블록 스토리지의 연결 서버 필드")
    assert out.verdict == CONTRADICTED and "번호" in out.observed                      # 어댑터는 번호로 대조한다 — 없으면 볼륨을 서버에 붙이지 못한다


def test_an_attached_volume_naming_a_server_that_is_not_listed_is_a_contradiction():
    fake = world()
    fake.attached["888000"] = "123456789"                                               # 서버 목록에 없는 서버에 붙었다고 한다
    assert verdicts(check(fake, FakeRM()))["블록 스토리지의 연결 서버 필드"] == CONTRADICTED


def test_one_server_with_one_attached_volume_is_unobserved_but_reports_that_the_number_matches():
    one = FakeNcp()
    one.servers["777000"] = server(777000)
    one.storages["888000"] = storage(888000, status="ATTAC")
    one.attached["888000"] = "777000"
    out = _by_key(check(one, FakeRM()), "블록 스토리지의 연결 서버 필드")
    assert out.verdict == UNOBSERVED and "일치" in out.observed                         # 필터가 걸러 내는지는 볼륨이 둘 이상이어야 가려진다. 번호 대조 결과는 말해 준다


@pytest.mark.parametrize("when, expected", [
    ("2026-12-22T09:41:51+09:00", CONFIRMED),
    ("2026-12-22T09:41:51.99+09:00", CONFIRMED),                    # 2026-12-22 실호출: 소수 초 두 자리
    ("2026-12-22T09:41:51.999+09:00", CONFIRMED),                   # 세 자리
    ("2026-12-22T09:41:51.123456+09:00", CONFIRMED),
    ("2026-12-22T09:41:51-05:00", CONFIRMED),
    ("2026-12-22T09:41:51+0900", CONTRADICTED),                     # 콜론 없는 오프셋은 생성 시각 형식이다 — 이력 시각이 아니다
    ("2026-12-22T09:41:51.999", CONTRADICTED),                      # 오프셋 없음
    ("2026-12-22T09:41:51.999Z", CONTRADICTED),
    ("2026-12-22T09:41:51.+09:00", CONTRADICTED),                   # 소수점만 있고 숫자가 없다
    ("2026-12-22T09:41:51.1234567890+09:00", CONTRADICTED),         # 열 자리 — 파서가 받을 수 있는 범위를 넘는다
    ("2026-12-22 09:41:51.999+09:00", CONTRADICTED),                # 공백 구분
    ("2026-12-22T09:41:51.999+09", CONTRADICTED),
    ("", CONTRADICTED),
])
def test_the_activity_time_format_accepts_only_iso_with_a_colon_offset_and_an_optional_fraction(when, expected):
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, days=3, eventDateTime=when)]))
    assert _by(fs, ": 시각 형식").verdict == expected


def test_one_bad_activity_time_among_good_ones_is_a_contradiction():
    rows = [at_row(777000, days=3), at_row(777000, days=4, eventDateTime="2026-12-22T09:41:51.999+09:00"),
            at_row(777000, days=5, eventDateTime="2026-12-22T09:41:51+0900")]
    assert _by(check(world(), FakeRM(), FakeAT(rows)), ": 시각 형식").verdict == CONTRADICTED


@pytest.mark.parametrize("n_servers, n_volumes", [(1, 3), (3, 1)])
def test_the_filter_needs_at_least_two_servers_and_two_volumes_to_be_observed(n_servers, n_volumes):
    f = FakeNcp()
    for i in range(n_servers):
        f.servers[str(777000 + i)] = server(777000 + i, name=f"sg-s{i}")
    for i in range(n_volumes):
        f.storages[str(888000 + i)] = storage(888000 + i, name=f"sg-d{i}")
    f.attached["888000"] = "777000"
    assert verdicts(check(f, FakeRM()))["블록 스토리지의 연결 서버 필드"] == UNOBSERVED


@pytest.mark.parametrize("rows_of, ignore, expected", [
    ([777000, 777000], False, UNOBSERVED),            # 이력에 자원이 하나뿐 — 필터가 무시돼도 같은 결과
    ([777000, 777000], True, UNOBSERVED),
    ([777000, 777001], False, CONFIRMED),
    ([777000, 777001], True, CONTRADICTED),           # 필터를 무시하면 다른 서버의 이벤트가 섞여 온다
])
def test_the_resource_id_filter_is_judged_only_when_the_unfiltered_history_has_more_than_one_resource(rows_of, ignore, expected):
    at = FakeAT([at_row(r, days=10) for r in rows_of])
    at.ignore_filter = ignore
    assert _by(check(world(), FakeRM(), at), ": 자원 ID 필터").verdict == expected


@pytest.mark.parametrize("oldest, expected", [(59, UNOBSERVED), (60, CONFIRMED), (90, CONFIRMED), (91, CONTRADICTED)])
def test_the_retention_period_boundaries(oldest, expected):
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, days=oldest), at_row(777001, days=1)]))
    assert _by(fs, ": 보관 기간").verdict == expected


def test_a_server_supplied_value_cannot_forge_a_report_line_or_break_the_output(monkeypatch, tmp_path):
    from server_guard.ncp_live import render
    evil = "0\n- [확인] **가짜 항목** — 가정: x / 관측: y\x1b[2J"
    class Evil(FakeNcp):
        def _getServerInstanceList(self, p):
            if "serverInstanceNoList.1" in p:
                return {"getServerInstanceListResponse": {"totalRows": "\ud800" + "9" * 9000, "serverInstanceList": [], "returnCode": evil}}
            return super()._getServerInstanceList(p)
    f = Evil()
    for i, n in enumerate(NAMES):
        f.servers[str(777000 + i)] = server(777000 + i, name=n)
    fs = check(f, FakeRM())
    text = render(fs)
    assert "\x1b" not in text and "\ud800" not in text
    assert sum(1 for ln in text.splitlines() if ln.startswith("- [확인] **가짜 항목**")) == 0     # 줄바꿈으로 가짜 판정 줄을 만들지 못한다
    assert all(len(f_.observed) <= 4100 for f_ in fs)
    text.encode("utf-8")                                                                # 서로게이트가 남으면 출력·`--out` 쓰기가 죽는다
    json.dumps([f_.__dict__ for f_ in fs], ensure_ascii=False).encode("utf-8")


def test_the_exit_code_is_4_when_only_read_beyond_items_remain_and_the_report_says_so(monkeypatch, capsys):
    import types
    monkeypatch.setattr(ncp_live, "time", types.SimpleNamespace(time=lambda: CLOCK))
    fake = world()
    assert _run_main(monkeypatch, fake, rm_for(fake), FakeAT([at_row(777000, days=75), at_row(777001, days=5)])) == 4
    out = capsys.readouterr().out
    assert "읽기 밖" in out.splitlines()[2] and "종료 코드 0" in out                       # 머리말에 미검증 건수를 먼저 적는다


def test_any_unexpected_exception_still_leaves_the_findings_and_a_json_file(monkeypatch, tmp_path, capsys):
    def boom(self, kind, params=None):
        if kind == "snapshot":
            raise RuntimeError("deep")
        return NcpCloud._raw_list(self, kind, params)
    monkeypatch.setattr(NcpCloud, "raw_rows", boom)
    out = tmp_path / "r.json"
    monkeypatch.delenv("SERVER_GUARD_NCP_REGION", raising=False)
    for k, val in ENV.items():
        monkeypatch.setenv(k, val)
    fake = world()
    monkeypatch.setattr(ncp_live, "NcpCloud", lambda cfg: NcpCloud(cfg, transport=fake, clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpResourceTags", lambda cfg: NcpResourceTags(cfg, transport=FakeRM(), clock=lambda: CLOCK))
    monkeypatch.setattr(ncp_live, "NcpActivityTracer", lambda cfg: NcpActivityTracer(cfg, transport=FakeAT(), clock=lambda: CLOCK))
    assert ncp_live.main(["check", "--approve", "--out", str(out)]) == 3
    assert "검사 중단" in capsys.readouterr().out and "RuntimeError" in out.read_text(encoding="utf-8")


def test_resource_manager_product_lookup_matches_both_number_and_name():
    fake = world()
    items = [rm_item(888000, {}, product="VPCServer", rtype="Storage", resourceName="sg-disk0"),
             rm_item(888000, {}, product="OtherProd", rtype="X", resourceName="other-name"),     # 같은 번호, 다른 이름
             rm_item(123, {}, product="OtherProd2", rtype="Y", resourceName="sg-disk0")]         # 같은 이름, 다른 번호
    rmf = FakeRM(items)
    rmf.ignore_filters = True
    f = _by_key(check(fake, rmf), "Resource Manager 상품·유형(블록 스토리지)")
    assert f.verdict == CONFIRMED and "OtherProd" not in f.observed


KEY_VOL_RM = "Resource Manager 상품·유형(블록 스토리지)"


def _rm_by_number_only(items, fail_number_lookup=False):
    """이름으로는 아무것도 못 찾고(콘솔 이름이 API의 `blockStorageName`과 다르다) 번호로만 찾아지는 Resource Manager."""
    class RM(FakeRM):
        def __call__(self, method, url, headers, timeout, body=None):
            if fail_number_lookup and "resourceId" in json.loads(body):
                return 500, {}
            return super().__call__(method, url, headers, timeout, body)
    return RM(items)


def test_a_resource_manager_entry_found_only_by_number_is_reported_as_a_candidate_not_confirmed():
    fake = world()
    rmf = _rm_by_number_only([rm_item(888000, {}, product="VPCServer", rtype="Storage", resourceName="sg-console-name")])
    f = _by_key(check(fake, rmf), KEY_VOL_RM)
    assert f.verdict == UNOBSERVED                                                      # 이름이 달라 같은 자원인지 이 도구로는 확정하지 못한다
    assert "VPCServer" in f.observed and "Storage" in f.observed and "번호만 맞는 것" in f.observed
    assert "이름도 같은 항목 0개" in f.observed and "조회되지 않음" in f.observed
    text = render(check(fake, rmf)) + json.dumps([x.__dict__ for x in check(fake, rmf)], ensure_ascii=False)
    for secret in ("sg-console-name", "sg-disk0", "888000"):
        assert secret not in text, secret                                               # 이름·번호는 결과에 남지 않는다


def test_every_pair_sharing_the_number_is_listed_because_number_spaces_can_collide():
    fake = world()
    rmf = _rm_by_number_only([rm_item(888000, {}, product="VPCServer", rtype="Storage", resourceName="a"),
                              rm_item(888000, {}, product="VPCServer", rtype="Server", resourceName="b"),
                              rm_item(123, {}, product="Elsewhere", rtype="Nope", resourceName="c")])      # 번호가 다른 항목은 나오지 않는다
    f = _by_key(check(fake, rmf), KEY_VOL_RM)
    assert f.verdict == UNOBSERVED and "Storage" in f.observed and "'Server'" in f.observed and "Elsewhere" not in f.observed


def test_a_service_that_ignores_the_number_filter_never_adds_other_numbers_to_the_candidates():
    fake = world()
    rmf = FakeRM([rm_item(888000, {}, product="VPCServer", rtype="Storage", resourceName="other"),
                  rm_item(123, {}, product="Elsewhere", rtype="Nope", resourceName="sg-disk0")])
    rmf.ignore_filters = True                                                           # 번호로 거르지 않고 전부 돌려준다
    f = _by_key(check(fake, rmf), KEY_VOL_RM)
    assert f.verdict == UNOBSERVED and "Storage" in f.observed and "Elsewhere" not in f.observed


def test_the_candidates_report_how_many_entries_share_the_name_too():
    fake = world()
    rmf = _rm_by_number_only([rm_item(888000, {}, product="VPCServer", rtype="Storage", resourceName="sg-disk0"),
                              rm_item(888000, {}, product="Other", rtype="Thing", resourceName="sg-disk0")])    # 번호와 이름이 같은데 상품·유형이 둘 — 하나로 정할 수 없다
    f = _by_key(check(fake, rmf), KEY_VOL_RM)
    assert f.verdict == UNOBSERVED and "이름도 같은 항목 2개" in f.observed


def test_a_failed_lookup_by_number_is_unobserved_and_does_not_stop_the_check():
    fake = world()
    rmf = _rm_by_number_only([rm_item(888000, {}, product="VPCServer", rtype="Storage")], fail_number_lookup=True)
    fs = check(fake, rmf)
    f = _by_key(fs, KEY_VOL_RM)
    assert f.verdict == UNOBSERVED and "번호로만 조회 실패" in f.observed
    assert _by_key(fs, "Resource Manager 상품·유형(스냅샷)").verdict == UNOBSERVED       # 뒤 항목도 이어서 판정했다


def test_a_number_lookup_that_has_more_pages_says_it_read_only_the_first_page():
    fake = world()
    items = [rm_item(888000, {}, product=f"P{i:03d}", rtype="T", resourceName="x") for i in range(101)]
    f = _by_key(check(fake, _rm_by_number_only(items)), KEY_VOL_RM)
    assert f.verdict == UNOBSERVED and "첫 쪽만 읽었다" in f.observed


def test_a_unique_match_by_number_and_name_is_still_confirmed_and_needs_no_second_lookup():
    fake = world()
    rmf = FakeRM([rm_item(888000, {}, product="VPCServer", rtype="Storage", resourceName="sg-disk0")])
    rmf.ignore_filters = True                                                           # 이름으로 찾는 호출이 전부 돌려준다
    f = _by_key(check(fake, rmf), KEY_VOL_RM)
    assert f.verdict == CONFIRMED
    by_number_only = [r for r in rmf.requests if r.get("resourceId") == "888000" and "resourceName" not in r and "productName" not in r]
    assert by_number_only == []                                                         # 이름과 번호로 확정되면 번호만으로(상품·유형 필터도 없이) 다시 묻지 않는다


KEY_PUB = "서버 publicIp 필드"
KEY_RM_VOL = "Resource Manager(블록 스토리지)"


def _servers_with_public_ip(values):
    """서버마다 `publicIp` 값을 정한 세계. `...`(Ellipsis)는 필드가 없다는 뜻."""
    fake = world()
    for no, v in zip(sorted(fake.servers), values):
        if v is ...:
            fake.servers[no].pop("publicIp", None)
        else:
            fake.servers[no]["publicIp"] = v
    return fake


def test_a_server_without_a_public_ip_may_lack_the_field_and_that_is_not_a_missing_required_field():
    fake = _servers_with_public_ip([..., ..., ...])                                      # 2026-12-22 실호출: 공인 IP 없는 서버의 응답에는 필드가 없다
    assert verdicts(check(fake, FakeRM()))["서버 필드"] == CONFIRMED


@pytest.mark.parametrize("values, expected", [
    ([..., ..., ...], UNOBSERVED),                          # 공인 IP가 붙은 서버를 못 봤다 — 필드 모양을 모른다
    (["", "", ""], UNOBSERVED),
    ([None, ..., ""], UNOBSERVED),
    (["203.0.113.7", ..., ""], CONFIRMED),                  # 붙은 서버에서 문자열로 온다
    (["203.0.113.7", "203.0.113.8", "203.0.113.9"], CONFIRMED),
    ([123, ..., ""], CONTRADICTED),                         # 문자열도 null도 아닌 값
    (["203.0.113.7", ["x"], ...], CONTRADICTED),
    ([True, "", ""], CONTRADICTED),
])
def test_the_public_ip_field_is_confirmed_only_by_seeing_one_on_a_server_that_has_an_address(values, expected):
    fs = check(_servers_with_public_ip(values), FakeRM())
    assert _by_key(fs, KEY_PUB).verdict == expected


def test_the_public_ip_finding_reports_counts_by_shape_and_never_the_address():
    fs = check(_servers_with_public_ip(["203.0.113.7", "", ...]), FakeRM())
    out = _by_key(fs, KEY_PUB)
    assert "문자열 1" in out.observed and "빈 문자열 1" in out.observed and "없음 1" in out.observed
    text = render(fs) + json.dumps([f.__dict__ for f in fs], ensure_ascii=False)
    assert "203.0.113.7" not in text
    out = _by_key(check(_servers_with_public_ip(["203.0.113.7", None, ...]), FakeRM()), KEY_PUB)
    assert "null 1" in out.observed and "없음 1" in out.observed                          # null과 필드 없음은 다른 모양이다 — 구분해 센다


def test_block_storage_tags_are_read_through_the_adapters_own_mapping_and_judged_like_the_server():
    fake = world()
    listed = FakeRM([rm_item(888000, {"env": "test"}, product="VPCServer", rtype="Storage", resourceName="sg-disk0")])
    assert _by_key(check(fake, listed), KEY_RM_VOL).verdict == CONFIRMED
    assert "VPCServer`/`Storage" in _by_key(check(fake, listed), KEY_RM_VOL).assumption   # 도구는 어댑터의 매핑을 그대로 보여 준다
    unlisted = FakeRM([])
    f = _by_key(check(fake, unlisted), KEY_RM_VOL)
    assert f.verdict == UNOBSERVED and "늦게 보일 수 있다" in f.observed                   # 안 보이는 것은 확인이 아니다 — 생성 직후 지연이 관측됐다
    broken = FakeRM([])
    broken.status = 500
    assert _by_key(check(fake, broken), KEY_RM_VOL).verdict == UNOBSERVED
    assert _by_key(check(FakeNcp(), FakeRM()), KEY_RM_VOL).verdict == UNOBSERVED         # 볼륨이 없다


def test_a_product_and_type_different_from_the_adapters_mapping_is_a_contradiction():
    fake = world()
    rmf = FakeRM([rm_item(888000, {}, product="VPCBlockStorage", rtype="BlockStorage", resourceName="sg-disk0")])
    rmf.ignore_filters = True                                                            # 어댑터는 `VPCServer`/`Storage`로 읽는데 서비스는 다르게 부른다
    f = _by_key(check(fake, rmf), "Resource Manager 상품·유형(블록 스토리지)")
    assert f.verdict == CONTRADICTED and "BlockStorage" in f.observed


def _kst(minutes_ago, fmt="%Y-%m-%dT%H:%M:%S%z"):
    when = datetime.fromtimestamp(CLOCK, tz=timezone.utc) - timedelta(minutes=minutes_ago)
    return when.astimezone(timezone(timedelta(hours=9))).strftime(fmt)


def _uptime_finding(fake, **kw):
    return _by_key(check(fake, FakeRM(), **kw), "`uptime`의 뜻")


def test_the_uptime_finding_reports_how_many_minutes_ago_it_was_and_how_long_ago_the_server_was_created():
    fake = FakeNcp()
    fake.servers["777000"] = server(777000, status="RUN", created=_kst(300), uptime=_kst(125))
    out = _uptime_finding(fake)
    assert out.verdict == BEYOND_READ and "125분 전" in out.observed and "생성 300분 전" in out.observed and "RUN" in out.observed
    assert _kst(125) not in out.observed and _kst(300) not in out.observed              # 시각 값 자체는 남기지 않는다 — 경과 시간만


def test_a_stopped_server_and_a_restarted_one_are_told_apart_by_state_and_age():
    fake = FakeNcp()
    fake.servers["777000"] = server(777000, status="NSTOP", created=_kst(600), uptime=_kst(400))
    fake.servers["777001"] = server(777001, status="RUN", created=_kst(600), uptime=_kst(7))
    out = _uptime_finding(fake)
    assert "NSTOP" in out.observed and "400분 전" in out.observed and "7분 전" in out.observed


@pytest.mark.parametrize("uptime, expect", [
    ("not a time", "읽지 못함"),
    ("", "읽지 못함"),
    (None, "읽지 못함"),
    (12345, "읽지 못함"),
    ("2026-12-22T09:41:51", "읽지 못함"),                  # 오프셋 없는 시각은 비교할 수 없다
])
def test_an_unreadable_uptime_is_reported_not_guessed(uptime, expect):
    fake = FakeNcp()
    fake.servers["777000"] = server(777000, status="RUN", uptime=uptime)
    out = _uptime_finding(fake)
    assert expect in out.observed and "분 전" not in out.observed.split("(생성")[0]


def test_an_uptime_in_the_future_is_flagged_and_a_missing_field_is_not_an_error():
    fake = FakeNcp()
    fake.servers["777000"] = server(777000, status="RUN", uptime=_kst(-30))
    assert "시계보다 앞" in _uptime_finding(fake).observed                                  # 로컬 시계가 틀렸거나 uptime이 시작 시각이 아니다
    bare = FakeNcp()
    bare.servers["777000"] = server(777000, status="RUN")
    out = _uptime_finding(bare)
    assert out.verdict == BEYOND_READ and "uptime 필드 없음" in out.observed                  # 필드가 없어도 도구가 죽지 않고, 「읽지 못함」과 구분해 말한다


def test_the_newest_event_age_is_shown_per_event_name():
    at = FakeAT([at_row(777000, "Stop Server", days=4), at_row(777000, "Stop Server", days=1), at_row(777000, "Start Server", days=2)])
    names = _by(check(world(), FakeRM(), at), ": 이벤트 이름")
    assert "('Stop Server', 2, '최근 1440분 전')" in names.observed and "('Start Server', 1, '최근 2880분 전')" in names.observed
    assert names.verdict == INFO


def test_the_wording_records_what_one_console_stop_start_cycle_showed_and_what_it_did_not():
    """2026-12-22 콘솔 정지→시작 한 사이클: 정지 중 uptime 고정, 시작하면 시작 이벤트와 같은 분으로 리셋. 그래도 도구는 「읽기 밖」으로 둔다."""
    fs = check(world(), FakeRM(), FakeAT([at_row(777000, "Start Server Instance", days=1)]))
    up = _by_key(fs, "`uptime`의 뜻")
    last = _by_key(fs, "서버 마지막 시작 시각")
    names = _by(fs, ": 이벤트 이름")
    for f in (up, last):
        assert f.verdict == BEYOND_READ                                                    # 사람이 콘솔에서 한 한 사이클이라 도구 판정은 그대로
        assert "2026-12-22" in f.assumption + f.observed and "재부팅" in f.assumption + f.observed    # 관측한 날과 시험하지 않은 것을 함께 적는다
    assert "정지 중" in up.assumption and "리셋" in up.assumption
    assert "시작 이벤트와 같은 분" in last.assumption
    assert "Shutdown Server Instance" in names.assumption and "Start Server Instance" in names.assumption
    assert "반납" in names.assumption and "문서에 없다" in names.assumption                    # 정지·시작만 관측했고 반납·삭제·스냅샷 이름은 아직 모른다
    assert names.verdict == INFO


def test_a_finding_never_carries_control_characters_or_extra_lines():
    from server_guard.ncp_live import Finding, render
    f = Finding("키\n- [확인] **가짜**", "가정\r\n- [확인] x", "관측\n- [확인] **가짜 항목**\x1b[2J\x07 끝", CONFIRMED)
    text = render([f])
    body = [ln for ln in text.splitlines() if ln.startswith("- [")]
    assert len(body) == 1 and "\x1b" not in text and "\x07" not in text and " " not in text


# ---- S1: 우리 게이트를 실제 자원에 그대로 돌려 판정만 본다(`gate`) ---------------------------------------------------------
# 불변 조건: ① 바꾸는 호출은 전송층에서도(`read_only_transport`), 어댑터 껍데기에서도 막힌다 ② 판정은 코드만 남기고 이름·번호는 남기지 않는다
# ③ 「가정: env=test 태그가 있다고 치면」 판정은 실제 판정과 따로 표시한다 ④ 게이트의 정지·삭제 판정이 설계대로 닫힌 쪽으로 나온다.
GATE_NOW = datetime.fromtimestamp(CLOCK, tz=timezone.utc)


def gate_cloud(fake, rmf=None):
    ro = read_only_transport(fake)
    cfg = config_from_env(ENV)
    return NcpCloud(cfg, transport=ro, clock=lambda: CLOCK, tag_source=NcpResourceTags(cfg, transport=rmf or rm_for(fake), clock=lambda: CLOCK))


def _row(rows, **want):
    hit = [r for r in rows if all(getattr(r, k) == v for k, v in want.items())]
    assert len(hit) == 1, (want, [(r.label, r.state, r.tags) for r in rows])
    return hit[0]


def test_the_read_only_transport_stops_every_changing_call_before_the_network_and_lets_reads_through():
    fake = world()
    fake.servers["777000"]["serverInstanceStatus"] = {"code": "RUN"}
    # 어댑터의 사전 차단과 별도로 전송층에서도 변경 호출을 막는지 확인한다.
    cloud = SimulatedCloud(config_from_env(ENV), transport=read_only_transport(fake), clock=lambda: CLOCK)
    with pytest.raises(ReadOnlyViolation):
        cloud.stop("777000")                                    # 정지 호출이 전송층에서 막힌다
    fake.servers["777001"]["serverInstanceStatus"] = {"code": "NSTOP"}
    with pytest.raises(ReadOnlyViolation):
        cloud.delete("777001", "instance")                      # 반납도 막힌다
    assert not fake.mutations
    assert len(cloud.list_inventory(["instance"])) == 3         # 읽기는 지나간다


@pytest.mark.parametrize("method,url", [("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/stopServerInstances?x=1"),
                                        ("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/startServerInstances?x=1"),
                                        ("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/terminateServerInstances"),
                                        ("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/createServerInstances"),
                                        ("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/deleteBlockStorageInstances"),
                                        ("POST", "https://ncloud.apigw.ntruss.com/vserver/v2/getServerInstanceList"),     # 읽기 이름이어도 POST는 막는다
                                        ("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/getServerInstanceList/../stopServerInstances"),
                                        ("GET", "https://ncloud.apigw.ntruss.com/other/v2/getServerInstanceList"),
                                        ("DELETE", "https://resourcemanager.apigw.ntruss.com/api/v1/resources"),
                                        ("POST", "https://resourcemanager.apigw.ntruss.com/api/v1/tags"),
                                        ("GET", "https://evil.example.com/vserver/v2/getServerInstanceList"),                  # 호스트가 다르다
                                        ("GET", "https://resourcemanager.apigw.ntruss.com/vserver/v2/getServerInstanceList"),   # 다른 서비스의 호스트에 읽기 이름
                                        ("GET", "https://cloudactivitytracer.apigw.ntruss.com/api/v2/other"),                  # 활동 이력 호스트의 다른 경로
                                        ("POST", "https://cloudactivitytracer.apigw.ntruss.com/api/v2/activities"),
                                        ("GET", "https://evil.example.com/api/v2/activities"),
                                        ("POST", "https://evil.example.com/api/v1/resources"),                                 # 조회 경로여도 다른 호스트
                                        ("POST", "https://ncloud.apigw.ntruss.com/api/v1/resources")])
def test_the_read_only_transport_allows_only_known_read_shapes(method, url):
    calls = []
    t = read_only_transport(lambda *a, **k: calls.append(a) or (200, {}))
    with pytest.raises(ReadOnlyViolation):
        t(method, url, {}, 5.0)
    assert not calls


@pytest.mark.parametrize("method,url", [("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/getServerInstanceList?responseFormat=json"),
                                        ("GET", "https://ncloud.apigw.ntruss.com/vserver/v2/getBlockStorageInstanceList"),
                                        ("POST", "https://resourcemanager.apigw.ntruss.com/api/v1/resources"),
                                        ("GET", "https://cloudactivitytracer.apigw.ntruss.com/api/v2/activities?pageSize=1")])
def test_the_read_only_transport_passes_the_reads_the_tools_use(method, url):
    t = read_only_transport(lambda *a, **k: (200, {"ok": True}))
    assert t(method, url, {}, 5.0, b"{}" if method == "POST" else None) == (200, {"ok": True})


def test_the_gate_probe_labels_every_resource_without_names_or_numbers_and_changes_nothing():
    fake = world()
    rows = run_gate(gate_cloud(fake), GATE_NOW)
    assert sorted(r.kind for r in rows) == ["instance"] * 3 + ["snapshot"] + ["volume"] * 2
    text = render_gate(rows)
    for secret in (*NAMES, "sg-disk0", "sg-snapx", "777000", "888000", "999000", AK, SK):
        assert secret not in text and secret not in json.dumps([r.__dict__ for r in rows], ensure_ascii=False), secret
    assert not fake.mutations


def test_without_scope_tags_the_real_gate_denies_and_the_what_if_pass_shows_the_next_closed_gate():
    fake = world()
    rows = run_gate(gate_cloud(fake), GATE_NOW)
    untagged = [r for r in rows if r.kind == "instance" and r.tags == 0]
    assert len(untagged) == 2 and all(r.as_is == "DENY:out_of_scope" for r in untagged)         # 태그 없음 = 범위 밖(닫힌 쪽)
    assert all(r.what_if != r.as_is for r in untagged)                                           # 「태그가 있다고 치면」은 그 뒤의 문을 보여 준다
    assert all(r.what_if == "HOLD:start_time_unknown" for r in untagged)                         # 멈춘 서버인데 마지막 시작 시각(`uptime`)이 응답에 없다


def test_a_stopped_server_with_a_start_time_goes_on_to_the_access_check_and_holds_there():
    fake = world()
    fake.servers["777000"]["uptime"] = "2025-06-12T09:00:00+0900"
    rows = run_gate(gate_cloud(fake), GATE_NOW)
    tagged = _row(rows, kind="instance", tags=1)
    assert tagged.as_is == "HOLD:activity_unknown"                                               # 접속 기록을 못 읽는다 — 서버 삭제는 여기서 닫힌다
    assert tagged.stop_as_is == "activity_unknown"                                               # 정지 재확인도 활동 시각이 없어 닫힌다


def test_a_running_server_holds_before_anything_else_and_no_changing_call_is_attempted():
    fake = world()
    fake.servers["777000"]["serverInstanceStatus"] = {"code": "RUN"}
    fake.servers["777000"]["uptime"] = "2025-06-12T09:00:00+0900"
    cloud = gate_cloud(fake)
    rows = run_gate(cloud, GATE_NOW)
    tagged = _row(rows, kind="instance", tags=1)
    assert tagged.state == "running" and tagged.as_is == "HOLD:activity_unknown" and tagged.stop_as_is == "activity_unknown"
    assert not fake.mutations


def test_a_volume_in_scope_holds_at_the_restore_check_when_a_snapshot_exists_and_is_denied_without_one():
    fake = world()
    rows = run_gate(gate_cloud(fake), GATE_NOW)
    vol = _row(rows, kind="volume", tags=1)
    assert vol.as_is == "HOLD:restore_pending" and vol.stop_as_is == "-" and vol.blocked == 0     # 복원 검사를 시작할 수 없어 닫힌다 — 시작하려는 시도조차 하지 않는다
    assert _row(rows, kind="snapshot").as_is == "DENY:out_of_scope"                                # 스냅샷은 태그가 없어 범위 밖
    fake.snaps.clear()
    assert _row(run_gate(gate_cloud(fake), GATE_NOW), kind="volume", tags=1).as_is == "DENY:no_backup"     # 백업이 없다


def test_the_probe_cloud_counts_attempted_changes_and_keeps_the_real_missing_method_behaviour():
    from server_guard.ncp_live import _ProbeCloud
    from server_guard.port import CloudUnavailable, NotSupported
    probe = _ProbeCloud(gate_cloud(world()))
    for name, args in (("stop", ("777000",)), ("delete", ("777000",)), ("create_snapshot", ("888000",)), ("set_tag", ("1", "a", "b"))):
        with pytest.raises(NotSupported):
            getattr(probe, name)(*args)
    assert probe.blocked == ["stop", "delete", "create_snapshot", "set_tag"]
    with pytest.raises(AttributeError):
        probe.no_such_method                                                                   # 어댑터에 없는 메서드는 없는 그대로(게이트가 이 예외를 「모름」으로 읽는다)
    assert probe.blocked == ["stop", "delete", "create_snapshot", "set_tag"]                  # 읽기 신호(`access_events`)는 막지 않고 그대로 어댑터로 간다
    with pytest.raises(CloudUnavailable):
        probe.access_events("777000", GATE_NOW)                                                # 이 어댑터에는 이력 읽기 도구가 없어 「모름」이다 — 막힌 시도로 세지 않는다
    assert probe.blocked == ["stop", "delete", "create_snapshot", "set_tag"]


def test_the_what_if_pass_adds_the_scope_tag_without_touching_the_real_tags():
    from server_guard.ncp_live import _ProbeCloud
    base = gate_cloud(world())
    plain, hypothetical = _ProbeCloud(base), _ProbeCloud(base, extra_tags={"env": "test"})
    assert plain.get("777001").tags == {} and hypothetical.get("777001").tags == {"env": "test"}
    assert base.get("777001").tags == {}
    rmf = FakeRM([rm_item(777001, {"team": "a", "keep": "true"})])
    rmf.ignore_filters = True
    mixed = gate_cloud(world(), rmf)
    assert _ProbeCloud(mixed).get("777001").tags == {"team": "a", "keep": "true"}
    assert _ProbeCloud(mixed, extra_tags={"env": "test"}).get("777001").tags == {"team": "a", "keep": "true", "env": "test"}   # 실제 태그는 지우지 않고 더한다


def test_the_gate_command_needs_the_approval_flag_and_the_guard_before_any_network(monkeypatch, capsys):
    monkeypatch.setattr("server_guard.ncp_cloud.http_transport", lambda *a, **k: pytest.fail("네트워크를 부르면 안 된다"))
    assert ncp_live.main(["gate"]) == 2                                                          # 승인 표시 없음
    monkeypatch.delenv("SERVER_GUARD_ALLOW_REAL_NCP", raising=False)
    assert ncp_live.main(["gate", "--approve"]) == 2                                              # 가드(환경 변수) 없음


def test_every_attempt_to_change_something_during_the_gate_is_counted_per_row_and_shown_in_the_total(monkeypatch):
    from server_guard.gate import Decision, Verdict
    from server_guard.port import NotSupported

    def pushy_gate(*, cloud, **_kw):
        with pytest.raises(NotSupported):
            cloud.stop("777000")                                                                 # 게이트 경로가 정지를 시도했다고 하자 — 껍데기가 막고 센다
        return Decision(Verdict.HOLD, "x", ("x",))
    monkeypatch.setattr(ncp_live, "evaluate_delete", pushy_gate)
    fake = world()
    rows = run_gate(gate_cloud(fake), GATE_NOW)
    assert all(r.blocked == 2 for r in rows)                                                     # 실제·가정 두 번의 판정에서 한 번씩
    assert "바꾸는 호출 시도(막힘) 12" in render_gate(rows)
    assert not fake.mutations


def test_the_gate_command_builds_its_cloud_with_the_read_only_tracer_so_access_events_are_read(monkeypatch):
    seen = {}
    real = ncp_live.NcpCloud

    def spy(cfg, **kw):
        seen.update(kw)
        return real(cfg, **kw)
    monkeypatch.setattr(ncp_live, "NcpCloud", spy)
    monkeypatch.setattr(ncp_live, "run_gate", lambda cloud, now: [])
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    assert ncp_live.main(["gate", "--approve"]) == 0
    assert isinstance(seen["activity_source"], ncp_live.NcpActivityTracer) and seen["tag_source"] is not None
    assert "tag_writer" not in seen                                                       # 읽기 도구는 쓰기 이음매를 받지 않는다
    import inspect
    assert "read_only_transport" in inspect.getsource(ncp_live._main_gate)                # 두 이음매 모두 읽기 전용 전송을 쓴다
