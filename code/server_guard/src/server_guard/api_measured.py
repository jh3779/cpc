"""모듈별 사용량을 재는 웹 서버. `server_guard.api`와 같은 앱에 측정만 붙인다.

실행: `SERVER_GUARD_USAGE_DB=<파일> python -m uvicorn server_guard.api_measured:app --host 127.0.0.1 --port 8000`
"""
from __future__ import annotations

import os

from .api import app
from .module_usage import ENV_USAGE_DB, UsageConfigError, UsageStore, install

_path = os.environ.get(ENV_USAGE_DB, "").strip()
if not _path:
    raise UsageConfigError(f"{ENV_USAGE_DB}에 기록할 파일 경로가 필요하다")
_store = UsageStore(_path)
install(app, _store)
_store.flush_every()
