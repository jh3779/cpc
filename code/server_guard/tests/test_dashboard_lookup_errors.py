"""대시보드는 조회 실패를 「삭제됨」이나 「없음」으로 보이지 않는다."""
from __future__ import annotations

import pytest

from server_guard.dashboard import render_dashboard, run_demo_flow, snapshot_world
from server_guard.port import AccessDenied, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound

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
