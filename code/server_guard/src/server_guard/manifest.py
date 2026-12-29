"""복원 기준값(manifest, C2) — 백업을 만들 때 '있어야 할 내용'을 함께 기록하고, 복원 뒤 같은 방식으로 다시 계산해 비교한다.
기준값이 없으면 얕은 검증(복원 볼륨이 만들어지는지)까지만 가능하다. 파일 목록은 (경로, 크기, sha256) 튜플이다."""
from __future__ import annotations

import hashlib
from typing import Any, Iterable


def build_manifest(entries: Iterable[tuple[str, int, str]]) -> dict[str, Any]:
    # 이름은 바이트로 바꿔 정렬한다. UTF-8이 아닌 이름(`surrogateescape`)도 임시 서버(`restore_checker.py`)와 같은 값이 나오고, UTF-8 이름의 값은 문자로 정렬할 때와 같다.
    items = sorted((path.encode("utf-8", "surrogateescape"), size, digest) for path, size, digest in entries)
    h = hashlib.sha256()
    for path, size, digest in items:
        h.update(path + f"\0{size}\0{digest}\n".encode())
    return {"files": len(items), "bytes": sum(s for _, s, _ in items), "checksum": h.hexdigest()}


def compare_manifest(reference: dict[str, Any] | None, restored: dict[str, Any] | None) -> tuple[str, str]:
    """(상태, 사유). 기준값이 없으면 SUCCEEDED가 아니라 'shallow_only'로 구분해 내용 검증을 주장하지 않는다."""
    if restored is None:
        return "FAILED", "restore_missing"
    if reference is None:
        return "SHALLOW_ONLY", "no_reference_manifest"
    for k in ("files", "bytes", "checksum"):
        if reference.get(k) != restored.get(k):
            return "FAILED", f"manifest_mismatch:{k}"
    return "SUCCEEDED", ""
