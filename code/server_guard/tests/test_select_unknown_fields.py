from copy import deepcopy

from server_guard.analyzer_rules import Evidence, Needs, ProjectProfile
from server_guard.analyzer_llm import _select_unknown_fields


def mixed_profile():
    return ProjectProfile(
        project="sample-app", kind="web_app", runtime="python",
        framework="unknown", entry="main.py", port=8000,
        needs=Needs(db="sql", db_engine="unknown", storage="unknown"),
    )


def test_some_unknown():
    assert _select_unknown_fields(mixed_profile()) == [
        "framework", "needs.db_engine", "needs.storage"
    ]


def test_all_unknown():
    assert _select_unknown_fields(ProjectProfile(project="sample")) == [
        "kind", "runtime", "framework", "entry", "port",
        "needs.db", "needs.db_engine", "needs.storage"
    ]


def test_all_known():
    p = ProjectProfile(project="sample", kind="web_app", runtime="python",
                       framework="fastapi", entry="main.py", port=8000,
                       needs=Needs(db="sql", db_engine="postgres", storage="files"))
    assert _select_unknown_fields(p) == []


def test_static_site_kind_protected():
    p = ProjectProfile(project="landing", kind="static_site")
    assert _select_unknown_fields(p) == [
        "runtime", "framework", "entry", "port", "needs.db",
        "needs.db_engine", "needs.storage"
    ]


def test_non_analysis_fields_excluded():
    p = ProjectProfile(project="unknown", evidence=[Evidence("unknown", "example.txt", "unknown")])
    result = _select_unknown_fields(p)
    assert len(result) == 8
    assert "project" not in result and "evidence" not in result


def test_profile_not_mutated():
    p = mixed_profile()
    p.evidence.append(Evidence("kind", "main.py", "main.py"))
    before = deepcopy(p)
    needs, evidence = p.needs, p.evidence
    _select_unknown_fields(p)
    assert p == before
    assert p.needs is needs and p.evidence is evidence


def test_stable_order_and_independent_result():
    p = mixed_profile()
    first = _select_unknown_fields(p)
    second = _select_unknown_fields(p)
    assert first == second == ["framework", "needs.db_engine", "needs.storage"]
    assert first is not second
    first.clear()
    assert _select_unknown_fields(p) == second
