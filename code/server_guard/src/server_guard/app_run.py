"""앱 실행(R2, D-089 ③): 배포한 서버에서 **공개 GitHub 저장소의 앱을 받아 실행**하는 시작 스크립트를 만든다.

설계서의 서버(`instance`)에 `params.app = {"source", "workdir", "runtime", "entry", "port"?}`를 붙이면, 서버가 처음 켜질 때 이 스크립트가 돈다.
스크립트는 **정해진 틀 하나**이고 값만 바뀐다 — 값은 모두 아래 형식 검사를 통과해야 하고(설계서 변환기와 생성 게이트가 같은 함수로 검사한다),
스크립트에 넣을 때 다시 셸 인용을 거친다. 임의 명령·임의 주소·저장소 밖 경로는 받지 않는다.

- 받는 저장소: `https://github.com/<계정>/<저장소>`(공개 저장소만 — 서버는 자격 증명 없이 받는다. 비공개면 받지 못해 앱이 뜨지 않는다).
- 실행 방식: Node(`node <entry>`)·Python(`python <entry>`, `requirements.txt`가 있으면 가상환경에 설치)만. 패키지 설치는 저장소의 의존성 파일을 따른다.
- 서버의 보안 설계는 그대로다: 들어오는 연결 0개(SSM으로만 접속), 나가는 연결 443만. 앱 확인은 SSM 비대화형 세션으로 서버 안에서 `curl`을 한 번 실행한다.
- 서버에서 앱 코드가 실행된다 — 사용자 자신의 앱을 시험하려는 것이 목적이다. 서버의 권한은 SSM 접속 정책 하나뿐이다(IMDSv2 강제).
"""
from __future__ import annotations

import posixpath
import re
import shlex
from typing import Any

RUNTIMES = ("node", "python")
APP_FIELDS = frozenset({"source", "workdir", "runtime", "entry", "port"})
_SOURCE = re.compile(r"https://github\.com/[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}?(?:\.git)?")
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_ENTRY = {"node": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.(?:js|mjs|cjs)"), "python": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.py")}
MAX_WORKDIR_DEPTH = 5
APP_DIR = "/opt/cpc-app"
SERVICE = "cpc-app"


def validate_app(app: Any) -> str | None:
    """형식이 맞으면 None, 아니면 거부 사유 코드(`bad_app_*`). 변환기·게이트·스크립트 생성이 모두 이 함수를 쓴다."""
    if not isinstance(app, dict) or not app:
        return "bad_app_shape"
    if set(app) - APP_FIELDS or not {"source", "runtime", "entry"} <= set(app):
        return "bad_app_fields"
    source, runtime, entry, workdir = app.get("source"), app.get("runtime"), app.get("entry"), app.get("workdir", "")
    if not isinstance(source, str) or not _SOURCE.fullmatch(source) or source.rstrip("/").endswith("/.git"):
        return "bad_app_source"
    if runtime not in RUNTIMES:
        return "bad_app_runtime"
    if not isinstance(entry, str) or not _ENTRY[runtime].fullmatch(entry):
        return "bad_app_entry"
    if not isinstance(workdir, str):
        return "bad_app_workdir"
    if workdir:
        parts = workdir.split("/")
        if len(parts) > MAX_WORKDIR_DEPTH or not all(_SEGMENT.fullmatch(p) and p not in (".", "..") for p in parts):
            return "bad_app_workdir"
    port = app.get("port")
    if port is not None and (type(port) is not int or not 1024 <= port <= 65535):
        return "bad_app_port"
    return None


def build_app(profile: dict[str, Any], source: str) -> tuple[dict[str, Any] | None, str]:
    """분석 결과(진입점·런타임·포트)와 저장소 주소로 `app`을 만든다. (app, 오류 문장). 분석이 모르는 값은 지어내지 않는다."""
    runtime, entry_path = profile.get("runtime"), profile.get("entry")
    if runtime not in RUNTIMES:
        return None, "분석이 Node·Python 앱으로 알아보지 못해 앱 실행을 넣을 수 없어요."
    if not isinstance(entry_path, str) or entry_path in ("", "unknown"):
        return None, "분석이 앱의 시작 파일을 찾지 못해 앱 실행을 넣을 수 없어요."
    workdir, entry = posixpath.split(entry_path)
    app: dict[str, Any] = {"source": source.strip(), "workdir": workdir, "runtime": runtime, "entry": entry}
    port = profile.get("port")
    if type(port) is int and 1024 <= port <= 65535:
        app["port"] = port
    code = validate_app(app)
    if code:
        return None, {"bad_app_source": "공개 GitHub 저장소 주소(https://github.com/계정/저장소)만 받아요.",
                      "bad_app_entry": f"시작 파일({entry})을 이 방식({runtime})으로 실행할 수 없어요."}.get(code, f"앱 실행 정보가 올바르지 않아요({code}).")
    return app, ""


def render_user_data(app: dict[str, Any]) -> str:
    """서버가 처음 켜질 때 한 번 도는 스크립트(틀 하나). 검사를 통과하지 않은 값은 받지 않는다."""
    code = validate_app(app)
    if code:
        raise ValueError(code)
    q = shlex.quote
    src_dir = f"{APP_DIR}/src"
    work = posixpath.join(src_dir, app.get("workdir") or "")
    port_line = f"Environment=PORT={app['port']}\n" if app.get("port") else ""
    if app["runtime"] == "node":
        install = f"dnf install -y git nodejs npm\n"
        deps = f"cd {q(work)}\nif [ -f package.json ]; then sudo -u cpcapp npm install --omit=dev --no-audit --no-fund; fi\n"
        start = f"/usr/bin/node {q(app['entry'])}"
    else:
        install = "dnf install -y git python3 python3-pip\n"
        deps = (f"sudo -u cpcapp python3 -m venv {APP_DIR}/venv\ncd {q(work)}\n"
                f"if [ -f requirements.txt ]; then sudo -u cpcapp {APP_DIR}/venv/bin/pip install --no-input -r requirements.txt; fi\n")
        start = f"{APP_DIR}/venv/bin/python {q(app['entry'])}"
    return (
        "#!/bin/bash\n"
        "# CPC 앱 실행(R2) — 정해진 틀. 값은 CPC가 형식을 검사한 뒤 넣었다.\n"
        "set -euo pipefail\n"
        "exec >>/var/log/cpc-app-setup.log 2>&1\n"
        + install +
        "id cpcapp >/dev/null 2>&1 || useradd --system --create-home --shell /sbin/nologin cpcapp\n"
        f"rm -rf {APP_DIR} && mkdir -p {APP_DIR} && chown cpcapp: {APP_DIR}\n"
        f"sudo -u cpcapp git clone --depth 1 {q(app['source'])} {src_dir}\n"
        + deps +
        f"cat > /etc/systemd/system/{SERVICE}.service <<'UNIT'\n"
        "[Unit]\nDescription=CPC app\nAfter=network-online.target\n\n"
        f"[Service]\nUser=cpcapp\nWorkingDirectory={work}\n{port_line}ExecStart={start}\nRestart=on-failure\n\n"
        "[Install]\nWantedBy=multi-user.target\nUNIT\n"
        "systemctl daemon-reload\n"
        f"systemctl enable --now {SERVICE}\n"
    )


def check_command(app: dict[str, Any]) -> str:
    """앱 확인용 한 줄(서버 안에서 SSM 비대화형 세션으로 실행). 서비스 상태와, 포트를 알면 그 포트의 HTTP 응답 코드를 찍는다."""
    if validate_app(app):
        raise ValueError("bad_app")
    line = f"echo CPC-SERVICE=$(systemctl is-active {SERVICE} 2>/dev/null || true)"
    if app.get("port"):
        line += f"; echo CPC-HTTP=$(curl -s -o /dev/null -w '%{{http_code}}' --max-time 5 http://127.0.0.1:{int(app['port'])}/ || true)"
    return line
