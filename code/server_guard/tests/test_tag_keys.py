"""책임자 표시 태그의 이름 바꾸기 2단계(D-125 ⑥) — 새 이름 `responsible`을 읽을 수 있고, 쓰기는 옛 이름 `owner` 그대로다.

새 IAM 정책을 실제 AWS에 적용하기 전에 새 이름으로 쓰면 허용 태그 목록 밖의 키라 자원 생성이 거부된다. 그래서 쓰기 스위치는 꺼져 있고(기본), 켠 경우의 동작은 여기서 따로 시험한다.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import World
from server_guard import tag_keys
from server_guard.extra_resources import ExtraResource
from server_guard.gate import Verdict
from server_guard.ops_status import collect_ops_status
from server_guard.provision import ProvisionPolicy, ProvisionRequest, build_plan, evaluate_provision
from test_provision import approval_for


def _plan(world: World, owner: str = "a-ssi"):
    return build_plan(ProvisionRequest("web_app_server", "booking-app", owner=owner, purpose="시험", ttl_days=7), world.clock.now())


def test_the_switch_is_off_by_default_so_new_resources_keep_the_legacy_tag(world):
    assert tag_keys.WRITE_RESPONSIBLE_TAG is False
    for spec in _plan(world).specs:
        assert spec.tags["owner"] == "a-ssi" and "responsible" not in spec.tags


def test_with_the_switch_on_new_resources_carry_only_the_new_tag(world, monkeypatch):
    monkeypatch.setattr(tag_keys, "WRITE_RESPONSIBLE_TAG", True)
    for spec in _plan(world).specs:
        assert spec.tags["responsible"] == "a-ssi" and "owner" not in spec.tags


@pytest.mark.parametrize("tags,expected", [
    ({"responsible": "kim"}, "kim"),
    ({"owner": "lee"}, "lee"),
    ({"responsible": "kim", "owner": "lee"}, "kim"),          # 둘 다 있으면 새 이름이 이긴다
    ({"responsible": "  ", "owner": "lee"}, "lee"),           # 새 이름이 비었으면 옛 이름으로
    ({"responsible": "", "owner": ""}, None),
    ({"env": "test"}, None),
])
def test_the_responsible_value_prefers_the_new_name_and_falls_back_to_the_old_one(tags, expected):
    assert tag_keys.responsible_of(tags) == expected


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("key", ["owner", "responsible"])
def test_the_create_gate_accepts_either_name_and_still_denies_when_neither_is_present(world, monkeypatch, switch, key):
    monkeypatch.setattr(tag_keys, "WRITE_RESPONSIBLE_TAG", switch)
    plan = _plan(world)
    for spec in plan.specs:                                    # 어느 이름으로 만들어졌든 하나만 있으면 통과
        spec.tags.pop("owner", None), spec.tags.pop("responsible", None)
        spec.tags[key] = "a-ssi"
    assert _verdict(world, plan).verdict is Verdict.ALLOW      # 승인·나머지 조건은 갖췄으니 태그 때문에만 갈린다
    for spec in plan.specs:
        spec.tags.pop(key)
    d = _verdict(world, plan)
    assert d.verdict is Verdict.DENY and d.code == "missing_tag" and "missing_tag:owner" in " ".join(d.reasons)


def _verdict(world: World, plan):
    return evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval_for(world, plan), plan=plan, now=world.clock.now(),
                              policy_version=world.policy_version, approvers=world.approvers, policy=ProvisionPolicy())


def test_the_ops_status_shows_the_responsible_value_under_either_tag(world):
    world.fake.add_volume(tags={"env": "test", "owner": "old-style"})
    world.fake.add_volume(tags={"env": "test", "responsible": "new-style"})
    world.fake.add_volume(tags={"env": "test", "responsible": "new-wins", "owner": "ignored"})
    world.fake.add_volume(tags={"env": "test"})
    shown = sorted(i.owner for i in collect_ops_status(world.cloud, world.clock.now()).items)
    assert shown == ["-", "new-style", "new-wins", "old-style"]


def test_the_extra_resource_screen_recognises_the_new_tag_name():
    r = ExtraResource(resource_id="vol-1", kind="volume", tags=(("env", "test"), ("responsible", "kim"), ("zzz", "x")), digest="d")
    assert ("responsible", "kim") in r.recognized and r.unrecognized == ("zzz",)


# ---------- 새 IAM 정책 판(-r1): 허용 태그 목록에 `responsible`만 더했다 ----------
POLICIES = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
REVISIONS = [("IAM정책-시작용-v03.json", "IAM정책-시작용-v03-r1.json"), ("IAM정책-v04.json", "IAM정책-v04-r1.json"),
             ("IAM정책-v05.json", "IAM정책-v05-r1.json")]


def _tag_key_lists(node):
    """정책 JSON 안의 모든 `aws:TagKeys` 허용 목록(문서 순서)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "aws:TagKeys" and isinstance(v, list):
                yield v
            else:
                yield from _tag_key_lists(v)
    elif isinstance(node, list):
        for v in node:
            yield from _tag_key_lists(v)


def _without_responsible(node):
    if isinstance(node, dict):
        return {k: (_strip(v) if k == "aws:TagKeys" and isinstance(v, list) else _without_responsible(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [_without_responsible(v) for v in node]
    return node


def _strip(keys):
    return [k for k in keys if k != "responsible"]


@pytest.mark.parametrize("old,new", REVISIONS)
def test_the_new_policy_revision_differs_from_the_original_only_by_the_responsible_key(old, new):
    before = json.loads((POLICIES / old).read_text(encoding="utf-8"))
    after = json.loads((POLICIES / new).read_text(encoding="utf-8"))
    assert _without_responsible(after) == before                       # 그 밖의 줄은 한 글자도 다르지 않다
    assert not any("responsible" in keys for keys in _tag_key_lists(before))   # 원본은 그대로(고정 해시 시험이 의존)


@pytest.mark.parametrize("old,new", REVISIONS)
def test_every_allow_list_that_names_the_old_tag_names_the_new_one_in_the_revision(old, new):
    lists = [keys for keys in _tag_key_lists(json.loads((POLICIES / new).read_text(encoding="utf-8"))) if "owner" in keys]
    assert lists, "옛 이름을 허용하던 목록이 있어야 이 시험이 뜻을 가진다"
    assert all("responsible" in keys and keys.count("responsible") == 1 for keys in lists)
    assert all("owner" in keys for keys in lists)                      # 옛 이름도 계속 허용(4단계 전까지 둘 다 쓸 수 있어야 한다)


def test_the_display_line_shows_the_tag_name_actually_attached(world, monkeypatch):
    from server_guard.provision import format_provision_request
    from datetime import timedelta
    for switch, key in ((False, "owner"), (True, "responsible")):
        monkeypatch.setattr(tag_keys, "WRITE_RESPONSIBLE_TAG", switch)
        plan = _plan(world)
        now = world.clock.now()
        text = format_provision_request(plan, now, now + timedelta(hours=1))
        assert f"책임: {key}=a-ssi" in text
