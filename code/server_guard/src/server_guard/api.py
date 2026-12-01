"""프론트엔드(React, `frontend/`)가 쓰는 JSON API.

`webapp.py`(127.0.0.1 전용 서버사이드 HTML 화면)와는 다른 것이다 — 이 모듈은 같은 분석·설계·게이트 로직을
`webapp.py`에서 그대로 가져와 JSON으로만 돌려준다(화면은 프론트엔드가 그린다). 로직을 두 번 쓰지 않도록
`check_folder`·`suggest_design`·`prepare_preview`를 그대로 재사용한다.

안전 경계는 `webapp.py`와 같다: LLM을 부르지 않고, 실제 AWS를 부르지 않는다. `/api/design/prepare`는
게이트 판정을 "미리 보여줄" 뿐 실제 생성은 하지 않는다(모의 실행은 아직 API로 꺼내지 않았다).

실행: PYTHONPATH=src uvicorn server_guard.api:app --reload --port 8000
"""
from __future__ import annotations

import dataclasses
import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .analyzer_rules import analyze_rules
from .webapp import check_folder, prepare_preview, suggest_design

ALLOWED_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]      # Vite 개발 서버 기본 포트
ALLOWED_HOST_NAMES = {"127.0.0.1", "localhost"}                            # Host 헤더의 호스트 이름(포트 제외)만 본다
MAX_UPLOAD_FILES = 500                                                     # 드래그&드롭 업로드 상한(분석기 자체 상한과는 별개)
MAX_UPLOAD_TOTAL_BYTES = 20 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024                                           # 이 크기로 나눠 받아, 한도를 넘는 양을 분석 폴더에 쓰지 않고 멈춘다 (FastAPI가 호출 전에 요청 본문을 이미 받아 두므로, "전체를 안 읽는다"는 뜻은 아니다)

app = FastAPI(title="server-guard API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _reject_disallowed_host_and_origin(request: Request, call_next):
    """CORS는 브라우저가 응답을 읽지 못하게 막을 뿐, 서버가 요청을 처리하는 것 자체는 막지 않는다
    (특히 multipart 업로드처럼 사전 요청 없이 보낼 수 있는 요청). `webapp.py`가 이미 하는 것과 같은
    Host·Origin 검사를 여기서도 해서, 이 로컬 전용 서버가 다른 Host·출처의 요청을 처리하지 않게 한다.
    브라우저는 cross-origin POST에 Origin을 반드시 붙이므로(명시적 fetch·form 둘 다), Origin이 없는
    POST까지 허용하면 Origin을 안 보내는 비-브라우저 요청으로 가장한 공격을 막지 못한다 — POST는
    Origin이 있고 허용 목록에 있을 때만 통과시킨다(curl 등 수동 호출은 `-H "Origin: ..."`로 맞춘다)."""
    hostname = request.headers.get("host", "").split(":")[0]
    if hostname not in ALLOWED_HOST_NAMES:
        return JSONResponse({"detail": "허용하지 않는 Host입니다."}, status_code=403)
    if request.method == "POST" and request.headers.get("origin") not in ALLOWED_ORIGINS:
        return JSONResponse({"detail": "같은 출처의 요청만 받습니다."}, status_code=403)
    return await call_next(request)


class AnalyzeRequest(BaseModel):
    folder: str


class AnalyzeResponse(BaseModel):
    profile: dict[str, Any]
    design_text: str


def _design_text_for(profile: dict[str, Any]) -> str:
    design = suggest_design(profile)
    if design:
        return json.dumps(design, ensure_ascii=False, indent=2)
    return json.dumps(
        {"project": profile["project"], "ttl_days": 7, "access": "ssm",
         "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]},
        ensure_ascii=False, indent=2,
    )


def _profile_for(root: Path) -> dict[str, Any]:
    try:
        return dataclasses.asdict(analyze_rules(root))
    except Exception as exc:                                    # 분석기가 어떤 이유로든 못 읽으면 종류만 알려준다
        raise HTTPException(500, f"분석하지 못했습니다({type(exc).__name__}).") from exc


@app.post("/api/analyze", response_model=AnalyzeResponse)
def analyze(req: AnalyzeRequest) -> AnalyzeResponse:
    root, err = check_folder(req.folder)
    if root is None:
        raise HTTPException(400, err)
    profile = _profile_for(root)
    return AnalyzeResponse(profile=profile, design_text=_design_text_for(profile))


@app.post("/api/analyze/upload", response_model=AnalyzeResponse)
async def analyze_upload(files: list[UploadFile] = File(...)) -> AnalyzeResponse:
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
    return AnalyzeResponse(profile=profile, design_text=_design_text_for(profile))


class PrepareRequest(BaseModel):
    profile: dict[str, Any]
    design_text: str
    owner: str = "owner"
    purpose: str = "외부 프로젝트 적용 시험"


class ResourceSpecOut(BaseModel):
    kind: str
    name: str | None = None
    params: dict[str, Any]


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


@app.post("/api/design/prepare", response_model=PrepareResponse)
def prepare(req: PrepareRequest) -> PrepareResponse:
    prepared, err = prepare_preview(
        req.profile, req.design_text, owner=req.owner, purpose=req.purpose, now=datetime.now(timezone.utc)
    )
    if prepared is None:
        raise HTTPException(400, err)
    if not prepared.ok:
        return PrepareResponse(ok=False, code=prepared.code)
    dep = prepared.deployment
    assert dep is not None
    specs = [ResourceSpecOut(kind=s.kind, name=s.name, params=s.params) for s in dep.plan.specs]
    return PrepareResponse(
        ok=True, code="ok", plan_id=dep.plan.plan_id, digest=dep.digest, request_text=dep.request_text,
        specs=specs, gate_verdict=prepared.gate_verdict, gate_code=prepared.gate_code,
        gate_reasons=list(prepared.gate_reasons),
    )


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ---- 03 배포(Deploy) — 스텁 ----
# frontend/src/pages/Deploy/가 쓰는 JSON API. gate.py(evaluate)·provision.py에는 아직 연결하지 않은
# "스텁"이다(정리 화면과 같은 이유·같은 한계 — 상태는 프로세스 메모리에만 있다, 아래 주석 참고).
# 승인은 Deploy의 feeConfirmed와 같은 원칙을 따른다: 체크박스는 화면에서만 막지 말고 서버도 다시 검사한다.

IAM_ROLE_ARN_PATTERN = re.compile(r"^arn:aws:iam::\d{12}:role/.+\Z")

_deploy_state: dict[str, dict[str, Any]] = {}


def _deploy_state_for(plan_id: str) -> dict[str, Any]:
    return _deploy_state.setdefault(plan_id, {"aws_connected": False, "approval": "pending"})


class DeployAwsConnectIn(BaseModel):
    plan_id: str
    role_arn: str


class DeployAwsConnectOut(BaseModel):
    connected: bool


@app.post("/api/deploy/aws/connect", response_model=DeployAwsConnectOut)
def deploy_connect_aws(req: DeployAwsConnectIn) -> DeployAwsConnectOut:
    if not IAM_ROLE_ARN_PATTERN.match(req.role_arn.strip()):
        raise HTTPException(400, "올바른 IAM 역할 ARN 형식이 아니에요.")
    _deploy_state_for(req.plan_id)["aws_connected"] = True
    return DeployAwsConnectOut(connected=True)


class DeployApprovalIn(BaseModel):
    plan_id: str
    action: str = "approve"  # "approve" | "hold" | "resume"
    # 승인(approve)일 때만 본다 — 지문 전체를 보내게 해서(화면은 앞 8자만 보여줌) "이 계획 내용 그대로"
    # 승인하는 것인지 확인한다. 실제 연동 시 gate.py가 저장된 설계서의 digest와 대조해야 한다
    # (지금은 그 대조를 할 저장소가 없어 "비어 있지 않다"만 검사하는 스텁).
    digest: str = ""
    fee_confirmed: bool = False


class DeployApprovalOut(BaseModel):
    verdict: str | None  # "ALLOW" | "HOLD" | "DENY" | None(hold·resume 응답엔 판정이 없다)
    held: bool
    status: str
    created: list[str]
    error: str | None


@app.post("/api/deploy/approval/submit", response_model=DeployApprovalOut)
def deploy_submit_approval(req: DeployApprovalIn) -> DeployApprovalOut:
    if req.action not in ("approve", "hold", "resume"):
        raise HTTPException(400, "모르는 action이에요.")
    state = _deploy_state_for(req.plan_id)
    if req.action == "hold":
        state["approval"] = "held"
        return DeployApprovalOut(verdict=None, held=True, status="held", created=[], error=None)
    if req.action == "resume":
        state["approval"] = "pending"
        return DeployApprovalOut(verdict=None, held=False, status="pending", created=[], error=None)
    if state["approval"] == "held":
        raise HTTPException(409, "보류 중이에요 — 먼저 검토를 다시 열어 주세요.")
    if not state["aws_connected"]:
        raise HTTPException(400, "AWS 연결이 필요해요.")
    if not req.digest:
        raise HTTPException(400, "계획 지문(digest)이 없어요 — 설계를 다시 준비해 주세요.")
    if not req.fee_confirmed:
        raise HTTPException(400, "예상 요금 확인이 필요해요.")
    state["approval"] = "approved"
    return DeployApprovalOut(verdict="ALLOW", held=False, status="approved", created=[], error=None)
