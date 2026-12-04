"""웹 화면의 **HTML 렌더링** — `webapp.py`에서 분리했다(2026-12-01(화) 구조 감사, 동작 불변).

주 화면(`render_page`)·정리(모의) 결과(`render_cleanup`)·시작용 IAM 템플릿 안내(`render_start_template`). 값은 모두 `html.escape`를 거치고 자바스크립트·외부 자원이 없다.
이 모듈은 `webapp`을 import하지 않는다."""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any
from .cleanup_demo import CleanupDemo
from .webapp_flow import KIND_KO, MockResult, Prepared, explain_rejection


CSS = ("body{font:15px/1.6 -apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;max-width:920px;margin:24px auto;padding:0 16px;color:#1b1f23}"
       "h1{font-size:22px}h2{font-size:17px;margin-top:28px;border-bottom:1px solid #d0d7de;padding-bottom:4px}"
       "table{border-collapse:collapse;width:100%;margin:8px 0}td,th{border:1px solid #d0d7de;padding:4px 8px;text-align:left;vertical-align:top}"
       "th{background:#f6f8fa}pre,textarea{font:13px/1.5 ui-monospace,Menlo,monospace;background:#f6f8fa;border:1px solid #d0d7de;padding:8px;"
       "width:100%;box-sizing:border-box;white-space:pre-wrap}input[type=text]{width:100%;padding:6px;box-sizing:border-box}"
       ".ok{color:#1a7f37;font-weight:600}.bad{color:#cf222e;font-weight:600}.warn{color:#9a6700;font-weight:600}"
       ".box{background:#fff8c5;border:1px solid #d4a72c;padding:8px 12px;margin:12px 0}button{padding:6px 14px;margin-top:8px}"
       ".muted{color:#57606a;font-size:13px}")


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
             "function_gone_log_group_remains": "함수가 사라졌는데 남아 있는 로그 그룹",
             "source_volume_gone_snapshot_remains": "원본 볼륨이 사라졌는데 남아 있는 스냅샷(지우지 않고 소유자에게 물음)"}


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


START_TEMPLATE_FILENAME = "sg-start-permissions-template.json"        # 헤더에 들어가므로 ASCII만


START_STACK_NAME = "sg-start-permissions"                              # 가이드 2-0의 CLI 예와 같다


START_REGION = "ap-southeast-2"                                        # D-059: 시작 시험의 승인 범위는 시드니 한 리전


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
