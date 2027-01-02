"""프론트엔드(React, `frontend/`)가 쓰는 JSON API.

`webapp.py`(127.0.0.1 전용 서버사이드 HTML 화면)와는 다른 것이다 — 이 모듈은 같은 분석·설계·게이트 로직을
`webapp.py`에서 그대로 가져와 JSON으로만 돌려준다(화면은 프론트엔드가 그린다). 로직을 두 번 쓰지 않도록
`check_folder`·`suggest_design`·`prepare_preview`를 그대로 재사용한다.

안전 경계: 기본 꺼짐인 `/api/agent/interpret`만 설정을 갖춘 경우 자연어 해석을 위해 LLM을 부른다.
`/api/design/prepare`는 게이트 판정을 "미리 보여줄" 뿐 실제 생성은 하지 않는다.
배포·정리 화면의 엔드포인트가 무엇과 대화하는지는 `SERVER_GUARD_WEB_BACKEND`(서버 시작 때 한 번)로 정한다 — `web_backend.py` 머리글 참고.
기본(`mock`)은 지금까지의 스텁 그대로(실제 AWS·게이트 미연결)이고, `engine`은 가상 환경에서 실제 게이트·파이프라인을, `aws`는 실제 AWS에서
같은 엔진을 돌린다(`aws_session`의 승인 표시·MFA 가드가 맞지 않으면 서버가 시작되지 않는다). 알 수 없는 값이면 시작하지 않는다.

실행: PYTHONPATH=src uvicorn server_guard.api:app --reload --port 8000
     (가상 환경 엔진: SERVER_GUARD_WEB_BACKEND=engine, 실제 AWS: 실행 절차 문서의 설정 뒤 SERVER_GUARD_WEB_BACKEND=aws, --reload 없이)
"""
from __future__ import annotations

import asyncio, dataclasses  # noqa: E401 — 다른 문서가 이 파일의 줄 번호를 인용한다
import hashlib
import json
import logging
import os
import re
import tempfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Callable, Iterable, Literal

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .web_limits import WebLimits, session_subject
from .web_privacy import AccessLogFilter, protect_response
from .analyzer_rules import analyze_rules
from .app_run import build_app, resolve_commit, resolve_install
from .executor import RETENTION_DAYS, RETENTION_SUMMARY
from .natural_language import Choice, Hint, Interpretation
from .natural_language_budget import BudgetDenied, ModelBudget, NaturalLanguageBudget
from .natural_language_client import InputTokenCounter, NaturalLanguageHTTPClient
from .natural_language_service import NaturalLanguageConfig, NaturalLanguageService
from . import cost_compare, course_budget_api, course_settings_api, design_compare, member_reach, ops_watch_api, plan_cost_api
from .ops_connect import OpsConnect
from .ops_watch import OpsWatchStore
from .ops_status import FLAG_KO as OPS_FLAG_KO, KIND_KO as OPS_KIND_KO
from .ops_status import ATTENTION_KO as OPS_ATTENTION_KO, OpsReport, describe_attention as describe_ops_attention
from .web_backend import ACTION_KO, ALREADY_STOPPED_LABEL, LABEL_KO, OpsOutcome, OpsTarget, START_DESIGN_KINDS, WebActionError, WebBackend, make_backend
from .web_backend import display_name as _item_name
from .web_backend import CONSOLE_IAM_USERS, START_STACK_NAME, stack_console_link
from .regions import APPROVED_REGIONS
from .webapp_render import START_TEMPLATE_FILENAME
from .web_auth import ENV_PUBLIC_URL, SESSION_COOKIE, SESSION_TTL, STATE_COOKIE, STATE_TTL, AuthConfigError, AuthStoreError, LoginFailed, User, WebAuth
from .web_github import RepoError, RepoSource, UrllibRepoSource, extract_archive, repo_folder_name
from .web_history import DeploymentStatus, HistoryReadError, HistoryStore, summarize_deployments
from .designer import DEFAULT_TTL_DAYS, MAX_TTL_DAYS, START_PLAN_PREFIX
from .webapp import check_folder, generate_start_template, prepare_preview, suggest_design

ALLOWED_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]      # Vite 개발 서버 기본 포트
ALLOWED_HOST_NAMES = {"127.0.0.1", "localhost"}                            # Host 헤더의 호스트 이름(포트 제외)만 본다
MAX_UPLOAD_FILES = 500                                                     # 드래그&드롭 업로드 상한(분석기 자체 상한과는 별개)
MAX_UPLOAD_TOTAL_BYTES = 20 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024                                           # 이 크기로 나눠 받아, 한도를 넘는 양을 분석 폴더에 쓰지 않고 멈춘다 (FastAPI가 호출 전에 요청 본문을 이미 받아 두므로, "전체를 안 읽는다"는 뜻은 아니다)

# 실행 백엔드(모드)는 서버 시작 때 한 번 정한다. 알 수 없는 모드·aws 모드의 승인·설정 문제면 여기서 예외가 나 서버가 뜨지 않는다(fail-closed).
BACKEND: WebBackend = make_backend()
HISTORY = HistoryStore.from_env()                                            # 로컬 SQLite 작업 기록(설정했을 때만). 열지 못하면 여기서 멈춘다
REPOS: RepoSource = UrllibRepoSource()                                       # GitHub 저장소 목록·압축 파일(web_github 머리글, 시험에서 바꿔 끼운다)
INSTALL_RESOLVER = resolve_install                                           # 앱 실행(R2): 그 커밋의 잠금·해시 파일 → 설치 방식(시험에서 바꿔 끼운다)
COMMIT_RESOLVER = resolve_commit                                             # 앱 실행(R2): 저장소 주소 → 기본 브랜치의 지금 커밋(시험에서 바꿔 끼운다)
AUTH = WebAuth.from_env()                                                    # GitHub 로그인(설정했을 때만, web_auth 머리글). 설정이 틀리면 여기서 멈춘다
PUBLIC_PATHS = frozenset({"/api/health", "/api/auth/login", "/api/auth/callback", "/api/auth/me", "/api/auth/logout", "/api/invites/preview", "/api/invites/start"})


def check_startup(auth: WebAuth, mode: str) -> None:
    """로그인을 켠 서버(여러 사람이 쓰는 서버)는 실제 AWS 모드로 띄우지 않는다 — 서버를 띄운 사람의 AWS 권한을 다른 사람이 쓰게 된다."""
    if auth.enabled and mode in ("aws", "aws-start"):
        raise AuthConfigError("로그인을 켠 서버는 aws 모드로 시작하지 않는다(사용자별 AWS 연결은 아직 없다)")


check_startup(AUTH, BACKEND.mode)

def _disabled_natural_language_service() -> NaturalLanguageService:
    return NaturalLanguageService(NaturalLanguageConfig(), None, None, auth_enabled=AUTH.enabled)


@asynccontextmanager
async def _lifespan(application: FastAPI):
    _close_lost_watches()
    service = (_natural_language_service_from_env() if os.environ.get("SERVER_GUARD_NATURAL_LANGUAGE_ENABLED") == "1"
               else _disabled_natural_language_service())
    application.state.natural_language_service = service
    try:
        yield
    finally:
        # 시작 전에 구성한 서비스를 보존하고 실행 중 교체된 상태는 다음 실행에 넘기지 않는다.
        application.state.natural_language_service = service


app = FastAPI(title="server-guard API", version="0.1.0", lifespan=_lifespan)
app.state.natural_language_service = _disabled_natural_language_service()


def _natural_language_service_from_env() -> NaturalLanguageService:
    """서버 시작 때만 읽는 모델·예산 설정. 설정이 빠지거나 잘못되면 기능을 끈다."""
    model = os.environ.get("SERVER_GUARD_NATURAL_LANGUAGE_MODEL", "").strip()
    ledger_path = os.environ.get("SERVER_GUARD_NATURAL_LANGUAGE_LEDGER", "").strip()
    try:
        model_budget = ModelBudget(
            max_input_tokens=int(os.environ["SERVER_GUARD_NATURAL_LANGUAGE_MAX_INPUT_TOKENS"]),
            max_output_tokens=int(os.environ["SERVER_GUARD_NATURAL_LANGUAGE_MAX_OUTPUT_TOKENS"]),
            input_usd_per_million=Decimal(os.environ["SERVER_GUARD_NATURAL_LANGUAGE_INPUT_USD_PER_MILLION"]),
            output_usd_per_million=Decimal(os.environ["SERVER_GUARD_NATURAL_LANGUAGE_OUTPUT_USD_PER_MILLION"]),
            pricing_version=os.environ["SERVER_GUARD_NATURAL_LANGUAGE_PRICING_VERSION"].strip(),
        )
        model_budget.maximum_cost_usd()
    except (BudgetDenied, KeyError, ValueError, InvalidOperation):
        model_budget = None
    configure_natural_language(
        model=model or None,
        model_budget=model_budget,
        ledger_path=ledger_path or None,
    )
    return app.state.natural_language_service


def configure_natural_language(
    *,
    model: str | None,
    model_budget: ModelBudget | None,
    ledger_path: str | Path | None,
    token_counter: InputTokenCounter | None = None,
) -> None:
    """모델별 정책을 공급한다. 별도 계량기가 없으면 Responses 계량을 사용한다."""
    config = NaturalLanguageConfig(
        enabled=os.environ.get("SERVER_GUARD_NATURAL_LANGUAGE_ENABLED") == "1",
        api_key=os.environ.get("OPENAI_API_KEY"),
        public_url=AUTH.public_url if AUTH.enabled else os.environ.get(ENV_PUBLIC_URL),
        model=model,
    )
    budget: NaturalLanguageBudget | None = None
    client: Any = None
    scoped = None
    if (
        config.enabled
        and isinstance(model, str) and model.strip()
        and isinstance(ledger_path, (str, Path))
        and isinstance(model_budget, ModelBudget)
        and (token_counter is None or callable(token_counter))
    ):
        budget = NaturalLanguageBudget(ledger_path, {model: model_budget})
        if os.environ.get("SERVER_GUARD_SCOPED_BUDGET_DIR", "").strip():   # 전체·기관·사용자 범위 예산(`budget_wiring`)
            from .budget_wiring import client_for

            scoped, client = client_for(budget, token_counter, models={model: model_budget})
        else:
            client = NaturalLanguageHTTPClient(budget, token_counter)
    service: Any = NaturalLanguageService(config, budget, client, auth_enabled=AUTH.enabled)
    if scoped is not None:
        from .budget_wiring import ScopedService

        service = ScopedService(scoped, service)
    app.state.natural_language_service = service


@app.exception_handler(RequestValidationError)
async def _validation_error_without_values(request: Request, exc: RequestValidationError) -> JSONResponse:
    """검증 오류(422)는 **어느 필드가 왜** 틀렸는지만 돌려준다 — 입력값(`input`)은 싣지 않는다(#230 리뷰).
    필수 필드가 빠지면 pydantic은 요청 본문 전체를 `input`으로 싣기 때문에, 필드 하나를 가리는 것으로는 MFA 코드·역할 ARN(계정 번호)이 새는 것을 막지 못한다."""
    errors = [{k: v for k, v in err.items() if k in ("type", "loc", "msg")} for err in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


logging.getLogger("uvicorn.access").addFilter(AccessLogFilter())
_limit_policy = os.environ.get("SERVER_GUARD_WEB_LIMITS")
WEB_LIMITS = WebLimits(json.loads(_limit_policy)) if _limit_policy else None


def _allowed() -> tuple[set[str], set[str]]:
    """받는 Host 이름과 POST Origin. 공개 HTTPS에서는 설정한 주소만 받는다. 로컬 HTTP에서만 개발 주소도 허용한다."""
    hosts, origins = set(ALLOWED_HOST_NAMES), set(ALLOWED_ORIGINS)
    if AUTH.enabled:
        if AUTH.public_origin.startswith("https://"):
            return {AUTH.public_host}, {AUTH.public_origin}
        hosts.add(AUTH.public_host)
        origins.add(AUTH.public_origin)
    return hosts, origins


@app.middleware("http")
async def _reject_disallowed_host_and_origin(request: Request, call_next):
    """CORS는 브라우저가 응답을 읽지 못하게 막을 뿐, 서버가 요청을 처리하는 것 자체는 막지 않는다
    (특히 multipart 업로드처럼 사전 요청 없이 보낼 수 있는 요청). `webapp.py`가 이미 하는 것과 같은
    Host·Origin 검사를 여기서도 해서, 이 로컬 전용 서버가 다른 Host·출처의 요청을 처리하지 않게 한다.
    브라우저는 cross-origin POST에 Origin을 반드시 붙이므로(명시적 fetch·form 둘 다), Origin이 없는
    POST까지 허용하면 Origin을 안 보내는 비-브라우저 요청으로 가장한 공격을 막지 못한다 — POST는
    Origin이 있고 허용 목록에 있을 때만 통과시킨다(curl 등 수동 호출은 `-H "Origin: ..."`로 맞춘다)."""
    hosts, origins = _allowed()
    hostname = request.headers.get("host", "").lower().split(":")[0]
    if AUTH.enabled and AUTH.public_origin.startswith("https://") and request.headers.get("host", "").lower() != AUTH.public_origin.split("://")[1]:
        return JSONResponse({"detail": "허용하지 않는 Host입니다."}, status_code=403)
    if hostname not in hosts:
        return JSONResponse({"detail": "허용하지 않는 Host입니다."}, status_code=403)
    if request.method == "POST" and request.headers.get("origin") not in origins:
        return JSONResponse({"detail": "같은 출처의 요청만 받습니다."}, status_code=403)
    if AUTH.enabled and request.method != "OPTIONS" and request.url.path not in PUBLIC_PATHS:   # 로그인을 켜면 공개 경로 밖은 모두 세션이 있어야 한다(새 경로도 기본으로 막힌다)
        try:
            user = await asyncio.to_thread(AUTH.user_for, request.cookies.get(SESSION_COOKIE))    # DB를 기다리는 동안 다른 요청을 막지 않는다
        except AuthStoreError:
            return JSONResponse({"detail": "로그인 정보를 확인하지 못했어요. 잠시 뒤 다시 시도해 주세요."}, status_code=503)
        if user is None:
            return JSONResponse({"detail": "로그인이 필요해요."}, status_code=401)
        if refused := member_reach.refusal(user.reach, request.url.path) or (_NO_FOLDER if request.url.path == "/api/analyze" else None):
            return JSONResponse({"detail": refused}, status_code=403)
        request.state.user = user
    return await call_next(request)


# 가장 바깥에서 인증 전 거절과 예외 응답에도 같은 보호를 적용한다.
@app.middleware("http")
async def _private_responses(request: Request, call_next):
    if not AUTH.enabled:
        return await call_next(request)
    async def limited(req):
        return await WEB_LIMITS.run(req, call_next, lambda: session_subject(AUTH, req.cookies.get(SESSION_COOKIE))) if WEB_LIMITS else await call_next(req)
    return await protect_response(request, limited)


# ---- 작업 프로세스 공용 세션 회수·한도(설정했을 때만, `web_session_guard` 머리글). 마지막에 더해 가장 바깥에 둔다 ----
if os.environ.get("SERVER_GUARD_SESSION_GUARD_DB", "").strip():
    from .web_session_guard import install as _install_session_guard

    _install_session_guard(app, auth=AUTH)


def _user(request: Request) -> User | None:
    return getattr(request.state, "user", None)


def _uid(request: Request) -> int | None:
    user = _user(request)
    return user.github_id if user else None


def _require_current(request: Request) -> None:
    """세션 가드를 켠 서버: 상태를 바꾸기 직전에 회수 여부를 다시 확인한다(요청 본문을 받는 사이의 회수)."""
    check = request.scope.get("cpc.require_current")
    if check is None:
        return
    try:
        check()
    except PermissionError:
        raise HTTPException(403, "권한이 회수됐어요. 다시 로그인해 주세요.") from None
    except Exception:
        raise HTTPException(503, "로그인 정보를 확인하지 못했어요.") from None


def _own(request: Request, plan_id: str) -> None:
    """로그인을 켠 서버: 이 사람이 설계한 계획만. 남의 계획과 없는 계획은 똑같이 404(있는지 알려 주지 않는다)."""
    user = _user(request)
    if not AUTH.enabled:
        return
    try:
        mine = user is not None and AUTH.owns(user, plan_id)
    except AuthStoreError:
        raise HTTPException(503, "로그인 정보를 확인하지 못했어요.") from None
    if not mine:
        raise HTTPException(404, "이 계정의 계획이 아니에요.")
    _require_current(request)


def _approver(request: Request) -> tuple[str, str]:
    user = _user(request)
    if not AUTH.enabled:
        return "owner", "owner"
    # 요청 본문 처리 중 권한이 회수되었으면 앞서 캐시한 신원을 승인자로 넘기지 않는다.
    try:
        current = AUTH.user_for(request.cookies.get(SESSION_COOKIE))
    except AuthStoreError:
        raise HTTPException(503, "로그인 정보를 확인하지 못했어요.") from None
    if current is None or user is None or current.github_id != user.github_id:
        raise HTTPException(401, "다시 로그인해 주세요.")
    _require_current(request)
    return current.approver, f"@{current.login}"


class AgentInterpretRequest(BaseModel):
    text: str = Field(strict=True)


class AgentInterpretResponse(BaseModel):
    intent: Literal["start_deploy", "start_cleanup", "unclear"]
    message: str
    hint: Hint | None
    choices: list[Choice]


@app.post("/api/agent/interpret", response_model=AgentInterpretResponse)
def agent_interpret(req: AgentInterpretRequest, request: Request) -> Interpretation:
    service: NaturalLanguageService = request.app.state.natural_language_service
    extra = {"job_key": request.headers.get("idempotency-key")} if getattr(service, "accepts_job_key", False) else {}
    return service.interpret(req.text, github_id=_uid(request), aws_start=BACKEND.mode == "aws-start", **extra)


class AnalyzeRequest(BaseModel):
    folder: str


class AnalyzeResponse(BaseModel):
    profile: dict[str, Any]
    design_text: str
    source_commit: str | None = None   # GitHub로 시작했으면 분석한 커밋(40자리) — 앱 실행을 넣을 때 같은 커밋으로 승인·배포한다(#227 리뷰)
    source_url: str | None = None      # GitHub로 시작했고 공개 저장소면 그 주소(설계 화면의 앱 실행 칸에 미리 채운다 — 넣는 것은 사람이 누를 때)


def _design_text_for(profile: dict[str, Any]) -> str:
    design = suggest_design(profile)
    if design and BACKEND.mode == "aws-start":                   # 실제 배포 모드: 시작용 권한(v03)이 만들고 지울 수 있는 서버만 제안한다(로그 그룹·DB는 권한 밖)
        design["resources"] = [r for r in design["resources"] if r.get("kind") in START_DESIGN_KINDS]
    if design:
        return json.dumps(design, ensure_ascii=False, indent=2)
    return json.dumps(
        {"project": profile["project"], "ttl_days": DEFAULT_TTL_DAYS, "access": "ssm",
         "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]},
        ensure_ascii=False, indent=2,
    )


def _profile_for(root: Path) -> dict[str, Any]:
    try:
        return dataclasses.asdict(analyze_rules(root, read_pep621=True))
    except Exception as exc:                                    # 분석기가 어떤 이유로든 못 읽으면 종류만 알려준다
        raise HTTPException(500, f"분석하지 못했습니다({type(exc).__name__}).") from exc


def _record_analysis(profile: dict[str, Any], source: str, uid: int | None) -> None:
    """분석 결과의 요약만 남긴다 — 폴더 경로와 근거 문장(파일 원문)은 남기지 않는다."""
    HISTORY.record("analysis", mode=BACKEND.mode, project=profile["project"], status=profile["kind"],
                   detail={"source": source, **{k: profile[k] for k in ("runtime", "framework", "port")}, "db": profile["needs"]["db"], "db_engine": profile["needs"]["db_engine"]}, github_id=uid)


@app.post("/api/analyze", response_model=AnalyzeResponse)
def analyze(req: AnalyzeRequest, request: Request) -> AnalyzeResponse:
    root, err = check_folder(req.folder)
    if root is None:
        raise HTTPException(400, err)
    profile = _profile_for(root)
    _record_analysis(profile, "path", _uid(request))
    return AnalyzeResponse(profile=profile, design_text=_design_text_for(profile))


@app.post("/api/analyze/upload", response_model=AnalyzeResponse)
async def analyze_upload(request: Request, files: list[UploadFile] = File(...)) -> AnalyzeResponse:
    """브라우저에서 폴더를 드래그&드롭해 올린 파일들로 분석한다.

    브라우저는 보안상 드롭한 폴더의 **실제 로컬 경로를 알려주지 않는다** — 그래서 `/api/analyze`(경로 문자열)와는
    따로, 파일 내용 자체를 받아 서버의 임시 폴더에 쓰고 그 폴더를 분석한다. 분석이 끝나면 임시 폴더는 지운다
    (분석기가 보는 "프로젝트 폴더"는 이 요청 동안만 존재한다). 업로드 전송 자체는 각 파일 이름에 상대 경로를
    실어 보낸다(`FormData.append('files', file, relativePath)`)."""
    if not files:
        raise HTTPException(400, "파일이 없습니다.")
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(413, f"파일이 너무 많습니다(최대 {MAX_UPLOAD_FILES}개).")
    with tempfile.TemporaryDirectory(prefix="sg-upload-") as tmp:
        root = Path(tmp).resolve()
        total = 0
        for upload in files:
            rel = (upload.filename or "").replace("\\", "/")
            parts = [p for p in rel.split("/") if p not in ("", ".", "..")]
            if not parts:
                continue
            dest = root.joinpath(*parts).resolve()
            if dest != root and root not in dest.parents:
                continue                                         # 경로 조작 방어(zip-slip과 같은 모양)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as out:
                while chunk := await upload.read(UPLOAD_CHUNK_BYTES):
                    total += len(chunk)
                    if total > MAX_UPLOAD_TOTAL_BYTES:             # 넘는 양은 분석 폴더에 복사하지 않고 멈춘다(요청 자체는 Starlette가 이미 디스크에 받아 둠)
                        raise HTTPException(413, "업로드 용량이 너무 큽니다.")
                    out.write(chunk)
        entries = list(root.iterdir())
        analyze_root = entries[0] if len(entries) == 1 and entries[0].is_dir() else root
        profile = _profile_for(analyze_root)
    _record_analysis(profile, "upload", _uid(request))
    return AnalyzeResponse(profile=profile, design_text=_design_text_for(profile))


class RepoOut(BaseModel):
    full_name: str
    private: bool
    html_url: str
    updated_at: str
    description: str


class RepoListOut(BaseModel):
    signed_in: bool                    # True면 로그인한 사람의 토큰으로 본 목록(비공개 포함), False면 계정 이름의 공개 저장소
    repos: list[RepoOut]
    truncated: bool = False            # 최대 개수까지 받아 더 있을 수 있다 — 화면이 알리고 「계정/저장소」 직접 입력을 안내한다


class GithubAnalyzeRequest(BaseModel):
    full_name: str


def _github_token(request: Request) -> str | None:
    """로그인한 사람의 GitHub 토큰(메모리). 로그인을 끈 서버·로그인하지 않은 요청은 None — 공개 저장소만 다룬다."""
    try:
        return AUTH.github_token_for(request.cookies.get(SESSION_COOKIE))
    except AuthStoreError:
        raise HTTPException(503, "로그인 기록을 읽지 못했어요.") from None


@app.get("/api/github/repos", response_model=RepoListOut)
def github_repos(request: Request, user: str | None = None) -> RepoListOut:
    """고를 수 있는 저장소 목록. 로그인했으면 그 사람이 접근할 수 있는 저장소, 아니면 `user`의 공개 저장소."""
    token = _github_token(request)
    if AUTH.enabled and token is None:
        raise HTTPException(401, "GitHub 저장소를 보려면 다시 로그인해 주세요(서버가 다시 시작되면 로그인이 필요해요).")
    try:
        listed = REPOS.list_repos(token=token, user=None if token else user)
    except RepoError as exc:
        raise HTTPException(exc.status, exc.message) from None
    return RepoListOut(signed_in=token is not None, repos=[RepoOut(full_name=r.full_name, private=r.private, html_url=r.html_url,
                                                                   updated_at=r.updated_at, description=r.description) for r in listed.repos],
                       truncated=listed.truncated)


@app.post("/api/analyze/github", response_model=AnalyzeResponse)
def analyze_github(req: GithubAnalyzeRequest, request: Request) -> AnalyzeResponse:
    """고른 저장소의 기본 브랜치를 받아 임시 폴더에서 분석하고 지운다(업로드 분석과 같은 방식)."""
    token = _github_token(request)
    if AUTH.enabled and token is None:
        raise HTTPException(401, "GitHub 저장소를 받으려면 다시 로그인해 주세요.")
    try:
        repo = REPOS.repo(req.full_name, token=token)
        commit = REPOS.head_commit(repo.full_name, repo.default_branch, token=token)   # 분석할 커밋을 먼저 정하고 그 커밋을 받는다
        with tempfile.TemporaryDirectory(prefix="sg-github-") as tmp:
            archive = Path(tmp) / "repo.tar.gz"
            REPOS.download(repo.full_name, archive, token=token, ref=commit)
            root = Path(tmp) / repo_folder_name(repo.full_name)
            root.mkdir()
            if extract_archive(archive, root) == 0:
                raise HTTPException(400, "저장소에 분석할 파일이 없어요.")
            archive.unlink()
            profile = _profile_for(root)
    except RepoError as exc:
        raise HTTPException(exc.status, exc.message) from None
    _record_analysis(profile, "github", _uid(request))
    return AnalyzeResponse(profile=profile, design_text=_design_text_for(profile), source_url=None if repo.private else repo.html_url,
                           source_commit=None if repo.private else commit)


class PrepareRequest(BaseModel):
    profile: dict[str, Any]
    design_text: str
    owner: str = "owner"
    purpose: str = "외부 프로젝트 적용 시험"
    app_source: str | None = None      # 앱 실행(R2): 공개 GitHub 저장소 주소. 주면 분석 결과(시작 파일·런타임·포트)로 서버의 시작 스크립트를 설계에 넣는다
    app_commit: str | None = None      # GitHub로 분석했으면 그 분석의 커밋 — 주면 지금 기본 브랜치 대신 이 커밋으로 고정한다(분석한 코드 = 승인한 코드)


class ResourceSpecOut(BaseModel):
    kind: str
    name: str | None = None
    params: dict[str, Any]


class StartTemplateOut(BaseModel):
    filename: str       # 내려받을 파일 이름(헤더에 들어가므로 ASCII)
    sha256: str         # 내려받기가 주는 바이트의 SHA-256 — 화면이 보여 주고 사용자가 대조한다
    download_path: str  # 같은 출처의 내려받기 주소
    console_url: str    # CloudFormation 「스택 생성」 콘솔 주소(시드니)
    stack_name: str     # 만들 스택 이름(마법사·연결 확인과 같은 값)
    tester_console_url: str  # IAM 사용자 콘솔 — 템플릿은 sg-tester 사용자·MFA 장치를 만들지 않는다(먼저 있어야 스택이 성공한다)


class CostItemOut(BaseModel):
    kind: str
    label: str
    amount_usd: str      # 반올림하지 않은 값(문자열) — 표시 자릿수는 화면이 정한다


class UncostedOut(BaseModel):
    kind: str
    reason: str          # 단가 없음·지원하지 않는 종류 등 — 추정하지 않고 이름으로 남긴다


class EstimateOut(BaseModel):
    """설계 단계의 예상 비용(D-121 ②). 실제 청구 금액이 아니다(K-77): 세금·무료 사용량·데이터 전송비가 빠지고 24시간 계속 운영을 가정한다."""
    region: str
    days: int                    # 설계서의 `ttl_days`(없으면 기본값)
    subtotal_usd: str            # 계산한 항목의 합(문자열). `uncosted`가 있으면 총액이 아니다
    complete: bool               # 계산 못 한 항목과 확인 전 단가가 모두 없을 때만 참
    items: list[CostItemOut]
    uncosted: list[UncostedOut]
    unverified: list[str]        # 확인 전 단가를 쓴 항목
    assumptions: list[str]
    price_dates: list[str]       # 쓴 단가 중 수집일을 확인한 것의 날짜


class PrepareResponse(BaseModel):
    ok: bool
    code: str
    plan_id: str | None = None
    digest: str | None = None
    request_text: str | None = None
    specs: list[ResourceSpecOut] | None = None
    gate_verdict: str | None = None
    gate_code: str | None = None
    gate_reasons: list[str] | None = None
    start_template: StartTemplateOut | None = None   # 설계를 준비하며 만든 시작용 IAM 템플릿(내려받기·콘솔 주소) — 못 만들면 None
    start_template_error: str | None = None          # 못 만든 사유의 종류(예외 이름)만 — 경로·내용은 싣지 않는다
    estimate: EstimateOut | None = None              # 예상 비용 — 계산하지 못하면 None(승인 요청문은 「확인 전」으로 남는다)


START_TEMPLATE_DOWNLOAD = "/api/design/start-template.json"
START_TEMPLATE_REGION = sorted(APPROVED_REGIONS)[0]    # 시작용 정책·승인이 허용하는 리전(시드니) — 콘솔 주소에 쓴다


def _estimate_out(est: Any) -> EstimateOut | None:
    if est is None:
        return None
    return EstimateOut(
        region=est.region, days=est.days, subtotal_usd=str(est.subtotal), complete=est.complete,
        items=[CostItemOut(kind=i.kind, label=i.label, amount_usd=str(i.amount)) for i in est.items],
        uncosted=[UncostedOut(kind=u.kind, reason=u.reason) for u in est.uncosted],
        unverified=list(est.unverified), assumptions=list(est.assumptions), price_dates=list(est.price_dates),
    )


def _start_template() -> tuple[StartTemplateOut | None, str | None]:
    """저장소 생성기가 정책 JSON에서 **지금** 만든 시작용 IAM 템플릿의 지문과 주소. AWS를 부르지 않는다.
    템플릿은 프로젝트마다 다르지 않다 — 실행 권한 범위(서버 1대 + 접속 자원)가 정해져 있다(D-091). 못 만들면 설계는 그대로 두고 사유 종류만 돌려준다."""
    try:
        text = generate_start_template()
    except Exception as exc:                      # 생성기·정책 파일이 어긋남 — 설계 준비를 막지 않는다
        return None, type(exc).__name__
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return StartTemplateOut(filename=START_TEMPLATE_FILENAME, sha256=digest,
                            download_path=f"{START_TEMPLATE_DOWNLOAD}?sha256={digest}",   # 내려받기를 화면에 보여 준 지문에 묶는다(#244 리뷰)
                            console_url=stack_console_link(START_TEMPLATE_REGION), stack_name=START_STACK_NAME,
                            tester_console_url=CONSOLE_IAM_USERS), None


def _with_app(profile: dict[str, Any], design_text: str, source: str, commit: str | None = None) -> str:
    """설계서의 서버에 앱 실행(R2)을 넣는다 — 값은 분석 결과에서만(지어내지 않는다). 넣을 수 없으면 400."""
    if commit is not None:                                          # 분석한 커밋을 그대로 쓴다(형식은 아래 build_app이 다시 본다)
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise HTTPException(400, "커밋은 40자리 소문자 16진수여야 해요.")
    else:
        try:
            commit = COMMIT_RESOLVER(source.strip())                # 승인할 커밋을 지금 확정한다(기본 브랜치의 현재 커밋) — 지문·승인 화면에 들어간다
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    app_spec, err = build_app(profile, source, commit, "none")
    if app_spec is not None:                                        # 의존성 설치 방식은 그 커밋의 잠금·해시 파일로 정한다(없으면 앱 실행을 넣지 않는다)
        try:
            app_spec, err = build_app(profile, source, commit, INSTALL_RESOLVER(app_spec["source"], commit, app_spec["workdir"], app_spec["runtime"]))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    if app_spec is None:
        raise HTTPException(400, err)
    try:
        design = json.loads(design_text)
        servers = [r for r in design.get("resources", []) if isinstance(r, dict) and r.get("kind") == "instance"]
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(400, "설계서가 올바른 JSON이 아닙니다.") from None
    if len(servers) != 1:
        raise HTTPException(400, "앱을 실행할 서버(EC2)가 설계서에 하나 있어야 해요.")
    servers[0].setdefault("params", {})["app"] = app_spec
    return json.dumps(design, ensure_ascii=False, indent=2)


@app.post("/api/design/prepare", response_model=PrepareResponse)
def prepare(req: PrepareRequest, request: Request) -> PrepareResponse:
    if BACKEND.mode == "aws-start":                              # 게이트도 막지만, 승인 화면까지 가기 전에 이유를 알린다
        try:
            kinds = {r.get("kind") for r in json.loads(req.design_text).get("resources", [])}
        except (ValueError, AttributeError, TypeError):
            kinds = set()
        extra = sorted(k for k in kinds if k not in START_DESIGN_KINDS and isinstance(k, str))
        if extra:
            raise HTTPException(400, f"실제 배포 모드에서는 서버(EC2)만 만들 수 있어요 — {', '.join(extra)}는 시작용 권한(v03) 밖이라 만들지 않아요.")
    design_text = req.design_text
    if req.app_source:
        design_text = _with_app(req.profile, design_text, req.app_source, req.app_commit)
    prepared, err = prepare_preview(
        req.profile, design_text, owner=req.owner, purpose=req.purpose, now=datetime.now(timezone.utc),
        plan_prefix=START_PLAN_PREFIX if BACKEND.mode == "aws-start" else "",   # 실제 배포 모드: 계획 ID(=세션 태그)가 시작용 역할 신뢰 정책의 `plan-start-check-*`를 맞춘다
        region=START_TEMPLATE_REGION, budget=_course_budget(request),   # 승인한 리전은 시드니 하나뿐이다 — 예상 비용도 그 리전의 단가로 낸다
    )
    if prepared is None:
        raise HTTPException(400, err)
    if not prepared.ok:
        HISTORY.record("design", mode=BACKEND.mode, project=str(req.profile.get("project", "")), status="rejected", detail={"code": prepared.code}, github_id=_uid(request))
        return PrepareResponse(ok=False, code=prepared.code)
    dep = prepared.deployment
    assert dep is not None
    user = _user(request)
    if user is not None:                                         # 로그인을 켠 서버: 이 계획의 주인을 먼저 남긴다(못 남기면 계획을 돌려주지 않는다)
        try:
            AUTH.set_owner(dep.plan.plan_id, user)
        except AuthStoreError:
            raise HTTPException(503, "계획의 주인을 기록하지 못했어요. 잠시 뒤 다시 시도해 주세요.") from None
    if BACKEND.deploy is not None:                               # engine·aws: 승인 때 지문을 대조할 수 있게 서버가 계획을 기억한다
        BACKEND.deploy.remember(dep)
    specs = [ResourceSpecOut(kind=s.kind, name=s.name, params=s.params) for s in dep.plan.specs]
    template, template_error = _start_template()
    HISTORY.record("design", mode=BACKEND.mode, project=str(req.profile.get("project", "")), plan_id=dep.plan.plan_id, status=prepared.gate_verdict or "",
                   detail={"gate_code": prepared.gate_code, "resources": [{"kind": s.kind, "name": s.name} for s in specs]}, github_id=_uid(request))
    return PrepareResponse(
        ok=True, code="ok", plan_id=dep.plan.plan_id, digest=dep.digest, request_text=dep.request_text,
        specs=specs, gate_verdict=prepared.gate_verdict, gate_code=prepared.gate_code,
        gate_reasons=list(prepared.gate_reasons), start_template=template, start_template_error=template_error,
        estimate=_estimate_out(dep.estimate),
    )


@app.get(START_TEMPLATE_DOWNLOAD)
def start_template_download(sha256: str = Query(pattern=r"^[0-9a-f]{64}$")) -> Response:
    """시작용 IAM 템플릿 내려받기 — 읽기 전용(AWS를 부르지 않고 상태를 바꾸지 않는다).
    **화면에 보여 준 지문(`sha256`)과 같은 바이트만** 준다 — 설계 준비 뒤 정책 파일이 바뀌어 다시 만든 템플릿이 다르면 409(설계를 다시 준비).
    검사한 것과 내려주는 것이 같은 바이트다(지금 만든 `text`의 지문을 비교한 뒤 그 `text`를 그대로 보낸다 — #244 리뷰 TOCTOU)."""
    try:
        text = generate_start_template()
    except Exception as exc:
        raise HTTPException(500, f"템플릿을 만들지 못했어요({type(exc).__name__}).") from None
    data = text.encode("utf-8")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise HTTPException(409, "템플릿이 설계를 준비한 뒤 바뀌었어요 — 설계를 다시 준비해 새 지문을 받아 주세요.")
    return Response(data, media_type="application/json; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{START_TEMPLATE_FILENAME}"', "Cache-Control": "no-store"})


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


class BackendOut(BaseModel):
    mode: str
    label: str
    instance: str  # 서버 인스턴스 ID(시작할 때마다 새로) — 위험 작업 요청에 함께 보내 서버가 대조한다(web_backend.WebBackend.check_client)
    deploy_enabled: bool = True          # 배포(생성)를 받는가 — aws 모드는 복구 역할 준비 전이라 닫혀 있다(화면은 연결·승인 버튼을 막는다)
    deploy_blocked_reason: str | None = None
    start_role_name: str | None = None   # 실제 배포 모드의 시작용 역할 이름(계정 번호 없이) — 화면이 「이 서버의 역할로 연결」에 보여 준다
    mfa_on_screen: bool = False          # 승인·되돌리기 때 MFA 코드를 화면에서 받는가(aws-start) — 아니면 서버 터미널이 묻는다


@app.get("/api/backend", response_model=BackendOut)
def backend_mode() -> BackendOut:
    """화면이 「모의 응답인지·실제 게이트인지·실제 AWS인지」를 서버의 실제 모드에서 받아 그대로 표시한다(화면이 스스로 짐작하지 않는다)."""
    return BackendOut(mode=BACKEND.mode, label=BACKEND.label, instance=BACKEND.instance, deploy_enabled=BACKEND.deploy_enabled,
                      deploy_blocked_reason=BACKEND.deploy_blocked_reason, start_role_name=BACKEND.start_role_name,
                      mfa_on_screen=BACKEND.mfa_on_screen)


def _screen_mfa():
    """화면에서 MFA 코드를 받는 모드(aws-start)의 받는 곳. 다른 모드에 코드를 보내면 거절한다(받아 두지 않는다)."""
    if BACKEND.mfa is None:
        raise WebActionError(400, "이 서버는 화면에서 MFA 코드를 받지 않아요 — 실제 배포 모드(aws-start)에서만 받아요.")
    return BACKEND.mfa


def _check_client(expected_mode: str | None, server_instance: str | None) -> None:
    try:
        BACKEND.check_client(expected_mode, server_instance)
    except WebActionError as exc:
        raise _http(exc) from None


def _http(exc: WebActionError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


# ---- 04 운영(Ops) — 읽기 전용(D-049) ----
_OPS_PLAN_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}")


class OpsItemOut(BaseModel):
    id: str
    kind: str
    kind_label: str
    state: str
    age_days: int
    days_left: int | None
    expires: date | None = None           # 클라우드 expires 태그의 만료일
    flags: list[str]
    allocated_storage_gb: int | None = None  # DB 설정 용량. 실제 저장 공간 사용량은 아님


class OpsAttentionReasonOut(BaseModel):
    code: str                             # ops_status.AttentionCode 값
    label: str
    detail: str


class OpsAttentionOut(BaseModel):
    target: str                           # 자원 ID, 또는 종류 전체를 읽지 못했으면 종류 이름(whole_kind)
    kind: str
    kind_label: str
    whole_kind: bool
    reasons: list[OpsAttentionReasonOut]


def _ops_attention_out(report: OpsReport) -> list[OpsAttentionOut]:
    return [OpsAttentionOut(target=e.target, kind=e.kind, kind_label=OPS_KIND_KO.get(e.kind, e.kind), whole_kind=e.whole_kind,
                            reasons=[OpsAttentionReasonOut(code=r.code.value, label=OPS_ATTENTION_KO[r.code],
                                                           detail=describe_ops_attention(r, report.idle_for)) for r in e.reasons])
            for e in report.attention]


class OpsStatusOut(BaseModel):
    mode: str
    label: str
    taken_at: str
    scope: str
    server_state: str                     # running | stopped | unknown(서버가 없거나 읽지 못함)
    reachable: bool = False               # 접속 확인은 하지 않는다
    reachable_checked: bool = False
    ttl_days: int | None = None           # 서버가 모르는 값은 비운다(지어내지 않는다)
    elapsed_days: int | None = None
    test_url: str | None = None
    items: list[OpsItemOut]
    unchecked: list[str]                  # 「없음」이 아니라 「확인하지 못함」
    out_of_scope: int
    attention: list[OpsAttentionOut]      # 먼저 볼 것 — 급한 것부터(ops_status.ATTENTION_ORDER)
    attention_counts: dict[str, int]      # total과 사유별 건수


@app.get("/api/ops/status", response_model=OpsStatusOut)
def ops_status(request: Request, plan_id: str = "ops-view") -> OpsStatusOut:
    if not _OPS_PLAN_ID.fullmatch(plan_id):
        raise HTTPException(400, "계획 ID 형식이 올바르지 않아요.")
    if AUTH.enabled and plan_id == "ops-view":
        raise HTTPException(404, "이 계정의 계획이 아니에요.")
    _own(request, plan_id)
    try:
        report = BACKEND.ops_report(plan_id)
    except WebActionError as exc:
        raise _http(exc) from None
    servers = [i for i in report.items if i.kind == "instance"]
    unread = {kind for kind, _ in report.unchecked}
    if "instance" in unread or not servers:
        server_state = "unknown"
    elif any(i.state == "running" for i in servers):
        server_state = "running"
    elif all(i.state == "stopped" for i in servers):
        server_state = "stopped"
    else:
        server_state = "unknown"
    return OpsStatusOut(
        mode=BACKEND.mode, label=BACKEND.label, taken_at=report.taken_at.isoformat(timespec="seconds"), scope="=".join(report.scope),
        server_state=server_state, out_of_scope=report.out_of_scope,
        attention=_ops_attention_out(report), attention_counts=report.attention_counts(),
        items=[OpsItemOut(id=i.id, kind=i.kind, kind_label=OPS_KIND_KO.get(i.kind, i.kind), state=i.state, age_days=i.age_days, days_left=i.days_left, expires=i.expires,
                          flags=[OPS_FLAG_KO[f] for f in i.flags], allocated_storage_gb=i.allocated_storage_gb) for i in report.items],
        unchecked=[f"{OPS_KIND_KO.get(kind, '방치 판정' if kind == 'idle_detector' else kind)} 확인 못 함({why.split('(')[0]})" for kind, why in report.unchecked])


# ---- 03 배포(Deploy) ----
# frontend/src/legacy/pages/Deploy/가 쓰는 JSON API. engine·aws-start 모드는 `BACKEND.deploy`(web_backend.DeployBackend)가
# 보관한 계획의 지문과 대조한 뒤 게이트(gate.py)·생성(provision.py)을 실제로 부른다. mock 모드(`BACKEND.deploy is None`)만
# 아래 `_deploy_state`의 메모리 상태로 같은 모양의 응답을 돌려주는 스텁이다(서버를 다시 시작하면 사라진다).
# 승인은 Deploy의 feeConfirmed와 같은 원칙을 따른다: 체크박스는 화면에서만 막지 말고 서버도 다시 검사한다.

IAM_ROLE_ARN_PATTERN = re.compile(r"^arn:aws:iam::\d{12}:role/.+\Z")

_deploy_state: dict[str, dict[str, Any]] = {}


def _deploy_state_for(plan_id: str) -> dict[str, Any]:
    return _deploy_state.setdefault(plan_id, {"aws_connected": False, "approval": "pending"})


class DeployAwsConnectIn(BaseModel):
    plan_id: str
    role_arn: str = ""
    use_server_role: bool = False        # True면 ARN 대신 이 서버의 시작용 역할로 연결한다(정해 둔 역할이 있는 모드만)


class ConnectCheckOut(BaseModel):
    key: str
    label: str
    status: Literal["ok", "fail", "unchecked"]   # unchecked = 이번에 읽지 않음(승인 때 AWS가 확인하거나 앞 단계가 막힘)
    detail: str = ""
    help: str | None = None                       # 무엇을 하면 되는지(명령·절차)
    link: str | None = None                       # 고칠 곳(AWS 콘솔 페이지, 계정 번호 없음)


class DeployAwsConnectOut(BaseModel):
    connected: bool
    mode: str = "mock"
    checks: list[ConnectCheckOut] = []           # 실제 배포 모드: 연결 확인 항목(읽기만). 실패가 있으면 connected=False


@app.post("/api/deploy/aws/connect", response_model=DeployAwsConnectOut)
def deploy_connect_aws(req: DeployAwsConnectIn, request: Request) -> DeployAwsConnectOut:
    _own(request, req.plan_id)
    if req.use_server_role:
        if BACKEND.deploy is None:
            raise HTTPException(400, "이 서버에는 정해 둔 시작용 역할이 없어요 — 역할 ARN을 붙여 넣어 주세요.")
        try:
            connected, checks = BACKEND.deploy.connect_server_role(req.plan_id)
        except WebActionError as exc:
            raise _http(exc) from None
        return DeployAwsConnectOut(connected=connected, mode=BACKEND.mode, checks=checks)
    if not IAM_ROLE_ARN_PATTERN.match(req.role_arn.strip()):
        raise HTTPException(400, "올바른 IAM 역할 ARN 형식이 아니에요.")
    if BACKEND.deploy is not None:
        try:
            connected, checks = BACKEND.deploy.connect(req.plan_id, req.role_arn)
        except WebActionError as exc:
            raise _http(exc) from None
        return DeployAwsConnectOut(connected=connected, mode=BACKEND.mode, checks=checks)
    _deploy_state_for(req.plan_id)["aws_connected"] = True
    return DeployAwsConnectOut(connected=True)


class DeployApprovalIn(BaseModel):
    plan_id: str
    action: str = "approve"  # "approve" | "hold" | "resume"
    # 승인(approve)일 때만 본다 — 지문 전체를 보내게 해서(화면은 앞 8자만 보여줌) "이 계획 내용 그대로"
    # 승인하는 것인지 확인한다. engine·aws-start는 서버가 보관한 계획의 지문과 대조하고(다르면 400, 아무것도 만들지 않음),
    # mock 스텁만 "비어 있지 않다"를 검사한다.
    digest: str = ""
    fee_confirmed: bool = False
    # 화면이 승인 직전에 다시 받은 서버 모드·인스턴스(engine·aws에서는 필수, 다르면 409 — 서버 재시작으로 모드가 바뀐 것을 옛 표기로 승인하지 않게)
    expected_mode: str | None = None
    server_instance: str | None = None
    # 실제 배포 모드(aws-start): 인증 앱의 MFA 코드(숫자 6자리). 이 요청의 세션을 만들 때 한 번만 쓰고 버린다 — 기록·로그·응답에 남기지 않는다.
    # 타입도 받지 않고(Any) 형식 검사는 web_backend.valid_mfa_code가 한다 — 숫자·배열로 와도 400 「6자리」로 거절하고 값은 되돌려 보내지 않는다. 주지 않으면 서버 터미널이 묻는다.
    mfa_code: Any = Field(default=None, repr=False)


class DeployApprovalOut(BaseModel):
    verdict: str | None  # "ALLOW" | "HOLD" | "DENY" | None(hold·resume 응답엔 판정이 없다)
    held: bool
    status: str
    created: list[str]
    error: str | None
    mode: str = "mock"


def _recorded_deploy(req: DeployApprovalIn, out: DeployApprovalOut, uid: int | None) -> DeployApprovalOut:
    HISTORY.record("deploy", mode=BACKEND.mode, plan_id=req.plan_id, status=out.verdict or out.status,
                   detail={"action": req.action, "status": out.status, "created": out.created, "error": out.error}, github_id=uid)
    return out


@app.post("/api/deploy/approval/submit", response_model=DeployApprovalOut)
def deploy_submit_approval(req: DeployApprovalIn, request: Request, after: BackgroundTasks) -> DeployApprovalOut:
    _own(request, req.plan_id)
    if req.action not in ("approve", "hold", "resume"):
        raise HTTPException(400, "모르는 action이에요.")
    if req.action == "approve":
        _check_client(req.expected_mode, req.server_instance)
    if BACKEND.deploy is not None:                               # engine·aws: 보관한 계획의 지문과 대조한 뒤 게이트로 실행(web_backend.DeployBackend)
        try:
            if req.mfa_code is not None and req.action == "approve":
                _screen_mfa().offer(req.plan_id, req.mfa_code)
            try:
                out = BACKEND.deploy.submit(req.plan_id, req.action, req.digest, req.fee_confirmed, approver=_approver(request)[0])
            finally:
                if BACKEND.mfa is not None:
                    BACKEND.mfa.withdraw(req.plan_id)            # 쓰지 않았어도(검사에서 거절 등) 남기지 않는다
        except WebActionError as exc:
            raise _http(exc) from None
        if out.status == "created":
            _watch_deployed_repo(request, req.plan_id, after)
        return _recorded_deploy(req, DeployApprovalOut(verdict=out.verdict, held=out.held, status=out.status, created=out.created, error=out.error, mode=BACKEND.mode), _uid(request))
    state = _deploy_state_for(req.plan_id)
    if req.action == "hold":
        state["approval"] = "held"
        return _recorded_deploy(req, DeployApprovalOut(verdict=None, held=True, status="held", created=[], error=None), _uid(request))
    if req.action == "resume":
        state["approval"] = "pending"
        return _recorded_deploy(req, DeployApprovalOut(verdict=None, held=False, status="pending", created=[], error=None), _uid(request))
    if state["approval"] == "held":
        raise HTTPException(409, "보류 중이에요 — 먼저 검토를 다시 열어 주세요.")
    if not state["aws_connected"]:
        raise HTTPException(400, "AWS 연결이 필요해요.")
    if not req.digest:
        raise HTTPException(400, "계획 지문(digest)이 없어요 — 설계를 다시 준비해 주세요.")
    if not req.fee_confirmed:
        raise HTTPException(400, "예상 요금 확인이 필요해요.")
    state["approval"] = "approved"
    return _recorded_deploy(req, DeployApprovalOut(verdict="ALLOW", held=False, status="approved", created=[], error=None), _uid(request))


# ---- 05 정리(Cleanup) 화면 ----
# frontend/src/legacy/pages/Cleanup/이 쓰는 JSON API. engine·aws 모드는 `BACKEND.cleanup`(web_backend.CleanupBackend)이
# 백업·복원 검사(backup.py)·승인 게이트·실행기(executor.py)를 거치는 정리 파이프라인을 실제로 돌린다.
# mock 모드(`BACKEND.cleanup is None`)만 아래 예시 값과 프로세스 메모리 상태로 같은 모양의 응답을 돌려주는 스텁이다
# (서버를 다시 시작하면 사라지고, 실제 감사 기록이 아님). aws-start 모드는 정리 화면을 닫는다(`_cleanup_open`).
# 응답 모양(필드명)은 모드와 관계없이 같아야 프론트(`types/cleanup.ts`)가 안 바뀐다.

_CLEANUP_PROJECT_LABEL = "flask-postgres-basic · 테스트 환경"

_CLEANUP_RESOURCES = [
    {"name": "테스트 앱 서버 (EC2)", "plan": "삭제", "status": "실행 중"},
    {"name": "프로젝트 DB (RDS)", "plan": "백업 후 삭제", "status": "사용 중"},
    {"name": "연결 디스크 (EBS)", "plan": "삭제", "status": "사용 중"},
    {"name": "앱 로그", "plan": "14일 보존", "status": "보존 선택"},
]
_CLEANUP_BACKUP_TARGETS = [{"target": "프로젝트 DB (RDS)", "retention": "7일", "cost": "약 300원 / 7일"}]
_CLEANUP_BACKUP_NAME = "cpc-db-20261130"
_CLEANUP_BACKUP_RETENTION_LABEL = "2026.12.07 18:00까지 · 7일"

_CLEANUP_APPROVAL_BY_CONTEXT = {
    "initial": {
        "backupRow": {"name": _CLEANUP_BACKUP_NAME, "retention": "7일 · 12/07까지", "cost": "약 300원 / 7일"},
        "deleteSection": [
            {"label": "삭제", "value": ["테스트 앱 서버 (EC2) · 프로젝트 DB (RDS)", "연결 디스크 (EBS)"]},
            {"label": "보존", "value": "DB 백업 7일 · 앱 로그 14일"},
        ],
        "costNoteLines": ["삭제를 시작하면 앱 접속이 중단돼요.", "남겨 둔 백업과 앱 로그에는 저장 비용이 생겨요."],
    },
    "retry": {
        "backupRow": {"name": _CLEANUP_BACKUP_NAME, "retention": "7일 · 12/07까지", "cost": "약 300원 / 7일"},
        "deleteSection": [
            {"label": "삭제 재시도", "value": "연결 디스크 (EBS)만"},
            {"label": "재시도 제외", "value": "EC2 삭제 확인 완료 · RDS 확인 중"},
            {"label": "보존", "value": "DB 백업 7일 · 앱 로그 14일"},
        ],
        "costNoteLines": [
            "앱 서버는 이미 삭제됐어요. 앱에 접속할 수 없어요.",
            "EBS가 남은 동안, 백업·로그를 보존하는 동안 비용이 생겨요.",
        ],
    },
}
_CLEANUP_CHECKLIST_LABEL = "삭제 대상과 남는 백업을 확인했어요"

_CLEANUP_RESULT_ROWS = [
    {"resource": "EC2", "status": "삭제 확인 완료", "detail": "삭제 확인(예시)"},
    {"resource": "RDS", "status": "삭제 확인 중", "detail": "완료로 보지 않아요"},
    {"resource": "DB 백업", "status": "보존 중", "detail": [_CLEANUP_BACKUP_NAME, "7일 · 12/07까지"]},
    {"resource": "연결 디스크 (EBS)", "status": "삭제 실패 · 자원 남아 있음", "detail": "삭제 권한 부족"},
    {"resource": "앱 로그", "status": "보존 중", "detail": "14일 보존"},
]
_CLEANUP_REMAINING_COST_LINES = [
    "EBS가 남아 저장 비용이 계속 생겨요.",
    "DB는 삭제 확인 전까지 비용이 남을 수 있어요.",
    "백업과 보존한 로그에도 저장 비용이 남아요.",
]

_CLEANUP_RETRY_REVIEW = {
    "retryRows": [{"resource": "연결 디스크 (EBS)", "action": "삭제 재요청", "reason": "삭제 권한 부족"}],
    "permissionNoteLines": ["EBS 삭제 권한을 확인한 뒤 새 승인을 요청해요.", "남아 있는 동안 저장 비용이 계속 생겨요."],
    "preserveRow": {"name": _CLEANUP_BACKUP_NAME, "retention": "7일 · 12/07까지", "cost": "약 300원 / 7일"},
    # preserveNoteLines는 RDS 확인 상태에 따라 cleanup_retry_review가 그때그때 만든다(아래 참고).
}

_cleanup_state: dict[str, dict[str, Any]] = {}


def _cleanup_state_for(plan_id: str) -> dict[str, Any]:
    return _cleanup_state.setdefault(
        plan_id, {"backup": "idle", "approval": "pending", "result_checks": 0, "ebs_retried": False},
    )


_CLEANUP_RDS_CONFIRM_AFTER_CHECKS = 3  # RDS 삭제 확인은 몇 번 더 물어봐야 끝나는 것처럼 흉내 낸다(폴링이 의미 있도록)


def _cleanup_rds_confirmed(state: dict[str, Any]) -> bool:
    return state["result_checks"] >= _CLEANUP_RDS_CONFIRM_AFTER_CHECKS


class CleanupResourceRowOut(BaseModel):
    name: str
    plan: str
    status: str
    id: str | None = None   # 자원 ID(engine·aws) — 운영 화면의 대상과 맞춰 보는 데 쓴다. 모의 행에는 없다


class CleanupBackupTargetRowOut(BaseModel):
    target: str
    retention: str
    cost: str


class CleanupPlanOut(BaseModel):
    project: str
    overdue: bool
    resources: list[CleanupResourceRowOut]
    backupTargets: list[CleanupBackupTargetRowOut]
    backupState: str
    backupName: str
    backupRetentionLabel: str
    approvalState: str  # "pending" | "held" | "approved" — 새로고침·재진입 때 화면이 어디로 돌아가야 할지 이 값으로 정한다
    mode: str = "mock"


def _cleanup_plan_out(plan_id: str) -> CleanupPlanOut:
    state = _cleanup_state_for(plan_id)
    return CleanupPlanOut(
        project=_CLEANUP_PROJECT_LABEL,
        overdue=False,
        resources=[CleanupResourceRowOut(**r) for r in _CLEANUP_RESOURCES],
        backupTargets=[CleanupBackupTargetRowOut(**r) for r in _CLEANUP_BACKUP_TARGETS],
        backupState=state["backup"],
        backupName=_CLEANUP_BACKUP_NAME,
        backupRetentionLabel=_CLEANUP_BACKUP_RETENTION_LABEL,
        approvalState=state["approval"],
    )


# ---- engine·aws 모드의 정리 응답(같은 모양, 내용은 실제 제안·백업·게이트·클라우드 재조회에서) ----
_ENGINE_BACKUP_RETENTION = "직접 지울 때까지 보존(자동 삭제 없음)"
_ENGINE_COST_UNKNOWN = "계산하지 않음"


def _cleanup_open() -> None:
    """aws-start(실제 배포 전용) 모드에는 정리 화면이 없다 — 정리용 세션이 없으므로 모의 값을 실제처럼 보여 주지 않고 거절한다."""
    if BACKEND.mode == "aws-start":
        raise HTTPException(409, "이 서버(실제 배포 모드)에는 정리 화면이 없어요 — 배포 화면의 「이번 배포 되돌리기」로 이번 배포가 만든 자원을 지워 주세요.")


def _cleanup_session(plan_id: str):
    assert BACKEND.cleanup is not None
    try:
        return BACKEND.cleanup.session(plan_id)
    except WebActionError as exc:
        raise _http(exc) from None


def _resource_state(s: Any, it: Any) -> str:
    try:
        return str(getattr(s.cloud.get(it.resource_id, it.kind), "state", "") or "있음")
    except Exception:
        return "읽지 못함"


def _engine_plan_out(plan_id: str) -> CleanupPlanOut:
    cb = BACKEND.cleanup
    assert cb is not None
    s = _cleanup_session(plan_id)
    rows = [CleanupResourceRowOut(name=_item_name(it), plan=ACTION_KO.get(it.action, it.action) if it.label == "cleanup" else LABEL_KO.get(it.label, it.label),
                                  status=_resource_state(s, it), id=it.resource_id) for it in s.items]
    targets = [CleanupBackupTargetRowOut(target=_item_name(it), retention="게이트 기준: 24시간 안의 백업 + 복원 검사 통과",
                                         cost=_ENGINE_COST_UNKNOWN) for it in cb.deletes(s) if it.kind in ("volume", "instance")]   # 스냅샷으로 백업하는 종류만(로그 그룹은 게이트가 데이터 유무로 판단)
    return CleanupPlanOut(project=f"{plan_id} · 시험 태그(env=test) 자원", overdue=False, resources=rows, backupTargets=targets,
                          backupState=s.backup, backupName=", ".join(cb.snapshot_ids(s)) or "-", backupRetentionLabel=_ENGINE_BACKUP_RETENTION,
                          approvalState=s.approval, mode=BACKEND.mode)


def _engine_approval_out(plan_id: str, context: str) -> CleanupApprovalOut:
    cb = BACKEND.cleanup
    assert cb is not None
    s = _cleanup_session(plan_id)
    if context == "retry":
        retry = [_item_name(r) for r in list(s.results.values()) if r.outcome != "EXECUTED"]
        done = [_item_name(r) for r in list(s.results.values()) if r.outcome == "EXECUTED"]
        section = [{"label": "삭제 재시도", "value": retry or "없음"}, {"label": "재시도 제외", "value": done or "없음"}]
    else:
        deletes = [_item_name(it) for it in cb.deletes(s)]
        already = cb.stopped_by_us(s)                            # 운영 화면 등에서 이미 멈춘 서버 — 이번 승인 대상에서 뺀다(web_backend.submit)
        stops = [_item_name(it) for it in cb.stops(s) if it.resource_id not in already]
        others = [_item_name(it) for it in s.items if it.label != "cleanup"]
        section = [{"label": "삭제", "value": deletes or "없음"}]
        if stops:
            section.append({"label": "중지", "value": stops})
        if already:
            section.append({"label": ALREADY_STOPPED_LABEL, "value": [_item_name(it) for it in cb.stops(s) if it.resource_id in already]})
        if others:
            section.append({"label": "실행하지 않음(사람 확인·유지)", "value": others})
    return CleanupApprovalOut(
        project=f"{plan_id} · 시험 태그(env=test) 자원",
        backupRow=CleanupBackupRowOut(name=", ".join(cb.snapshot_ids(s)) or "-", retention=_ENGINE_BACKUP_RETENTION, cost=_ENGINE_COST_UNKNOWN),
        deleteSection=[CleanupApprovalLineOut(**line) for line in section],
        costNoteLines=["삭제는 되돌릴 수 없어요 — 실행 직전에 게이트가 백업·복원 검사·승인을 다시 확인해요.",
                       "승인은 지금 화면에 보인 대상에만 적용돼요. 남겨 둔 백업에는 저장 비용이 생겨요."],
        checklistLabel=_CLEANUP_CHECKLIST_LABEL,
        held=s.approval == "held",
    )


@app.get("/api/cleanup/{plan_id}", response_model=CleanupPlanOut)
def cleanup_plan(plan_id: str, request: Request) -> CleanupPlanOut:
    _cleanup_open()
    _own(request, plan_id)
    if BACKEND.cleanup is not None:
        return _engine_plan_out(plan_id)
    return _cleanup_plan_out(plan_id)


_CLEANUP_BACKUP_NEXT = {"idle": "failed", "failed": "done", "done": "done"}


class CleanupClientIn(BaseModel):
    expected_mode: str | None = None       # 화면이 직전에 다시 받은 서버 모드·인스턴스(engine·aws에서는 필수)
    server_instance: str | None = None


def _recorded_backup(plan_id: str, out: CleanupPlanOut, uid: int | None) -> CleanupPlanOut:
    HISTORY.record("cleanup_backup", mode=BACKEND.mode, plan_id=plan_id, status=out.backupState,
                   detail={"snapshots": out.backupName, "targets": [t.target for t in out.backupTargets]}, github_id=uid)
    return out


@app.post("/api/cleanup/{plan_id}/backup", response_model=CleanupPlanOut)
def cleanup_create_backup(plan_id: str, request: Request, req: CleanupClientIn | None = None) -> CleanupPlanOut:
    _cleanup_open()
    """mock: 백업을 한 번 시도한다 — 첫 시도는 실패, 다시 시도하면 성공으로 둔다(스텁). engine·aws: 삭제 대상의 스냅샷·복원 검사를 실제로 한다."""
    _own(request, plan_id)
    _check_client(req.expected_mode if req else None, req.server_instance if req else None)
    if BACKEND.cleanup is not None:
        try:
            BACKEND.cleanup.backup(plan_id)
        except WebActionError as exc:
            raise _http(exc) from None
        return _recorded_backup(plan_id, _engine_plan_out(plan_id), _uid(request))
    state = _cleanup_state_for(plan_id)
    state["backup"] = _CLEANUP_BACKUP_NEXT[state["backup"]]
    return _recorded_backup(plan_id, _cleanup_plan_out(plan_id), _uid(request))


class ExtraItemOut(BaseModel):
    resourceId: str
    kind: str
    tags: list[list[str]]                  # 뜻을 아는 태그(`env`·`expires`·`keep`·`owner`)만 값을 보인다 — 외부 입력이라 화면이 구별해 표시한다
    unrecognizedTagKeys: list[str]         # 나머지 태그는 키 이름만
    digest: str | None                     # 확인 요청에 되돌려 보내는 값(읽지 못한 자원은 None)
    decision: str | None                   # 지금 지문에 유효한 확인("cleanup"·"keep"), 없으면 None
    status: str


class ExtraListOut(BaseModel):
    items: list[ExtraItemOut]
    unreadableKinds: list[str]
    backupBlocked: bool


class ExtraConfirmIn(BaseModel):
    resourceId: str
    kind: str
    choice: str                            # "cleanup" | "keep"
    digest: str                            # 화면에 보여 준 지문 — 서버가 다시 읽은 지문과 다르면 409
    expected_mode: str | None = None       # 다른 위험 요청과 같다: engine에서는 화면이 직전에 다시 받은 서버 모드·인스턴스가 필요하다
    server_instance: str | None = None


def _extra_out(status: Any) -> ExtraListOut:
    return ExtraListOut(
        items=[ExtraItemOut(resourceId=r.resource_id, kind=r.kind, tags=[[k, v] for k, v in r.tags], unrecognizedTagKeys=list(r.unrecognized_tag_keys),
                            digest=r.digest, decision=r.decision, status=r.status) for r in status.rows],
        unreadableKinds=list(status.unreadable_kinds), backupBlocked=status.backup_blocked)


@app.get("/api/cleanup/{plan_id}/extra", response_model=ExtraListOut)
def cleanup_extra_list(plan_id: str, request: Request) -> ExtraListOut:
    """CPC가 만들지 않은 자원(추가 자원)의 목록과 근거. 추가 자원 확인을 지원하지 않는 모드(mock·aws)는 빈 목록이다 — 화면은 섹션을 숨긴다."""
    _cleanup_open()
    _own(request, plan_id)
    cb = BACKEND.cleanup
    if cb is None or not cb.extras:
        return ExtraListOut(items=[], unreadableKinds=[], backupBlocked=False)
    try:
        return _extra_out(cb.extra_status(plan_id))
    except WebActionError as exc:
        raise _http(exc) from None


@app.post("/api/cleanup/{plan_id}/extra", response_model=ExtraListOut)
def cleanup_extra_confirm(plan_id: str, req: ExtraConfirmIn, request: Request) -> ExtraListOut:
    """자원 하나를 정리·보존으로 확인한다. **정리 확인은 삭제 승인이 아니다** — 이 자원은 백업·복원 검사·사람 승인·게이트를 그대로 거친다."""
    _cleanup_open()
    _own(request, plan_id)
    cb = BACKEND.cleanup
    if cb is None or not cb.extras:
        raise HTTPException(409, "이 서버 모드에서는 추가 자원 확인을 지원하지 않아요.")
    _check_client(req.expected_mode, req.server_instance)
    try:
        out = _extra_out(cb.confirm_extra(plan_id, req.resourceId, req.kind, req.choice, req.digest, _approver(request)[0]))
    except WebActionError as exc:
        raise _http(exc) from None
    return out


class CleanupBackupRowOut(BaseModel):
    name: str
    retention: str
    cost: str


class CleanupApprovalLineOut(BaseModel):
    label: str
    value: str | list[str]


class CleanupApprovalOut(BaseModel):
    project: str
    backupRow: CleanupBackupRowOut
    deleteSection: list[CleanupApprovalLineOut]
    costNoteLines: list[str]
    checklistLabel: str
    held: bool


def _cleanup_approval_out(plan_id: str, context: str) -> CleanupApprovalOut:
    data = _CLEANUP_APPROVAL_BY_CONTEXT.get(context, _CLEANUP_APPROVAL_BY_CONTEXT["initial"])
    state = _cleanup_state_for(plan_id)
    delete_section = [dict(line) for line in data["deleteSection"]]
    if context == "retry":
        rds_label = "RDS 삭제 확인 완료" if _cleanup_rds_confirmed(state) else "RDS 확인 중"
        for line in delete_section:
            if line["label"] == "재시도 제외":
                line["value"] = f"EC2 삭제 확인 완료 · {rds_label}"
    return CleanupApprovalOut(
        project=_CLEANUP_PROJECT_LABEL,
        backupRow=CleanupBackupRowOut(**data["backupRow"]),
        deleteSection=[CleanupApprovalLineOut(**line) for line in delete_section],
        costNoteLines=data["costNoteLines"],
        checklistLabel=_CLEANUP_CHECKLIST_LABEL,
        held=state["approval"] == "held",
    )


@app.get("/api/cleanup/{plan_id}/approval", response_model=CleanupApprovalOut)
def cleanup_approval(plan_id: str, request: Request, context: str = "initial") -> CleanupApprovalOut:
    _cleanup_open()
    _own(request, plan_id)
    if BACKEND.cleanup is not None:
        return _engine_approval_out(plan_id, context)
    return _cleanup_approval_out(plan_id, context)


class CleanupApprovalAction(BaseModel):
    action: str  # "approve" | "hold" | "resume"
    # 로그인 없는 로컬 경로도 확인란을 서버에서 검사한다. 확인란은 요청별 재인증 증거가 아니다.
    checked: bool = False
    expected_mode: str | None = None       # 승인(approve)일 때: 화면이 직전에 다시 받은 서버 모드·인스턴스(engine·aws에서는 필수)
    server_instance: str | None = None


def _recorded_cleanup_approval(plan_id: str, action: str, context: str, out: CleanupApprovalOut, uid: int | None) -> CleanupApprovalOut:
    HISTORY.record("cleanup_approval", mode=BACKEND.mode, plan_id=plan_id, status=action,
                   detail={"context": context, "sections": [line.model_dump() for line in out.deleteSection]}, github_id=uid)
    return out


@app.post("/api/cleanup/{plan_id}/approval", response_model=CleanupApprovalOut)
def cleanup_submit_approval(plan_id: str, req: CleanupApprovalAction, request: Request, context: str = "initial") -> CleanupApprovalOut:
    _cleanup_open()
    _own(request, plan_id)
    if req.action not in ("approve", "hold", "resume"):
        raise HTTPException(400, "모르는 action이에요.")
    if AUTH.enabled and req.action != "hold":
        raise HTTPException(403, "요청별 재인증이 필요해요. 현재 로그인한 웹에서는 보류만 할 수 있어요.")
    if req.action == "approve" and not req.checked:
        raise HTTPException(400, "삭제 대상과 남는 백업을 확인했다는 체크 없이는 승인할 수 없어요.")
    if req.action == "approve":
        _check_client(req.expected_mode, req.server_instance)
    if BACKEND.cleanup is not None:                              # engine·aws: 웹 승인 → 파이프라인(게이트·실행기). 승인은 화면에 보인 대상에만
        try:
            approver, label = _approver(request)
            BACKEND.cleanup.submit(plan_id, req.action, req.checked, context, approver=approver, approver_label=label)
        except WebActionError as exc:
            raise _http(exc) from None
        return _recorded_cleanup_approval(plan_id, req.action, context, _engine_approval_out(plan_id, context), _uid(request))
    state = _cleanup_state_for(plan_id)
    if req.action == "hold":
        state["approval"] = "held"
    elif req.action == "resume":
        state["approval"] = "pending"
    elif req.action == "approve":
        state["approval"] = "approved"
        if context == "retry":
            state["ebs_retried"] = True
    return _recorded_cleanup_approval(plan_id, req.action, context, _cleanup_approval_out(plan_id, context), _uid(request))


class CleanupResultRowOut(BaseModel):
    resource: str
    status: str
    detail: str | list[str]


class CleanupResultOut(BaseModel):
    project: str
    approverName: str
    approvedAtLabel: str
    rows: list[CleanupResultRowOut]
    remainingCostLines: list[str]
    mode: str = "mock"
    running: bool = False  # 백그라운드(aws) 실행이 아직 끝나지 않았다 — 화면은 이 값이 참인 동안 결과를 다시 묻는다


def _record_cleanup_result(plan_id: str, out: CleanupResultOut, uid: int | None) -> None:
    HISTORY.record("cleanup_result", mode=BACKEND.mode, plan_id=plan_id, status="recorded", once=True,
                   detail={"rows": [r.model_dump() for r in out.rows]}, github_id=uid)


@app.get("/api/cleanup/{plan_id}/result", response_model=CleanupResultOut)
def cleanup_result(plan_id: str, request: Request) -> CleanupResultOut:
    _cleanup_open()
    """조회할 때마다 RDS 삭제 확인이 조금씩 진행되는 것처럼 흉내 낸다 — 화면이 한 번만 조회하지 않고
    주기적으로 다시 물어봐야 하는 이유(폴링)를 보여주는 스텁이다. 실제로는 몇 번 조회했는지가 아니라
    AWS가 실제 삭제를 확인해 줬는지로 판단해야 한다(executor.py 연동 때 바뀔 부분). EBS는 재승인
    (`context=retry`로 approve)이 끝나야 "삭제 확인 완료"로 바뀐다 — 재시도 승인 없이는 계속 실패로 남아,
    재검토 화면이 실제로 할 일이 있다는 것을 보여준다.
    engine·aws 모드는 조회 횟수가 아니라 클라우드 재조회로 「삭제 확인 완료」를 정한다(web_backend.CleanupBackend.result_rows)."""
    _own(request, plan_id)
    if BACKEND.cleanup is not None:
        cb = BACKEND.cleanup
        s = _cleanup_session(plan_id)
        out = CleanupResultOut(project=f"{plan_id} · 시험 태그(env=test) 자원",
                               approverName=f"{s.approved_by or 'owner'} · 웹 승인" if s.approved_at else "-", approvedAtLabel=cb.approved_at_label(s),
                               rows=[CleanupResultRowOut(**r) for r in cb.result_rows(s)], remainingCostLines=cb.remaining_lines(s), mode=BACKEND.mode,
                               running=cb.is_running(s))
        if s.approved_at and not out.running:
            _record_cleanup_result(plan_id, out, _uid(request))
        return out
    state = _cleanup_state_for(plan_id)
    state["result_checks"] += 1
    rds_confirmed = _cleanup_rds_confirmed(state)

    rows = [dict(r) for r in _CLEANUP_RESULT_ROWS]
    for row in rows:
        if row["resource"] == "RDS" and rds_confirmed:
            row["status"] = "삭제 확인 완료"
            row["detail"] = "삭제 확인(예시)"
        if row["resource"] == "연결 디스크 (EBS)" and state["ebs_retried"]:
            row["status"] = "삭제 확인 완료"
            row["detail"] = "삭제 확인(예시)"

    approved_at = "2026.11.30 18:12 KST · 재승인 예시" if state["ebs_retried"] else "2026.11.30 18:05 KST · 예시"

    out = CleanupResultOut(
        project=_CLEANUP_PROJECT_LABEL,
        approverName="김민수 · 예시",
        approvedAtLabel=approved_at,
        rows=[CleanupResultRowOut(**r) for r in rows],
        remainingCostLines=_CLEANUP_REMAINING_COST_LINES,
    )
    if state["approval"] == "approved":
        _record_cleanup_result(plan_id, out, _uid(request))
    return out


class CleanupRetryRowOut(BaseModel):
    resource: str
    action: str
    reason: str


class CleanupReReviewOut(BaseModel):
    project: str
    retryRows: list[CleanupRetryRowOut]
    permissionNoteLines: list[str]
    preserveRow: CleanupBackupRowOut
    preserveNoteLines: list[str]


@app.get("/api/cleanup/{plan_id}/retry-review", response_model=CleanupReReviewOut)
def cleanup_retry_review(plan_id: str, request: Request) -> CleanupReReviewOut:
    _cleanup_open()
    _own(request, plan_id)
    if BACKEND.cleanup is not None:
        cb = BACKEND.cleanup
        s = _cleanup_session(plan_id)
        failed = [r for r in list(s.results.values()) if r.outcome != "EXECUTED"]
        done = [r for r in list(s.results.values()) if r.outcome == "EXECUTED"]
        return CleanupReReviewOut(
            project=f"{plan_id} · 시험 태그(env=test) 자원",
            retryRows=[CleanupRetryRowOut(resource=_item_name(r), action="다시 승인 요청", reason=f"사유 코드 {r.code or r.outcome}") for r in failed],
            permissionNoteLines=["사유를 확인한 뒤 새 승인으로 다시 시도해요.", "실행 직전에 게이트가 백업·승인을 다시 확인해요."],
            preserveRow=CleanupBackupRowOut(name=", ".join(cb.snapshot_ids(s)) or "-", retention=_ENGINE_BACKUP_RETENTION, cost=_ENGINE_COST_UNKNOWN),
            preserveNoteLines=["백업 스냅샷은 그대로 남겨요.", f"완료된 {len(done)}개는 재시도에서 제외해요."],
        )
    state = _cleanup_state_for(plan_id)
    rds_label = "RDS는 삭제 확인 완료라" if _cleanup_rds_confirmed(state) else "RDS는 확인 중이라"
    preserve_note_lines = [
        "DB 백업과 앱 로그는 그대로 남겨요.",
        f"EC2는 삭제 확인 완료, {rds_label} 재시도에서 제외해요.",
    ]
    return CleanupReReviewOut(
        project=_CLEANUP_PROJECT_LABEL,
        retryRows=[CleanupRetryRowOut(**r) for r in _CLEANUP_RETRY_REVIEW["retryRows"]],
        permissionNoteLines=_CLEANUP_RETRY_REVIEW["permissionNoteLines"],
        preserveRow=CleanupBackupRowOut(**_CLEANUP_RETRY_REVIEW["preserveRow"]),
        preserveNoteLines=preserve_note_lines,
    )


# ---- 작업 기록(로컬 SQLite) — 읽기만 ----
class HistoryItemOut(BaseModel):
    id: int
    at: str
    kind: str
    mode: str
    project: str
    plan_id: str
    status: str
    detail: dict[str, Any]


class HistoryOut(BaseModel):
    enabled: bool
    error: str = ""
    items: list[HistoryItemOut]


@app.get("/api/history", response_model=HistoryOut)
def history(request: Request, limit: int = 50) -> HistoryOut:
    """보여 주기용 작업 기록. 감사 로그가 아니며 승인·정리 판정은 이 기록을 읽지 않는다(web_history 머리글)."""
    items = HISTORY.recent(limit, owner=_uid(request), owned_only=AUTH.enabled)
    return HistoryOut(enabled=HISTORY.enabled, error=HISTORY.last_error, items=[HistoryItemOut(**i) for i in items])


class AgentDeploymentOut(BaseModel):
    plan_id: str
    project: str
    deployed_at: str
    status: DeploymentStatus


class AgentDeploysOut(BaseModel):
    deploys: list[AgentDeploymentOut]


@app.get("/api/agent/deploys", response_model=AgentDeploysOut)
def agent_deploys(request: Request) -> AgentDeploysOut:
    unavailable = "배포 기록을 볼 수 없어요. 아래 버튼으로 바로 시작할 수 있어요."
    if not HISTORY.enabled:
        raise HTTPException(503, unavailable)
    try:
        events = HISTORY.deployment_events(owner=_uid(request), owned_only=AUTH.enabled)
    except HistoryReadError:
        raise HTTPException(503, unavailable) from None
    return AgentDeploysOut(deploys=[AgentDeploymentOut(**row) for row in summarize_deployments(events)])


# ---- GitHub 로그인(web_auth) ----
def _no_auth() -> HTTPException:
    return HTTPException(404, "이 서버는 로그인을 쓰지 않아요.")


@app.get("/api/auth/login")
def auth_login() -> RedirectResponse:
    if not AUTH.enabled:
        raise _no_auth()
    try:
        state, url = AUTH.start_login()
    except AuthStoreError:
        raise HTTPException(503, "로그인을 시작하지 못했어요.") from None
    res = RedirectResponse(url, status_code=302)
    _keep_state(res, state)
    return res


@app.get("/api/auth/callback")
def auth_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
    """GitHub에서 돌아오는 곳. 결과와 상관없이 고정된 화면 주소로만 보낸다(돌아갈 주소를 요청에서 받지 않는다)."""
    if not AUTH.enabled:
        raise _no_auth()
    try:
        notice, (_, token) = "", AUTH.finish_login(code, state, request.cookies.get(STATE_COOKIE, ""), previous=request.cookies.get(SESSION_COOKIE))
    except LoginFailed as exc:
        notice, token = f"?login={exc.reason}", exc.token        # 초대로 가입하지 못했어도 이미 회원이면 로그인은 됐다
    except AuthStoreError:
        notice, token = "?login=failed", None
    res = RedirectResponse(f"{AUTH.public_url}/{notice}", status_code=302)
    if token:
        res.set_cookie(SESSION_COOKIE, token, max_age=int(SESSION_TTL.total_seconds()), path="/api", httponly=True, samesite="lax", secure=AUTH.secure_cookies)
    res.delete_cookie(STATE_COOKIE, path="/api/auth")
    return res


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    if not AUTH.enabled:
        return {"enabled": False, "user": None}
    try:
        user = AUTH.user_for(request.cookies.get(SESSION_COOKIE))
    except AuthStoreError:
        raise HTTPException(503, "로그인 정보를 확인하지 못했어요.") from None
    return {"enabled": True, "user": {"github_id": user.github_id, "login": user.login} if user else None}


@app.post("/api/auth/logout")
def auth_logout(request: Request) -> JSONResponse:
    if AUTH.enabled:
        try:
            AUTH.logout(request.cookies.get(SESSION_COOKIE))
        except AuthStoreError:
            raise HTTPException(503, "로그아웃을 기록하지 못했어요.") from None
    res = JSONResponse({"ok": True})
    res.delete_cookie(SESSION_COOKIE, path="/api")
    return res


# ---- 이번 배포 되돌리기(engine·aws-start): 이 계획이 만든 자원만 ----
class DeployTeardownIn(BaseModel):
    plan_id: str
    expected_mode: str | None = None
    server_instance: str | None = None
    mfa_code: Any = Field(default=None, repr=False)   # 실제 배포 모드: 배포 세션이 끝났을 때만 쓴다(살아 있으면 쓰지 않고 버린다). 형식은 valid_mfa_code가 본다


class DeployTeardownOut(BaseModel):
    status: str                 # not_started | running | done | left | failed
    left: list[str]
    errors: list[str]
    executed_at: str | None
    can_teardown: bool
    has_app: bool = False
    mode: str
    auto: bool = False                  # 서버가 정리 기한에 스스로 지웠는가(사람이 누른 것과 구분)
    auto_teardown_at: str | None = None # 실제 배포 모드: 이 시각까지 안 지우면 서버가 지운다(시작 기록 뒤 50분)
    next_retry_at: str | None = None    # 다 지우지 못했으면 서버가 다시 시도할 시각
    attempts: int = 0                   # 서버가 정리를 시도한 횟수(실패·남음 포함)
    mfa_needed: bool = False            # 실제 배포 모드: 배포 세션이 끝나 되돌리려면 MFA 코드가 필요하다(화면이 입력칸을 보여 준다)


def _teardown_out(plan_id: str) -> DeployTeardownOut:
    assert BACKEND.deploy is not None
    return DeployTeardownOut(**BACKEND.deploy.teardown_status(plan_id), mode=BACKEND.mode,
                             mfa_needed=BACKEND.mfa is not None and BACKEND.mfa.needed(plan_id))


@app.post("/api/deploy/teardown", response_model=DeployTeardownOut)
def deploy_teardown(req: DeployTeardownIn, request: Request) -> DeployTeardownOut:
    _own(request, req.plan_id)
    _check_client(req.expected_mode, req.server_instance)
    if BACKEND.deploy is None:
        raise HTTPException(409, "모의(mock) 모드에는 되돌릴 배포가 없어요.")
    try:
        if req.mfa_code is not None:
            current = BACKEND.deploy.teardown_status(req.plan_id)
            if current["can_teardown"] and current["status"] in ("not_started", "failed", "left"):   # 지울 수 있을 때만 코드를 쓴다(헛되이 쓰지 않게)
                _screen_mfa().prime(req.plan_id, req.mfa_code)
        BACKEND.deploy.teardown(req.plan_id)
    except WebActionError as exc:
        raise _http(exc) from None
    HISTORY.record("deploy", mode=BACKEND.mode, plan_id=req.plan_id, status="teardown_started", detail={"action": "teardown"}, github_id=_uid(request))
    return _teardown_out(req.plan_id)


@app.get("/api/deploy/teardown", response_model=DeployTeardownOut)
def deploy_teardown_status(plan_id: str, request: Request) -> DeployTeardownOut:
    _own(request, plan_id)
    if BACKEND.deploy is None:
        raise HTTPException(409, "모의(mock) 모드에는 되돌릴 배포가 없어요.")
    out = _teardown_out(plan_id)
    if out.status in ("done", "left", "failed"):
        HISTORY.record("deploy", mode=BACKEND.mode, plan_id=plan_id, status=f"teardown_{out.status}", once=True,
                       detail={"action": "teardown", "left": len(out.left)}, github_id=_uid(request))
    return out


class AppCheckOut(BaseModel):
    status: Literal["ok", "starting", "failed", "check_failed", "no_plugin", "not_available", "no_app", "gone"]   # 화면(serverGuardApi.ts AppCheckResponse)과 같은 목록 — 시험이 대조한다
    service: str | None
    http: str | None
    message: str


@app.post("/api/deploy/app-check", response_model=AppCheckOut)
def deploy_app_check(req: DeployTeardownIn, request: Request) -> AppCheckOut:
    """앱 응답 확인(R2, 읽기만): 배포 때 만든 세션으로 서버 안에서 서비스 상태·HTTP 응답을 한 번 본다. 새 MFA는 묻지 않는다."""
    _own(request, req.plan_id)
    _check_client(req.expected_mode, req.server_instance)
    if BACKEND.deploy is None:
        raise HTTPException(409, "모의(mock) 모드에는 확인할 배포가 없어요.")
    try:
        out = BACKEND.deploy.app_check(req.plan_id)
    except WebActionError as exc:
        raise _http(exc) from None
    HISTORY.record("deploy", mode=BACKEND.mode, plan_id=req.plan_id, status=f"app_{out['status']}", detail={"action": "app_check", "http": out.get("http")},
                   github_id=_uid(request))
    return AppCheckOut(**out)


# ---- 04 운영(Ops) — 조치: 정리 검토로 이동·서버 하나 중지·되돌리기·로그 보존 기간 설정(D-089) ----
# 위의 읽기 전용 현황(`/api/ops/status`, D-049)은 그대로 두고, 조치는 이 블록의 경로로만 받는다. 대상 목록은 서버가 정한다(화면은 계산하지 않는다).
class OpsTargetOut(BaseModel):
    id: str
    name: str


class OpsActionsOut(BaseModel):
    mode: str
    cleanup_candidates: list[OpsTargetOut]       # 정리 제안 — 「정리 검토로 이동」
    expiry_not_proposed: list[OpsTargetOut]      # 만료(임박) 표시가 있지만 정리 제안에는 없는 자원(아직 만료 전인 것·범위 밖·읽지 못한 것 등)
    stoppable: list[OpsTargetOut]                # 하나씩 중지할 수 있는 서버
    stop_blocked_reason: str | None = None       # 지금 중지를 받지 않는 이유(있으면 화면이 버튼을 막는다)
    restartable: list[OpsTargetOut]              # 이 백엔드가 중지해 다시 시작할 수 있는 서버(화면은 이 목록에만 「다시 시작」을 그린다)
    start_blocked_reason: str | None = None
    retention_targets: list[OpsTargetOut]        # 보존 기간을 정할 수 있는 로그 그룹(되돌릴 수 없는 조치 — 화면은 이 목록에만 버튼을 그린다)
    retention_blocked_reason: str | None = None
    retention_days: int = RETENTION_DAYS         # 정할 보존 기간(일) — 화면이 숫자를 따로 적지 않게
    retention_summary: str = RETENTION_SUMMARY   # 실행 조건과 「되돌릴 수 없음」 문구(실행기의 정의 그대로)


class OpsActionIn(BaseModel):
    resource_id: str
    checked: bool = False                        # 「이 서버에 대한 조치를 확인했어요」 체크 — 화면이 버튼을 막아도 서버가 다시 본다
    expected_mode: str | None = None             # 화면이 직전에 다시 받은 서버 모드·인스턴스(engine·aws에서는 필수)
    server_instance: str | None = None


class OpsActionOut(BaseModel):
    mode: str
    resource_id: str
    action: str
    outcome: str                                 # EXECUTED | DENIED | HELD | UNKNOWN 등(파이프라인 결과)
    code: str                                    # 거부·보류 사유 코드(예: activity_unobservable)
    ok: bool                                     # 실행기가 EXECUTED라고 한 때만 참 — 거부·결과 불명은 성공이 아니다
    status: str                                  # 클라우드를 다시 읽은 상태(성공일 때) 또는 실패 표시
    detail: str


def _ops_plan(request: Request, plan_id: str) -> None:
    """운영 조치 경로가 계획 ID를 받는 한 곳: 형식(400) → 로그인을 켠 서버면 이 사람의 계획인지(`_own`, 남의 계획·없는 계획은 같은 404).
    계획을 통과한 뒤 그 계획 안에서 대상이 아닌 자원 ID는 백엔드가 409로 답한다 — 계획 소유 거절과 섞지 않는다."""
    if not _OPS_PLAN_ID.fullmatch(plan_id):
        raise HTTPException(400, "계획 ID 형식이 올바르지 않아요.")
    if plan_id == "ops-view":
        raise HTTPException(404, "이 계정의 계획이 아니에요.")
    _own(request, plan_id)


def _ops_guard(request: Request, plan_id: str, req: OpsActionIn) -> str:
    """운영 조치 요청을 받는 한 곳: 계획(형식·주인) → 지금 이 서버의 모드·인스턴스 → 확인 체크. 승인자를 돌려준다
    (로그인을 켠 서버는 로그인 사용자, 끈 서버는 지금처럼 소유자 본인 — `_approver`)."""
    _ops_plan(request, plan_id)
    _check_client(req.expected_mode, req.server_instance)
    if not req.checked:
        raise HTTPException(400, "이 서버에 대한 조치를 확인했다는 체크 없이는 실행할 수 없어요.")
    return _approver(request)[0]


def _targets_out(targets: Iterable[OpsTarget]) -> list[OpsTargetOut]:
    return [OpsTargetOut(id=t.id, name=t.name) for t in targets]


def _ops_action_out(o: OpsOutcome) -> OpsActionOut:
    return OpsActionOut(mode=BACKEND.mode, resource_id=o.resource_id, action=o.action, outcome=o.outcome, code=o.code, ok=o.ok,
                        status=o.status, detail=o.detail)


def _ops_run(request: Request, plan_id: str, req: OpsActionIn, run: Callable[[str, str, str], OpsOutcome]) -> OpsActionOut:
    """조치 경로가 공유하는 한 곳: `_ops_guard`(계획 → 모드·인스턴스 → 확인 체크 → 승인자)를 통과한 요청만 백엔드 조치 `run`에 넘긴다."""
    approver = _ops_guard(request, plan_id, req)
    try:
        out = run(plan_id, req.resource_id, approver)
    except WebActionError as exc:
        raise _http(exc) from None
    return _ops_action_out(out)


@app.get("/api/ops/{plan_id}/actions", response_model=OpsActionsOut)
def ops_actions(plan_id: str, request: Request) -> OpsActionsOut:
    """운영 화면의 조치 대상(읽기만). 정리 화면과 같은 계획 세션의 제안에서 고른다."""
    _ops_plan(request, plan_id)
    try:
        acts = BACKEND.ops_actions(plan_id)
    except WebActionError as exc:
        raise _http(exc) from None
    return OpsActionsOut(mode=BACKEND.mode, cleanup_candidates=_targets_out(acts.cleanup_candidates),
                         expiry_not_proposed=_targets_out(acts.expiry_not_proposed), stoppable=_targets_out(acts.stoppable),
                         stop_blocked_reason=acts.stop_blocked_reason, restartable=_targets_out(acts.restartable),
                         start_blocked_reason=acts.start_blocked_reason, retention_targets=_targets_out(acts.retention_targets),
                         retention_blocked_reason=acts.retention_blocked_reason)


@app.post("/api/ops/{plan_id}/stop", response_model=OpsActionOut)
def ops_stop(plan_id: str, req: OpsActionIn, request: Request) -> OpsActionOut:
    """서버 하나 중지. 대상은 이 계획의 정리 제안 중 중지 항목뿐이고, 정리와 같은 파이프라인(승인 → 중지 직전 재확인 → 실행기 → 감사)을 거친다."""
    return _ops_run(request, plan_id, req, BACKEND.ops_stop)


@app.post("/api/ops/{plan_id}/start", response_model=OpsActionOut)
def ops_start(plan_id: str, req: OpsActionIn, request: Request) -> OpsActionOut:
    """되돌리기: 이 백엔드가 중지한 서버 하나 다시 시작. 근거는 이 백엔드의 감사 기록이고, 시작 경로(승인 → 시작 직전 재확인 → 실행기 → 감사)를 거친다."""
    return _ops_run(request, plan_id, req, BACKEND.ops_start)


@app.post("/api/ops/{plan_id}/retention", response_model=OpsActionOut)
def ops_retention(plan_id: str, req: OpsActionIn, request: Request) -> OpsActionOut:
    """로그 그룹 하나의 보존 기간 설정(되돌릴 수 없음). 대상은 이 계획의 정리 제안 중 「함수를 지운 뒤 남은 로그 그룹」이면서 지금 보존 기간이 없는 것뿐이고,
    승인 → 실행기(쓰기 직전 재확인 → 의도 선점 → 한 번 쓰기 → 다시 읽기 → 감사)를 거친다. 무응답 자동 실행은 없다."""
    return _ops_run(request, plan_id, req, BACKEND.ops_retention)


# ---- 기관 소속을 거치는 읽기 조회(설정했을 때만, `org_access` 머리글) ----
def _org_plan_rows(plan_id: str) -> list[dict[str, str]]:
    assert BACKEND.cleanup is not None
    return [{"id": it.resource_id, "kind": it.kind, "action": it.action, "label": it.label} for it in BACKEND.cleanup.session(plan_id).items]


if os.environ.get("SERVER_GUARD_ORG_DB", "").strip():                      # boto3가 없는 설치는 이 모듈을 읽지 않는다
    from .org_access import install as _install_org_access

    _install_org_access(app, auth=AUTH, mode=BACKEND.mode, rows_for=_org_plan_rows)


def _watch_deployed_repo(request: Request, plan_id: str, after: BackgroundTasks) -> None:
    """앱을 넣은 배포가 끝나면 그 저장소를 운영 변경 알림에 등록한다. 응답을 보낸 뒤에 하고, 실패해도 배포 결과를 바꾸지 않는다."""
    app_spec = BACKEND.deploy.deployed_app(plan_id) if BACKEND.deploy is not None else None
    if OPS_WATCH is None or app_spec is None:
        return
    after.add_task(OPS_CONNECT.register_deployed, OPS_WATCH, REPOS, plan_id, _user_key(request), app_spec, _token_or_none(request), BACKEND.mode)
    after.add_task(_close_if_removed, plan_id)


def _close_watch(plan_id: str) -> None:
    if OPS_WATCH is not None:
        OPS_WATCH.close(plan_id)


def _close_if_removed(plan_id: str) -> None:
    """등록하는 동안(분석은 오래 걸릴 수 있다) 되돌리기가 먼저 끝났으면 그 알림을 놓쳤다 — 등록한 뒤 한 번 더 본다."""
    if BACKEND.deploy is not None:
        BACKEND.deploy.tell_if_removed(plan_id)


def _user_key(request: Request) -> str:
    user = _user(request)
    return user.approver if user is not None else "owner"


def _token_or_none(request: Request) -> str | None:
    try:
        return AUTH.github_token_for(request.cookies.get(SESSION_COOKIE))
    except AuthStoreError:                                                 # 배포는 이미 끝났다 — 공개 저장소로만 읽는다
        return None


def _check_repo_now(request: Request, store: OpsWatchStore, plan_id: str) -> dict[str, Any]:
    token = _github_token(request)
    if AUTH.enabled and token is None:                                     # 토큰 없이 물으면 비공개 저장소가 「볼 수 없음」으로 바뀐다
        raise HTTPException(401, "저장소를 확인하려면 다시 로그인해 주세요.")
    app_spec = BACKEND.deploy.deployed_app(plan_id) if BACKEND.deploy is not None else None
    try:
        return OPS_CONNECT.check(store, REPOS, plan_id, _user_key(request), app_spec, token, BACKEND.mode)
    finally:
        _close_if_removed(plan_id)


OPS_CONNECT = OpsConnect.from_env()                                        # 저장소 확인과 분석기(`ops_connect`). 분석기는 아직 모의만 있다
OPS_WATCH = ops_watch_api.store_from_env()                                 # 운영 변경 알림(`ops_watch_api`)
app.include_router(ops_watch_api.router(lambda: OPS_WATCH, lambda r, p: _own(r, p), lambda r: _approver(r)[0],
                                    _check_repo_now, lambda: OPS_CONNECT.analysis))


def _close_lost_watches() -> None:
    """engine의 서버는 메모리에만 있어 서버를 다시 켜면 모두 사라진다 — engine에서 등록한 감시를 멈춘다. 같은 DB를 쓰는 실제 배포(aws-start)는 둔다."""
    if BACKEND.mode == "engine" and OPS_WATCH is not None:
        OPS_WATCH.close_backend("engine")


# 위 함수는 서버가 뜰 때 부른다(`_lifespan`). 여기서 부르면 설치 전에 불러와 보기만 해도, 같은 DB를 쓰는 떠 있는 서버의 감시가 멈춘다.
if BACKEND.deploy is not None:
    BACKEND.deploy.follow_removals(_close_watch)                           # 배포를 되돌리면 그 저장소를 더 확인하지 않는다


# ---- 설계 비용 비교. 다른 문서가 이 파일의 줄 번호를 인용하므로 끝에 둔다 ----
class CompareBudgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit_usd: str                                 # 과정 예산 한도
    existing_usd: str | None = None                # 기존 지출과 남은 예정 비용(LLM 포함). 모르면 null이고 판정은 미확정이다


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: dict[str, Any]
    design_texts: list[Annotated[str, Field(max_length=65_536)]] = Field(min_length=cost_compare.MIN_ESTIMATES, max_length=cost_compare.MAX_ESTIMATES)
    days: int | None = Field(default=None, ge=1, le=MAX_TTL_DAYS, strict=True)
    budget: CompareBudgetIn | None = None


class CompareBudgetOut(BaseModel):
    status: Literal["within", "reached", "exceeded", "unconfirmed"]
    total_usd: str | None                          # 기존 금액 + 이 설계의 아는 금액. null인 경우와 판정은 API 명세 「설계 비용 비교」의 표를 따른다
    remaining_usd: str | None
    over_by_usd: str | None
    over_by_is_minimum: bool                       # 참이면 실제 초과액은 이보다 클 수 있다


class CompareOptionOut(BaseModel):
    design_days: int                               # 설계서의 운영 기간. `days`와 다르면 승인 요청문의 금액은 이 비교와 다르다
    estimate: EstimateOut
    difference_usd: str | None                     # 첫 설계서 대비. 음수면 더 싸다. 둘 중 하나라도 과금 항목을 하나도 계산하지 못했으면 null
    difference_confirmed: bool
    budget: CompareBudgetOut | None


class CompareResponse(BaseModel):
    ok: bool
    code: str
    design_index: int | None = None                # 거부된 설계서(0부터)
    days: int | None = None
    options: list[CompareOptionOut] = []
    budget_note: str | None = None                 # 예산을 입력했으면 늘 붙는다. 화면은 판정과 함께 보여 준다


def _usd_or_none(amount: Decimal | None) -> str | None:
    return None if amount is None else format(amount, "f")


@app.post("/api/design/compare", response_model=CompareResponse)
def compare_design_costs(req: CompareRequest) -> CompareResponse:
    """설계서 2~4개의 예상 비용 비교. 계획·주인·작업 기록을 남기지 않는다."""
    limit = existing = None
    if req.budget is not None:
        try:
            limit = cost_compare.parse_usd(req.budget.limit_usd)
            existing = None if req.budget.existing_usd is None else cost_compare.parse_usd(req.budget.existing_usd)
        except ValueError as exc:
            raise HTTPException(400, f"예산 금액을 확인해 주세요 — {exc}") from None
        if limit < cost_compare.MIN_LIMIT_USD:
            raise HTTPException(400, f"예산 한도는 {cost_compare.MIN_LIMIT_USD}달러 이상이어야 해요.")
    try:
        result = design_compare.compare_designs(req.profile, req.design_texts, region=START_TEMPLATE_REGION, now=datetime.now(timezone.utc), days=req.days,
                                 kinds=START_DESIGN_KINDS if BACKEND.mode == "aws-start" else None, limit=limit, existing=existing)
    except design_compare.NotJson as exc:
        raise HTTPException(400, f"{exc.index + 1}번째 설계서가 올바른 JSON이 아닙니다.") from None
    if result.code != "ok":
        return CompareResponse(ok=False, code=result.code, design_index=result.design_index)
    options = []
    for o in result.options:
        shown = _estimate_out(o.estimate)
        assert shown is not None
        options.append(CompareOptionOut(
            design_days=o.design_days, estimate=shown,
            difference_usd=_usd_or_none(o.comparison.difference) if o.difference_known else None,
            difference_confirmed=o.comparison.difference_confirmed,
            budget=None if o.budget is None else CompareBudgetOut(
                status=o.budget.status, total_usd=_usd_or_none(o.budget.total), remaining_usd=_usd_or_none(o.budget.remaining),
                over_by_usd=_usd_or_none(o.budget.over_by), over_by_is_minimum=o.budget.over_by_is_minimum)))
    return CompareResponse(ok=True, code="ok", days=result.days, options=options, budget_note=design_compare.BUDGET_NOTE if req.budget else None)


# ---- 계획의 누적 예상 비용(`plan_cost_api`). 공용 DB와 수집을 서버에 연결하기 전이라 None이고 409로 답한다 ----
PLAN_COSTS: plan_cost_api.PlanCosts | None = None
app.include_router(plan_cost_api.router(lambda: PLAN_COSTS, lambda r, p: _own(r, p)))


# ---- 교육 과정의 예산(`course_budget_api`). 공용 DB를 아직 연결하지 않아 409로 답한다 ----
# 기관 담당 확인은 기관 회원 부분(3.1·3.3, #603)이 만드는 `MANAGES_ORG`를 그대로 쓴다. 여기서 다시 정하면 그 값을 덮어쓴다.
COURSE_BUDGETS: course_budget_api.CourseBudgets | None = None
app.include_router(course_budget_api.router(lambda: COURSE_BUDGETS, lambda: MANAGES_ORG, _uid, _require_current))


def _course_budget(request: Request) -> Any:
    """승인 요청문에 붙일 과정 예산 판정. 로그인하지 않았거나 공용 DB를 연결하지 않은 서버는 붙이지 않는다."""
    uid, source = _uid(request), COURSE_BUDGETS
    if source is None or uid is None:
        return None
    return lambda specs, region, days: source.request_line(uid, specs, region=region, days=days)


# ---- 담당 기관이 교육 과정의 기간·예산을 정하는 경로(`course_settings_api`). 공용 DB를 아직 연결하지 않아 409로 답한다 ----
COURSE_SETTINGS: course_settings_api.CourseSettings | None = None
app.include_router(course_settings_api.router(lambda: COURSE_SETTINGS, lambda: MANAGES_ORG, _uid, _require_current))


# ---- 기관 회원(3.1·3.3, 이슈 #603). 다른 문서가 이 파일의 줄 번호를 인용하므로 끝에 둔다 ----
from . import org_members, org_members_api  # noqa: E402

ORG_MEMBERS = org_members.from_env(os.environ) if AUTH.enabled else None          # `SERVER_GUARD_DB`가 있을 때만
MANAGES_ORG = ORG_MEMBERS.manages if ORG_MEMBERS else None                        # (GitHub 숫자 ID, 기관 ID) → 지금 그 기관의 담당인가
app.include_router(org_members_api.router(lambda: ORG_MEMBERS, _uid, _require_current))


# ---- 과정의 이름 명단과 초대 링크, 교육생의 가입(3.1, 이슈 #603) ----
from . import course_invites, course_invites_api  # noqa: E402

_NO_FOLDER = "여러 사람이 쓰는 서버에서는 서버 폴더 경로 분석을 쓰지 않아요 — 폴더를 끌어다 놓아 주세요."
COURSE_INVITES = course_invites.from_env(os.environ) if AUTH.enabled else None    # `SERVER_GUARD_DB`와 감사 기록 폴더가 있을 때만


def _keep_state(res: Response, state: str) -> None:
    res.set_cookie(STATE_COOKIE, state, max_age=int(STATE_TTL.total_seconds()), path="/api/auth", httponly=True, samesite="lax", secure=AUTH.secure_cookies)


def _begin_login(res: Response, join: Callable[[int, str], str | None]) -> str:
    state, url = AUTH.start_login(join)
    _keep_state(res, state)
    return url


app.include_router(course_invites_api.manager_router(lambda: COURSE_INVITES, lambda: MANAGES_ORG, _uid, _require_current,
                                                     lambda token: f"{AUTH.public_url}/invite#{token}"))
app.include_router(course_invites_api.student_router(lambda: COURSE_INVITES, lambda: AUTH.enabled, _begin_login))


# ---- 팀, 팀장 교체, 과정에서 제외(3.3, 이슈 #603) ----
from . import org_teams, org_teams_api  # noqa: E402

_TEAM_PARTS = course_invites.shared_audit(os.environ) if AUTH.enabled else None
ORG_TEAMS = org_teams.OrgTeams(*_TEAM_PARTS) if _TEAM_PARTS else None
app.include_router(org_teams_api.router(lambda: ORG_TEAMS, lambda: MANAGES_ORG, _uid, _require_current))


# ---- 기관 AWS 계정 연결의 등록(1.1.2, #316). 로그인·공용 DB·브로커 설정이 모두 있는 서버에만 붙는다(`org_registration_server`) ----
from . import org_registration_server  # noqa: E402

if (_org_registration := org_registration_server.from_env(os.environ, auth=AUTH, manages=MANAGES_ORG)) is not None:
    app.include_router(_org_registration)
