"""추가 자원 확인 API(`/api/cleanup/{plan_id}/extra`) — 기능명세서(#330) 4절·7절. HTTP 계층에서 본다(판단 로직은 test_extra_resources*.py, 세션 연결은 test_extra_web_backend.py).

실제 AWS를 부르지 않는다: engine 모드의 가상 무대(`engine_world(with_extra=True)`)에는 CPC가 만든 자원들과 만들지 않은 볼륨 하나(`env=test`, `owner=someone`)가 있다."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_backend as wb  # noqa: E402

ORIGIN = {"origin": "http://localhost:5173"}
PID = "plan-extra-1"


def client(monkeypatch, mode="engine"):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: mode} if mode != "mock" else {}))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def guard():
    return {"expected_mode": "engine", "server_instance": api.BACKEND.instance}


def retag(item, value="lee"):
    """사람이 콘솔에서 태그를 바꾼 것처럼 가짜 클라우드를 직접 고친다(정책 덮개는 이 쓰기를 막는다)."""
    api.BACKEND.cleanup.session(PID).cloud._inner.set_tag(item["resourceId"], "owner", value)


def listing(c, pid=PID):
    r = c.get(f"/api/cleanup/{pid}/extra")
    assert r.status_code == 200, r.text
    return r.json()


def confirm(c, item, choice, pid=PID, digest=None, **over):
    body = {"resourceId": item["resourceId"], "kind": item["kind"], "choice": choice, "digest": item["digest"] if digest is None else digest, **guard(), **over}
    return c.post(f"/api/cleanup/{pid}/extra", json=body, headers=ORIGIN)


def the_extra(c, pid=PID):
    items = listing(c, pid)["items"]
    assert len(items) == 1
    return items[0]


def test_the_list_shows_the_extra_with_its_evidence_and_blocks_the_backup(monkeypatch):
    c = client(monkeypatch)
    body = listing(c)
    item = the_extra(c)
    assert item["kind"] == "volume" and item["status"] == "unconfirmed" and item["decision"] is None
    assert item["tags"] == [["env", "test"], ["owner", "someone"]] and item["unrecognizedTagKeys"] == []
    assert isinstance(item["digest"], str) and item["digest"]
    assert body["backupBlocked"] is True and body["unreadableKinds"] == []


def test_an_unconfirmed_extra_is_not_a_delete_candidate_in_the_plan_or_the_approval(monkeypatch):
    c = client(monkeypatch)
    item = the_extra(c)
    rows = {r["id"]: r for r in c.get(f"/api/cleanup/{PID}").json()["resources"]}
    assert rows[item["resourceId"]]["plan"] == wb.LABEL_KO["ask_owner"]                      # 「사람 확인」 — 삭제 후보가 아니다
    section = {x["label"]: x["value"] for x in c.get(f"/api/cleanup/{PID}/approval").json()["deleteSection"]}
    assert not any(item["resourceId"] in name for name in section["삭제"])


def test_the_backup_is_refused_by_the_server_even_when_the_screen_is_bypassed(monkeypatch):
    c = client(monkeypatch)
    listing(c)
    r = c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN)
    assert r.status_code == 409
    assert c.get(f"/api/cleanup/{PID}").json()["backupState"] == "idle"


def test_keeping_unblocks_the_backup_and_the_extra_never_gets_deleted(monkeypatch):
    c = client(monkeypatch)
    item = the_extra(c)
    r = confirm(c, item, "keep")
    assert r.status_code == 200 and r.json()["items"][0]["status"] == "kept" and r.json()["items"][0]["decision"] == "keep" and r.json()["backupBlocked"] is False
    assert c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN).json()["backupState"] == "done"
    assert c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN).status_code == 200
    assert api.BACKEND.cleanup.session(PID).cloud.get(item["resourceId"], "volume")           # 그대로 있다


def test_a_confirmed_cleanup_goes_through_backup_approval_and_the_gate(monkeypatch):
    c = client(monkeypatch)
    item = the_extra(c)
    r = confirm(c, item, "cleanup")
    assert r.status_code == 200 and r.json()["items"][0]["status"] == "confirmed"
    rows = {x["id"]: x for x in c.get(f"/api/cleanup/{PID}").json()["resources"]}
    assert rows[item["resourceId"]]["plan"] == wb.ACTION_KO["delete"]                        # 「1. 삭제할 것과 남길 것」에 합류
    assert c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN).json()["backupState"] == "done"
    assert c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN).status_code == 200
    result = {x["resource"]: x for x in c.get(f"/api/cleanup/{PID}/result").json()["rows"]}
    assert result[wb.kind_and_id("volume", item["resourceId"])]["status"] == "삭제 확인 완료"


def test_a_stale_digest_is_a_409_and_the_list_then_shows_the_changed_tags(monkeypatch):
    c = client(monkeypatch)
    item = the_extra(c)
    retag(item)
    assert confirm(c, item, "cleanup").status_code == 409
    fresh = the_extra(c)
    assert fresh["digest"] != item["digest"] and fresh["decision"] is None and ["owner", "lee"] in fresh["tags"]


def test_a_tag_change_after_the_confirmation_asks_again(monkeypatch):
    c = client(monkeypatch)
    item = the_extra(c)
    assert confirm(c, item, "cleanup").status_code == 200
    retag(item)
    again = the_extra(c)
    assert again["status"] == "changed" and again["decision"] is None
    rows = {x["id"]: x for x in c.get(f"/api/cleanup/{PID}").json()["resources"]}
    assert rows[item["resourceId"]]["plan"] == wb.LABEL_KO["ask_owner"]


@pytest.mark.parametrize("over,status", [({"choice": "delete"}, 400), ({"expected_mode": "mock"}, 409), ({"server_instance": "0" * 16}, 409),
                                         ({"resourceId": "vol-nope"}, 404), ({"kind": "instance"}, 404)])
def test_bad_confirmation_requests_are_refused_and_record_nothing(monkeypatch, over, status):
    c = client(monkeypatch)
    item = the_extra(c)
    assert confirm(c, item, over.pop("choice", "cleanup"), **over).status_code == status
    assert the_extra(c)["decision"] is None


def test_a_confirmation_without_the_client_guard_is_refused(monkeypatch):
    c = client(monkeypatch)
    item = the_extra(c)
    r = c.post(f"/api/cleanup/{PID}/extra", json={"resourceId": item["resourceId"], "kind": "volume", "choice": "cleanup", "digest": item["digest"]}, headers=ORIGIN)
    assert r.status_code == 409 and the_extra(c)["decision"] is None


def test_the_mock_mode_has_no_extras_and_refuses_confirmations(monkeypatch):
    c = client(monkeypatch, "mock")
    assert c.get(f"/api/cleanup/{PID}/extra").json() == {"items": [], "unreadableKinds": [], "backupBlocked": False}
    r = c.post(f"/api/cleanup/{PID}/extra", json={"resourceId": "x", "kind": "volume", "choice": "keep", "digest": "d"}, headers=ORIGIN)
    assert r.status_code == 409
