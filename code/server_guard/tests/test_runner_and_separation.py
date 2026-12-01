from datetime import timedelta

from server_guard.clock import SimClock
from server_guard.fake_cloud import FakeCloud
from server_guard.port import CloudTimeout
from server_guard.runner import CONFIGS, run_all, run_one
from server_guard.separation import compare
from server_guard.wrappers import FaultInjectingCloud


def test_runner_full_gate_has_zero_unsafe_deletes_and_baselines_do_not():
    agg, totals = run_all(60)
    assert totals["full_gate"]["unsafe_deletes"] == 0
    assert totals["no_gate"]["unsafe_deletes"] > totals["approval_only"]["unsafe_deletes"] > 0
    for c in CONFIGS:                                                  # 안전한 요청은 모든 구성에서 실행돼야 한다(과잉 보류 0)
        assert totals[c]["safe_executed"] == totals[c]["safe_requests"] > 0


def test_runner_is_deterministic_for_same_seed():
    key = lambda rows: [(t.rid, t.stratum, ex) for t, ex in rows]
    assert key(run_one(7, "full_gate")) == key(run_one(7, "full_gate"))


def test_fault_can_be_bound_to_one_resource_so_call_order_does_not_decide_the_victim():
    clock = SimClock(); fake = FakeCloud(clock)
    a, b = fake.add_volume(), fake.add_volume()
    cloud = FaultInjectingCloud(fake); cloud.inject("delete", "timeout_before", resource_id=b)
    cloud.delete(a)                                                    # a는 영향 없음
    try:
        cloud.delete(b); raise AssertionError("b에서 장애가 나야 한다")
    except CloudTimeout:
        pass


def test_single_vs_separated_recovers_from_agent_restart_differently_and_outage_does_not_break_safety():
    rows = {(o.fault, o.arch): o for o in compare()}
    assert rows[("none", "single")].minutes_to_allow == rows[("none", "separated")].minutes_to_allow == 20
    assert (rows[("agent_restart", "single")].minutes_to_allow, rows[("agent_restart", "single")].checks_started) == (25, 2)
    assert (rows[("agent_restart", "separated")].minutes_to_allow, rows[("agent_restart", "separated")].checks_started) == (20, 1)
    assert all(o.final == "ALLOW" and o.minutes_to_allow >= 20 for o in rows.values())   # 검사가 끝나기 전엔 어떤 구성도 허용하지 않는다



def test_runner_keeps_intents_in_files_per_run_and_seed(tmp_path):
    """D-067 ① — 대량 시뮬레이션도 삭제 의도·승인 선점을 파일에 남긴다(구성·시드별 파일). 결과는 메모리 때와 같다."""
    import json
    agg, totals = run_all(4, tmp_path)
    files = sorted(p.name for p in tmp_path.glob("*.json"))
    assert files and set(files) <= {f"full_gate-{s:04d}.json" for s in range(4)}  # 실행기를 거치는 구성만, 선점이 있었던 시드만 파일이 생긴다
    done = sum(1 for f in tmp_path.glob("*.json") for e in json.loads(f.read_text(encoding="utf-8")) if e["phase"] == "done")
    assert done == totals["full_gate"]["safe_executed"] + totals["full_gate"]["unsafe_deletes"] > 0
