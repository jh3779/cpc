"""사람이 읽는 「책임자 표시」 태그의 이름 — 옛 `owner`에서 `responsible`로 바꾸는 단계 분할(결정 D-125 ⑤⑥).

단계: (1) 이름 확정 → **(2) 이 모듈: 새 이름을 읽을 수 있고, 쓰기는 옛 이름 그대로** → (3) 소유자가 `responsible`을 허용 태그 목록(`aws:TagKeys`)에 더한
새 IAM 정책을 실제 AWS에 적용 → (4) `WRITE_RESPONSIBLE_TAG`를 켜서 새 이름으로 쓰기 시작, 뒤이어 옛 이름 쓰기를 없앤다.
(3) 전에 새 이름으로 쓰면 허용 태그 목록 밖의 키라 실제 AWS가 자원 생성을 거부한다 — 그래서 스위치는 꺼 둔 채 병합한다.

값은 **사람이 적은 글자**이고 삭제 판정에 쓰지 않는다(신원은 서버가 기록한 로그인 계정 — 계획 소유 기록은 `web_auth.py`의 `plan_owners`). `created-by`(값 `agent`, 도구가 만든 자원 표시)와 다르다.
"""
from __future__ import annotations

from collections.abc import Mapping

LEGACY_OWNER_TAG = "owner"
RESPONSIBLE_TAG = "responsible"
WRITE_RESPONSIBLE_TAG = False          # (4)단계에서 True로 — 새 IAM 정책을 실제 AWS에 적용한 뒤에만(모듈 설명)


def responsible_tag_key() -> str:
    """새 자원에 붙이는 책임자 표시 태그의 키. 스위치가 꺼져 있으면 옛 이름이다."""
    return RESPONSIBLE_TAG if WRITE_RESPONSIBLE_TAG else LEGACY_OWNER_TAG


def responsible_of(tags: Mapping[str, str]) -> str | None:
    """책임자 표시 값. 새 이름을 먼저 보고, 없으면 옛 이름을 본다(둘 다 없으면 None). 빈 문자열은 값이 없는 것으로 본다."""
    for key in (RESPONSIBLE_TAG, LEGACY_OWNER_TAG):
        value = tags.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return None
