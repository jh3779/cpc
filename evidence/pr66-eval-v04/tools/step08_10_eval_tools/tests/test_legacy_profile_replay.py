import pytest
from profile_replay import ProfileRecorder, ProfileReplay, prompt_hash


def recorder(fn, approved=True):
    return ProfileRecorder(fn, model="synthetic", model_version="test-v1", sample_id="test", round_no=1, synthetic_approved=approved)


def test_record_and_replay_exact_hash():
    r=recorder(lambda prompt: {"suggestions":[]})
    assert r("test prompt")=={"suggestions":[]}
    assert r.records[0]["prompt_hash"]==prompt_hash("test prompt")
    assert r.records[0]["model_version"]=="test-v1"
    assert "called_at" in r.records[0]
    assert ProfileReplay(r.records)("test prompt")=={"suggestions":[]}
    with pytest.raises(ValueError,match="replay_prompt_mismatch"):
        ProfileReplay(r.records)("other prompt")


def test_refuse_record_without_explicit_flag():
    with pytest.raises(ValueError): recorder(lambda _:None,False)


def test_record_failure_without_message():
    def fail(_): raise SystemExit("synthetic confidential error")
    r=recorder(fail)
    with pytest.raises(SystemExit): r("test")
    assert r.records[0]["status"]=="call_failed"
    assert "synthetic confidential error" not in repr(r.records)
    with pytest.raises(RuntimeError): ProfileReplay(r.records)("test")
