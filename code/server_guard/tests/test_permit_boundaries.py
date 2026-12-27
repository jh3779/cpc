"""허가 표 1-c. 직접 삭제와 발급·확정 지점의 추가는 검토를 거친다."""
import ast
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from permit_helpers import rollback_permit
from server_guard.executor import rollback_targets_match
from server_guard.permit import PermitKind
from server_guard.port import NotFound


def sites(module, source):
    class Scan(ast.NodeVisitor):
        owner = ""
        def visit_FunctionDef(self, node):
            previous, self.owner = self.owner, node.name
            self.generic_visit(node)
            self.owner = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ImportFrom(self, node):
            if (node.module or "").split(".")[-1] in {"permit", "permit_db"}:
                for name in node.names:
                    if name.name in {"*", "DurablePermitStore", "MemoryPermitStore", "_MapStore", "SharedPermitStore"} or name.name.startswith("issue_"):
                        found[module, self.owner, name.name] += 1

        def visit_Attribute(self, node):
            if node.attr == "confirm" and isinstance(node.value, ast.Name) and node.value.id == "args":
                return  # 자연어 실험 CLI의 입력 필드
            if node.attr in {"delete", "issue_or_get", "confirm", "DurablePermitStore", "MemoryPermitStore",
                             "_MapStore", "SharedPermitStore"}:
                found[module, self.owner, node.attr] += 1
            self.generic_visit(node)

        def visit_Call(self, node):
            if (isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant) and node.args[1].value in {"delete", "confirm", "issue_or_get"}):
                found[module, self.owner, node.args[1].value] += 1
            self.generic_visit(node)

    found = Counter()
    Scan().visit(ast.parse(source))
    return found


ROOT = Path(__file__).resolve().parents[1] / "src/server_guard"
SHARED = ROOT / "shared_claims.py"


def test_direct_calls_are_frozen():
    observed = Counter()
    for path in ROOT.glob("*.py"):
        observed.update(sites(path.stem, path.read_text(encoding="utf-8")))
    allowed = Counter({
        ("executor", "", "DurablePermitStore"): 1,
        ("executor", "", "MemoryPermitStore"): 1,
        ("permit_db", "", "_MapStore"): 1,
        ("gate", "decide_delete", "issue_or_get"): 1,
        ("executor", "_execute_delete", "confirm"): 1,
        ("web_backend", "confirm_extra", "confirm"): 1,
        ("executor", "_dispatch_delete", "delete"): 1,
        ("a2a_aws", "_delete_logged", "delete"): 1,
        ("a2a_aws", "delete", "delete"): 1,
        ("a2a_aws", "run_aws_once", "delete"): 1,
        ("gcp_live", "direct_sa_delete", "delete"): 1,
        ("l2_start_check", "_delete_kind", "delete"): 1,
        ("l2_start_check", "_drain_instances", "delete"): 1,
        ("ncp_cloud", "_discard_temp_volume", "delete"): 1,
        ("org_session", "delete", "delete"): 1,          # 실행기가 넘긴 재확인 함수가 없으면 여기까지 오지 않는다(test_org_session)
        ("runner", "run_one", "delete"): 2,
        ("web_backend", "_resolve_temp", "delete"): 1,
        ("web_backend", "work", "delete"): 1,
        ("webapp_flow", "run_mock", "delete"): 1,
        ("wrappers", "delete", "delete"): 1,
    })
    if SHARED.is_file():  # #476과 합친 트리에서는 내부 위임 한 곳만 추가된다.
        allowed["shared_claims", "delete", "delete"] = 1
    assert observed == allowed, (observed - allowed, allowed - observed)


@pytest.mark.parametrize("source", ["from .permit import DurablePermitStore as db", "x = store.issue_or_get",
                                    "cloud.delete(rid)", "getattr(store, 'confirm')(pid)", "import server_guard.permit as p; p.MemoryPermitStore()",
                                    "from .permit import _MapStore", "from .permit_db import SharedPermitStore",
                                    "import server_guard.permit_db as p; p.SharedPermitStore(db)"])
def test_new_sites_are_detected(source):
    assert sites("outside", source)


@pytest.mark.parametrize("fault", ["changed", "missing", "identity", "absent", "ok"])
def test_rollback_checks_the_last_resource_before_accepting_the_set(fault):
    class Cloud:
        def get(self, rid):
            if rid == "b" and fault == "absent":
                raise NotFound(rid)
            tags = {"provision-id": "plan-1"}
            if rid == "b" and fault == "changed":
                tags["provision-id"] = "other"
            if rid == "b" and fault == "missing":
                tags.clear()
            return SimpleNamespace(id="a" if fault == "identity" else rid, tags=tags)

    permit = rollback_permit()
    assert rollback_targets_match(Cloud(), permit, "plan-1", ("a", "b")) is (fault == "ok")   # 고장 난 자원이 마지막이어야 첫 자원만 보는 코드가 걸린다
    assert rollback_targets_match(Cloud(), permit, "plan-1", ("b", "a")) is (fault == "ok")
    assert not rollback_targets_match(Cloud(), permit, "other", ("a", "b"))
    assert not rollback_targets_match(Cloud(), permit, "plan-1", ("a", "a", "b"))


class _OwnedByPlan:
    """어떤 자원을 물어도 계획 `plan-1`의 것이라고 답한다. 거절이 나오면 허가 쪽 조건 때문이다."""

    def get(self, rid):
        return SimpleNamespace(id=rid, tags={"provision-id": "plan-1"})


def _accepted(permit):
    return rollback_targets_match(_OwnedByPlan(), permit, "plan-1", ("a", "b"))


@pytest.mark.parametrize("over", [
    {"kind": next(k for k in PermitKind if k is not PermitKind.ROLLBACK_REVIEW)}, {"action": "stop"},
    {"bound": {"plan_id": "plan-2", "selected_resource_ids": ["a", "b"]}},
], ids=["kind", "action", "bound_plan"])
def test_rollback_refuses_a_permit_issued_for_something_else(over):
    permit = rollback_permit()
    assert _accepted(permit)
    fields = {name: getattr(permit, name) for name in ("kind", "action", "resource_ids", "bound")}
    assert not _accepted(SimpleNamespace(**{**fields, **over}))      # `Permit`이 만들 때 막는 조합도 이 함수가 따로 거절해야 한다


@pytest.mark.skipif(not SHARED.is_file(), reason="#476 공용 선점 모듈이 있는 조합에서만 위임을 검증한다")
@pytest.mark.parametrize("accepted", [True, False])
def test_shared_claim_is_acquired_before_forwarding_delete(accepted):
    from server_guard.port import NotPermitted
    from server_guard.shared_claims import ClaimingCloud, resource_key

    events = []

    def acquire(key):
        events.append(("acquire", key))
        if not accepted:
            raise NotPermitted("not claimed")
        return "ticket"

    claims = SimpleNamespace(acquire=acquire, finished=lambda ticket: events.append(("finish", ticket)),
                             ensure_current=lambda ticket, key: events.append(("check", ticket, key)))
    inner = SimpleNamespace(delete=lambda rid, kind: events.append(("delete", rid, kind)))
    cloud = ClaimingCloud(inner, claims, "engine/p1")
    expected = [("acquire", resource_key("engine/p1", "target"))]
    if accepted:
        cloud.delete("target", kind="volume")
        # 선점 응답 뒤에 점유·세대·동결을 한 번 대조하고 나서 위임한다.
        expected.extend([("check", "ticket", resource_key("engine/p1", "target")),
                         ("delete", "target", "volume"), ("finish", "ticket")])
    else:
        with pytest.raises(NotPermitted):
            cloud.delete("target", kind="volume")
    assert events == expected
