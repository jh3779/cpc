"""시연용 공용 DB를 새로 만들고 예시 데이터를 넣는다. 클라우드도 Discord도 부르지 않는다.

code/server_guard 안에서 실행한다. **빈 DB에만** 넣는다. 표가 하나라도 있으면 아무것도 바꾸지 않고 멈추므로 실제 DB에는 들어가지 않는다.
  SERVER_GUARD_DEMO_DB=sqlite:////<절대 경로>/demo.db python scripts/seed_shared_demo.py --github-id <숫자> --login <이름>
      [--at 2027-01-08T14:00] [--approver-channel <채널 ID>] [--team-channel <채널 ID>] [--discord-user <Discord ID>]
      [--admin <숫자> <이름> <Discord ID>]    # 이 값을 주면 --discord-user와 --team-channel도 준다

- 모든 시각은 `--at`(한국 시각, 없으면 지금)을 기준으로 잡는다. 그날이 지나면 만료 알림이, 그 시각에서 멀어지면 비용이
  달라지므로 시연하는 시각으로 만든다.
- `--github-id`의 사람이 예시 계획의 주인이고 팀의 승인자다. 그 계정으로 로그인해야 계획이 보인다. `--admin`은 같은 팀의 관리자다.
- 두 사람은 14일 전에 가입해 Discord를 연결했고, 첫 연결 뒤 24시간 대기(D-145)가 끝났다.
- `--admin`이 있으면 그 사람이 10분 전에 보낸 삭제 요청 하나가 승인을 기다린다. 알림과 답은 넣지 않는다. 실제로 보내고 눌러서 생긴다.
  관리자는 자기 요청을 승인할 수 없으므로, 승인할 사람(`--discord-user`)과 요청을 보낼 팀 채널(`--team-channel`)이 없으면 멈춘다.
- 예시 계정에는 역할이 없다. 서버가 이 연결로 AWS를 부르려 하면 쓸 수 없는 연결로 거절된다.
- 도중에 멈추면 그 DB를 버리고 빈 DB로 다시 한다.
- 사용 기록은 `demo-cost-…` 계획에만 넣는다. 만료 알림을 보여 주는 `demo-shop`의 비용은 「미확정」이다.
- 비용을 보여 주는 쪽은 사용 기록을 읽은 기간을 `PlanCosts`에 직접 넘긴다. 이 DB에는 그 기간이 없고, 넘기지 않으면 네 계획이 모두 「미확정」이다.
  계정 `demo-account`, 위치 `ap-southeast-2`에만 `--at`의 90일 전부터 비용을 보는 시각까지로 넘긴다. `demo-cost-unconfirmed`만 「미확정」이면
  맞다(`tests/test_seed_shared_demo.py`의 `_cost`).
"""
from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.db import Database, timestamp  # noqa: E402
from server_guard.detectors import BACKUP_TAG  # noqa: E402
from server_guard.discord_notifications import SNOWFLAKE  # noqa: E402
from server_guard.discord_responses_shared import end_of_day  # noqa: E402
from server_guard.expiry_day import KST  # noqa: E402
from server_guard.model import Instance, Resource, Snapshot, Volume  # noqa: E402
from server_guard.org_connection_store import PASSED  # noqa: E402
from server_guard.plan_owner_store import SharedPlanOwners  # noqa: E402
from server_guard.resource_inventory import Registered, register_inventory  # noqa: E402
from server_guard.resource_registry import register_resource  # noqa: E402
from server_guard.usage_cost import (CLOUD_AUDIT, CPC_RECORD, DELETED, INSTANCE, SNAPSHOT, STARTED, STOPPED, VOLUME,  # noqa: E402
                                     AttachedVolume, ResourceKey)
from server_guard.usage_event_store import (Record, UsageEventStore, changed, created_server, created_snapshot,  # noqa: E402
                                            created_volume, deleted_storage)

ENV_DB = "SERVER_GUARD_DEMO_DB"                           # 서비스가 쓰는 `SERVER_GUARD_DB`를 읽지 않는다
ORG, ACCOUNT, COURSE, TEAM = "demo-org", "demo-account", "demo-course", "demo-team"
MEMBER, ADMIN = "demo-member", "demo-admin"
REGION = "ap-southeast-2"
JOINED = timedelta(days=14)
STOPPED_AGO = timedelta(days=7, hours=1)                  # 다시 묻는 때(7일 뒤)가 막 지났다(D-146 ②)
STOPPED_SERVER, REQUESTED_SERVER = "i-0de30000000000009", "i-0de30000000000010"
REQUEST = "demo-delete-request"
SHOP = "demo-shop"                                        # 만료 알림을 보여 주는 계획
RUNNING, OFF, UNCONFIRMED, BACKUP = COSTS = (             # 비용을 보여 주는 계획. 켜져 있음, 꺼 둠, 「미확정」, 지운 뒤 백업만 남음
    "demo-cost-running", "demo-cost-stopped", "demo-cost-unconfirmed", "demo-cost-backup")


@dataclass(frozen=True)
class Demo:
    plans: tuple[str, ...]
    registered: Registered


def seed(database: Database, *, github_id: int, login: str, now: datetime, approver_channel: str | None = None,
         team_channel: str | None = None, discord_user: str | None = None, admin: tuple[int, str, str] | None = None) -> Demo:
    """빈 DB에 표를 만들고 예시를 넣는다. 계획과 자원은 서비스가 쓰는 함수로 적는다."""
    for value in (approver_channel, team_channel, discord_user, admin and admin[2]):
        if value is not None and not SNOWFLAKE.fullmatch(value):
            raise ValueError("Discord ID는 숫자여야 합니다")
    if admin is not None and (admin[0] == github_id or admin[2] == discord_user):
        raise ValueError("관리자는 계획 주인과 다른 사람이어야 합니다")
    if admin is not None and (discord_user is None or team_channel is None):
        raise ValueError("관리자의 삭제 요청에는 승인할 사람의 Discord ID와 팀 채널이 있어야 합니다")
    today, at, joined = now.astimezone(KST).date(), timestamp(now), timestamp(now - JOINED)
    database.initialize_schema()
    with database.transaction() as tx:
        tx.insert("institutions", institution_id=ORG, name="예시 기관", mode="academy", tag_prefix="demo-", member_cap=30,
                  notice_pct=50, warn_pct=70, block_pct=80, stop_pct=90, auto_stop_enabled=0, created_at=at)
        tx.insert("cloud_accounts", cloud_account_id=ACCOUNT, institution_id=ORG, provider="aws", account_ref="000000000000",
                  external_id="demo-external-id", checked_at=at, check_result=PASSED, connection_version=1, region=REGION)
        tx.insert("courses", course_id=COURSE, institution_id=ORG, name="예시 과정", starts_on=(today - timedelta(days=14)).isoformat(),
                  ends_on=(today + timedelta(days=14)).isoformat())
        tx.insert("teams", team_id=TEAM, institution_id=ORG, course_id=COURSE, name="예시 팀", admin_generation=0,
                  approver_channel_id=approver_channel, team_channel_id=team_channel, approver_set_version=0)
        people = [(MEMBER, github_id, login, discord_user, "approver")]
        if admin is not None:
            people.append((ADMIN, *admin, None))          # 관리자인지는 팀이 적는다. 승인자는 아니다
        for member, number, name, discord, role in people:
            linked = None if discord is None else 1
            tx.insert("users", github_id=number, login=name, first_seen=joined, last_seen=at, revoke_epoch=0, link_version=linked or 0,
                      first_link_version=linked)
            if linked:
                tx.insert("account_links", discord_user_id=discord, github_id=number, verified_at=joined)
            tx.insert("members", member_id=member, institution_id=ORG, github_id=number, role="student", status="active",
                      joined_at=joined, membership_version=1)
            tx.insert("enrollments", enrollment_id=f"{member}-enrollment", member_id=member, team_id=TEAM, team_role=role,
                      enrolled_at=joined, active_member_id=member, link_notice_confirmed_at=joined if linked else None,
                      link_notice_version=linked)
        if admin is not None:
            tx.execute("UPDATE teams SET admin_enrollment_id = ?, admin_generation = 1 WHERE team_id = ?", (f"{ADMIN}-enrollment", TEAM))
    owners = SharedPlanOwners(database)
    for plan in (SHOP, *COSTS):
        owners.set_owner(plan, github_id, login, now, member_id=MEMBER, cloud_account_id=ACCOUNT)
    found = _resources(today, now)
    for resource in found:
        day, kept = resource.tags.get("expires"), resource.tags.get("keep") == "true"
        if day is not None or kept:
            register_resource(database, cloud_account_id=ACCOUNT, location=REGION, resource_type=resource.kind, resource_id=resource.id,
                              now=now, plan_id=resource.tags["provision-id"], kept_at=now if kept else None,
                              expires_at=None if kept else end_of_day(date.fromisoformat(day)))
    registered = register_inventory(database, found, cloud_account_id=ACCOUNT, location=REGION, now=now)
    UsageEventStore(database).save(_usage(now), collected_at=now)
    _stopped_by_approver(database, github_id, now - STOPPED_AGO)
    if admin is not None:
        _delete_requested(database, admin[0], now - timedelta(minutes=10))
    return Demo((SHOP, *COSTS), registered)


def _stopped_by_approver(database: Database, github_id: int, at: datetime) -> None:
    """승인자가 대시보드에서 중지한 기록. 자동 삭제를 막고, 7일 뒤 계속 중지할지 다시 묻는다."""
    with database.transaction() as tx:
        row = tx.one("SELECT resource_no, responsibility_seq FROM resources WHERE resource_id = ?", (STOPPED_SERVER,))
        tx.insert("responses", channel="dashboard", choice="stop", applied=1, responded_at=timestamp(at), resource_no=row["resource_no"],
                  github_id=github_id, blocks_auto_delete=1, responsibility_seq=row["responsibility_seq"])
        tx.execute("UPDATE resources SET ask_again_at = ? WHERE resource_no = ?",
                   (timestamp(at + timedelta(days=7)), row["resource_no"]))


def _delete_requested(database: Database, github_id: int, at: datetime) -> None:
    """2차 승인을 기다리는 삭제 요청. 24시간 동안 답이 없으면 취소된다(D-146 ③)."""
    with database.transaction() as tx:
        number = tx.one("SELECT resource_no FROM resources WHERE resource_id = ?", (REQUESTED_SERVER,))["resource_no"]
        tx.insert("cleanup_requests", request_id=REQUEST, plan_id=SHOP, requester_github_id=github_id, policy_version="web-v1",
                  state="active", version=1, requested_at=timestamp(at), expires_at=timestamp(at + timedelta(hours=24)))
        tx.insert("cleanup_request_resources", request_id=REQUEST, resource_no=number, active_resource_no=number)


def _id(number: int) -> str:
    return f"0de3000000000{number:04d}"


def _resources(today: date, now: datetime) -> list[Resource]:
    """클라우드에서 읽은 것처럼 만든 예시 자원."""
    made = now - timedelta(days=10)

    def server(number: int, plan: str | None, **tags: str) -> Instance:
        owned = {} if plan is None else {"env": "test", "provision-id": plan}
        return Instance("i-" + _id(number), {**owned, **tags}, made, kind="instance", instance_type="t3.micro")

    def until(days: int) -> str:
        return (today + timedelta(days=days)).isoformat()

    disk = Volume("vol-" + _id(6), {"env": "test", "provision-id": SHOP}, made)
    return [
        server(1, SHOP, expires=until(2)),                # 만료 2일 전 알림
        server(2, SHOP, expires=until(0)),                # 만료 당일 알림
        server(3, SHOP, expires=until(-1)),               # 만료가 하루 지난 알림
        server(4, SHOP, keep="true"),                     # `keep=true` 태그가 있어 지금 코드가 만료를 보지 않는다
        server(9, SHOP, expires=until(5)),                # 승인자가 중지했다. 만료 알림은 아직 없다
        server(10, SHOP, expires=until(10)),              # 관리자가 삭제를 요청했다. 만료 알림은 없다
        disk,                                             # 만료일 미설정
        Snapshot("snap-" + _id(7), {"env": "test", BACKUP_TAG: "demo-backup"}, made, volume_id=disk.id, state="completed"),
        server(8, None, name="made-outside-cpc"),         # CPC 밖에서 만들어 계획을 모른다. 등록되지 않는다
        *(server(number, plan, expires=until(20)) for number, plan in enumerate(COSTS, 11)),       # 만료가 멀어 알림이 없다
        Snapshot("snap-" + _id(14), {"env": "test", "provision-id": BACKUP, "expires": until(20)}, made, volume_id="vol-" + _id(14),
                 state="completed"),
    ]


def _usage(now: datetime) -> list[Record]:
    """비용 계획의 사용 기록. 서버마다 72시간 전에 8GB 디스크 하나와 함께 만들어 켰다."""
    def ago(hours: int) -> datetime:
        return now - timedelta(hours=hours)

    records = []
    for number in range(11, 15):
        server, disk = _key(INSTANCE, number), _key(VOLUME, number)
        records += [created_server(server, ago(72), CLOUD_AUDIT, instance_type="t3.micro", public_ip=True,
                                   volumes=[AttachedVolume(disk.resource_id, True)]),
                    changed(server, STARTED, ago(72), CLOUD_AUDIT),
                    created_volume(disk, ago(72), CLOUD_AUDIT, size_gb=8, volume_type="gp3")]
    return [*records,
            changed(_key(INSTANCE, 12), STOPPED, ago(64), CLOUD_AUDIT),
            changed(_key(INSTANCE, 13), STOPPED, ago(2), CPC_RECORD),            # 클라우드 기록이 없어 「미확정」이 된다
            created_snapshot(_key(SNAPSHOT, 14), ago(25), CLOUD_AUDIT, size_gb=8),
            changed(_key(INSTANCE, 14), DELETED, ago(24), CLOUD_AUDIT),
            deleted_storage(_key(VOLUME, 14), ago(24), CLOUD_AUDIT, kept_until=ago(24))]       # 휴지통에 남지 않았다


def _key(kind: str, number: int) -> ResourceKey:
    return ResourceKey(ACCOUNT, REGION, kind, {INSTANCE: "i-", VOLUME: "vol-", SNAPSHOT: "snap-"}[kind] + _id(number))


def _korean_time(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    return at.replace(tzinfo=KST) if at.tzinfo is None else at.astimezone(KST)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="시연용 빈 DB에 예시 데이터를 넣는다")
    parser.add_argument("--github-id", type=int, required=True)
    parser.add_argument("--login", required=True)
    parser.add_argument("--at", type=_korean_time)
    parser.add_argument("--approver-channel")
    parser.add_argument("--team-channel")
    parser.add_argument("--discord-user")
    parser.add_argument("--admin", nargs=3, metavar=("GITHUB_ID", "LOGIN", "DISCORD_ID"))
    args = parser.parse_args(argv)
    if args.admin and not args.admin[0].isdigit():
        parser.error("--admin의 첫 값은 GitHub 숫자 ID다")
    if args.admin and not (args.discord_user and args.team_channel):
        parser.error("--admin을 주면 삭제 요청을 승인할 수 있게 --discord-user와 --team-channel도 준다")
    url = (os.environ if env is None else env).get(ENV_DB, "").strip()
    if not url:
        print(f"{ENV_DB}에 시연용 빈 DB의 주소를 설정한다", file=sys.stderr)
        return 2
    now = args.at or datetime.now(KST)
    admin = (int(args.admin[0]), args.admin[1], args.admin[2]) if args.admin else None
    try:
        demo = seed(Database(url), github_id=args.github_id, login=args.login, now=now, approver_channel=args.approver_channel,
                    team_channel=args.team_channel, discord_user=args.discord_user, admin=admin)
    except Exception as error:                            # DB 오류의 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
        used = isinstance(error, RuntimeError)
        print("표가 이미 있는 DB다. 아무것도 바꾸지 않았다" if used else f"예시 데이터를 넣지 못했다({type(error).__name__})", file=sys.stderr)
        return 1
    print(f"예시 데이터를 넣었다: 기준 시각 {now:%Y-%m-%d %H:%M}, 계획 {', '.join(demo.plans)}")
    print("만료일 미설정:", ", ".join(i for _, i in demo.registered.without_expiry))
    print("계획을 모르는 자원:", ", ".join(i for _, i in demo.registered.without_plan))
    if args.approver_channel is None and args.team_channel is None:
        print("승인자 채널과 팀 채널이 모두 없어 만료 알림은 만들어지지 않는다(--approver-channel, --team-channel)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
