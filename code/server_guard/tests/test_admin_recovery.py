from uuid import uuid4
import pytest
from server_guard.admin_recovery import project_admin_event, reconstruct_admin


def test_provider_actions_rebuild_only_the_target_team():
    school, team = uuid4(), uuid4()
    provider = "service"
    rows = []
    for generation, action in enumerate(("admin_replaced", "admin_recovered"), 1):
        event = dict(subject_org_id=school, actor_org_id=provider, operation=action,
                     team_id=team, event_id=uuid4(), generation=generation, result="completed",
                     actor="human", actor_id=uuid4(), role_session_name="private", details={"nested": [{"tags": {"owner": "private"}}]})
        assert project_admin_event(event, provider) is None
        copy = project_admin_event(event, school)
        assert "private" not in repr(copy) and str(event["actor_id"]) not in repr(copy)
        assert (copy.actor, copy.actor_org_id) == ("human", "service")
        internal = project_admin_event(dict(event, actor_org_id=school), school)
        assert internal.actor_org_id == school and internal.actor_id == event["actor_id"]
        assert internal.role_session_name == "private" and internal != copy
        rows.append(copy)

    def restore(records):
        return reconstruct_admin(records, school, team, verified_generation=2,
                                 resolve_member=lambda row: "new" if row == rows[-1] else None)
    assert restore(rows) == "new"
    for broken in [[], rows[:1], rows[1:], rows[::-1], rows * 2]:
        with pytest.raises(ValueError):
            restore(broken)


def test_replay_and_conflict_do_not_expand_authority():
    from server_guard.admin_recovery import index_admin_events
    org, team = uuid4(), uuid4()
    event = dict(subject_org_id=org, team_id=team, actor="policy", actor_id="system", actor_org_id="service", operation="admin_recovered", generation=1,
                 event_id=uuid4(), result="completed", details={"responsible": "private"})
    rows = index_admin_events([event, event, dict(event, result="denied")], org, team)
    assert len(rows) == 1 and "private" not in repr(rows)
    for change in (dict(operation="admin_replaced"), dict(event_id=uuid4()), dict(generation=True)):
        with pytest.raises(ValueError):
            index_admin_events([event, dict(event, **change)], org, team)
    with pytest.raises(ValueError):
        reconstruct_admin(rows, org, team, verified_generation=1, resolve_member=lambda row: None)


@pytest.mark.parametrize("kind", ["human", "policy", "bot", "agent", "llm", "rule"])
def test_external_copy_has_no_person_or_session_fields(kind):
    from dataclasses import asdict
    org, other, principal = uuid4(), uuid4(), uuid4()
    event = dict(subject_org_id=org, team_id=uuid4(), operation="admin_recovered", generation=1,
                 event_id=uuid4(), result="completed", actor=kind, actor_org_id="service",
                 actor_id=principal if kind == "human" else "system", requester_actor_id=uuid4(),
                 role_session_name="private-session", details={"tags": {"owner": "private-tag"}})
    row = asdict(project_admin_event(event, org))
    assert row["actor"] == kind and row["actor_org_id"] == "service"
    assert not ({"actor_id", "requester_actor_id", "role_session_name", "details"} & row.keys())
    assert "private" not in str(row)
    if kind == "human":
        foreign = asdict(project_admin_event(dict(event, actor_org_id=other), org))
        assert foreign == dict(row, actor_org_id="external")
        inside = asdict(project_admin_event(dict(event, actor_org_id=org), org))
        assert inside["actor_id"] == principal and inside["actor_org_id"] == org
        assert str(event["requester_actor_id"]) not in str(inside) and "private-tag" not in str(inside)
    else:
        with pytest.raises(ValueError):
            project_admin_event(dict(event, actor_org_id=other), org)
    with pytest.raises(ValueError):
        project_admin_event(dict(event, actor="private"), org)


def _internal_event(org):
    return dict(subject_org_id=org, team_id=uuid4(), operation="admin_recovered", generation=1,
                event_id=uuid4(), result="completed", actor="human", actor_org_id=org,
                actor_id="member_opaque", role_session_name="session/name")


@pytest.mark.parametrize("session", ["session/name", "s", "session/" + "x" * 80, None])
def test_issuer_values_are_preserved_only_for_internal_actors(session):
    from dataclasses import asdict
    from server_guard.admin_recovery import index_admin_events

    org = uuid4()
    event = dict(_internal_event(org), role_session_name=session)
    row, = index_admin_events([event, dict(event)], org, event["team_id"])
    assert (row.actor_id, row.role_session_name) == ("member_opaque", session)
    for source in ("service", uuid4()):
        copy = asdict(project_admin_event(dict(event, actor_org_id=source), org))
        assert "actor_id" not in copy and "role_session_name" not in copy


@pytest.mark.parametrize("value", ["service", "all", "global", "system", "external", "unmapped", "", " ", None, 1, {}])
def test_reserved_or_missing_human_id_is_rejected(value):
    org = uuid4()
    with pytest.raises(ValueError, match="human actor"):
        project_admin_event(dict(_internal_event(org), actor_id=value), org)


def test_non_text_session_is_rejected():
    org = uuid4()
    with pytest.raises(ValueError, match="role session"):
        project_admin_event(dict(_internal_event(org), role_session_name={"nested": "private"}), org)


@pytest.mark.parametrize("change", ["ok", "ambiguous", "left", "other", "old", "duplicate", "unknown",
                                    "foreign_event", "rotated", "new_generation", "mismatch", "space",
                                    "service", "all", "global", "system", "external", "unmapped"])
def test_authoritative_recovery_requires_one_current_target(change):
    from dataclasses import replace
    from server_guard.admin_recovery import AdminHead, AdminTarget, verify_admin_history

    org, team, event_id = uuid4(), uuid4(), uuid4()
    head = AdminHead(org, team, 1, event_id, 5)
    event = dict(_internal_event(org), team_id=team, event_id=event_id, actor_org_id="service", ref="first")
    events = [dict(event, subject_org_id=uuid4()), event, dict(event)]
    if change == "duplicate":
        events[-1].update(actor_id="member_other", ref="second")
    if change == "foreign_event":
        events = events[:1]
    if change == "mismatch":
        head = replace(head, event_id=uuid4())
    candidate = AdminTarget(head, "target_member", True)
    candidates = {
        "ambiguous": [candidate, candidate], "left": [replace(candidate, active=False)],
        "other": [replace(candidate, head=replace(head, org=uuid4()))],
        "old": [replace(candidate, head=replace(head, membership_version=4))],
        **{value: [replace(candidate, member=value)]
           for value in ("service", "all", "global", "system", "external", "unmapped")},
        "space": [replace(candidate, member="target_member ")],
        "unknown": [],
    }.get(change, [candidate])
    final = {"rotated": replace(head, membership_version=6), "new_generation": replace(head, generation=2)}.get(change, head)
    heads = iter([head, final])

    def run():
        return verify_admin_history(events, org, team, read_head=lambda *_: next(heads),
                                    source_ref=lambda e: e["ref"], resolve_targets=lambda *_: candidates)

    if change == "ok":
        assert run() == candidate
        assert candidate.member != event["actor_id"] and candidate.member not in repr(candidate)
    else:
        with pytest.raises(ValueError):
            run()
