"""04 운영 화면의 응답 매핑(`frontend/src/pages/Ops/mapApiToOpsData.ts`)이 「먼저 볼 것」을 옮기는지 — 화면 시험 도구가 없어 Node의 타입 제거 실행으로 매핑 함수만 직접 부른다.

불변 조건: 주의 목록이 없는 옛 서버 응답에도 깨지지 않고, 그때는 「주의 없음」이 아니라 「확인 못 함」으로 보인다(fail-closed).
Node가 없거나 `.ts` 파일의 타입 제거 실행을 지원하지 않으면(22.6 미만) 건너뛴다.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MAPPER = Path(__file__).resolve().parents[3] / "frontend" / "src" / "pages" / "Ops" / "mapApiToOpsData.ts"
NODE = shutil.which("node")
STRIP_TYPES = ("--experimental-strip-types", "--no-warnings")
MIN_NODE = (22, 6)                              # `.ts` 파일의 타입 제거 실행이 들어온 판


def _node_strips_types() -> bool:
    """버전만 본다 — 매핑 파일을 읽다 실패한 것을 「Node 없음」으로 건너뛰면 매핑의 오류가 가려진다."""
    if NODE is None:
        return False
    version = subprocess.run([NODE, "-p", "process.versions.node"], capture_output=True, text=True, timeout=30).stdout
    return tuple(int(part) for part in version.strip().split(".")[:2]) >= MIN_NODE


pytestmark = pytest.mark.skipif(not _node_strips_types(), reason="Node 타입 제거 실행(22.6+) 없음")

BASE_RESPONSE = {
    "mode": "engine", "label": "가상 환경", "taken_at": "2026-12-03T09:00:00+00:00", "scope": "env=test", "server_state": "running",
    "reachable": False, "reachable_checked": False, "ttl_days": None, "elapsed_days": None, "test_url": None,
    "items": [{"id": "i-1", "kind": "instance", "kind_label": "서버", "state": "running", "age_days": 3, "days_left": None, "flags": ["방치 후보"]}],
    "unchecked": [], "out_of_scope": 0,
}
ATTENTION = [
    {"target": "i-1", "kind": "instance", "kind_label": "서버", "whole_kind": False,
     "reasons": [{"code": "idle_candidate", "label": "방치 후보", "detail": "마지막 활동 72시간 전"}]},
    {"target": "volume", "kind": "volume", "kind_label": "디스크", "whole_kind": True,
     "reasons": [{"code": "unchecked", "label": "확인하지 못함", "detail": "조회 실패(AccessDenied)"}]},
]


def _map(response: dict) -> dict:
    script = (f"import {{ mapOpsStatusToOverview }} from {json.dumps(MAPPER.as_uri())};\n"
              f"console.log(JSON.stringify(mapOpsStatusToOverview({json.dumps(response, ensure_ascii=False)})));")
    done = subprocess.run([NODE, *STRIP_TYPES, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _card(overview: dict, label: str) -> dict:
    return next(c for c in overview["statusCards"] if c["label"] == label)


@pytest.mark.parametrize("missing", [{}, {"attention": None, "attention_counts": None}])
def test_given_an_older_server_without_attention_when_mapped_then_it_says_unchecked_not_none(missing):
    overview = _map({**BASE_RESPONSE, **missing})
    assert overview["attention"]["received"] is False and overview["attention"]["entries"] == []
    assert _card(overview, "먼저 볼 것")["value"] == "확인 못 함"


def test_given_an_empty_attention_list_when_mapped_then_the_count_is_zero():
    overview = _map({**BASE_RESPONSE, "attention": [], "attention_counts": {"total": 0}})
    assert overview["attention"]["received"] is True and _card(overview, "먼저 볼 것")["value"] == "0건"


def test_given_attention_entries_when_mapped_then_reasons_and_count_reach_the_page_in_order():
    overview = _map({**BASE_RESPONSE, "attention": ATTENTION, "attention_counts": {"total": 2}})
    assert _card(overview, "먼저 볼 것")["value"] == "2건"
    assert [e["name"] for e in overview["attention"]["entries"]] == ["서버 i-1", "디스크 전체"]
    assert overview["attention"]["entries"][1]["reasons"] == [{"label": "확인하지 못함", "detail": "조회 실패(AccessDenied)"}]
    detail = next(d for d in overview["resourceDetails"] if d["id"] == "i-1")
    assert {"label": "먼저 볼 것", "value": "방치 후보 — 마지막 활동 72시간 전"} in detail["rows"]


def test_given_a_whole_kind_entry_named_like_a_resource_when_mapped_then_it_is_not_attached_to_that_resource():
    item = {**BASE_RESPONSE["items"][0], "id": "volume", "kind": "log_group", "kind_label": "로그 그룹", "flags": []}
    overview = _map({**BASE_RESPONSE, "items": [item], "attention": [ATTENTION[1]]})
    assert {"label": "먼저 볼 것", "value": "없음"} in overview["resourceDetails"][0]["rows"]
