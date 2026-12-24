from uuid import uuid4
import pytest
from server_guard.admin_recovery import project_admin_event, reconstruct_admin


def test_provider_actions_rebuild_only_the_target_team():
    provider, school, team = uuid4(), uuid4(), uuid4()
    rows = []
    for generation, action in enumerate(("admin_replaced", "admin_recovered"), 1):
        event = dict(subject_org_id=school, actor_org_id=provider, operation=action,
                     team_id=team, event_id=uuid4(), generation=generation, result="completed",
                     actor="private", details={"nested": [{"tags": {"owner": "private"}}]})
        assert project_admin_event(event, provider) is None
        copy = project_admin_event(event, school)
        assert "private" not in repr(copy) and str(provider) not in repr(copy)
        assert project_admin_event(dict(event, actor_org_id=school), school) == copy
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
    event = dict(subject_org_id=org, team_id=team, operation="admin_recovered", generation=1,
                 event_id=uuid4(), result="completed", details={"responsible": "private"})
    rows = index_admin_events([event, event, dict(event, result="denied")], org, team)
    assert len(rows) == 1 and "private" not in repr(rows)
    for change in (dict(operation="admin_replaced"), dict(event_id=uuid4()), dict(generation=True)):
        with pytest.raises(ValueError):
            index_admin_events([event, dict(event, **change)], org, team)
    with pytest.raises(ValueError):
        reconstruct_admin(rows, org, team, verified_generation=1, resolve_member=lambda row: None)
