"""프로젝트 적용 화면(로컬 웹) — 폴더를 고르면 **분석 → 설계서 → 계획·승인 요청문·게이트 판정**을 보고, 가짜 AWS(moto)에서 만들고 정리하는 것까지 해 본다.

안전 경계(이 화면이 하지 않는 것):
- **LLM을 부르지 않는다.** 분석은 규칙 분석기(①-A)뿐이고 비밀 파일(`.env` 등)은 열지 않는다. 설계서는 규칙으로 만든 제안이며 직접 고칠 수 있다(S0 3-1: 외부 API로는 합성 샘플만).
- **실제 AWS를 부르지 않는다.** '모의 실행'은 moto(메모리 안의 가짜 AWS) 안에서만 돈다. 실제 적용은 소유자가 DEC-006 절차로 한다 — 이 화면은 거기에 연결돼 있지 않다.
- **시작용 IAM 템플릿 화면(`/start-template`)은 템플릿을 만들어 보여 주고 내려받게 할 뿐이다.** AWS를 부르지 않고, 관리자 자격을 받지 않고, 스택을 대신 만들지 않는다(스택 생성의 승인 체크는 계정 관리자가 직접 한다).
- **정리(모의) 결과 화면(`/cleanup`)은 읽기 전용이다.** 모의 환경에서 실제 정리 파이프라인을 돌린 결과를 보여 줄 뿐, 누르거나 보낼 곳이 없고 승인은 시연용 가짜 응답기가 대신한다(`cleanup_demo.py`).
- **내 컴퓨터(127.0.0.1)에서만 열린다.** 자바스크립트·외부 자원 없음(CSP), 모든 값은 `html.escape`, POST는 CSRF 토큰·같은 출처·Host 검사를 통과해야 한다.

실행: PYTHONPATH=src python -m server_guard.webapp [--port 8765]   (이어서 브라우저에서 출력된 주소를 연다)
"""
from __future__ import annotations

import argparse
import dataclasses
import html
import importlib.util
import json
import os
import secrets
import threading
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from .analyzer_rules import analyze_rules
from .provision_plan import DEFAULT_TTL_DAYS
from .audit import AuditLog
from .cleanup_demo import CleanupDemo, run_cleanup_demo
from .clock import SimClock
from .deployer import Deployment, make_approval, prepare_deployment, run_deployment
from .fake_cloud import FakeCloud
from .gate import Ledger
from .provision import DESIGN_KINDS, CreateIntentLog, ProvisionPolicy, evaluate_provision, tags_not_read
from .webapp_flow import (  # noqa: F401 — 분리 전 `webapp.<이름>`을 그대로 쓸 수 있게 다시 내보낸다
    ESTIMATE_REGION, KIND_KO, MAX_PATH, MOCK_REGION, MockResult, POLICY_VERSION, Prepared, REJECT_KO, _DUMMY_ENV, _MotoIam, check_folder, explain_rejection, prepare_preview, run_mock, suggest_design,
)
from .webapp_render import (  # noqa: F401 — 분리 전 `webapp.<이름>`을 그대로 쓸 수 있게 다시 내보낸다
    ACTION_KO, CODE_KO, CSS, REASON_KO, START_REGION, START_STACK_NAME, START_TEMPLATE_FILENAME, State, _asked, _outcome_ko, _render_mock, _render_prepared, _render_profile, _rows, esc, render_cleanup, render_page, render_start_template,
)


HOST = "127.0.0.1"


MAX_BODY = 64 * 1024


# ---------- AWS 연결(시작) 화면: 시작용 IAM 권한 템플릿 — 읽기 전용 ----------
REPO_ROOT = Path(__file__).resolve().parents[4]


START_TEMPLATE_GENERATOR = REPO_ROOT / "code" / "server_guard" / "scripts" / "build_cfn_start_template.py"


def generate_start_template() -> str:
    """저장소의 생성기(`scripts/build_cfn_start_template.py`)가 정책 JSON 3개에서 **지금** 만든 템플릿(JSON 문자열). AWS를 부르지 않는다.
    생성기를 못 찾거나 정책 파일이 어긋나면 예외가 난다(호출하는 쪽이 사유 종류만 보여 준다)."""
    spec = importlib.util.spec_from_file_location("_sg_build_cfn_start_template", START_TEMPLATE_GENERATOR)
    if spec is None or spec.loader is None:
        raise FileNotFoundError("generator")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return str(mod.render())


# ---------- 서버 ----------
class WebApp:
    """상태(한 사람이 쓰는 로컬 화면이라 하나)와 동작. HTTP와 분리해 시험한다."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self.state = State()
        self.lock = threading.Lock()

    def allowed_hosts(self) -> set[str]:
        return {f"{HOST}:{self.port}", f"localhost:{self.port}"}

    def analyze(self, folder: str) -> None:
        self.state = State(folder=folder.strip())
        root, err = check_folder(folder)
        if root is None:
            self.state.message = err
            return
        try:
            profile = dataclasses.asdict(analyze_rules(root))
        except Exception as exc:                                # 분석기가 어떤 이유로든 못 읽으면 사유만 보여 준다
            self.state.message = f"분석하지 못했습니다({type(exc).__name__})."
            return
        self.state.profile = profile
        design = suggest_design(profile)
        self.state.design_text = json.dumps(design, ensure_ascii=False, indent=2) if design else json.dumps(
            {"project": profile["project"], "ttl_days": DEFAULT_TTL_DAYS, "access": "ssm", "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]},
            ensure_ascii=False, indent=2)

    def prepare(self, design_text: str, owner: str, purpose: str) -> None:
        st = self.state
        if st.profile is None:
            st.message = "먼저 프로젝트 폴더를 분석해 주세요."
            return
        st.design_text, st.owner, st.purpose, st.mock, st.message = design_text, owner, purpose, None, ""
        prepared, err = prepare_preview(st.profile, design_text, owner=owner, purpose=purpose, now=datetime.now(timezone.utc), region=ESTIMATE_REGION)
        st.prepared = prepared
        st.message = err

    def mock_run(self) -> None:
        st = self.state
        if st.prepared is None or not st.prepared.ok or st.prepared.gate_verdict != "ALLOW" or st.prepared.deployment is None:
            st.message = "게이트가 허용한 계획이 있을 때만 모의 실행을 할 수 있습니다."
            return
        st.mock = run_mock(st.prepared.deployment, datetime.now(timezone.utc))

    def reset(self) -> None:
        self.state = State()


def make_handler(app: WebApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "server-guard-web"

        def log_message(self, *args: Any) -> None:           # 요청 본문·경로를 기록하지 않는다
            return

        def _send(self, status: int, body: str, ctype: str = "text/html; charset=utf-8", extra: dict[str, str] | None = None) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            # `no-referrer`로 두면 Chrome이 폼 POST의 `Origin`을 'null'로 보내 아래 출처 검사가 **모든 버튼을 거부**한다(2026-11-30(월) 실제 Chrome으로 재현).
            # `same-origin`은 같은 출처에는 `Origin`·`Referer`를 보내고 다른 출처에는 `Referer`를 보내지 않는다 — 이 화면은 외부 링크·자원이 없어 누출되는 것은 같다.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in app.allowed_hosts()

        def do_GET(self) -> None:
            if not self._host_ok():
                return self._send(403, "허용하지 않는 Host입니다.", "text/plain; charset=utf-8")
            route = self.path.split("?")[0]
            if route == "/cleanup":                                  # 읽기 전용: 상태를 바꾸지 않아 POST·토큰이 필요 없다(Host 검사는 위에서 이미 했다)
                return self._send(200, render_cleanup(run_cleanup_demo(), run_cleanup_demo(corrupt_backup=True)))
            if route in ("/start-template", "/start-template.json"):    # 읽기 전용: AWS를 부르지 않고 상태를 바꾸지 않는다(Host 검사는 위에서 이미 했다)
                try:
                    text = generate_start_template()
                    template = json.loads(text)
                except Exception as exc:                                 # 생성기·정책 파일이 어긋나면 종류만 말한다(경로·내용은 말하지 않는다)
                    return self._send(500, f"템플릿을 만들지 못했습니다({type(exc).__name__}).", "text/plain; charset=utf-8")
                if route == "/start-template.json":
                    return self._send(200, text, "application/json; charset=utf-8", {"Content-Disposition": f'attachment; filename="{START_TEMPLATE_FILENAME}"'})
                return self._send(200, render_start_template(template))
            if route != "/":
                return self._send(404, "없는 주소입니다.", "text/plain; charset=utf-8")
            with app.lock:
                self._send(200, render_page(app.state, app.token))

        def do_POST(self) -> None:
            if not self._host_ok():
                return self._send(403, "허용하지 않는 Host입니다.", "text/plain; charset=utf-8")
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in app.allowed_hosts()}:
                return self._send(403, "같은 출처의 요청만 받습니다.", "text/plain; charset=utf-8")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._send(400, "요청 길이가 올바르지 않습니다.", "text/plain; charset=utf-8")
            if length < 0 or length > MAX_BODY:
                return self._send(413, "요청이 너무 큽니다.", "text/plain; charset=utf-8")
            form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
            field_of = lambda k: (form.get(k) or [""])[0]
            if not secrets.compare_digest(field_of("token"), app.token):
                return self._send(403, "화면 토큰이 맞지 않습니다. 처음 화면에서 다시 시도해 주세요.", "text/plain; charset=utf-8")
            route = self.path.split("?")[0]
            with app.lock:
                if route == "/analyze":
                    app.analyze(field_of("folder"))
                elif route == "/prepare":
                    app.prepare(field_of("design"), field_of("owner"), field_of("purpose"))
                elif route == "/mock-run":
                    app.mock_run()
                elif route == "/reset":
                    app.reset()
                else:
                    return self._send(404, "없는 주소입니다.", "text/plain; charset=utf-8")
            self.send_response(303)                           # 새로고침해도 같은 동작을 다시 하지 않게 처음 화면으로 돌린다
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Handler


def make_server(port: int = 8765, host: str = HOST) -> tuple[ThreadingHTTPServer, WebApp]:
    if host != HOST:
        raise ValueError("이 화면은 127.0.0.1에서만 열 수 있습니다(외부에서 접근할 수 없게)")
    srv = ThreadingHTTPServer((HOST, port), BaseHTTPRequestHandler)
    app = WebApp(srv.server_address[1])                       # port 0이면 운영체제가 정한 번호를 쓴다
    srv.RequestHandlerClass = make_handler(app)
    return srv, app


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="프로젝트 적용 화면(로컬 웹, 127.0.0.1 전용, LLM·실제 AWS 호출 없음)")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    srv, app = make_server(args.port)
    print(f"프로젝트 적용 화면: http://{HOST}:{app.port}/  (끝내려면 Ctrl+C) — 내 컴퓨터에서만 열립니다")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
