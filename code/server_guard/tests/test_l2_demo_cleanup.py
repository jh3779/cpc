"""l2_demo의 중단 시 정리(cleanup_test_volume) 시험 — 가짜 EC2 클라이언트만 쓴다(자동 리뷰: 생성 도중 실패하면 새 볼륨이 남는다)."""
from botocore.exceptions import ClientError

from server_guard.l2_demo import cleanup_test_volume


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


class Ec2:
    """삭제 호출 뒤에는 볼륨이 NotFound(또는 deleting)로 보이는 가짜 EC2. after_delete로 삭제 뒤 조회 결과를 바꾼다."""
    def __init__(self, volume=None, describe_error=None, delete_error=None, after_delete="NotFound"):
        self.volume, self.describe_error, self.delete_error, self.deleted, self.after_delete = volume, describe_error, delete_error, [], after_delete

    def describe_volumes(self, VolumeIds):
        if self.deleted:
            nxt = self.after_delete
            if isinstance(nxt, list):                                  # 조회마다 다음 값(마지막은 계속 유지)
                nxt = nxt.pop(0) if len(nxt) > 1 else nxt[0]
            if nxt == "NotFound":
                raise err("InvalidVolume.NotFound")
            if isinstance(nxt, Exception):
                raise nxt
            return {"Volumes": [{"State": nxt, "Tags": self.volume["Tags"]}]}
        if self.describe_error:
            raise err(self.describe_error) if isinstance(self.describe_error, str) else self.describe_error
        return {"Volumes": [self.volume]}

    def delete_volume(self, VolumeId):
        if self.delete_error:
            raise err(self.delete_error) if isinstance(self.delete_error, str) else self.delete_error
        self.deleted.append(VolumeId)


def vol(state="available", tags=None):
    t = {"env": "test", "purpose": "restore-check"} if tags is None else tags
    return {"State": state, "Tags": [{"Key": k, "Value": v} for k, v in t.items()]}


def test_a_leftover_test_volume_with_the_expected_tags_is_deleted():
    ec2 = Ec2(volume=vol())
    msg = cleanup_test_volume(ec2, "vol-1", print, sleep=lambda s: None)
    assert ec2.deleted == ["vol-1"] and "삭제 확인" in msg and "NotFound" in msg


def test_a_volume_with_other_tags_is_never_deleted():
    for tags in ({"env": "prod", "purpose": "restore-check"}, {"env": "test"}, {}):
        ec2 = Ec2(volume=vol(tags=tags))
        assert "지우지 않음" in cleanup_test_volume(ec2, "vol-1", print, sleep=lambda s: None) and ec2.deleted == []


def test_already_gone_or_deleting_is_left_alone():
    assert cleanup_test_volume(Ec2(describe_error="InvalidVolume.NotFound"), "vol-1", print) == "이미 없음"
    ec2 = Ec2(volume=vol(state="deleting"))
    assert cleanup_test_volume(ec2, "vol-1", print) == "이미 삭제 중" and ec2.deleted == []


def test_failures_are_reported_not_hidden():
    assert "확인 불가(UnauthorizedOperation)" in cleanup_test_volume(Ec2(describe_error="UnauthorizedOperation"), "vol-1", print)
    msg = cleanup_test_volume(Ec2(volume=vol(), delete_error="UnauthorizedOperation"), "vol-1", print)
    assert "삭제 실패(UnauthorizedOperation)" in msg and "직접 확인·삭제" in msg


# ---- 자동 리뷰: SDK 오류(연결·타임아웃)와 삭제 확인 ----
def test_connection_errors_during_cleanup_are_reported_not_raised():
    """정리 함수가 예외를 내면 원래 실패가 가려지고 수동 확인 안내도 남지 않는다 — SDK 오류도 문장으로 돌려준다."""
    from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError
    for exc in (ReadTimeoutError(endpoint_url="http://x"), ConnectTimeoutError(endpoint_url="http://x")):
        msg = cleanup_test_volume(Ec2(volume=vol(), describe_error=exc), "vol-9", print, sleep=lambda s: None)
        assert "확인 불가" in msg and "vol-9" in msg and "직접 확인" in msg
        msg = cleanup_test_volume(Ec2(volume=vol(), delete_error=exc), "vol-9", print, sleep=lambda s: None)
        assert "결과 불명" in msg and "vol-9" in msg
        ec2 = Ec2(volume=vol(), after_delete=exc)                          # 삭제는 요청했지만 확인 조회가 끊김
        msg = cleanup_test_volume(ec2, "vol-9", print, sleep=lambda s: None)
        assert ec2.deleted == ["vol-9"] and "확인 불가" in msg and "직접 확인" in msg


def test_deletion_is_verified_by_lookup_and_an_unconfirmed_deletion_is_not_called_done():
    stuck = Ec2(volume=vol(), after_delete="in-use")                         # 삭제 요청 뒤에도 계속 남아 있음
    slept = []
    msg = cleanup_test_volume(stuck, "vol-1", print, sleep=slept.append, attempts=3)
    assert "확인하지 못함" in msg and "직접 확인" in msg and len(slept) == 3


def test_a_volume_still_deleting_is_polled_until_it_is_gone_and_never_called_confirmed_while_it_exists():
    """자동 리뷰: `deleting`은 아직 존재하는 중간 상태 — 첫 조회가 deleting이어도 '삭제 확인'으로 끝내면 안 된다."""
    slept = []
    ec2 = Ec2(volume=vol(), after_delete=["deleting", "deleting", "NotFound"])
    msg = cleanup_test_volume(ec2, "vol-1", print, sleep=slept.append)
    assert "삭제 확인" in msg and "NotFound" in msg and len(slept) == 2          # 두 번 더 기다린 뒤 부재를 확인
    forever = Ec2(volume=vol(), after_delete="deleting")                       # 끝까지 deleting이면 확인 못 한 것으로 보고
    msg = cleanup_test_volume(forever, "vol-1", print, sleep=lambda s: None, attempts=3)
    assert "삭제 확인" not in msg and "확인하지 못함" in msg and "vol-1" in msg and "직접 확인" in msg


def test_every_expected_denial_in_the_demo_is_sent_as_a_dry_run():
    """자동 리뷰: 정책이 잘못 연결돼 허용되더라도 거부 시험이 실제 스냅샷 삭제·태그 변경·볼륨 생성이 되지 않게 모두 DryRun으로 보낸다."""
    import inspect
    from server_guard import l2_demo
    lines = [ln for ln in inspect.getsource(l2_demo).splitlines() if "expect_denied(" in ln and "lambda" in ln]
    assert len(lines) == 3 and all("DryRun=True" in ln for ln in lines)
    assert "DryRunOperation" in inspect.getsource(l2_demo)                                  # 허용(DryRun 성공)은 '예상 밖'으로 기록한다

# ---- 자동 리뷰 7차: 정상 실행의 사후 확인도 deleting을 삭제 완료로 보지 않는다 ----
def test_the_post_run_check_waits_through_deleting_until_the_volume_is_really_gone():
    from server_guard.l2_demo import wait_volume_gone
    slept = []
    ec2 = Ec2(volume=vol(), after_delete=["deleting", "deleting", "NotFound"])
    ec2.deleted.append("vol-1")                                                    # 삭제 요청은 이미 보낸 상태
    assert wait_volume_gone(ec2, "vol-1", sleep=slept.append) == (True, "NotFound") and len(slept) == 2
    assert wait_volume_gone(_after("deleted"), "vol-1", sleep=slept.append) == (True, "deleted")


def _after(state):
    e = Ec2(volume=vol(), after_delete=state)
    e.deleted.append("vol-1")
    return e


def test_a_volume_stuck_in_deleting_or_unreachable_is_reported_as_unconfirmed_never_as_gone():
    from server_guard.l2_demo import wait_volume_gone
    from botocore.exceptions import ReadTimeoutError
    slept = []
    assert wait_volume_gone(_after("deleting"), "vol-1", sleep=slept.append, attempts=4) == (False, "deleting") and len(slept) == 3
    assert wait_volume_gone(_after("in-use"), "vol-1", sleep=lambda s: None, attempts=2) == (False, "in-use")
    ok, last = wait_volume_gone(_after(ReadTimeoutError(endpoint_url="http://x")), "vol-1", sleep=lambda s: None, attempts=2)
    assert not ok and "조회 오류(ReadTimeoutError)" in last
    ok, last = wait_volume_gone(_after(err("UnauthorizedOperation")), "vol-1", sleep=lambda s: None, attempts=2)
    assert not ok and "UnauthorizedOperation" in last                               # 확인할 수 없으면 완료로 말하지 않는다


def test_the_demo_report_text_is_conditional_on_the_deletion_being_confirmed():
    import inspect
    from server_guard import l2_demo
    src = inspect.getsource(l2_demo)
    assert "삭제를 확인하지 못했다" in src and "삭제 미확인" in src and "wait_volume_gone(ec2, vid)" in src
    assert 'if state in ("deleting", "deleted"):\n                    gone = True' not in src          # 옛 루프(deleting을 완료로 처리)가 남아 있지 않다


# ---- 자동 리뷰: 통합 흐름이 정상으로 끝나지 않으면 실행기가 완료로 처리하지 않는다 ----
def _res(outcome, code="ok", rid="vol-1"):
    from types import SimpleNamespace
    return SimpleNamespace(resource_id=rid, outcome=outcome, code=code)


def test_demo_problems_lists_every_way_the_flow_did_not_finish_cleanly():
    from server_guard.l2_demo import demo_problems
    assert demo_problems([_res("EXECUTED")], True, "NotFound", "vol-1") == []                                   # 정상
    assert demo_problems([_res("HELD", "backup_timeout")], True, "NotFound", "vol-1") == ["vol-1 → HELD(backup_timeout)"]
    for outcome in ("DENIED", "UNKNOWN", "NO_RESPONSE_HELD", "OWNER_DENIED", "EVIDENCE_MISMATCH", "KEPT", "ASKED_OWNER", "WARNED"):
        assert demo_problems([_res(outcome)], True, "NotFound", "vol-1")                                          # EXECUTED가 아니면 모두 문제
    assert demo_problems([_res("EXECUTED")], False, "deleting", "vol-1") == ["시험 볼륨 vol-1 삭제 미확인(deleting)"]
    assert demo_problems([], True, "NotFound", "vol-1") == ["파이프라인 결과 없음"]                              # 결과가 비어도 정상으로 보지 않는다
    assert len(demo_problems([_res("HELD"), _res("DENIED", rid="x")], False, "in-use", "vol-1")) == 3


def test_the_demo_raises_after_writing_its_record_and_the_runner_reports_it_as_a_failure():
    import inspect
    from server_guard import l2_demo, l2_run_all
    src = inspect.getsource(l2_demo.main)
    assert src.index("l2_run{suffix}.md") < src.index("demo_problems(results, gone, last_state, vid)") < src.index("raise DemoIncompleteError")   # 기록 → 판정 → 예외
    assert issubclass(l2_demo.DemoIncompleteError, RuntimeError) and not issubclass(l2_demo.DemoIncompleteError, SystemExit)
    funcs = {"demo": lambda aws, a: (_ for _ in ()).throw(l2_demo.DemoIncompleteError("통합 흐름이 정상으로 끝나지 않았다")),
             "leftovers": lambda aws, a: None}
    from datetime import timedelta
    import argparse
    class Aws:
        def require_valid(self, margin=timedelta(minutes=5)):
            pass
    res = l2_run_all.run_steps(("demo", "leftovers"), Aws(), argparse.Namespace(encrypted=False, trail_wait=900, idle_minutes=5), funcs=funcs, confirm=lambda m: True)
    assert [x.status for x in res] == ["실패", "실행 안 함"] and "DemoIncompleteError" in res[0].detail



def test_the_demo_pipeline_audits_to_a_durable_journal_before_intents_are_finished():
    """실제 AWS 정리 실행(l2_demo)의 파이프라인 감사 기록은 처음부터 즉시 저장되는 파일(`FileAuditLog`)이어야 한다 —
    삭제 성공 기록이 의도 확정보다 먼저 디스크에 남는다(동작은 test_cleanup_intent_durable의 중단 시험이 확인한다, #161 자동 리뷰)."""
    import inspect
    from server_guard import l2_demo
    src = inspect.getsource(l2_demo.main)
    journal = src.index("audit = FileAuditLog(")
    assert journal < src.index("pl = Pipeline(") and "audit=audit" in src[src.index("pl = Pipeline("):]
    assert "AuditLog(clock.now)" not in src.replace("FileAuditLog(", "")              # 메모리 감사 기록으로 되돌아가지 않았다
    assert src.index("resume(cloud, ledger, intents, audit=recovery_audit)") < src.index("pl = Pipeline(")
