"""시연용 공용 DB를 새로 만들고 예시 데이터를 넣는다. 클라우드도 Discord도 부르지 않는다.

code/server_guard 안에서 실행한다. **빈 DB에만** 넣는다. 표가 하나라도 있으면 아무것도 바꾸지 않고 멈추므로 실제 DB에는 들어가지 않는다.
  SERVER_GUARD_DEMO_DB=sqlite:////<절대 경로>/demo.db python scripts/seed_shared_demo.py --github-id <숫자> --login <이름>
      [--today 2027-01-08] [--approver-channel <채널 ID>] [--team-channel <채널 ID>] [--discord-user <사용자 ID>]

- 만료일은 `--today`(없으면 오늘, 한국 날짜)를 기준으로 잡는다. 알림은 그날에만 맞으므로 시연하는 날짜로 만든다.
- `--github-id`의 사람이 예시 계획의 주인이다. 그 계정으로 로그인해야 계획이 보인다.
- 예시 계정에는 역할이 없다. 서버가 이 연결로 AWS를 부르려 하면 쓸 수 없는 연결로 거절된다.
- 도중에 멈추면 그 DB를 버리고 빈 DB로 다시 한다.
- 비용 계산에 쓰는 사용 기록(`usage_events`)은 아직 넣지 않는다.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.db import Database  # noqa: E402
from server_guard.detectors import BACKUP_TAG  # noqa: E402
from server_guard.discord_delivery_shared import timestamp  # noqa: E402
from server_guard.discord_notifications import SNOWFLAKE  # noqa: E402
from server_guard.discord_responses_shared import end_of_day  # noqa: E402
from server_guard.expiry_day import KST  # noqa: E402
from server_guard.model import Instance, Resource, Snapshot, Volume  # noqa: E402
from server_guard.org_connection_store import PASSED  # noqa: E402
from server_guard.plan_owner_store import SharedPlanOwners  # noqa: E402
from server_guard.resource_inventory import Registered, register_inventory  # noqa: E402
from server_guard.resource_registry import register_resource  # noqa: E402

ENV_DB = "SERVER_GUARD_DEMO_DB"                           # 서비스가 쓰는 `SERVER_GUARD_DB`를 읽지 않는다
ORG, ACCOUNT, COURSE, TEAM, MEMBER = "demo-org", "demo-account", "demo-course", "demo-team", "demo-member"
REGION = "ap-northeast-2"
SHOP, BLOG = "demo-shop", "demo-blog"                     # 계획


@dataclass(frozen=True)
class Demo:
    today: date
    plans: tuple[str, ...]
    registered: Registered


def seed(database: Database, *, github_id: int, login: str, now: datetime, approver_channel: str | None = None,
         team_channel: str | None = None, discord_user: str | None = None) -> Demo:
    """빈 DB에 표를 만들고 예시를 넣는다. 계획과 자원은 서비스가 쓰는 함수로 적는다."""
    for value in (approver_channel, team_channel, discord_user):
        if value is not None and not SNOWFLAKE.fullmatch(value):
            raise ValueError("Discord ID는 숫자여야 합니다")
    today, at = now.astimezone(KST).date(), timestamp(now)
    database.initialize_schema()
    with database.transaction() as tx:
        tx.insert("institutions", institution_id=ORG, name="예시 기관", mode="institution", tag_prefix="demo-", member_cap=30,
                  notice_pct=50, warn_pct=70, block_pct=80, stop_pct=90, auto_stop_enabled=0, created_at=at)
        tx.insert("cloud_accounts", cloud_account_id=ACCOUNT, institution_id=ORG, provider="aws", account_ref="000000000000",
                  external_id="demo-external-id", checked_at=at, check_result=PASSED, connection_version=1, region=REGION)
        tx.insert("courses", course_id=COURSE, institution_id=ORG, name="예시 과정", starts_on=(today - timedelta(days=14)).isoformat(),
                  ends_on=(today + timedelta(days=14)).isoformat())
        tx.insert("users", github_id=github_id, login=login, first_seen=at, last_seen=at, revoke_epoch=0,
                  link_version=0 if discord_user is None else 1)
        if discord_user is not None:
            tx.insert("account_links", discord_user_id=discord_user, github_id=github_id, verified_at=at)
        tx.insert("members", member_id=MEMBER, institution_id=ORG, github_id=github_id, role="student", status="active", joined_at=at,
                  membership_version=1)
        tx.insert("teams", team_id=TEAM, institution_id=ORG, course_id=COURSE, name="예시 팀", admin_generation=0,
                  approver_channel_id=approver_channel, team_channel_id=team_channel, approver_set_version=0)
        tx.insert("enrollments", enrollment_id="demo-enrollment", member_id=MEMBER, team_id=TEAM, team_role="approver", enrolled_at=at,
                  active_member_id=MEMBER)
    owners = SharedPlanOwners(database)
    for plan in (SHOP, BLOG):
        owners.set_owner(plan, github_id, login, now, member_id=MEMBER, cloud_account_id=ACCOUNT)
    found = _resources(today, now)
    for resource in found:
        day, kept = resource.tags.get("expires"), resource.tags.get("keep") == "true"
        if day is not None or kept:
            register_resource(database, cloud_account_id=ACCOUNT, location=REGION, resource_type=resource.kind, resource_id=resource.id,
                              now=now, plan_id=resource.tags["provision-id"], kept_at=now if kept else None,
                              expires_at=None if kept else end_of_day(date.fromisoformat(day)))
    return Demo(today, (SHOP, BLOG), register_inventory(database, found, cloud_account_id=ACCOUNT, location=REGION, now=now))


def _resources(today: date, now: datetime) -> list[Resource]:
    """클라우드에서 읽은 것처럼 만든 예시 자원."""
    made = now - timedelta(days=5)

    def server(number: int, plan: str | None, **tags: str) -> Instance:
        owned = {} if plan is None else {"env": "test", "provision-id": plan}
        return Instance(f"i-0de3000000000000{number}", {**owned, **tags}, made, kind="instance", instance_type="t3.micro")

    def until(days: int) -> str:
        return (today + timedelta(days=days)).isoformat()

    disk = Volume("vol-0de30000000000006", {"env": "test", "provision-id": SHOP}, made)
    return [
        server(1, SHOP, expires=until(2)),                # 만료 2일 전 알림
        server(2, SHOP, expires=until(0)),                # 만료 당일 알림
        server(3, SHOP, expires=until(-1)),               # 만료가 하루 지난 알림
        server(4, SHOP, keep="true"),                     # 「유지」를 골라 알림이 없다
        server(5, BLOG, expires=until(20)),               # 만료가 멀어 알림이 없다
        disk,                                             # 만료일 미설정
        Snapshot("snap-0de30000000000007", {"env": "test", BACKUP_TAG: "demo-backup"}, made, volume_id=disk.id, state="completed"),
        server(8, None, name="made-outside-cpc"),         # CPC 밖에서 만들어 계획을 모른다. 등록되지 않는다
    ]


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="시연용 빈 DB에 예시 데이터를 넣는다")
    parser.add_argument("--github-id", type=int, required=True)
    parser.add_argument("--login", required=True)
    parser.add_argument("--today", type=date.fromisoformat)
    parser.add_argument("--approver-channel")
    parser.add_argument("--team-channel")
    parser.add_argument("--discord-user")
    args = parser.parse_args(argv)
    url = (os.environ if env is None else env).get(ENV_DB, "").strip()
    if not url:
        print(f"{ENV_DB}에 시연용 빈 DB의 주소를 설정한다", file=sys.stderr)
        return 2
    now = datetime.now(KST) if args.today is None else datetime.combine(args.today, time(9), KST)
    try:
        demo = seed(Database(url), github_id=args.github_id, login=args.login, now=now, approver_channel=args.approver_channel,
                    team_channel=args.team_channel, discord_user=args.discord_user)
    except Exception as error:                            # DB 오류의 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
        used = isinstance(error, RuntimeError)
        print("표가 이미 있는 DB다. 아무것도 바꾸지 않았다" if used else f"예시 데이터를 넣지 못했다({type(error).__name__})", file=sys.stderr)
        return 1
    print(f"예시 데이터를 넣었다: 기준일 {demo.today}, 계획 {', '.join(demo.plans)}")
    print("만료일 미설정:", ", ".join(i for _, i in demo.registered.without_expiry))
    print("계획을 모르는 자원:", ", ".join(i for _, i in demo.registered.without_plan))
    if args.approver_channel is None:
        print("승인자 채널이 없어 만료 알림은 만들어지지 않는다(--approver-channel)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
