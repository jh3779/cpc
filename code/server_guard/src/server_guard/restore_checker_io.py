"""내용 검사 임시 서버의 시작 스크립트를 만들고, 콘솔 출력에서 결과를 읽는다(D-149 ④). 클라우드를 부르지 않는다.

임시 서버에는 자격 증명도 네트워크도 없다. 결과가 나오는 길은 콘솔뿐이고, 검사하는 디스크의 내용이 콘솔에 글자를 남길 수 있다고 본다.
그래서 실행마다 새로 만든 난수가 있는 줄만 읽고, 그 줄이 둘 이상이면 믿지 않는다."""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from . import restore_checker

SHUTDOWN_MINUTES = 15          # 서비스가 정리하지 못해도 서버가 스스로 꺼진다(`content_check.CHECK_MINUTES`와 같다)
READ_MINUTES = 3               # 결과를 쓴 뒤 서비스가 콘솔을 읽을 시간 🟡
_WORK_SECONDS = 11 * 60        # 이 안에 끝나지 않거나 비정상 종료하면 `error:checker_failed`
_USER_DATA_LIMIT = 16 * 1024
_NONCE, _VOLUME = re.compile(r"[0-9a-f]{32}"), re.compile(r"vol-([0-9a-f]{8}|[0-9a-f]{17})")


def new_nonce() -> str:
    return secrets.token_hex(16)


def user_data(volume_id: str, nonce: str) -> str:
    """시작 스크립트. 두 값은 셸 명령에 들어가므로 모양이 정확히 맞을 때만 받는다."""
    if not _NONCE.fullmatch(nonce) or not (volume := _VOLUME.fullmatch(volume_id)):
        raise ValueError("볼륨 ID 또는 난수의 모양이 다르다")
    program = Path(restore_checker.__file__).read_text(encoding="utf-8")
    script = f"""#!/bin/bash
shutdown -h +{SHUTDOWN_MINUTES}
cat > /run/cpc_restore_checker.py <<'CPC_PROGRAM_END'
{program}
CPC_PROGRAM_END
timeout {_WORK_SECONDS} python3 -I /run/cpc_restore_checker.py {nonce} vol{volume.group(1)} >/dev/null 2>&1
if [ $? -ne 0 ]; then printf '\\nCPC-RESULT {nonce} error:checker_failed END\\n' > /dev/console; fi
shutdown -h +{READ_MINUTES}
"""
    if len(script.encode()) > _USER_DATA_LIMIT:
        raise ValueError("시작 스크립트가 EC2의 한도(16KB)를 넘는다")
    return script


def read_console(output: str, nonce: str) -> str | None:
    """콘솔 출력의 결과(`files=…` 또는 `error:<code>`). 아직 없거나 줄이 덜 쓰였으면 None — 기다리다 끝나면 검사는 실패로 끝난다."""
    if not _NONCE.fullmatch(nonce):
        raise ValueError("난수의 모양이 다르다")
    lines = [line.strip() for line in re.split(r"[\r\n]+", output) if nonce in line]
    if len(lines) > 1:
        return "error:result_duplicated"
    found = re.fullmatch(rf"CPC-RESULT {nonce} (\S+) END", lines[0]) if lines else None
    return found.group(1) if found else None
