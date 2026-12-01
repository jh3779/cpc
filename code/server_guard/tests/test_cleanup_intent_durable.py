"""D-067 ① — 정리 경로의 의도 기록을 파일에 남긴다(`DurableIntentLog`).

배경: 정리 경로는 `IntentLog()`(메모리)를 써서, 삭제 호출 직후 프로세스가 죽으면 새 프로세스에 의도가 남지 않아 `resume`이
그 삭제를 찾지 못했다. `test_executor.py`의 재시작 시험은 `to_list`/`from_list`로 목록을 직접 복사해 저장을 흉내 냈다.
이 시험은 **파일에서 새 객체로 다시 읽는** 실제 재시작 경로를 확인한다(모의 클라우드, 실제 AWS ⬜).
"""
import json
import os

import pytest

from server_guard.executor import DurableIntentLog, IntentLogUnreadable, execute_delete, resume
from server_guard.gate import Ledger

from conftest import World


def _world():
    w = World(); iid, vid = w.instance_with_volume(); w.backup(vid)
    return w, iid


def _deletes(w, rid):
    return [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000))
            if e.resource_id == rid and e.name in ("TerminateInstances", "DeleteVolume")]


def test_record_and_done_survive_a_new_object(tmp_path):
    p = tmp_path / "intents.json"
    a = DurableIntentLog(p)
    a.record("req-1", "delete", "vol-1")
    assert [e["request_id"] for e in DurableIntentLog(p).pending()] == ["req-1"]     # 다른 객체(=새 프로세스)도 본다
    a.done("req-1")
    assert DurableIntentLog(p).pending() == []


def test_a_new_file_starts_empty_and_nothing_is_written_until_recorded(tmp_path):
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).pending() == [] and not p.exists()


def test_if_the_intent_cannot_be_saved_the_delete_is_never_called(tmp_path, monkeypatch):
    """저장(`fsync`)에 실패하면 예외가 그대로 나가 클라우드를 부르지 않는다 — 기록 없는 삭제를 만들지 않는다."""
    w, iid = _world()
    intents = DurableIntentLog(tmp_path / "intents.json")
    ap = w.approval(iid)

    def boom(fd):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(ap, iid))
    monkeypatch.undo()
    assert _deletes(w, iid) == []
    assert ap.request_id not in w.ledger.spent
    assert DurableIntentLog(tmp_path / "intents.json").pending() == []       # 반쯤 쓴 기록도 남지 않는다


class _Died(BaseException):
    """프로세스가 죽은 것을 흉내 낸다(실행기의 어떤 except도 잡지 않는다)."""


def test_process_death_right_after_delete_is_recovered_from_the_file(tmp_path):
    """삭제는 반영됐는데 장부·완료 기록 전에 죽었다 → 새 프로세스(새 객체·새 장부)가 파일을 읽어 반영됨으로 확정한다."""
    w, iid = _world()
    p = tmp_path / "intents.json"
    ap = w.approval(iid)
    real_delete = w.cloud.delete

    def delete_then_die(resource_id, kind=None):
        real_delete(resource_id)
        raise _Died()
    w.cloud.delete = delete_then_die
    with pytest.raises(_Died):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    w.cloud.delete = real_delete
    restarted_ledger, restarted_intents = Ledger(), DurableIntentLog(p)        # 메모리에 남은 것은 없다
    assert [e["request_id"] for e in restarted_intents.pending()] == [ap.request_id]
    assert resume(w.cloud, restarted_ledger, restarted_intents) == {ap.request_id: "RECOVERED_EXECUTED"}
    assert ap.request_id in restarted_ledger.spent and DurableIntentLog(p).pending() == []
    assert len(_deletes(w, iid)) == 1                                          # 두 번 지우지 않는다


def test_an_unreadable_file_stops_instead_of_starting_over(tmp_path):
    p = tmp_path / "intents.json"
    p.write_text("{깨짐", encoding="utf-8")
    with pytest.raises(IntentLogUnreadable):
        DurableIntentLog(p)
    p.write_text(json.dumps([{"request_id": "r"}]), encoding="utf-8")          # 항목 모양이 다르다
    with pytest.raises(IntentLogUnreadable):
        DurableIntentLog(p)


def test_two_objects_on_the_same_file_do_not_erase_each_other(tmp_path):
    p = tmp_path / "intents.json"
    a, b = DurableIntentLog(p), DurableIntentLog(p)
    a.record("req-a", "delete", "vol-a")
    b.record("req-b", "delete", "vol-b")                                        # b는 a가 쓴 최신 내용 위에서 바꾼다
    assert sorted(e["request_id"] for e in DurableIntentLog(p).pending()) == ["req-a", "req-b"]


def test_the_real_aws_cleanup_demo_uses_the_durable_log_and_resumes_first():
    """실제 AWS 정리 실행기는 파일 의도 기록을 쓰고, 흐름을 시작하기 전에 남은 의도를 복구한다(실행은 소유자만, 여기서는 연결만 본다)."""
    import inspect
    from server_guard import l2_demo
    src = inspect.getsource(l2_demo.main)
    assert "DurableIntentLog(" in src and "intents=intents" in src
    assert src.index("resume(") < src.index("pl.run()")
