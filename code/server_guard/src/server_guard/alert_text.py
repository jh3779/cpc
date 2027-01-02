"""알림 글에 함께 쓰는 이름표와 조각. 만료 알림(`expiry_alerts`)과 방치 알림(`idle_alerts`)이 쓴다."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

_LINK_PLAN = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}")     # 운영 화면이 받는 계획 ID(`api._OPS_PLAN_ID`)
SERVER_ICON = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,20}>")       # Discord에 등록한 그림을 글에 넣는 모양
CLEANUP_BUTTON = "운영 화면에서 정리하기"
UNKNOWN = "확인하지 못함"
_NAME_MAX = 60
REGIONS = {"ap-northeast-2": "서울", "ap-southeast-2": "시드니", "asia-northeast3": "서울"}       # 없으면 리전 코드를 그대로 적는다


@dataclass(frozen=True)
class Cloud:
    """클라우드마다 다른 이름. 처음에 연결한 클라우드(`cloud_accounts.provider`)로 고른다."""
    where: str
    account: str
    tags: tuple[str, str]                 # 자원에 붙이는 표시의 이름에 「이/가」, 「은/는」을 붙인 말
    prefix: dict[str, str]                # 자원 이름 앞에 붙는 말
CLOUDS = {"aws": Cloud("AWS", "계정", ("태그가", "태그는"), {"instance": "EC2 ", "volume": "EBS ", "snapshot": "EBS "}),
           "gcp": Cloud("GCP", "프로젝트", ("라벨이", "라벨은"), {"instance": "Compute Engine ", "volume": "Compute Engine "})}
ANY_CLOUD = Cloud("클라우드", "계정", ("태그가", "태그는"), {})


@dataclass(frozen=True)
class Person:
    text: str                             # 멘션이나 GitHub 계정 이름
    discord: tuple[str, ...] = ()
    known: bool = True                    # 기록이 있는가


def person_of(tx, github_id: int | None) -> Person:
    """확인을 마친 Discord 계정을 모두 멘션한다. 한 사람이 여러 계정을 연결할 수 있다."""
    if github_id is None:
        return Person(UNKNOWN, known=False)
    found = tx.all("SELECT discord_user_id FROM account_links WHERE github_id = ? AND verified_at IS NOT NULL "
                   "ORDER BY verified_at, discord_user_id", (github_id,))
    linked = tuple(row["discord_user_id"] for row in found)
    if linked:
        return Person(" ".join(f"<@{discord}>" for discord in linked), linked)
    user = tx.one("SELECT login FROM users WHERE github_id = ?", (github_id,))
    return Person(f"GitHub 계정 `{user['login'].replace('`', '')}`" if user and user["login"] else UNKNOWN)


def person_text(person: Person) -> str:
    return person.text if person.discord or not person.known else f"{person.text}(Discord 연결 안 됨)"


def short_day(day: date) -> str:
    return f"{day.month}월 {day.day}일"


def weekday(day: date) -> str:
    return "월화수목금토일"[day.weekday()]


def plain(name: str) -> str:
    """사람이 정한 이름이 줄이나 글자 모양을 바꾸지 못하게 한다."""
    name = " ".join(name.split())
    return re.sub(r"([\\*_~`|<>\[\]#@])", r"\\\1", name if len(name) <= _NAME_MAX else name[:_NAME_MAX - 1] + "…")


def ops_link(row, public_url: str) -> str:
    base = public_url.rstrip("/") + "/ops"
    if not _LINK_PLAN.fullmatch(row["plan_id"]):         # 화면이 받지 않는 계획 ID면 운영 화면의 첫 화면으로 간다
        return base
    return base + "?" + urlencode({"plan": row["plan_id"], "resource": row["resource_id"]})
