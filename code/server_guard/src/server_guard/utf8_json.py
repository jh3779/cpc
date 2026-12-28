"""모델이 보낸 값을 UTF-8 파일에 쓴다. 답에는 짝이 없는 대리 문자처럼 UTF-8로 쓸 수 없는 문자가 섞여 올 수 있다."""
from __future__ import annotations

import json
from typing import Any


def writable(text: str) -> str:
    """UTF-8 파일에 쓸 수 있는 글. 짝이 없는 대리 문자만 `\\ud800`처럼 이스케이프한다."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def json_text(value: Any, **options: Any) -> str:
    """UTF-8 파일에 쓸 수 있는 JSON. 읽으면 같은 값이다."""
    return writable(json.dumps(value, ensure_ascii=False, **options))


def save_json(path: str, value: Any, **options: Any) -> None:
    text = json_text(value, **options)                           # 파일을 열기 전에 다 만든다 — 실패해도 잘린 파일이 남지 않는다
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
