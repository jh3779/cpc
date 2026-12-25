"""읽기 전용 계정 점검(l2_survey) — 개수 집계가 맞고, 기본은 자원 ID를 기록하지 않으며, 쓰기 호출을 하지 않는지."""
from datetime import timedelta

from server_guard.clock import SimClock
from server_guard.fake_cloud import FakeCloud
from server_guard.l2_survey import render, summarize


def world():
    c = SimClock(); f = FakeCloud(c); day = timedelta(days=1)
    f.add_instance(tags={"env": "test"}, last_activity_ago=3 * day)
    f.add_instance(tags={}, last_activity_ago=4 * day)
    f.add_volume(tags={"env": "test"}, age=12 * day)          # 연결 안 됨
    f.add_log_group("/aws/lambda/a", stored_bytes=2048)        # 보존 없음
    f.add_log_group("/aws/lambda/b", retention_days=14)
    return c, f


def test_counts_and_oldest_detached_volume():
    c, f = world()
    s = summarize(f.list_inventory(), c.now(), [{"resource_type": "EBS_SNAPSHOT"}])
    assert (s["instances_total"], s["instances_no_tags"]) == (2, 1)
    assert (s["volumes_detached"], s["volumes_detached_oldest_days"]) == (1, 12)
    assert (s["log_groups_total"], s["log_groups_no_retention"], s["log_groups_no_retention_bytes"]) == (2, 1, 2048)
    assert s["recycle_bin"] == "no_volume_rule"                 # 스냅샷 규칙만 있으면 볼륨 규칙은 없는 것


def test_recycle_bin_states_and_ids_are_off_by_default():
    c, f = world()
    inv = f.list_inventory()
    assert summarize(inv, c.now(), [{"resource_type": "EBS_VOLUME"}])["recycle_bin"] == "volume_rule"
    assert summarize(inv, c.now(), None)["recycle_bin"] == "unknown"
    s = summarize(inv, c.now(), [])
    assert "ids" not in s and "vol-" not in render(s, c.now())      # 기본은 개수만
    detailed = render(summarize(inv, c.now(), [], with_ids=True), c.now())
    assert "vol-" in detailed and "기록하지 않았다" not in detailed


def test_empty_account_does_not_divide_by_zero():
    c = SimClock(); f = FakeCloud(c)
    md = render(summarize(f.list_inventory(), c.now(), []), c.now())
    assert "0/0" in md


def test_no_detached_volume_does_not_print_none_days():
    """연결 안 된 볼륨이 0개면 '가장 오래된 것' 값이 없다 — 보고서에 "None일"이 찍히지 않는다(2026-11-26(목) 시드니 실행에서 발견)."""
    c = SimClock(); f = FakeCloud(c)
    f.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=1))
    md = render(summarize(f.list_inventory(), c.now(), []), c.now())
    assert "None" not in md and "가장 오래된 것" not in md
    c2, f2 = world()
    assert "가장 오래된 것 생성 후 12일" in render(summarize(f2.list_inventory(), c2.now(), []), c2.now())   # 있으면 그대로 보인다


def test_snapshots_are_counted_so_leftovers_of_a_test_run_can_be_confirmed_gone():
    """통합 흐름이 남긴 스냅샷이 지워졌는지 다음 점검에서 숫자로 확인할 수 있어야 한다(자동 리뷰 지적: 정리 완료 근거)."""
    c = SimClock(); f = FakeCloud(c)
    vid = f.add_volume(tags={"env": "test"}, age=timedelta(days=1))
    sid = f.seed_snapshot(vid, timedelta(hours=1)); f.set_tag(sid, "env", "test")
    s = summarize(f.list_inventory(), c.now(), [])
    assert (s["snapshots_total"], s["snapshots_env_test"]) == (1, 1)
    assert "스냅샷(이 계정 소유" in render(s, c.now()) and "1개 (env=test 1개)" in render(s, c.now())
    f.human_delete(sid)
    s2 = summarize(f.list_inventory(), c.now(), [])
    assert (s2["snapshots_total"], s2["snapshots_env_test"]) == (0, 0) and "0개 (env=test 0개)" in render(s2, c.now())


def test_listing_rule_does_not_promise_recovery_when_detail_is_denied():
    c, f = world()
    incomplete = {"resource_type": "EBS_VOLUME", "status": None, "tags": None,
                  "exclude_tags": None, "retention_days": 7}
    summary = summarize(f.list_inventory(), c.now(), [incomplete])
    report = render(summary, c.now())
    assert "기간 내 복구" not in report
    assert "적용 확인 0개 · 미적용 0개 · 미확인 1개" in report
    assert "vol-" not in report


def test_survey_distinguishes_matching_excluded_and_unverified_volumes():
    c, f = world()
    f.add_volume(tags={"env": "test", "skip": "yes"})
    rule = dict(resource_type="EBS_VOLUME", status="available", tags=[("env", "test")],
                exclude_tags=[("skip", "yes")], retention_days=7, unit="DAYS")
    cases = [
        ([rule], (1, 1, 0)),
        ([rule, {"resource_type": "EBS_VOLUME"}], (1, 0, 1)),
        (None, (0, 0, 2)),
        ([], (0, 2, 0)),
        ([dict(rule, retention_days=0)], (0, 1, 1)),
    ]
    for rules, (matched, excluded, unknown) in cases:
        report = render(summarize(iter(f.list_inventory()), c.now(), rules), c.now())
        assert f"적용 확인 {matched}개 · 미적용 {excluded}개 · 미확인 {unknown}개" in report
        assert "vol-" not in report and "skip" not in report


def test_ambiguous_attachment_is_not_a_detached_volume_or_an_id():
    from dataclasses import replace

    c, f = world()
    source = next(v for v in f.list_inventory() if v.kind == "volume" and v.attached_to is None)
    cases = [("in-use", None), ("available", ""), ("available", "attached"), ("creating", None)]
    inventory = [replace(source, id=f"ambiguous-{i}", state=state, attached_to=owner)
                 for i, (state, owner) in enumerate(cases)]
    inventory.append(replace(source, id="busy", state="in-use", attached_to="instance"))
    s = summarize(inventory, c.now(), [], with_ids=True)
    assert s["volumes_detached"] == 0 and not s["ids"]["volumes_detached"]
    assert s["volumes_detached_oldest_days"] is None
    assert sum(s["detached_coverage"].values()) == 0
    assert s["volumes_attachment_unknown"] == 4
    assert "연결 상태 미확인" in render(s, c.now()) and "ambiguous-" not in render(s, c.now())


def test_a_missing_unit_is_not_confirmed_retention():
    c, f = world()
    rule = dict(resource_type="EBS_VOLUME", status="available", tags=[], exclude_tags=[], retention_days=7)
    assert summarize(f.list_inventory(), c.now(), [rule])["detached_coverage"]["unknown"] == 1
