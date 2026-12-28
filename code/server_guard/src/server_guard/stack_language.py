"""① 판정의 `language` 필드."""
from __future__ import annotations

from typing import Any

from .stack_base import Found, _Files, _candidates, _pick
from .stack_languages import LANGUAGES
from .stack_runtime import _Runtime


def _language(files: _Files, runtime: _Runtime) -> dict[str, Any]:
    found: Found = {}
    reason = runtime.lowered
    for name in runtime.names:
        proof, language = runtime.proofs.get(name, []), LANGUAGES.get(name)
        values, unsure = language.dialects(files, runtime.sources, proof) if language and language.dialects else ({name: proof}, None)
        found.update(values)
        reason = reason or unsure
    if not runtime.from_function and not runtime.has_source:
        reason = reason or "source_not_found"
    return _candidates(found, reason) if reason else _pick(found, "")
