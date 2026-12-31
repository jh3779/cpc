"""분석·설계 단계의 예상 비용 계산(D-121 ②의 단가표 × 시간). 클라우드도 LLM도 부르지 않는다.

계획의 자원 목록과 리전·운영 일수를 받아 항목별 금액을 낸다. **실제 청구 금액이 아니다.**
단가가 없거나 지원하지 않는 자원은 추정하지 않고 「계산 못 함」으로 남기며, 그때 합계는 아는 금액의 소계다.
단가표에 「확인 필요」가 남은 행이나 출처 주소가 없는 행을 쓰면, 그리고 부트 디스크 크기를 확인하지 못한 리전이면
금액은 내되 완전한 견적(`complete`)으로 보지 않는다. 계획이 이미지를 직접 고른 서버는 부트 디스크 크기를 알 수 없어 「계산 못 함」이다.
"""

from __future__ import annotations

import csv
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from .model import ResourceSpec

PRICE_TABLE = Path(__file__).with_name("unit_prices.csv")
HOURS_PER_MONTH = Decimal(730)          # GB-월 단가를 시간으로 바꾸는 CPC 계산 가정(실제 청구의 월 환산과 다를 수 있다)
MINIMUM_SECONDS = 60                    # AWS·GCP 서버의 최소 과금 시간
# 부트 디스크는 계획의 자원 목록에 없다. 이미지 기본 크기로 더한다.
BOOT_DISK_GB = {"aws": 8, "gcp": 10}
# 부트 디스크 크기를 직접 확인한 (클라우드, 리전). AWS AL2023은 시드니만 확인했고 서울은 조회가 막혀 확인하지 못했다.
# GCP debian-12는 이미지 크기를 확인했다(디스크 종류 pd-standard는 확인 필요 — 단가 행이 미확인으로 따로 표시된다).
# 여기 없는 리전의 서버 견적은 금액은 내되 완전하지 않다. 크기를 확인하면 여기에 더한다.
BOOT_DISK_CHECKED = frozenset({("aws", "ap-southeast-2"), ("gcp", "asia-northeast3"), ("gcp", "australia-southeast1")})
PRICED_DISK_TYPE = {"aws": "gp3", "gcp": "pd-standard"}      # 단가표의 「disk」는 이 종류의 단가다
DEFAULT_INSTANCE_TYPE = {"aws": "t3.micro", "gcp": "e2-micro"}
E2_SHAPES = {"e2-micro": (Decimal("0.25"), Decimal(1)), "e2-small": (Decimal("0.5"), Decimal(2))}   # (과금 vCPU, GiB)
UNCHECKED = "확인 필요"               # 단가표에서 아직 확인하지 못한 값
# 항목별로 계산식이 전제하는 단위. 여기 없는 클라우드·항목·단위는 단가표 오류다.
UNITS = {
    ("aws", "t3.micro"): "Hrs", ("aws", "disk"): "GB-Mo", ("aws", "snapshot"): "GB-Mo", ("aws", "public_ipv4"): "Hrs",
    ("gcp", "e2_vcpu"): "h", ("gcp", "e2_memory"): "GiBy.h", ("gcp", "disk"): "GiBy.mo", ("gcp", "public_ipv4"): "h",
}
NO_CHARGE_KINDS = frozenset({"security_group", "role", "instance_profile"})
ASSUMPTIONS = (
    "운영 기간 내내 24시간 켜 두는 것으로 계산",
    "디스크의 한 달은 730시간",
    "기본 이미지를 쓰는 서버의 부트 디스크는 AWS 8GB, GCP 10GB로 계산하며, 직접 지정한 이미지의 부트 디스크는 소계에서 제외",
    "세금, 무료 사용량, 데이터 전송, CPU 크레딧 추가 요금, 할인 제외",
)


class PriceTableError(Exception):
    """단가표를 읽지 못했거나 값이 잘못됨."""


@dataclass(frozen=True)
class Price:
    cloud: str
    region: str
    item: str
    unit_price: Decimal
    collected_date: str
    verified: bool = True              # SKU·적용일·수집일에 「확인 필요」가 없고 출처가 https 주소인가


@dataclass(frozen=True)
class CostItem:
    kind: str
    label: str
    amount: Decimal


@dataclass(frozen=True)
class Uncosted:
    kind: str
    reason: str


@dataclass(frozen=True)
class Estimate:
    region: str
    days: int
    items: tuple[CostItem, ...]
    uncosted: tuple[Uncosted, ...]
    assumptions: tuple[str, ...]
    price_dates: tuple[str, ...]        # 쓴 단가 중 수집일을 확인한 것의 날짜(미확인은 `unverified`가 말한다)
    unverified: tuple[str, ...] = ()    # 확인이 끝나지 않은 단가를 쓴 항목

    @property
    def complete(self) -> bool:
        return not self.uncosted and not self.unverified

    @property
    def subtotal(self) -> Decimal:
        """계산한 금액의 합. `uncosted`가 있으면 총액이 아니고, `unverified`가 있으면 확인 전 단가를 썼다."""
        return sum((i.amount for i in self.items), Decimal(0))


def display(amount: Decimal) -> str:
    """화면 표시용. 계산 중에는 반올림하지 않는다."""
    return f"{amount.quantize(Decimal('0.0001'), ROUND_HALF_UP)}"


def usd2(amount: Decimal) -> str:
    """승인 요청문 표시용: 소수점 둘째 자리까지 반올림한 USD 금액. 계산 중에는 반올림하지 않는다."""
    return f"{amount.quantize(Decimal('0.01'), ROUND_HALF_UP)}"


KIND_KO = {"instance": "서버", "volume": "디스크", "log_group": "로그", "function": "함수", "db_instance": "DB"}


def _uncosted_names(result: Estimate) -> str:
    """계산하지 못한 항목의 이름(중복 없이, 처음 나온 순서). 서버는 금액을 냈어도 부트 디스크만 못 구했을 수 있어 따로 쓴다."""
    names: list[str] = []
    for u in result.uncosted:
        name = "서버의 부트 디스크" if (u.kind, u.reason) == ("instance", "boot_disk_unknown") else KIND_KO.get(u.kind, u.kind)
        if name not in names:
            names.append(name)
    return "·".join(names)


def request_text(result: Estimate) -> str:
    """승인 요청문에 들어갈 「예상 비용: …」 문구(K-77: 실제 청구와 다를 수 있다).
    - 계산하지 못한 항목이 있으면 금액 앞에 「계산된 항목 소계」를 쓰고 빠진 항목의 이름을 적는다(전체 금액으로 읽히지 않게).
    - 계산된 항목이 하나도 없으면 금액을 쓰지 않는다. 계산에 실패했으면 「계산 못 함」, 과금 대상이 없는 계획이면 「과금 대상 항목 없음」."""
    notes = [f"{result.days}일 계속 운영"]
    if result.price_dates:
        notes.append("단가 수집 " + "·".join(result.price_dates))
    notes.append("세금·데이터 전송비 제외")
    if result.unverified:
        notes.append("확인 전 단가 포함")
    if result.uncosted:
        notes.append("계산 못 한 항목: " + _uncosted_names(result))
    notes.append("실제 청구와 다를 수 있음")
    tail = "(" + ", ".join(notes) + ")"
    if not result.items:
        return ("예상 비용: 계산 못 함" if result.uncosted else "예상 비용: 과금 대상 항목 없음") + tail
    return f"예상 비용: {'계산된 항목 소계 ' if result.uncosted else ''}{usd2(result.subtotal)} USD{tail}"


def _squash(value: str) -> str:
    """공백과 보이지 않는 서식 문자(폭 없는 공백 U+200B 등)를 뺀다."""
    return "".join(c for c in value if not c.isspace() and unicodedata.category(c) != "Cf")


def _unchecked(value: str) -> bool:
    """「확인 필요」 표시가 들어 있는가. 띄어쓰기·보이지 않는 글자가 달라도, 설명이 붙어도 걸린다."""
    return _squash(UNCHECKED) in _squash(value)


def _has_address(source: str) -> bool:
    """출처가 도메인이 있는 https 주소인가. 서비스 이름이나 `https://`만 있는 값은 아니다."""
    try:
        parts = urlsplit(source.strip())
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme != "https" or host is None:
        return False
    labels = (host[:-1] if host.endswith(".") else host).split(".")   # 끝에 붙은 점 하나는 허용
    return len(labels) >= 2 and all(labels)


def load_prices(path: Path = PRICE_TABLE) -> dict[tuple[str, str], Price]:
    """(리전, 항목) → 단가."""
    try:
        with path.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        prices: dict[tuple[str, str], Price] = {}
        clouds: dict[str, str] = {}
        for r in rows:
            if None in r or any(v is None for v in r.values()):      # 칸이 모자라거나 남는 행
                raise PriceTableError("bad_row")
            value = Decimal(r["unit_price"])
            key = (r["region"], r["item"])
            if not value.is_finite() or value < 0 or r["currency"] != "USD" or key in prices:
                raise PriceTableError("bad_row")
            unit = UNITS.get((r["cloud"], r["item"]))
            if unit is None or r["unit"] != unit or not r["sku"] or not r["source"]:
                raise PriceTableError("bad_row")
            if clouds.setdefault(r["region"], r["cloud"]) != r["cloud"]:
                raise PriceTableError("bad_row")
            for day in (r["effective_date"], r["collected_date"]):
                if not _unchecked(day):
                    date.fromisoformat(day)
            verified = _has_address(r["source"]) and not any(
                _unchecked(r[k]) for k in ("sku", "effective_date", "collected_date", "source"))
            prices[key] = Price(r["cloud"], r["region"], r["item"], value, r["collected_date"], verified)
    except (OSError, UnicodeError, csv.Error, KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise PriceTableError(type(exc).__name__) from exc
    if not prices:
        raise PriceTableError("empty")
    return prices


def server_cost(hourly: Decimal, seconds: int) -> Decimal:
    """켜져 있던 한 구간의 서버 비용(초 단위, 최소 60초)."""
    if seconds <= 0:
        return Decimal(0)
    return hourly * max(seconds, MINIMUM_SECONDS) / Decimal(3600)


def instance_hourly(cloud: str | None, itype: str | None, price: Callable[[str], Decimal | None]) -> Decimal | None:
    """서버 사양의 시간당 단가. `price`는 항목 이름으로 단가를 찾는다. 지원하지 않는 사양이나 단가 누락은 None."""
    if cloud == "aws" and itype == "t3.micro":
        return price("t3.micro")
    if cloud == "gcp" and itype in E2_SHAPES:
        vcpu, memory = price("e2_vcpu"), price("e2_memory")
        if vcpu is not None and memory is not None:
            return E2_SHAPES[itype][0] * vcpu + E2_SHAPES[itype][1] * memory
    return None


def _size(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def _unreadable(specs: Iterable[ResourceSpec], region: str, days: int) -> Estimate:
    missing = tuple(Uncosted(s.kind, "price_table_unreadable") for s in specs if s.kind not in NO_CHARGE_KINDS)
    return Estimate(region, days, (), missing, ASSUMPTIONS, (), ())


def estimate_all(plans: Iterable[Iterable[ResourceSpec]], *, region: str, days: int) -> list[Estimate]:
    """여러 계획의 견적. 단가표를 한 번만 읽어 모두 같은 단가로 계산한다(읽는 사이 단가표가 바뀌어도 차이에 섞이지 않는다)."""
    try:
        prices = load_prices()
    except PriceTableError:
        return [_unreadable(specs, region, days) for specs in plans]
    return [estimate(specs, region=region, days=days, prices=prices) for specs in plans]


def estimate(specs: Iterable[ResourceSpec], *, region: str, days: int, within: timedelta | None = None,
             prices: dict[tuple[str, str], Price] | None = None) -> Estimate:
    """`days`일 동안 계속 켜 두었을 때의 예상 비용. `within`을 주면 그 안에 쓰는 것만 센다. `prices`를 주지 않으면 저장소의 단가표를 읽는다."""
    if type(days) is not int or days < 1:
        raise ValueError("days")
    if within is not None and within <= timedelta(0):
        raise ValueError("within")
    seconds = days * 86400 if within is None else min(days * 86400, -(-within // timedelta(seconds=1)))      # 1초가 안 되는 끝자리는 올린다
    specs = list(specs)
    items: list[CostItem] = []
    uncosted: list[Uncosted] = []
    dates: set[str] = set()
    unverified: set[str] = set()

    def result() -> Estimate:
        return Estimate(region, days, tuple(items), tuple(uncosted), ASSUMPTIONS, tuple(sorted(dates)), tuple(sorted(unverified)))

    if prices is None:
        try:
            prices = load_prices()
        except PriceTableError:
            return _unreadable(specs, region, days)
    cloud = next((p.cloud for p in prices.values() if p.region == region), None)
    hours = Decimal(seconds) / 3600

    def price(item: str) -> Decimal | None:
        found = prices.get((region, item))
        if found is None:
            return None
        if not _unchecked(found.collected_date):
            dates.add(found.collected_date)
        if not found.verified:
            unverified.add(item)
        return found.unit_price

    def add_disk(kind: str, label: str, size: object) -> None:
        gb, monthly = _size(size), price("disk")
        if gb is None:
            uncosted.append(Uncosted(kind, "bad_size"))
        elif monthly is None:
            uncosted.append(Uncosted(kind, "no_price"))
        else:
            items.append(CostItem(kind, f"{label} {gb}GB", monthly * gb * hours / HOURS_PER_MONTH))

    def add_instance(params: dict) -> None:
        itype = params.get("instance_type", DEFAULT_INSTANCE_TYPE.get(cloud))
        if not isinstance(itype, str):
            itype = None
        hourly = instance_hourly(cloud, itype, price)
        if hourly is None:
            uncosted.append(Uncosted("instance", "no_price"))
        else:
            items.append(CostItem("instance", f"서버 {itype}", server_cost(hourly, seconds)))
        if params.get("image_id"):                       # 운영자가 연 계획만 이미지를 고를 수 있다. 그 이미지의 기본 크기는 모른다
            uncosted.append(Uncosted("instance", "boot_disk_unknown"))
        else:
            add_disk("instance", "부트 디스크", BOOT_DISK_GB[cloud])
            if (cloud, region) not in BOOT_DISK_CHECKED:
                unverified.add("boot_disk")
        if "data_volume_gb" in params:
            add_disk("instance", "데이터 디스크", params["data_volume_gb"])
        if params.get("public_ip"):
            ip = price("public_ipv4")
            if ip is None:
                uncosted.append(Uncosted("instance", "no_price"))
            else:
                items.append(CostItem("instance", "공인 IPv4", ip * hours))

    for spec in specs:
        if spec.kind in NO_CHARGE_KINDS:
            continue
        if cloud is None:
            uncosted.append(Uncosted(spec.kind, "region_not_priced"))
        elif spec.kind == "instance":
            add_instance(spec.params)
        elif spec.kind == "volume":
            add_disk("volume", "디스크", spec.params.get("size_gb"))
        else:
            uncosted.append(Uncosted(spec.kind, "kind_not_supported"))
    return result()
