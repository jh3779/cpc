"""시작 단계 템플릿의 인식(규칙) — 프로젝트 파일 이름만 보고 템플릿을 고른다. `provision.py`에서 나뉘었다(동작 불변).
이 모듈은 `provision`을 import하지 않는다(순환 방지). `server_guard.provision`이 이 모듈의 이름을 다시 내보낸다(`from server_guard.provision import Recognition, recognize` 그대로 동작)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Recognition:
    template_id: str | None        # None이면 고르지 않았다(추측해서 만들지 않음)
    reason: str
    matched: tuple[str, ...] = ()


_DEP_FILES = {"requirements.txt", "package.json", "pyproject.toml", "pom.xml", "go.mod", "gemfile"}
_ENTRY_FILES = {"app.py", "main.py", "manage.py", "wsgi.py", "server.js", "index.js", "app.js"}
_FUNCTION_FILES = {"lambda_function.py", "handler.py", "serverless.yml", "serverless.yaml"}
_STATIC_EXT = (".html", ".css")


def recognize(files: Iterable[str]) -> Recognition:
    """파일 이름만 본다(내용은 읽지 않는다). 웹앱 신호와 함수 신호가 함께 있거나 어느 쪽도 아니면 고르지 않는다."""
    names = {f.replace("\\", "/").rsplit("/", 1)[-1].lower() for f in files if f}
    if not names:
        return Recognition(None, "no_files")
    fn_hit = tuple(sorted(names & _FUNCTION_FILES))
    web_deps, web_entry = tuple(sorted(names & _DEP_FILES)), tuple(sorted(names & _ENTRY_FILES))
    web = bool(web_deps and web_entry)
    if fn_hit and web:
        return Recognition(None, "ambiguous_both_signals", fn_hit + web_deps + web_entry)
    if fn_hit:
        return Recognition("serverless_function", "function_signal", fn_hit)
    if web:
        return Recognition("web_app_server", "web_app_signal", web_deps + web_entry)
    if all(n.endswith(_STATIC_EXT) or n in ("favicon.ico",) for n in names):
        return Recognition(None, "static_site_unsupported")
    return Recognition(None, "unrecognized")
