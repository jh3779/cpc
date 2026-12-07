"""자원의 종류·ID·모든 태그에 대한 지문(D-101 ②). 다른 모듈을 가져오지 않는다 — 삭제 게이트와 추가 자원 확인 흐름이 같은 값을 쓰도록 둔 공용 계산이다."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def digest_of(resource_id: str, kind: str, tags: Any) -> str:
    """태그 순서와 무관한 지문. `tags`는 dict 또는 (키, 값) 쌍의 나열."""
    pairs = sorted(dict(tags).items())
    return hashlib.sha256(json.dumps([resource_id, kind, [list(p) for p in pairs]], ensure_ascii=False).encode("utf-8")).hexdigest()


def tag_digest(resource: Any) -> str:
    """읽은 자원(`.id`·`.kind`·`.tags`)의 지문."""
    return digest_of(resource.id, resource.kind, resource.tags)
