"""대시보드는 조회 실패를 「삭제됨」이나 「없음」으로 보이지 않는다."""
from __future__ import annotations

import inspect
import io
import re
import sys
import tokenize

import pytest

from server_guard import dashboard
from server_guard.dashboard import (ResourceView, WorldSnapshot, _backup_rows, _resource_cards, render_dashboard,
                                    run_demo_flow, snapshot_world)
from server_guard.port import AccessDenied, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound
from test_ncp_cloud import make, server, storage

# 자원이 없다고 알려 주는 것(NotFound)만 「삭제됨」이다. 나머지는 읽지 못한 것이다.
FAILURES = (CloudUnavailable("x"), CloudTimeout("x"), AccessDenied("x"), AmbiguousResource("x"), RuntimeError("x"))


class _Broken:
    """`get`만 지정한 예외를 내고 나머지는 원래 클라우드에 넘긴다."""

    def __init__(self, cloud, error, only=None):
        self._cloud, self._error, self._only = cloud, error, only

    def __getattr__(self, name):
        return getattr(self._cloud, name)

    def get(self, resource_id, kind=None):
        if self._only is None or resource_id.startswith(self._only):
            raise self._error
        return self._cloud.get(resource_id, kind)


@pytest.fixture()
def flow():
    pl, before, names = run_demo_flow()
    return pl, before


def _state_cells(page: str) -> str:
    """자원 카드의 「상태」 칸과 백업 표만 모은다(타임라인·설명 문구는 제외)."""
    cards = [part.split("</dd>", 1)[0] for part in page.split("<dt>상태</dt><dd>")[1:]]
    table = page.split("<th>볼륨 현재 상태</th>", 1)[1].split("</table>", 1)[0]
    return "".join(cards) + table


@pytest.mark.parametrize("error", FAILURES, ids=lambda e: type(e).__name__)
def test_a_failed_lookup_is_not_reported_as_deleted(flow, error):
    pl, before = flow
    pl.cloud = _Broken(pl.cloud, error)
    cells = _state_cells(render_dashboard(pl, before))
    assert "삭제됨" not in cells
    assert "조회 불가" in cells


def test_a_missing_resource_is_still_reported_as_deleted(flow):
    pl, before = flow
    pl.cloud = _Broken(pl.cloud, NotFound("x"))
    cells = _state_cells(render_dashboard(pl, before))
    assert "삭제됨" in cells
    assert "조회 불가" not in cells.split("<td>")[-1]


def test_volumes_that_could_not_be_listed_are_announced(flow):
    pl, before = flow
    pl.cloud = _Broken(pl.cloud, CloudUnavailable("x"), only="i-")
    page = render_dashboard(pl, before)
    assert "연결된 볼륨을 조회하지 못한 서버" in page


@pytest.mark.parametrize("error", (None, NotFound("x")), ids=("readable", "gone"))
def test_no_announcement_when_nothing_failed(flow, error):
    pl, before = flow
    if error is not None:
        pl.cloud = _Broken(pl.cloud, error, only="i-")
    assert "연결된 볼륨을 조회하지 못한 서버" not in render_dashboard(pl, before)


# NCP는 번호 공간이 종류마다 따로라 서버와 볼륨이 같은 번호를 가질 수 있다. 다시 읽을 때 종류를 넘기지 않으면 남의 상태를 보이거나 읽지 못한다.
def _ncp_world(flow, *, volume_exists: bool):
    pl, _ = flow
    cloud, fake, _ = make()
    fake.servers["7"] = server(7, status="RUN")
    fake.storages["600"] = storage(600)
    fake.attached["600"] = "7"
    if volume_exists:
        fake.storages["7"] = storage(7)
    pl.cloud = cloud
    views = tuple(ResourceView("7", kind, (), "before", 1) for kind in ("instance", "volume"))
    return pl, WorldSnapshot(pl.clock.now(), views)


def _after(cards_html: str, n: int) -> str:
    """n번째 자원 카드의 「상태」 칸에서 화살표 뒤 값."""
    card = cards_html.split(f'id="r-{n}"', 1)[1]
    return card.split("<dt>상태</dt><dd>", 1)[1].split("</dd>", 1)[0].split("→", 1)[1]


def test_a_deleted_volume_does_not_show_the_state_of_a_server_with_the_same_number(flow):
    pl, before = _ncp_world(flow, volume_exists=False)
    cards = _resource_cards(pl, before, {})
    assert "running" in _after(cards, 1)
    assert "삭제됨" in _after(cards, 2)


def test_resources_sharing_a_number_are_each_read_by_their_kind(flow):
    pl, before = _ncp_world(flow, volume_exists=True)
    cards = _resource_cards(pl, before, {})
    assert "running" in _after(cards, 1)
    assert "조회 불가" not in _after(cards, 2) and "삭제됨" not in _after(cards, 2) and "running" not in _after(cards, 2)


def test_the_backup_table_reads_a_shared_number_as_a_server_and_a_volume(flow):
    pl, before = _ncp_world(flow, volume_exists=True)
    table = _backup_rows(pl, before)
    assert "연결된 볼륨을 조회하지 못한 서버" not in table
    rows = {re.sub("<[^>]+>", "", row.split("</code>", 1)[0]): row for row in table.split("<tr><td><code>")[1:]}
    assert set(rows) == {"600", "7"}                      # 600은 서버 7에 붙은 볼륨
    assert "running" not in rows["7"] and "조회 불가" not in rows["7"].rsplit("<td>", 1)[1]


def test_the_dashboard_source_is_readable_by_python_3_11():
    """자동 리뷰: f-string의 `{…}` 안에서 바깥과 같은 따옴표나 역슬래시를 쓰면 3.12에서는 읽히지만
    지원 하한인 3.11에서는 구문 오류다(CI는 3.12만 돈다)."""
    if sys.version_info < (3, 12):
        return                                                      # 이 파일이 import한 것으로 이미 확인됐다
    source = inspect.getsource(dashboard)
    quotes, bad = [], []                                            # quotes: 지금 감싸고 있는 f-string의 따옴표
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.FSTRING_END:
            quotes.pop()
            continue
        if quotes and tok.type in (tokenize.STRING, tokenize.FSTRING_START):
            if "\\" in tok.string or any(q in tok.string for q in quotes):
                bad.append((tok.start[0], tok.string))
        if tok.type == tokenize.FSTRING_START:
            quotes.append(tok.string.lstrip("rRfFbB"))
    assert bad == []
