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
from .audit import AuditLog
from .cleanup_demo import CleanupDemo, run_cleanup_demo
from .clock import SimClock
from .deployer import Deployment, make_approval, prepare_deployment, run_deployment
from .fake_cloud import FakeCloud
from .gate import Ledger
from .provision import DESIGN_KINDS, CreateIntentLog, ProvisionPolicy, evaluate_provision, tags_not_read

HOST = "127.0.0.1"
MAX_BODY = 64 * 1024
MAX_PATH = 1024
MOCK_REGION = "ap-northeast-2"
POLICY_VERSION = "web-preview"

KIND_KO = {"web_app": "웹 앱", "function": "함수", "static_site": "정적 사이트", "unknown": "알 수 없음"}
REJECT_KO = {
    "profile_kind_unresolved": "분석이 프로젝트 종류(웹 앱·함수·정적 사이트)를 알아내지 못해 계획을 만들지 않습니다. 추측하지 않는 것이 규칙입니다.",
    "project_mismatch": "설계서의 프로젝트 이름이 분석 결과와 다릅니다.",
    "db_engine_mismatch": "설계서의 DB 엔진이 분석이 알아낸 엔진과 다릅니다(분석이 모르면 DB를 만들지 않습니다).",
    "db_engine_not_allowed": "허용하지 않는 DB 엔진입니다(postgres·mysql만).",
    "bad_design_shape": "설계서 모양이 올바르지 않습니다(JSON 객체여야 합니다).",
    "unknown_field": "설계서에 허용되지 않은 항목이 있습니다.",
    "empty_design": "설계서에 자원이 하나도 없습니다.",
    "access_not_supported": "access는 none 또는 ssm만 가능합니다.",
    "ttl_too_long": "사용 기한(ttl_days)이 상한을 넘었습니다.",
    "resource_count_exceeded": "자원 개수가 상한을 넘었습니다.",
    "kind_not_supported": "지원하지 않는 자원 종류입니다.",
    "digest_uncomputable": "내용 지문을 계산할 수 없는 값이 들어 있습니다.",
    "function_requires_role": "함수에는 실행 역할이 필요합니다. 설계서의 함수보다 앞에 {\"kind\": \"role\", \"params\": {}}를 넣어 주세요.",
    "duplicate_resource": "같은 종류의 자원이 둘 이상 들어 있습니다(종류마다 하나만 허용).",
    "bad_param_type": "인자의 값 형식이 올바르지 않습니다(숫자는 따옴표 없는 정수여야 합니다).",
    "bad_param_range": "인자의 값이 허용 범위 밖입니다.",
    "public_exposure": "외부에서 접근할 수 있는 구성입니다. 공인 IP는 접속을 SSM으로만 하고 인바운드가 없을 때만 허용합니다.",
    "access_requires_instance": "access를 ssm으로 하려면 설계서에 서버(instance)가 있어야 합니다. 서버를 넣거나 access를 none으로 바꿔 주세요.",
    "bad_identifier": "계획 식별자(run_id)가 허용된 모양이 아닙니다.",
    "db_class_not_allowed": "허용하지 않는 DB 크기입니다(db.t3.micro만).",
    "db_multi_az": "DB 다중 가용 영역(multi_az)은 허용하지 않습니다. false로 두세요(비용 상한).",
    "db_no_ttl": "DB는 비용이 크므로 사용 기한(ttl_days)을 설계서에 직접 적어야 합니다(기본값 없음).",
    "db_not_encrypted": "DB 저장소 암호화(storage_encrypted)를 끌 수 없습니다. true로 두세요.",
    "db_public": "DB를 외부에 공개(publicly_accessible)할 수 없습니다. false로 두세요.",
    "disk_too_large": "데이터 디스크 크기가 상한(30GB)을 넘었습니다.",
    "db_storage_too_large": "DB 저장 공간이 허용 범위(20~30GB) 밖입니다.",
    "imds_not_required": "서버의 메타데이터 보호(imds)는 required만 허용합니다.",
    "instance_type_not_allowed": "허용하지 않는 서버 유형입니다(t3.micro만).",
}
CSS = ("body{font:15px/1.6 -apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;max-width:920px;margin:24px auto;padding:0 16px;color:#1b1f23}"
       "h1{font-size:22px}h2{font-size:17px;margin-top:28px;border-bottom:1px solid #d0d7de;padding-bottom:4px}"
       "table{border-collapse:collapse;width:100%;margin:8px 0}td,th{border:1px solid #d0d7de;padding:4px 8px;text-align:left;vertical-align:top}"
       "th{background:#f6f8fa}pre,textarea{font:13px/1.5 ui-monospace,Menlo,monospace;background:#f6f8fa;border:1px solid #d0d7de;padding:8px;"
       "width:100%;box-sizing:border-box;white-space:pre-wrap}input[type=text]{width:100%;padding:6px;box-sizing:border-box}"
       ".ok{color:#1a7f37;font-weight:600}.bad{color:#cf222e;font-weight:600}.warn{color:#9a6700;font-weight:600}"
       ".box{background:#fff8c5;border:1px solid #d4a72c;padding:8px 12px;margin:12px 0}button{padding:6px 14px;margin-top:8px}"
       ".muted{color:#57606a;font-size:13px}")


# ---------- 순수 함수: 폴더 검사 · 설계서 제안 · 거부 사유 ----------
def check_folder(raw: str) -> tuple[Path | None, str]:
    """사용자가 적은 경로가 분석해도 되는 폴더인가. 쓸 수 없으면 (None, 사유)."""
    text = (raw or "").strip()
    if not text or "\x00" in text or len(text) > MAX_PATH:
        return None, "폴더 경로를 입력해 주세요(최대 1024자)."
    path = Path(text).expanduser()
    if not path.is_absolute():
        return None, "절대 경로(예: /Users/이름/projects/my-app) 또는 ~로 시작하는 경로를 입력해 주세요."
    try:
        info = path.lstat()
    except OSError:
        return None, "그 경로를 찾을 수 없습니다."
    if path.is_symlink() or (info.st_mode & 0o170000) == 0o120000:
        return None, "심볼릭 링크 폴더는 받지 않습니다(분석 범위를 벗어날 수 있습니다)."
    if not path.is_dir():
        return None, "폴더가 아닙니다."
    root = path.resolve()
    if len(root.parts) <= 2:
        return None, "너무 상위 폴더입니다. 프로젝트 폴더 하나를 가리켜 주세요."
    return root, ""


def suggest_design(profile: dict[str, Any], ttl_days: int = 7) -> dict[str, Any] | None:
    """분석 결과로 규칙에 따라 설계서를 제안한다(LLM 아님). 종류를 모르면 제안하지 않는다(None)."""
    kind = profile.get("kind")
    if kind not in ("web_app", "function", "static_site"):
        return None
    resources: list[dict[str, Any]]
    if kind == "function":
        resources = [{"kind": "role", "params": {}}, {"kind": "function", "params": {"url_auth": "AWS_IAM"}}]      # 함수는 실행 역할이 있어야 한다 — 역할을 함수보다 먼저
    else:
        resources = [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True, "imds": "required"}}]
    needs = profile.get("needs") or {}
    if kind == "web_app" and needs.get("db") == "sql" and needs.get("db_engine") in ("postgres", "mysql"):
        resources.append({"kind": "db_instance", "params": {"engine": needs["db_engine"], "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
                                                           "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}})
    resources.append({"kind": "log_group", "params": {"retention_days": 14}})
    design: dict[str, Any] = {"project": profile["project"], "ttl_days": ttl_days, "resources": resources}
    if kind != "function":
        design["access"] = "ssm"                                 # 접속은 SSM만(인바운드 0개)
    return design


def explain_rejection(code: str) -> str:
    return REJECT_KO.get(code, f"거부 사유 코드 `{code}` — S0의 거부 사유 표에서 뜻을 확인합니다.")


# ---------- 화면에 쓰는 결과 묶음 ----------
@dataclass
class Prepared:
    ok: bool
    code: str
    deployment: Deployment | None = None
    gate_verdict: str = ""
    gate_code: str = ""
    gate_reasons: tuple[str, ...] = ()


@dataclass
class MockResult:
    status: str = ""
    created: list[str] = field(default_factory=list)
    deviations: list[str] = field(default_factory=list)
    left_over: list[str] = field(default_factory=list)
    teardown_errors: list[str] = field(default_factory=list)
    detail: str = ""                                   # 생성이 끝까지 가지 못한 사유(예: 어댑터가 아직 지원하지 않는 종류)
    unverified_tags: list[str] = field(default_factory=list)   # 어댑터가 태그를 읽지 않아 재확인하지 못한 종류(만들었어도 '확인 완료'가 아니다)
    error: str = ""


def prepare_preview(profile: dict[str, Any], design_text: str, *, owner: str, purpose: str, now: datetime) -> tuple[Prepared | None, str]:
    """설계서 문장을 검사·변환해 계획·승인 요청문·내용 지문을 만들고, 가짜 환경에서 게이트 판정을 미리 본다. (결과, 입력 오류 문장)."""
    try:
        design = json.loads(design_text)
    except ValueError:
        return None, "설계서가 올바른 JSON이 아닙니다."
    res = prepare_deployment(profile, design, now=now, owner=owner.strip() or "owner", purpose=purpose.strip() or "외부 프로젝트 적용 시험", audit=AuditLog(lambda: now))
    if not res.ok:
        return Prepared(False, res.code), ""
    dep = res.deployment
    approval = make_approval(dep, request_id=f"web-{dep.plan.plan_id}", approver="owner", policy_version=POLICY_VERSION, now=now)
    dec = evaluate_provision(cloud=FakeCloud(SimClock()), ledger=Ledger(), approval=approval, plan=dep.plan, now=now, policy_version=POLICY_VERSION,
                             approvers=frozenset({"owner"}), policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), profile=dep.profile, design=dep.design)
    return Prepared(True, "ok", dep, dec.verdict.value, dec.code, tuple(dec.reasons)), ""


class _MotoIam:
    """moto의 IAM은 AWS 관리형 정책 연결을 받지 못한다 — 연결 호출만 기록하고 나머지는 moto로 보낸다(시험 대역과 같은 방식)."""
    def __init__(self, inner: Any) -> None:
        self._inner, self._attached = inner, {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def attach_role_policy(self, RoleName: str, PolicyArn: str) -> None:
        self._attached.setdefault(RoleName, []).append(PolicyArn)

    def list_attached_role_policies(self, RoleName: str, **_: Any) -> dict[str, Any]:
        return {"AttachedPolicies": [{"PolicyName": a.rsplit("/", 1)[-1], "PolicyArn": a} for a in self._attached.get(RoleName, [])]}

    def detach_role_policy(self, RoleName: str, PolicyArn: str) -> None:
        self._attached[RoleName].remove(PolicyArn)


_DUMMY_ENV = {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": MOCK_REGION,
              "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}


def run_mock(dep: Deployment, now: datetime) -> MockResult:
    """moto 안에서 승인 → 생성 → 재확인 → 정리까지 해 본다. **실제 AWS 자격·설정은 쓰지 않는다**(가짜 키를 환경 변수에 넣고 끝나면 되돌린다)."""
    try:
        from moto import mock_aws
    except ImportError:
        return MockResult(error="moto가 설치되어 있지 않아 모의 실행을 할 수 없습니다(requirements.txt의 moto[...] 설치).")
    from .boto3_cloud import Boto3Cloud
    from .l2_start_check import sweep_run
    saved = {k: os.environ.get(k) for k in (*_DUMMY_ENV, "AWS_PROFILE")}
    os.environ.pop("AWS_PROFILE", None)
    os.environ.update(_DUMMY_ENV)
    try:
        with mock_aws():
            cloud = Boto3Cloud(MOCK_REGION)
            cloud.iam = _MotoIam(cloud.iam)
            audit = AuditLog(lambda: now)
            approval = make_approval(dep, request_id=f"web-{dep.plan.plan_id}", approver="owner", policy_version=POLICY_VERSION, now=now)
            res = run_deployment(dep, cloud=cloud, ledger=Ledger(), audit=audit, approval=approval, now=now, policy_version=POLICY_VERSION,
                                 approvers=frozenset({"owner"}), policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), intents=CreateIntentLog())
            for rid in [r for r in res.created if r.startswith("/")]:         # 로그 그룹은 시작 시험의 정리 대상 종류가 아니라 여기서 직접 지운다(만든 ID로)
                try:
                    cloud.delete(rid)
                except Exception:                                              # 못 지우면 아래 남은 자원 확인에 그대로 나타난다
                    pass
            tick = [0.0]

            def monotonic() -> float:
                tick[0] += 1.0
                return tick[0]
            left, errors = sweep_run(cloud, dep.plan.plan_id, sleep=lambda s: None, monotonic=monotonic, poll=1.0, created_ids=list(res.created),
                                     plan_kinds=[s.kind for s in dep.plan.specs])
            made = dep.plan.specs[:len(res.created)]                # 생성은 계획 순서대로 가다 멈추므로, 실제로 만든 것은 앞에서부터 만든 개수만큼이다(만들지 못한 종류는 '태그 미확인'이 아니다)
            unverified = sorted({s.kind for s in made if s.kind in tags_not_read(cloud)})        # 태그를 읽지 않는다는 선언은 종류가 아니라 어댑터의 속성이다(#80)
            return MockResult(res.status, list(res.created), list(res.deviations), list(left), list(errors), res.detail, unverified)
    except Exception as exc:                                    # 화면이 죽지 않게: 어떤 오류든 사유로 보여 준다
        return MockResult(error=f"모의 실행 중 오류: {type(exc).__name__}")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ---------- 화면(HTML) ----------
def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _rows(pairs: list[tuple[str, Any]]) -> str:
    return "<table>" + "".join(f"<tr><th>{esc(a)}</th><td>{b}</td></tr>" for a, b in pairs) + "</table>"


@dataclass
class State:
    folder: str = ""
    profile: dict[str, Any] | None = None
    design_text: str = ""
    owner: str = "owner"
    purpose: str = "외부 프로젝트 적용 시험"
    prepared: Prepared | None = None
    mock: MockResult | None = None
    message: str = ""


def render_page(state: State, token: str) -> str:
    out = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>프로젝트 적용 화면</title><style>{CSS}</style></head><body>",
           "<h1>프로젝트 적용 화면 (server-guard)</h1>",
           "<div class='box'>이 화면은 <b>내 컴퓨터에서만</b> 열립니다. <b>LLM을 부르지 않고</b>, <b>실제 AWS를 건드리지 않습니다</b>. "
           "'모의 실행'은 가짜 AWS(moto) 안에서만 돌아가며, 실제 적용은 소유자가 승인 절차(DEC-006)로 따로 합니다.</div>",
           "<p class='muted'>정리 흐름이 궁금하다면: <a href='/cleanup'>정리(모의) 결과 보기</a> — 가짜 AWS에서 실제 정리 파이프라인을 돌린 결과를 읽기만 합니다. "
           "AWS 연결이 필요하다면: <a href='/start-template'>시작용 IAM 설정 템플릿</a> — 만들어 보여 주고 내려받게 할 뿐 AWS를 부르지 않습니다.</p>"]
    if state.message:
        out.append(f"<p class='bad'>{esc(state.message)}</p>")
    out.append("<h2>1. 프로젝트 폴더</h2>")
    out.append(f"<form method='post' action='/analyze'><input type='hidden' name='token' value='{esc(token)}'>"
               f"<input type='text' name='folder' placeholder='/Users/이름/projects/my-app' value='{esc(state.folder)}'>"
               "<button>분석하기</button> <span class='muted'>규칙으로만 분석합니다. .env 같은 비밀 파일은 열지 않고, 파일 내용은 어디로도 보내지 않습니다.</span></form>")
    if state.profile is not None:
        out.append(_render_profile(state, token))
    if state.prepared is not None:
        out.append(_render_prepared(state, token))
    if state.mock is not None:
        out.append(_render_mock(state.mock))
    out.append("<h2>이 화면이 하지 않는 것</h2><ul class='muted'><li>실제 AWS 호출·변경 (모의 실행은 가짜 AWS 안에서만)</li>"
               "<li>LLM 호출 (분석·설계 제안 모두 규칙 기반, LLM 설계 평가는 합성 샘플로만 — S0 3-1)</li>"
               "<li>외부 프로젝트의 실제 AWS 적용 — 아직 연결돼 있지 않습니다(시험 실행기 `l2_start_check`는 고정 샘플만 만듭니다)</li></ul>")
    out.append("<form method='post' action='/reset'><input type='hidden' name='token' value='" + esc(token) + "'><button>처음부터 다시</button></form></body></html>")
    return "".join(out)


def _render_profile(state: State, token: str) -> str:
    p = state.profile or {}
    needs = p.get("needs") or {}
    kind = p.get("kind", "unknown")
    pairs: list[tuple[str, Any]] = [
        ("프로젝트", esc(p.get("project"))),
        ("종류", f"<span class='{'ok' if kind != 'unknown' else 'bad'}'>{esc(KIND_KO.get(kind, kind))}</span> ({esc(kind)})"),
        ("런타임 / 프레임워크", f"{esc(p.get('runtime'))} / {esc(p.get('framework'))}"),
        ("진입 파일 / 포트", f"{esc(p.get('entry'))} / {esc(p.get('port'))}"),
        ("DB / 엔진 / 저장소", f"{esc(needs.get('db'))} / {esc(needs.get('db_engine'))} / {esc(needs.get('storage'))}")]
    ev = "".join(f"<tr><td>{esc(e.get('field'))}</td><td>{esc(e.get('path'))}</td><td>{esc(e.get('value'))}</td><td>{esc(e.get('source'))}</td></tr>"
                 for e in (p.get("evidence") or [])) or "<tr><td colspan='4'>근거 없음</td></tr>"
    out = ["<h2>2. 분석 결과</h2>", _rows(pairs),
           f"<table><tr><th>항목</th><th>파일</th><th>값</th><th>출처</th></tr>{ev}</table>"]
    if kind == "unknown":
        out.append("<p class='bad'>종류를 알 수 없어 <b>계획을 만들 수 없습니다</b>(`profile_kind_unresolved`). 파일 구성이 모호하면 추측하지 않습니다.</p>")
    out.append("<h2>3. 설계서 → 계획</h2><p class='muted'>아래 설계서는 <b>규칙으로 만든 제안</b>입니다(LLM 아님). 고쳐도 되고, 허용 범위 밖이면 계획이 거부됩니다.</p>")
    out.append(f"<form method='post' action='/prepare'><input type='hidden' name='token' value='{esc(token)}'>"
               f"<textarea name='design' rows='16'>{esc(state.design_text)}</textarea>"
               f"<table><tr><th>책임자(owner)</th><td><input type='text' name='owner' value='{esc(state.owner)}'></td></tr>"
               f"<tr><th>용도(purpose)</th><td><input type='text' name='purpose' value='{esc(state.purpose)}'></td></tr></table>"
               "<button>계획 만들기·게이트 판정 보기</button></form>")
    return "".join(out)


def _render_prepared(state: State, token: str) -> str:
    pr = state.prepared
    assert pr is not None
    if not pr.ok:
        return f"<h2>4. 결과</h2><p class='bad'>계획이 거부되었습니다: <code>{esc(pr.code)}</code></p><p>{esc(explain_rejection(pr.code))}</p>"
    dep = pr.deployment
    assert dep is not None
    specs = "".join(f"<tr><td>{esc(s.kind)}</td><td>{esc(s.name or '')}</td><td>{esc(', '.join(f'{k}={v}' for k, v in s.params.items()))}</td></tr>" for s in dep.plan.specs)
    verdict_cls = {"ALLOW": "ok", "HOLD": "warn", "DENY": "bad"}.get(pr.gate_verdict, "warn")
    out = ["<h2>4. 계획과 승인 요청문</h2>",
           f"<table><tr><th>종류</th><th>이름</th><th>인자</th></tr>{specs}</table>",
           f"<p>계획 ID <code>{esc(dep.plan.plan_id)}</code> · 내용 확인 코드 <code>{esc(dep.digest[:8])}</code></p>",
           f"<pre>{esc(dep.request_text)}</pre>",
           f"<p>게이트 미리 판정(가짜 환경): <span class='{verdict_cls}'>{esc(pr.gate_verdict)}</span> <code>{esc(pr.gate_code)}</code> {esc(', '.join(pr.gate_reasons))}</p>"]
    if pr.gate_verdict == "ALLOW":
        out.append(f"<form method='post' action='/mock-run'><input type='hidden' name='token' value='{esc(token)}'>"
                   "<button>모의 환경에서 실행(가짜 AWS)</button> <span class='muted'>만들고 → 계획과 같은지 재확인하고 → 모두 정리합니다. 실제 AWS는 호출하지 않습니다.</span></form>")
    else:
        out.append("<p class='muted'>게이트가 허용하지 않아 모의 실행 버튼을 보이지 않습니다.</p>")
    return "".join(out)


def _render_mock(m: MockResult) -> str:
    if m.error:
        return f"<h2>5. 모의 실행 결과</h2><p class='bad'>{esc(m.error)}</p>"
    clean = not m.left_over and not m.teardown_errors
    return ("<h2>5. 모의 실행 결과 (가짜 AWS)</h2>" + _rows([
        ("생성 상태", f"<span class='{'ok' if m.status == 'CREATED' else 'bad'}'>{esc(m.status)}</span>"),
        ("만든 자원", esc(", ".join(m.created) or "없음")),
        ("계획과 다른 점", esc(", ".join(m.deviations) or ("없음(단, 아래 종류의 태그는 확인하지 못함)" if m.unverified_tags else "없음"))),
        ("태그를 확인하지 못한 종류", esc(", ".join(m.unverified_tags) + " — 어댑터가 이 종류의 태그를 읽지 않아 재확인하지 못했습니다(만든 뒤의 태그는 미확인)") if m.unverified_tags else "없음"),
        ("끝까지 가지 못한 사유", esc(m.detail + (" — 어댑터가 아직 만들 수 없는 종류가 있습니다(DB는 #58 병합 전, 함수는 이 어댑터에서 시험하지 않음)" if "NotSupported" in m.detail else "")) if m.detail else "없음"),
        ("정리 뒤 남은 자원", f"<span class='{'ok' if clean else 'bad'}'>{esc(', '.join(m.left_over) or '0개')}</span>"),
        ("정리 중 오류", esc(", ".join(m.teardown_errors) or "없음"))]) +
        "<p class='muted'>가짜 환경에서의 결과입니다. 실제 AWS의 IAM 전파·SSM 연결 등은 이 결과로 알 수 없습니다.</p>")


# ---------- 정리(모의) 결과 화면 — 읽기 전용 ----------
ACTION_KO = {"stop": "중지", "delete": "삭제"}
REASON_KO = {"idle": "12시간 넘게 활동이 없는 서버", "detached_volume_idle": "서버에 붙어 있지 않고 방치된 볼륨",
             "function_gone_log_group_remains": "함수가 사라졌는데 남아 있는 로그 그룹"}
CODE_KO = {"ok": "게이트 통과", "EXECUTED": "실행됨",
           "log_data_needs_decision": "로그 그룹에 데이터가 있어 사람이 정해야 합니다 — 삭제하지 않았습니다",
           "restore_failed": "복원 검사가 실패해 승인을 묻지 않고 거부했습니다 — 삭제하지 않았습니다"}


def _outcome_ko(item: Any) -> str:
    verb = ACTION_KO.get(item.action, item.action)
    if item.outcome == "EXECUTED":
        return f"{verb}됨"
    return {"HELD": "보류(실행하지 않음)", "DENIED": "거부(실행하지 않음)"}.get(item.outcome, item.outcome)


def _asked(demo: CleanupDemo, rid: str) -> tuple[bool, bool]:
    ev = [e for e in demo.events if e.get("resource_id") == rid]
    return any(e["event"] == "owner_asked" for e in ev), any(e["event"] == "approval_issued" for e in ev)


def render_cleanup(ok: CleanupDemo, bad: CleanupDemo) -> str:
    """읽기 전용 화면. 문장은 `Pipeline`이 모의 환경에서 낸 결과(`ok`: 정상, `bad`: 복원 검사가 실패하는 세계)에서만 나온다 — 누르거나 보낼 곳이 없다."""
    out = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>정리(모의) 결과</title><style>{CSS}</style></head><body>",
           "<h1>정리(모의) 결과 (server-guard)</h1>",
           "<div class='box'>모의 환경(가짜 AWS)에서 <b>실제 정리 파이프라인</b>을 돌린 결과를 보여 주는 <b>읽기 전용</b> 화면입니다. 실제 AWS를 건드리지 않고, "
           "이 화면에서는 승인하거나 지울 수 없습니다. 승인은 <b>시연용 가짜 응답기</b>가 대신했을 뿐이며, 실제 승인은 승인 채널에서만 합니다.</div>"]
    rows = "".join(f"<tr><td>{esc(i.label)}</td><td>{esc(ACTION_KO.get(i.action, i.action))}</td>"
                   f"<td>{esc(REASON_KO.get(i.reason, i.reason))} <span class='muted'>(<code>{esc(i.reason)}</code>)</span></td></tr>" for i in ok.items)
    out.append("<h2>1. 무엇을 판정했나</h2><table><tr><th>자원</th><th>제안</th><th>이유</th></tr>" + rows +
               f"<tr><td>{esc('서버에 붙은 원본 볼륨')}</td><td>제안 없음</td><td>서버에 붙어 있어 정리 후보가 아닙니다</td></tr></table>")
    out.append("<p class='muted'>방치 서버는 <b>삭제하지 않고 중지</b>합니다(되돌릴 수 있음). 규칙 제안자가 서버를 중지로만 제안합니다.</p>")
    brows = "".join(f"<tr><td>{esc(i.label)}</td><td>{('<code>' + esc(i.backup_note) + '</code>') if i.backup_note else ('백업 없음 — 중지는 되돌릴 수 있습니다' if i.action == 'stop' else '검사 기록 없음')}</td></tr>"
                    for i in ok.items)
    out.append("<h2>2. 백업·복원 검사</h2><p class='muted'>삭제는 복원 검사가 통과한 최신 백업이 있을 때만 게이트를 지날 수 있습니다.</p>"
               "<table><tr><th>자원</th><th>검사 결과</th></tr>" + brows + "</table>")
    arows = ""
    for i in ok.items:
        asked, approved = _asked(ok, i.resource_id)
        arows += f"<tr><td>{esc(i.label)}</td><td>{'물음' if asked else '묻지 않음'}</td><td>{'승인됨(시연용 가짜 응답)' if approved else '승인 없음'}</td></tr>"
    out.append("<h2>3. 승인(모의)</h2><table><tr><th>자원</th><th>승인 요청</th><th>응답</th></tr>" + arows + "</table>")
    orows = "".join(f"<tr><td>{esc(i.label)}</td><td><b>{esc(_outcome_ko(i))}</b></td>"
                    f"<td>{esc(CODE_KO.get(i.code, i.code))} <span class='muted'>(<code>{esc(i.code)}</code>)</span></td></tr>" for i in ok.items)
    out.append("<h2>4. 결과</h2><table><tr><th>자원</th><th>결과</th><th>설명</th></tr>" + orows + "</table>")
    left = "".join(f"<li>{esc(k)} — {esc(v)}</li>" for k, v in ok.remaining.items()) or "<li>없음</li>"
    out.append(f"<p>끝난 뒤 남은 자원(서버 상태: <b>{esc(ok.server_state)}</b>, 만들어진 백업: {ok.snapshots}개):</p><ul>{left}</ul>")
    vol = next((i for i in bad.items if i.label == "서버에 안 붙은 방치 볼륨"), None)
    if vol is not None:
        asked, _ = _asked(bad, vol.resource_id)
        out.append("<h2>5. 복원 검사가 실패하면</h2><p class='muted'>같은 파이프라인에서 방치 볼륨의 최신 스냅샷이 깨진 세계를 따로 돌렸습니다.</p>"
                   f"<table><tr><th>자원</th><th>결과</th><th>승인 요청</th><th>설명</th></tr><tr><td>{esc(vol.label)}</td><td><b>{esc(_outcome_ko(vol))}</b></td>"
                   f"<td>{'물음' if asked else '묻지 않음'}</td><td>{esc(CODE_KO.get(vol.code, vol.code))} <span class='muted'>(<code>{esc(vol.code)}</code>)</span></td></tr></table>"
                   f"<p>이 볼륨은 {'남아 있습니다' if vol.label in bad.remaining else '지워졌습니다'}.</p>")
    out.append("<h2>이 화면의 한계</h2><ul class='muted'><li>모의 환경(<code>FakeCloud</code>) 결과입니다. 실제 AWS의 스냅샷 소요 시간·복원 검사·삭제 게이트 동작은 이 결과로 알 수 없습니다.</li>"
               "<li>승인은 시연용 가짜 응답기가 모두 승인한 것입니다. 사람이 승인하는 화면이 아닙니다.</li>"
               "<li>Figma 화면설계(CPC) 시안과 같지 않습니다. 시안은 서버를 삭제하지만 실제 정리 규칙은 방치 서버를 <b>중지</b>합니다.</li></ul>")
    out.append("<p><a href='/'>← 처음 화면</a></p></body></html>")
    return "".join(out)


# ---------- AWS 연결(시작) 화면: 시작용 IAM 권한 템플릿 — 읽기 전용 ----------
REPO_ROOT = Path(__file__).resolve().parents[4]
START_TEMPLATE_GENERATOR = REPO_ROOT / "code" / "server_guard" / "scripts" / "build_cfn_start_template.py"
START_TEMPLATE_FILENAME = "sg-start-permissions-template.json"        # 헤더에 들어가므로 ASCII만
START_STACK_NAME = "sg-start-permissions"                              # 가이드 2-0의 CLI 예와 같다
START_REGION = "ap-southeast-2"                                        # D-059: 시작 시험의 승인 범위는 시드니 한 리전


def generate_start_template() -> str:
    """저장소의 생성기(`scripts/build_cfn_start_template.py`)가 정책 JSON 3개에서 **지금** 만든 템플릿(JSON 문자열). AWS를 부르지 않는다.
    생성기를 못 찾거나 정책 파일이 어긋나면 예외가 난다(호출하는 쪽이 사유 종류만 보여 준다)."""
    spec = importlib.util.spec_from_file_location("_sg_build_cfn_start_template", START_TEMPLATE_GENERATOR)
    if spec is None or spec.loader is None:
        raise FileNotFoundError("generator")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return str(mod.render())


def render_start_template(template: dict[str, Any]) -> str:
    """읽기 전용 화면. 자원·출력 목록은 템플릿에서 그대로 읽는다(글자를 미리 박아 두지 않는다)."""
    res = template.get("Resources") or {}
    only_iam = bool(res) and all(str(v.get("Type", "")).startswith("AWS::IAM::") for v in res.values())
    rows = ""
    for lid, v in res.items():
        props = v.get("Properties") or {}
        rows += (f"<tr><td><code>{esc(lid)}</code></td><td><code>{esc(v.get('Type'))}</code></td>"
                 f"<td><code>{esc(props.get('RoleName') or props.get('ManagedPolicyName') or '')}</code></td><td>{esc(props.get('Description', ''))}</td></tr>")
    outs = "".join(f"<tr><td><code>{esc(k)}</code></td><td>{esc((v or {}).get('Description', ''))}</td></tr>" for k, v in (template.get("Outputs") or {}).items())
    cli = (f"aws cloudformation create-stack --stack-name {START_STACK_NAME} \\\n  --template-body file://{START_TEMPLATE_FILENAME} \\\n"
           f"  --capabilities CAPABILITY_NAMED_IAM --region {START_REGION}")
    out = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>AWS 연결 — 시작용 IAM 템플릿</title><style>{CSS}</style></head><body>",
           "<h1>AWS 연결 — 시작용 IAM 설정 템플릿 (server-guard)</h1>",
           "<div class='box'>이 화면은 시작용 IAM 권한 템플릿을 <b>만들어 보여 주고 내려받게</b> 할 뿐입니다. <b>AWS를 부르지 않고, 관리자 자격을 받지 않으며, 스택을 대신 만들지 않습니다.</b> "
           "스택 생성 화면의 <b>\"IAM 리소스를 만들 수 있음을 승인합니다\"</b> 체크는 계정 관리자가 직접 합니다. "
           "<b>수동 절차(가이드 2-1~2-3)가 기본</b>이고 이 템플릿은 같은 결과를 만드는 선택 경로입니다(D-055).</div>",
           "<h2>1. 이 템플릿이 만드는 것</h2><table><tr><th>논리 이름</th><th>종류</th><th>이름</th><th>설명</th></tr>" + rows + "</table>"]
    out.append("<p>" + ("모두 IAM 자원입니다 — <b>과금 자원 없음</b>." if only_iam else "<span class='warn'>IAM이 아닌 자원이 들어 있습니다 — 내용을 확인하세요.</span>") + "</p>")
    out.append("<h2>2. 먼저 있어야 하는 것</h2><ul>"
               "<li><b>테스터 IAM 사용자 <code>sg-tester</code>가 먼저 있어야 합니다</b> — 신뢰 정책이 이 사용자 ARN을 검사하므로 없으면 스택이 실패합니다. 사용자 이름은 고정이며 입력이 없습니다.</li>"
               "<li>IAM 리소스를 만들 수 있는 <b>계정 관리자 권한</b>(이 도구와 에이전트는 그 자격을 받지 않습니다).</li>"
               "<li>같은 이름이 이미 있으면 스택이 실패합니다(이름 고정, 계정당 스택 1개). 가이드 2-1~2-3을 손으로 이미 했다면 이 템플릿을 쓰지 마세요.</li></ul>")
    out.append("<h2>3. 빠르게 하는 방법</h2><ol>"
               f"<li><a href='/start-template.json'>템플릿 내려받기</a> (<code>{esc(START_TEMPLATE_FILENAME)}</code>)</li>"
               "<li>콘솔: CloudFormation → 스택 생성 → 새 리소스 사용 → <b>템플릿 파일 업로드</b>(입력할 매개변수 없음) → <b>\"IAM 리소스를 만들 수 있음을 승인합니다\"에 체크</b> → 스택 생성</li>"
               f"<li>또는 명령(계정 관리자가 본인 자격으로 실행, 리전은 D-059의 시드니):<pre>{esc(cli)}</pre></li></ol>")
    out.append("<h2>4. 끝난 뒤</h2><p>스택 출력 두 값을 로컬 설정에 넣습니다.</p><table><tr><th>출력</th><th>쓰는 곳</th></tr>" + outs + "</table>")
    out.append("<h2>이 화면의 한계</h2><ul class='muted'>"
               "<li>✅ 소유자 개인 계정(시드니)에서 이 템플릿으로 <b>실제 스택 생성에 성공</b>했습니다(2026-11-30 밤, 정책 검증 147/147·C4 2차 합격에 쓰임). ⬜ <code>validate-template</code>·<code>cfn-guard</code>는 따로 실행하지 않았고, 팀 계정에서의 생성은 확인하지 못했습니다.</li>"
               "<li>⬜ 같은 이름이 이미 있을 때 실제로 생성이 거부되는지, <code>cfn-guard</code> 규칙 검사는 확인하지 못했습니다.</li>"
               "<li><b>원클릭 링크는 없습니다</b> — 콘솔의 퀵 생성 링크는 템플릿이 S3에 있어야 하는데 그 위치가 아직 정해지지 않았습니다(소유자 결정).</li>"
               "<li>정리용 역할(<code>sg-cleanup-test</code>)은 이 템플릿 범위 밖입니다.</li></ul>")
    out.append("<p><a href='/'>← 처음 화면</a></p></body></html>")
    return "".join(out)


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
            {"project": profile["project"], "ttl_days": 7, "access": "ssm", "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]},
            ensure_ascii=False, indent=2)

    def prepare(self, design_text: str, owner: str, purpose: str) -> None:
        st = self.state
        if st.profile is None:
            st.message = "먼저 프로젝트 폴더를 분석해 주세요."
            return
        st.design_text, st.owner, st.purpose, st.mock, st.message = design_text, owner, purpose, None, ""
        prepared, err = prepare_preview(st.profile, design_text, owner=owner, purpose=purpose, now=datetime.now(timezone.utc))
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
