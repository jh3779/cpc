"""비밀값(키·토큰·개인 키) 모양의 단일 정의 — 실행 중 문자열을 가리는 세 곳이 함께 쓴다.

- 감사 기록(`audit.scrub`): 값이 비밀값 모양이면 그 문자열 전체를 `<redacted>`로 바꾼다.
- Discord 오류·로그 문장(`discord_channel.redact`), LLM 전송 전 파일 내용(`analyzer_llm`): 걸린 부분만 `<redacted>`로 바꾼다.

저장소 검사(`scripts/check_secrets.sh`)의 내용 규칙과 같은 종류를 본다. 그쪽에만 있는 ARN 계정 번호·OpenAI 프로젝트 ID는
비밀값이 아니라 식별자라 여기 넣지 않는다(계정 번호 가림은 `l2_compare.mask_account`·`web_backend._mask_account`가 따로 한다).
패턴 기반이라 전부를 잡지는 못한다 — 알려진 모양만 가린다."""
from __future__ import annotations

import re

REDACTED = "<redacted>"

# 토큰 모양. sk-는 낱말 안(flask-…·task-…)에서 걸리지 않게 앞에 영숫자가 없을 때만 본다(check_secrets.sh와 같은 경계).
# GitHub: gh + p(개인)·o(OAuth)·u(사용자-서버)·s(서버-서버)·r(갱신) + _, 미세 권한 개인 토큰 github_pat_.
_TOKEN = (
    r"(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AIza[0-9A-Za-z_\-]{30,}"
    # Discord 봇 토큰(점으로 나뉜 세 토막. 시작 글자·앞 경계를 두지 않고 넓게 본다) · 웹훅 URL(경로의 토큰이 비밀값이다)
    r"|[A-Za-z0-9_\-]{23,30}\.[A-Za-z0-9_\-]{6,7}\.[A-Za-z0-9_\-]{27,}"
    # 웹훅 주소의 앞부분(스킴·호스트·경로 낱말)은 대소문자를 가리지 않고, 끝 점·포트·API 버전 칸(/api/v10/)이 붙어도 같은 웹훅이다
    r"|(?i:(?:https?://)?(?:[a-z]+\.)?discord(?:app)?\.com\.?(?::[0-9]+)?/api(?:/v[0-9]+)?/webhooks/)[0-9]{15,}/[A-Za-z0-9_\-]{40,}"
)
_PRIVATE_KEY_HEADER = r"-----BEGIN [A-Z ]*PRIVATE KEY-----"

# 「이 문자열에 비밀값이 있는가」 판정용(개인 키는 머리줄만 보면 된다).
SECRET_VALUE = re.compile(_TOKEN + "|" + _PRIVATE_KEY_HEADER)

# 가림용. 개인 키는 본문 줄이 어떤 토큰 모양에도 걸리지 않으므로 머리줄부터 끝줄까지 블록째 가린다.
# 끝줄이 없으면(잘린 문장·깨진 파일) 문자열 끝까지 가린다 — 본문을 남기는 것보다 많이 가리는 쪽을 택한다.
_PRIVATE_KEY_BLOCK = re.compile(r"-----BEGIN ([A-Z ]*)PRIVATE KEY-----.*?(?:-----END \1PRIVATE KEY-----|\Z)", re.S)
_TOKEN_RE = re.compile(_TOKEN)


def redact_secrets(text: str) -> tuple[str, int]:
    """알려진 비밀값 모양을 `<redacted>`로 바꾼 문자열과 바꾼 곳의 수를 돌려준다. 걸린 것이 없으면 원문 그대로다(결정적)."""
    text, blocks = _PRIVATE_KEY_BLOCK.subn(REDACTED, text)
    text, tokens = _TOKEN_RE.subn(REDACTED, text)
    return text, blocks + tokens
