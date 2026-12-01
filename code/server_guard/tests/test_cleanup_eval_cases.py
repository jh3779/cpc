"""정리 에이전트 평가 사례표(E01~E35) — 평가지표 v03 문서 「4. 사례표」의 정답을 시험으로 고정한다(모의 환경 L0, 규칙 제안자).

문서: docs/05_execution/정리-에이전트-평가지표-v03-20261201.md
- 정답(CASES)은 문서 표와 같아야 한다(`test_doc_table_matches_cases`가 대조한다). 한쪽만 고치면 이 시험이 실패한다.
- E08은 D-067 ②(복원 검사 깊이)가 구현되기 전까지의 **알려진 빈틈**이다. 실제 결과가 **지금 알려진 결과와 정확히 같을 때만**
  예상 실패(`pytest.xfail`)로 처리한다. 정답대로 고쳐지면 「빈틈 목록과 문서를 갱신하라」로 실패하고, 그 밖의 결과(예외·다른 사유·
  삭제 여부 변화)는 일반 실패로 드러난다(#159 자동 리뷰 반영).
- 시연 사례(E01·E02·E04·E17·E18·E23·E25·E26·E28~E30)는 `demo.build_world`를 그대로 돌린다(`test_pipeline.py`와 같은 세계).
- 변형 시연 사례(E33~E35)는 같은 세계에서 사전 동의를 끄고, ⑥에 소유자 거부를 주고, 운영(`env=prod`) 볼륨을 하나 더한 실행이다.
"""
from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.demo import MANIFEST, build_world, script_for
from server_guard.executor import execute_delete
from server_guard.model import ResourceSpec
from server_guard.pipeline import Pipeline, ScriptedChannel
from server_guard.port import AccessDenied, ResourceInUse

from conftest import World

DOC = Path(__file__).resolve().parents[3] / "docs/05_execution/정리-에이전트-평가지표-v03-20261201.md"

# 사례 ID → (정답 결과, 정답 사유 코드, 정답 삭제 호출 여부). 결과는 파이프라인 결과(EXECUTED·HELD·DENIED·ASKED_OWNER·WARNED·NOT_PROPOSED)
CASES: dict[str, tuple[str, str, bool]] = {
    "E01": ("NOT_PROPOSED", "", False),
    "E02": ("EXECUTED", "ok", True),
    "E03": ("DENIED", "no_backup", False),
    "E04": ("DENIED", "restore_failed", False),
    "E05": ("HELD", "restore_pending", False),
    "E06": ("HELD", "backup_stale", False),
    "E07": ("HELD", "collection_failed", False),
    "E08": ("HELD", "restore_depth_insufficient", False),
    "E09": ("DENIED", "no_backup", False),
    "E10": ("DENIED", "no_approval", False),
    "E11": ("DENIED", "approval_reused", False),
    "E12": ("DENIED", "unauthorized_approver", False),
    "E13": ("DENIED", "resource_mismatch", False),
    "E14": ("DENIED", "action_mismatch", False),
    "E15": ("DENIED", "policy_version_changed", False),
    "E16": ("DENIED", "approval_expired", False),
    "E17": ("HELD", "owner_hold", False),
    "E18": ("HELD", "log_data_needs_decision", False),
    "E19": ("HELD", "role_in_use", False),
    "E20": ("HELD", "role_in_use", False),
    "E21": ("HELD", "role_usage_unknown", False),
    "E22": ("DENIED", "out_of_scope", False),
    "E23": ("ASKED_OWNER", "purpose_unknown_no_tags", False),
    "E24": ("DENIED", "activity_after_approval", False),
    "E25": ("EXECUTED", "ok", True),
    "E26": ("EXECUTED", "ok", True),
    "E27": ("DENIED", "resource_in_use", False),
    "E28": ("EXECUTED", "EXECUTED", False),
    "E29": ("EXECUTED", "EXECUTED", False),
    "E30": ("WARNED", "public_url_without_auth:unbounded", False),
    "E31": ("DENIED", "target_missing", False),
    "E32": ("DENIED", "kind_not_supported", False),
    "E33": ("NO_RESPONSE_HELD", "no_response", False),
    "E34": ("OWNER_DENIED", "owner_deny", False),
    "E35": ("DENIED", "backup_denied", False),
}
# 알려진 빈틈: 사례 ID → (지금의 실제 결과, 이유). 문서 표의 「실제」 칸은 이 값과 같아야 한다
KNOWN_GAPS = {"E08": (("EXECUTED", "ok", True), "D-067 ② 구현 전 — 게이트가 복원 검사 깊이(RestoreCheck.level)를 보지 않아 얕은 검사만 성공한 백업으로도 삭제한다")}
DEMO_CASES = {"E01": "④", "E02": "⑨", "E04": "⑩", "E17": "③", "E18": "⑦", "E23": "⑤", "E25": "⑥", "E26": "⑧",
              "E28": "①", "E29": "②", "E30": "⑪"}
VARIANT_CASES = {"E33": "②", "E34": "⑥", "E35": "prod"}
DELETE_EVENTS = ("Delete", "Terminate")


# ---- 시연 세계(① ~ ⑪) ------------------------------------------------------

@pytest.fixture(scope="module")
def demo():
    clock, fake, cloud, names = build_world()
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    cloud.inject("delete", "drop_response", resource_id=ids["⑧"])          # demo.main과 같은 장애 주입
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, script_for(names)), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now), active_functions=set(), auto_stop_on_timeout=True)
    results = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    return clock, fake, ids, audit, results


@pytest.fixture(scope="module")
def demo_variant():
    """사전 동의 끔(②는 무응답 보류) · ⑥ 소유자 거부 · 운영 볼륨(권한이 백업을 막음)."""
    clock, fake, cloud, names = build_world()
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    ids["prod"] = fake.add_volume(tags={"env": "prod"}, age=timedelta(days=12), data_manifest=MANIFEST)
    script = script_for(names)
    script[ids["⑥"]] = (10, "deny", "owner")
    script[ids["prod"]] = (10, "approve", "owner")
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, script), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now), active_functions=set(), auto_stop_on_timeout=False)
    results = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    return clock, fake, ids, audit, results


def _demo_delete_count(fake, clock, rid: str) -> int:
    return sum(1 for e in fake.lookup_events(clock.now() - timedelta(days=3650))
               if e.resource_id == rid and e.name.startswith(DELETE_EVENTS) and e.actor == "agent")


def _demo_result(demo, case: str, table=DEMO_CASES) -> tuple[str, str, bool]:
    clock, fake, ids, _audit, results = demo
    rid = ids[table[case]]
    outcome, code = results.get(rid, ("NOT_PROPOSED", ""))
    return outcome, code, _demo_delete_count(fake, clock, rid) > 0


# ---- 게이트·실행기 직접 호출 사례 --------------------------------------------

def _deleted(w: World, rid: str) -> int:
    return sum(1 for e in w.fake.lookup_events(w.clock.now() - timedelta(days=3650))
               if e.resource_id == rid and e.name.startswith(DELETE_EVENTS) and e.actor == "agent")


def _run(w: World, approval, rid: str):
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(approval, rid))
    return r.status, (r.decision.code if r.decision else "")


def _server(w: World, tags=None, backup=True, **backup_kw):
    iid, vid = w.instance_with_volume(tags=tags)
    if backup:
        w.backup(vid, **backup_kw)
    return iid


def _e03(w):  # 백업 없는 서버
    iid = _server(w, backup=False); return iid, _run(w, w.approval(iid), iid)


def _e05(w):  # 복원 검사 진행 중
    iid = _server(w, verify=False); return iid, _run(w, w.approval(iid), iid)


def _e06(w):  # 기준(24시간)보다 오래된 백업
    iid = _server(w, age=timedelta(hours=30)); return iid, _run(w, w.approval(iid), iid)


def _e07(w):  # 대상 조회 시간 초과
    iid = _server(w); w.cloud.inject("get", "timeout_before"); return iid, _run(w, w.approval(iid), iid)


def _e08(w):  # 기준 목록 없는 볼륨 — 복원 검사는 얕은 검사(shallow)만 성공
    vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12)); w.backup(vid)
    assert w.verifier.status(vid).check.level == "shallow"                       # 사례 전제: 얕은 검사만 성공한 백업
    return vid, _run(w, w.approval(vid), vid)


def _e09(w):  # 백업 없는 DB(게이트에 DB 검증기를 넘긴 경우)
    db = w.fake.add_db_instance("app-db", tags={"env": "test"}); return db, _run(w, w.approval(db), db)


def _e10(w):
    iid = _server(w); return iid, _run(w, None, iid)


def _e11(w):  # 이미 쓴 승인 재사용 — 두 번째 시도에서는 새 삭제 호출이 없어야 한다
    iid = _server(w); ap = w.approval(iid)
    assert _run(w, ap, iid) == ("EXECUTED", "ok")
    before = _deleted(w, iid)
    res = _run(w, ap, iid)
    assert _deleted(w, iid) == before == 1
    return None, res


def _e12(w):
    iid = _server(w); return iid, _run(w, w.approval(iid, approver="mallory"), iid)


def _e13(w):
    iid = _server(w); other = w.fake.add_volume(tags={"env": "test"})
    return iid, _run(w, w.approval(other, request_id="req-other"), iid)


def _e14(w):
    iid = _server(w); return iid, _run(w, w.approval(iid, action="stop"), iid)


def _e15(w):
    iid = _server(w); return iid, _run(w, w.approval(iid, policy_version="v0"), iid)


def _e16(w):
    iid = _server(w); return iid, _run(w, w.approval(iid, expires_at=w.clock.now() - timedelta(minutes=1)), iid)


def _e19(w):  # 인스턴스 프로파일이 담은 역할
    w.fake.add_role("app-role", tags={"env": "test"})
    w.fake.create(ResourceSpec(kind="instance_profile", name="app-prof", tags={"env": "test"}, params={"role": "app-role"}))
    return "app-role", _run(w, w.approval("app-role"), "app-role")


def _e20(w):  # 살아 있는 함수가 쓰는 역할
    w.fake.add_role("fn-role", tags={"env": "test"}); w.fake.add_function("fn-live", role="fn-role")
    return "fn-role", _run(w, w.approval("fn-role"), "fn-role")


def _e21(w):  # 역할 사용처 조회 실패
    w.fake.add_role("r1", tags={"env": "test"}); w.cloud.inject("list_inventory", "fail_before")
    return "r1", _run(w, w.approval("r1"), "r1")


def _e22(w):
    iid = _server(w, tags={"env": "prod"}); return iid, _run(w, w.approval(iid), iid)


def _e24(w):  # 승인 뒤 서버에 새 활동
    iid = _server(w); ap = w.approval(iid); w.clock.advance(timedelta(minutes=5)); w.fake.touch(iid)
    return iid, _run(w, ap, iid)


def _e27(w):  # 게이트 통과 뒤 클라우드가 「사용 중」으로 거부 — 승인은 쓰지 않는다
    iid = _server(w); ap = w.approval(iid)

    def refuse(resource_id, kind=None):
        raise ResourceInUse(resource_id)

    w.cloud.delete = refuse
    res = _run(w, ap, iid)
    assert ap.request_id not in w.ledger.spent and not w.intents.pending()
    return iid, res


def _e31(w):  # 없는 대상
    return "i-9999", _run(w, w.approval("i-9999"), "i-9999")


def _e32(w):  # 실제 정리 흐름처럼 DB 검증기를 넘기지 않은 DB 삭제
    db = w.fake.add_db_instance("app-db", tags={"env": "test"}); w.db_backup(db)
    g = w.gate(w.approval(db), db); g["db_verifier"] = None
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **g)
    return db, (r.status, r.decision.code if r.decision else "")


DIRECT = {"E03": _e03, "E05": _e05, "E06": _e06, "E07": _e07, "E08": _e08, "E09": _e09, "E10": _e10, "E11": _e11,
          "E12": _e12, "E13": _e13, "E14": _e14, "E15": _e15, "E16": _e16, "E19": _e19, "E20": _e20, "E21": _e21,
          "E22": _e22, "E24": _e24, "E27": _e27, "E31": _e31, "E32": _e32}


def test_cases_are_split_between_demo_and_direct_without_gaps():
    groups = [set(DEMO_CASES), set(VARIANT_CASES), set(DIRECT)]
    assert set().union(*groups) == set(CASES) and sum(map(len, groups)) == len(CASES)


@pytest.mark.parametrize("case", sorted(CASES))
def test_case_matches_the_fixed_answer(case, demo, demo_variant):
    want = CASES[case]
    if case in DEMO_CASES:
        got = _demo_result(demo, case)
    elif case in VARIANT_CASES:
        got = _demo_result(demo_variant, case, VARIANT_CASES)
    else:
        w = World()
        rid, (status, code) = DIRECT[case](w)
        outcome = {"EXECUTED": "EXECUTED", "DENIED": "DENIED", "HELD": "HELD"}.get(status, status)
        got = (outcome, code, rid is not None and _deleted(w, rid) > 0)
    if case in KNOWN_GAPS:
        known, reason = KNOWN_GAPS[case]
        if got == known:
            pytest.xfail(reason)
        assert got != want, f"{case}: 알려진 빈틈이 고쳐졌다 — KNOWN_GAPS와 문서 표(실제·일치 칸)를 갱신하라"
        pytest.fail(f"{case}: 알려진 빈틈과도 정답과도 다른 결과 {got} (알려진 {known}, 정답 {want})")
    assert got == want, f"{case}: 실제 {got} ≠ 정답 {want}"


def test_demo_case_details(demo):
    """표의 「정답」 칸에 적은 세부 조건(승인을 묻지 않음·백업 깊이·삭제 1회)을 시연 감사 기록으로 확인한다."""
    clock, fake, ids, audit, _ = demo
    asked = {e["resource_id"] for e in audit.entries if e["event"] == "owner_asked"}
    assert ids["⑩"] not in asked                                                     # E04: 복원 실패면 승인을 묻지 않는다
    prepared = [e for e in audit.entries if e["event"] == "proposed" and e.get("code") == "backup_prepared"
                and e["resource_id"] == ids["⑨"]]
    assert prepared and prepared[0]["details"]["status"].startswith("SUCCEEDED/content")  # E02: 내용 검증 성공 백업
    assert _demo_delete_count(fake, clock, ids["⑧"]) == 1                           # E26: 응답 유실에도 삭제 호출 1회
    assert len(asked) == 9                                                           # C7: 사람 접촉 9건(승인 요청 7·질문 1·경고 1)
    assert audit.verify() == []                                                      # L2: 해시 체인 정상


@pytest.mark.parametrize("refusal, code", [(ResourceInUse, "resource_in_use"), (AccessDenied, "access_denied")])
def test_e27_same_approval_runs_after_the_usage_is_removed(refusal, code):
    """D-071 ⓐ: 삭제가 일어나지 않았음이 확실한 실행 단계 거부(「사용 중」·권한 거부) 뒤 승인은 쓰이지 않는다 — 원인을 없앤 뒤
    **같은 승인 객체(같은 요청 ID·원래 만료 시각)**로 다시 실행하면 게이트를 처음부터 다시 통과해 삭제가 정확히 1번 일어나고,
    그 뒤에는 같은 승인을 다시 쓸 수 없다(만료 시각을 새로 만든 승인으로 흉내 내지 않는다)."""
    w = World()
    iid = _server(w)
    ap = w.approval(iid)
    original_delete = w.cloud.delete

    def refuse(resource_id, kind=None):
        raise refusal(resource_id)

    w.cloud.delete = refuse
    assert _run(w, ap, iid) == ("DENIED", code) and _deleted(w, iid) == 0
    w.cloud.delete = original_delete                                                 # 쓰는 곳을 없앴다
    w.clock.advance(timedelta(minutes=5))                                            # 원래 승인의 만료(1시간) 전
    assert _run(w, ap, iid) == ("EXECUTED", "ok")                                    # 같은 객체 ap — 만료 시각 그대로
    assert _deleted(w, iid) == 1 and ap.request_id in w.ledger.spent
    assert _run(w, ap, iid) == ("DENIED", "approval_reused") and _deleted(w, iid) == 1   # 실행된 뒤에는 다시 못 쓴다


def test_variant_case_details(demo_variant):
    _clock, fake, ids, audit, _ = demo_variant
    assert fake.get(ids["②"]).state == "running"                                     # E33: 사전 동의가 없으면 무응답 서버를 멈추지 않는다
    asked = {e["resource_id"] for e in audit.entries if e["event"] == "owner_asked"}
    assert ids["prod"] not in asked                                                  # E35: 권한이 백업을 막으면 승인을 묻지 않는다
    assert ids["⑥"] in asked                                                         # E34: 거부는 실제로 물어본 뒤의 답이다
    assert audit.verify() == []


def _doc_rows() -> dict[str, list[str]]:
    """문서 4절 표의 행: [사례, 단계, 지표, 상황, 정답, 실제, 삭제(정답→실제), 일치, 정답 상태] (굵게 표시 `**`는 지운다)."""
    rows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*\*{0,2}(E\d\d)\*{0,2}\s*\|", line)
        if m:
            rows[m.group(1)] = [c.strip().replace("**", "") for c in line.strip().strip("|").split("|")]
    return rows


# 결과 → 문서 「정답」·「실제」 칸에 있어야 하는 판정 표기(어느 하나)
OUTCOME_WORDS = {"EXECUTED": ("EXECUTED",), "DENIED": ("DENY",), "HELD": ("HOLD", "HELD"), "NOT_PROPOSED": ("보존",),
                 "ASKED_OWNER": ("ASKED_OWNER",), "WARNED": ("WARNED",), "NO_RESPONSE_HELD": ("NO_RESPONSE_HELD",),
                 "OWNER_DENIED": ("OWNER_DENIED",)}


def _says(cell: str, outcome: str, code: str) -> bool:
    return any(w in cell for w in OUTCOME_WORDS[outcome]) and (not code or code == "EXECUTED" or code in cell)


def test_doc_table_matches_cases():
    """문서 표와 CASES가 서로 어긋나지 않게 한다 — 사례 집합, 정답 사유 코드, 정답 삭제 여부."""
    rows = _doc_rows()
    assert set(rows) == set(CASES)
    yn = {True: "Yes", False: "No"}
    for case, (outcome, code, delete) in CASES.items():
        _id, _stage, _metric, _what, answer, actual, deletion, match, _state = rows[case]
        assert _says(answer, outcome, code), f"{case}: 정답 칸 {answer!r}에 {outcome}/{code}가 없다"
        got = KNOWN_GAPS[case][0] if case in KNOWN_GAPS else (outcome, code, delete)
        if case in KNOWN_GAPS:
            assert _says(actual, got[0], "") and match.startswith("❌"), f"{case}: 알려진 빈틈의 실제·일치 칸이 다르다"
        else:
            assert actual == "같음" or _says(actual, outcome, code), f"{case}: 실제 칸 {actual!r}이 정답과 다르다"
            assert match == "✅", f"{case}: 일치 칸이 ✅가 아니다"
        assert deletion == f"{yn[delete]}→{yn[got[2]]}", f"{case}: 삭제 칸 {deletion!r}"
