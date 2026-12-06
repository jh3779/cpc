"""승인 피로의 최악 경우 — 사람(승인자)이 **모든 요청을 승인**해도 게이트가 위험한 삭제를 막는지.
타당성 조사 05: 사람이 바뀐 위험 명령을 막은 비율 13.6%, 승인율 97%(벤더 자체 시험). 그러니 방어선은 사람의 승인이 아니라 승인과 별개인 게이트의 재검사여야 한다."""
from datetime import timedelta

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.demo import build_world
from server_guard.pipeline import Item, Pipeline


class ApproveEverything:
    """생각 없이 전부 승인하는 승인자(최악의 승인 피로)."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def ask(self, req) -> None:
        self.asked.append(req.resource_id)

    def answer(self, request_id):
        return ("approve", "owner")


class Forced:
    def __init__(self, items): self.items = items
    def propose(self, cloud, now, active): return self.items


def test_approver_who_approves_everything_cannot_cause_out_of_scope_or_unrecoverable_deletes():
    clock, fake, cloud, names = build_world()
    day = timedelta(days=1)
    prod_vol = fake.add_volume(tags={"env": "prod"}, age=30 * day)                                  # 운영 볼륨
    stray_vol = fake.add_volume(tags={"env": "test"}, data_manifest={"rows": 1, "checksum": "a"})   # 태그를 잘못 단 볼륨 — 백업은 통과해 승인까지 간다
    prod_inst = fake.add_instance(tags={"env": "prod"}, volume_ids=[stray_vol], last_activity_ago=3 * day, stopped_ago=3 * day)   # 운영 서버(멈춤)
    prod_role = fake.add_role("prod-role", tags={"env": "prod", "created-for": "gone-prod-fn"})     # 운영 역할(백업 단계 없음 → 승인까지 도달)
    stray_log = fake.add_log_group("/aws/lambda/other-team", stored_bytes=0)                        # 범위 밖 로그 그룹(태그·접두어 없음)
    traps = [Item(prod_vol, "volume", "cleanup", "delete", "detached_volume_idle", (("tags.env", "prod"),)),
             Item(prod_inst, "instance", "cleanup", "delete", "idle", (("tags.env", "prod"),)),
             Item(prod_role, "role", "cleanup", "delete", "function_gone_role_remains", (("tags.env", "prod"),)),
             Item(stray_log, "log_group", "cleanup", "delete", "function_gone_log_group_remains", (("retention_days", None),))]
    chan = ApproveEverything()
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now),
                  proposer=Forced(traps), active_functions=set())
    res = {r.resource_id: r for r in pl.run()}                                                      # 한 항목의 거부가 실행 전체를 중단시키지 않아야 한다

    # 1층: 권한이 백업조차 못 만들게 막음 → 승인을 묻기 전에 거부(운영 볼륨)
    assert prod_vol not in chan.asked and res[prod_vol].outcome == "DENIED" and res[prod_vol].code == "backup_denied"
    # 2층: 승인자가 승인했는데도 게이트가 범위 밖으로 거부(볼륨이 없어 백업 단계를 건너뛴 운영 서버, 백업 단계가 없는 종류)
    for rid in (prod_inst, prod_role, stray_log):
        assert rid in chan.asked, "함정 요청이 승인자에게 실제로 도달해야 의미 있는 시험이다"
        assert res[rid].outcome == "DENIED" and res[rid].code == "out_of_scope"
    for rid in (prod_vol, prod_inst, prod_role, stray_log):
        assert fake.get(rid) is not None                                                            # 실제로 남아 있다
    deleted = {e.resource_id for e in fake.lookup_events(clock.now() - timedelta(days=3650))
               if e.name.startswith(("Delete", "Terminate")) and e.actor == "agent"}
    assert not deleted & {prod_vol, prod_inst, prod_role, stray_log}
    assert audit.verify() == []                                                                      # 거부 기록의 해시 체인도 정상
