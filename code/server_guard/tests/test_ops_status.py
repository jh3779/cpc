"""운영 현황(읽기 전용, D-049) 시험 — 모의 환경(L0)만, 실제 AWS·LLM 호출 없음.

확인하는 것: 범위 필터·방치 후보(기존 탐지기 재사용)·만료 경계·"알 수 없음"을 활동 없음으로 읽지 않음·
한 종류의 조회 실패가 다른 종류를 가리지 않음("확인하지 못했다" 표시)·읽기 호출만 사용·같은 입력 같은 출력·HTML 이스케이프·대시보드 구역.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard import ops_status as ops
from server_guard.port import AccessDenied, CloudTimeout


def _tags(owner="alice", expires=None, **extra):
    t = {"env": "test", "owner": owner, "purpose": "시험"}
    if expires is not None:
        t["expires"] = expires.isoformat()
    t.update(extra)
    return t


def _by_id(report):
    return {i.id: i for i in report.items}


class _DenyKind:
    """특정 종류의 목록 조회만 실패시키는 감싸개(RDS 거부 같은 실제 권한 부족을 흉내)."""

    def __init__(self, inner, kind, exc=AccessDenied):
        self._inner, self._kind, self._exc = inner, kind, exc

    def list_inventory(self, kinds=None):
        if kinds is not None and self._kind in kinds:
            raise self._exc("denied")
        return self._inner.list_inventory(kinds)


def test_only_resources_in_scope_are_listed_and_others_are_only_counted(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=1))
    world.fake.add_instance(tags={"env": "prod", "owner": "ops"}, last_activity_ago=timedelta(hours=100))
    world.fake.add_volume(tags={"owner": "no-env"})                                    # 환경 태그가 없으면 범위 밖
    r = ops.collect_ops_status(world.cloud, world.clock.now())
    assert [i.kind for i in r.items] == ["instance"] and r.out_of_scope == 2


def test_db_allocated_storage_is_reported_as_configuration_not_usage(world):
    db_id = world.fake.add_db_instance("test-db", allocated_storage_gb=24, tags=_tags())
    r = ops.collect_ops_status(world.cloud, world.clock.now())
    item = _by_id(r)[db_id]
    assert item.kind == "db_instance" and item.allocated_storage_gb == 24
    assert "할당 저장 용량 24 GB (실제 사용량 아님)" in ops.render_ops_text(r)


def test_a_failed_db_inventory_is_reported_without_hiding_other_resources(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=1))
    r = ops.collect_ops_status(_DenyKind(world.cloud, "db_instance"), world.clock.now())
    assert ("db_instance", "AccessDenied") in r.unchecked
    assert any(item.kind == "instance" for item in r.items)


def test_idle_candidate_uses_the_existing_detector_and_boundary_is_inclusive(world):
    exact = world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=12))
    almost = world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=11, minutes=59))
    kept = world.fake.add_instance(tags=_tags(keep="true"), last_activity_ago=timedelta(hours=50))
    r = ops.collect_ops_status(world.cloud, world.clock.now())
    got = _by_id(r)
    assert "idle_candidate" in got[exact].flags
    assert "idle_candidate" not in got[almost].flags
    assert "idle_candidate" not in got[kept].flags and "keep" in got[kept].flags      # keep=true는 방치 후보에서 빠진다(탐지기 규칙 그대로)
    assert got[exact].idle_hours == 12 and got[almost].idle_hours == 11


def test_unknown_activity_is_not_read_as_idle_or_as_active(world):
    iid = world.fake.add_instance(tags=_tags(), last_activity_ago=None)
    r = ops.collect_ops_status(world.cloud, world.clock.now())
    it = _by_id(r)[iid]
    assert "activity_unknown" in it.flags and "idle_candidate" not in it.flags and it.idle_hours is None
    text = ops.render_ops_text(r)
    assert "마지막 활동 알 수 없음(권한 거부 또는 데이터 없음)" in text and "구분하지 못합니다" in text      # 원인을 구분하지 못한다는 한계를 숨기지 않는다


@pytest.mark.parametrize("delta_days,flag,absent", [
    (-1, "expired", {"expiring_soon"}),
    (0, "expiring_soon", {"expired"}),                 # 만료일 당일은 아직 지나지 않았다
    (2, "expiring_soon", {"expired"}),                 # 임박 기준 2일 이내(포함)
    (3, None, {"expired", "expiring_soon"}),
])
def test_expiry_boundaries(world, delta_days, flag, absent):
    today = world.clock.now().date()
    vid = world.fake.add_volume(tags=_tags(expires=today + timedelta(days=delta_days)))
    it = _by_id(ops.collect_ops_status(world.cloud, world.clock.now()))[vid]
    assert it.days_left == delta_days
    if flag:
        assert flag in it.flags
    assert not (set(it.flags) & absent)


def test_missing_and_malformed_expiry_tags_are_flagged_not_crashing(world):
    a = world.fake.add_volume(tags=_tags())
    b = world.fake.add_volume(tags={**_tags(), "expires": "내일"})
    got = _by_id(ops.collect_ops_status(world.cloud, world.clock.now()))
    assert "no_expiry_tag" in got[a].flags and got[a].expires is None
    assert "bad_expiry_tag" in got[b].flags and got[b].days_left is None


def test_a_failed_kind_is_reported_as_unchecked_and_does_not_hide_the_others(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=1))
    world.fake.add_volume(tags=_tags())
    r = ops.collect_ops_status(_DenyKind(world.cloud, "volume"), world.clock.now())
    assert ("volume", "AccessDenied") in r.unchecked
    assert [i.kind for i in r.items] == ["instance"]                                  # 서버 결과는 그대로
    text = ops.render_ops_text(r)
    assert "확인하지 못했다" in text and "volume: AccessDenied" in text                # "없다"로 말하지 않는다
    assert "확인하지 못한 항목 1" in text


def test_a_failed_instance_listing_also_skips_the_idle_judgement_and_says_so(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=99))
    r = ops.collect_ops_status(_DenyKind(world.cloud, "instance", CloudTimeout), world.clock.now())
    assert ("instance", "CloudTimeout") in r.unchecked and not r.items
    assert "방치 후보 0" in ops.render_ops_text(r) and "확인하지 못한 항목" in ops.render_ops_text(r)


def test_it_only_reads_and_never_changes_anything(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=40))
    world.fake.add_volume(tags=_tags(expires=world.clock.now().date() - timedelta(days=3)))
    before = sorted((x.id, tuple(sorted(x.tags.items()))) for x in world.fake.list_inventory())
    ops.collect_ops_status(world.cloud, world.clock.now())
    assert set(world.cloud.calls) <= {"list_inventory"}                               # 읽기 호출뿐
    assert before == sorted((x.id, tuple(sorted(x.tags.items()))) for x in world.fake.list_inventory())


def test_same_input_gives_the_same_report(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=20))
    world.fake.add_volume(tags=_tags(expires=world.clock.now().date()))
    a = ops.render_ops_text(ops.collect_ops_status(world.cloud, world.clock.now()))
    b = ops.render_ops_text(ops.collect_ops_status(world.cloud, world.clock.now()))
    assert a == b


def test_most_urgent_items_come_first_and_every_flag_is_shown(world):
    today = world.clock.now().date()
    world.fake.add_volume(tags=_tags(expires=today + timedelta(days=30)))
    idle_soon = world.fake.add_instance(tags=_tags(expires=today + timedelta(days=1)), last_activity_ago=timedelta(hours=30))
    expired = world.fake.add_volume(tags=_tags(expires=today - timedelta(days=2)))
    r = ops.collect_ops_status(world.cloud, world.clock.now())
    assert [i.id for i in r.items][:2] == [expired, idle_soon]                         # 만료 지남 → 방치 후보 순
    text = ops.render_ops_text(r)
    assert "표시: 방치 후보, 만료 임박" in text                                         # 요약 개수와 줄이 어긋나 보이지 않는다
    assert r.counts()["expiring_soon"] == 1 and r.counts()["idle_candidate"] == 1


def test_html_section_escapes_everything_and_states_it_is_read_only(world):
    world.fake.add_instance(tags=_tags(owner="<script>alert(1)</script>"), last_activity_ago=timedelta(hours=1))
    page = ops.render_ops_section_html(ops.collect_ops_status(world.cloud, world.clock.now()))
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert 'id="ops"' in page and "읽기만 하며" in page


def test_html_section_shows_the_unchecked_banner(world):
    page = ops.render_ops_section_html(ops.collect_ops_status(_DenyKind(world.cloud, "role"), world.clock.now()))
    assert "확인하지 못한 항목" in page and "role(AccessDenied)" in page


def test_demo_cli_prints_the_report_for_the_mock_world(capsys):
    ops.main([])
    out = capsys.readouterr().out
    assert "운영 현황(읽기 전용)" in out and "방치 후보" in out and "범위 밖(env≠test) 자원 1개" in out


def test_dashboard_page_contains_the_ops_section():
    from server_guard import dashboard
    page = dashboard.build_demo_html()
    assert 'id="ops"' in page and "운영 현황 (읽기 전용)" in page and 'href="#ops"' in page

class _TagsNotRead:
    """실제 AWS 어댑터처럼 특정 종류의 태그를 읽지 않는다고 선언하는 감싸개(`Boto3Cloud.TAGS_NOT_READ`)."""
    TAGS_NOT_READ = frozenset({"log_group"})

    def __init__(self, inner):
        self._inner = inner
        self.queried = []

    def list_inventory(self, kinds=None):
        self.queried.append(tuple(kinds or ()))
        return self._inner.list_inventory(kinds)


def test_a_kind_whose_tags_the_adapter_does_not_read_is_unchecked_not_out_of_scope(world):
    world.fake.add_log_group("/aws/lambda/demo", tags={"env": "test", "owner": "alice"})            # 실제 AWS에서는 태그가 빈 채로 온다
    world.fake.add_volume(tags=_tags())
    cloud = _TagsNotRead(world.cloud)
    r = ops.collect_ops_status(cloud, world.clock.now())
    assert any(k == "log_group" and why.startswith("TagsNotRead") for k, why in r.unchecked)       # "확인하지 못함"으로 표시
    assert r.out_of_scope == 0 and [i.kind for i in r.items] == ["volume"]                         # "범위 밖"으로 세거나 조용히 빼지 않는다
    assert ("log_group",) not in cloud.queried                                                     # 태그를 못 읽는 종류는 조회하지도 않는다
    assert "log_group: TagsNotRead" in ops.render_ops_text(r)
