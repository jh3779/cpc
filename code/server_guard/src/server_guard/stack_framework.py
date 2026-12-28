"""① 판정의 `framework` 필드: 진입 파일이 가져온 것, 없으면 실행 의존성 하나."""
from __future__ import annotations

from typing import Any

from .poc_fields import field
from .stack_base import Found, _Files, _Language, _candidates, _pick


def _without_underlying(found: Found) -> Found:
    """진입 파일이 함께 가져왔으면 프레임워크가 안에서 쓰는 것은 따로 세지 않는다(FastAPI의 Starlette, NestJS의 Express·Fastify)."""
    hidden = {name for top, below in (("fastapi", ("starlette",)), ("nestjs", ("express", "fastify"))) if top in found for name in below}
    return {name: proof for name, proof in found.items() if name not in hidden}


def _framework(files: _Files, language: _Language, entries: list[str]) -> dict[str, Any]:
    declared, development = language.dependencies(files)
    imported, unsure = language.imports(files, entries)
    if "nestjs" in declared and "nestjs" not in imported and set(imported) & {"express", "fastify"}:
        return _candidates({**{name: declared.get(name, []) + proof for name, proof in imported.items()}, "nestjs": declared["nestjs"]},
                           "multiple_frameworks")                # NestJS가 안에서 쓰는 것인지, 옛 의존성이 남은 것인지 모른다
    found = {name: declared.get(name, []) + proof for name, proof in _without_underlying(imported).items()} or declared
    if found:                                                    # 확실하지 않은 가져오기가 다른 것을 가리키면 하나로 확정하지 않는다
        others = {name: declared.get(name, []) + proof for name, proof in unsure.items()
                  if name not in found and ("nestjs" not in imported or name not in ("express", "fastify"))}
        return _pick({**found, **others}, "multiple_frameworks")
    if development:
        return _candidates(development, "dev_dependency_only")
    return field("unknown", reason="no_framework_evidence")
