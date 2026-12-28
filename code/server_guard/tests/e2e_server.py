"""종단 시험용 서버 실행 파일(시험 전용, 제품 코드가 아니다). `server_guard.api:app`을 그대로 띄우되, 컴퓨터 바깥의 것만 대역으로 바꾼다.

- GitHub 코드 교환: 가짜(`e2e-<id>` 코드 → 그 사용자). 로그인 라우트·세션 저장·쿠키는 제품 경로 그대로다.
- 모델 공급자: `httpx.MockTransport`. 보낸 요청을 파일에 한 줄씩 남긴다. 실제 모델은 부르지 않는다.
- 클라우드: 제품의 가상 AWS(`FakeCloud`). 시험이 「바깥에서 생긴 변화」를 넣고 호출 기록을 읽도록 `/_e2e/` 라우트를 더한다.

`E2E_DIR`의 표시 파일로 지연·중단 지점을 만든다: `hang-provider`·`hang-restore`·`slow-page`·`hang-start`·`hold-claim`, `arm`(승인 직후의 변화: `keep-tag`·`expire`·`attach`)."""
import json
import os
import sys
import time
from datetime import timedelta
from pathlib import Path

import httpx
import uvicorn

from server_guard import content_check_mock, natural_language_client, shared_claims, web_backend

BOX = Path(os.environ["E2E_DIR"])
MODEL = "e2e-model"


def record(name, line):
    with open(BOX / name, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


_real_acquire = shared_claims.SharedClaims.acquire


def held_acquire(self, resource):
    """`hold-claim`이 있으면 선점 저장 **직전**에 멈춘다 — 두 서버가 함께 여기까지 온 것을 확인한 뒤 풀어 준다."""
    if (BOX / "hold-claim").exists():
        record("claim.log", resource)
        deadline = time.monotonic() + 30
        while (BOX / "hold-claim").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    return _real_acquire(self, resource)


shared_claims.SharedClaims.acquire = held_acquire


def wait_if(flag, seconds):
    if (BOX / flag).exists():
        time.sleep(seconds)


def provider(request):
    kind = "count" if request.url.path.endswith("/input_tokens") else "generate"
    record("provider.log", kind)
    if kind == "count":
        return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 800})
    wait_if("hang-provider", 600)
    content = '{"wants":["deploy"],"cleanup_target":null}'
    return httpx.Response(200, json={"model": MODEL, "usage": {"input_tokens": 600, "output_tokens": 30}, "status": "completed",
                                     "output": [{"type": "message", "role": "assistant", "status": "completed",
                                                 "content": [{"type": "output_text", "text": content}]}]})


class FakeGitHub:
    def exchange(self, code, redirect_uri, *, code_verifier=None):
        return "token-" + code

    def user(self, token):
        uid = int(token.rsplit("-", 1)[1])
        return uid, f"user{uid}"


_transport_init = natural_language_client.ResponsesHTTPClient.__init__


def _init(self, *, transport=None, **kwargs):
    _transport_init(self, transport=httpx.MockTransport(provider), **kwargs)


natural_language_client.ResponsesHTTPClient.__init__ = _init

_read_result = content_check_mock.MockIsolatedRestore.read_result


def _slow_read_result(self, checker_id):
    record("restore.log", "read_result")
    wait_if("hang-restore", 600)
    return _read_result(self, checker_id)


content_check_mock.MockIsolatedRestore.read_result = _slow_read_result

SESSIONS = {}
_session = web_backend.CleanupBackend.session
_answer = web_backend._WebChannel.answer


def _remember(self, plan_id):
    SESSIONS[plan_id] = _session(self, plan_id)
    return SESSIONS[plan_id]


def _answer_then_change(self, request_id):
    """승인 답을 낸 **뒤**, 실행 전에 세상이 바뀐다."""
    answer = _answer(self, request_id)
    arm = BOX / "arm"
    if arm.exists() and answer[0] == "approve":
        for session in SESSIONS.values():
            if session.channel is self:
                if arm.read_text() == "expire":
                    # 볼륨 삭제 승인에만 건다. 앞선 승인(서버 중지 등)에서 시간을 넘기면 흐름이 볼륨 승인까지
                    # 가지 않아(볼륨에 대한 판정 기록 없음) 이 시험이 보려는 「승인 만료」 판정이 생기지 않는다.
                    if str(self._requests[request_id].resource_id).startswith("vol-"):
                        session.pipeline.clock.advance(timedelta(days=3))
                    continue
                target = session.cloud._inner._resources[self._requests[request_id].resource_id]
                if arm.read_text() == "attach" and hasattr(target, "attached_to"):
                    target.state, target.attached_to = "in-use", "i-0001"
                elif arm.read_text() == "keep-tag":
                    target.tags["keep"] = "true"
    return answer


web_backend.CleanupBackend.session = _remember
web_backend._WebChannel.answer = _answer_then_change

from server_guard import api  # noqa: E402 — 대역을 끼운 뒤에 앱을 만든다

if api.AUTH.enabled:
    api.AUTH.github = FakeGitHub()
if os.environ.get("SERVER_GUARD_ORG_DB"):
    from server_guard import org_access

    _read_pages = org_access.read_plan_pages

    def _slow_pages(*args, fetch_page, **kwargs):
        def slow(*a, **k):
            if (BOX / "slow-page").exists():
                record("page.log", "waiting")
                while (BOX / "slow-page").exists():
                    time.sleep(0.05)
            return fetch_page(*a, **k)

        return _read_pages(*args, fetch_page=slow, **kwargs)

    org_access.read_plan_pages = _slow_pages


@api.app.get("/_e2e/events")
def events(plan: str):
    session = SESSIONS.get(plan)
    return [] if session is None else [[e.name, e.resource_id] for e in session.cloud._inner._events if e.actor == "agent"]


@api.app.post("/_e2e/corrupt-backup")
def corrupt_backup(plan: str):
    """검사가 끝난 뒤 스냅샷의 기준값이 달라진다."""
    changed = [r for r in SESSIONS[plan].cloud._inner._resources.values() if hasattr(r, "reference") and r.reference]
    for snapshot in changed:
        snapshot.reference = {**snapshot.reference, "checksum": "0" * 64}
    return len(changed)


if __name__ == "__main__":
    wait_if("hang-start", 600)                                            # 살아 있지만 준비되지 않는 서버
    uvicorn.run(api.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
