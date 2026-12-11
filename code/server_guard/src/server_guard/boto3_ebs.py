"""실제 EBS direct API 읽기 어댑터(D-100 S2) — `block_integrity.SnapshotBlockReader`의 boto3 구현.

**이 모듈은 호출만 한다.** 호출 횟수 제한(예약·장부)은 `block_integrity.check_block_integrity`가 쪽마다·블록마다 **호출 전에** 하므로,
이 어댑터는 `list_blocks` 한 번에 `ListSnapshotBlocks` 한 번, `read_block` 한 번에 `GetSnapshotBlock` 한 번만 부르고 스스로 다시 시도하거나 쪽을 이어 읽지 않는다
(그러면 장부에 없는 유료 호출이 생긴다). 클라이언트의 자동 재시도는 쓰는 쪽이 총 시도 횟수 1(`total_max_attempts`)로 끈다 — `ebs_client()`가 그렇게 만든다.

공식 문서로 확인한 사실(⚠️ 실제 AWS 확인 ⬜, DEC-006): `ListSnapshotBlocks`의 `MaxResults`는 100~10,000이고 빈 쪽·짧은 쪽이 와도 `NextToken`이 있으면 끝이 아니다.
`GetSnapshotBlock` 응답은 `Checksum`(Base64 SHA256)·`ChecksumAlgorithm`·`DataLength`를 준다. 체크섬이 **무엇에 대한** 값인지(블록 전체인지, 0 채움 포함인지)는 문서에 없다 —
그래서 실제 AWS에서 한 번 맞춰 보기 전에는 `block_integrity`를 믿을 결과로 쓰지 않는다(S5). 암호화 스냅샷은 KMS 키 권한이 더 필요하다(문서) — 부족해 거부되는
방식은 확인하지 못해 `AccessDenied`가 아니라 일반 실패(`CloudUnavailable`)로 닫힌다.

모든 실패는 `CloudError`로 번역한다. 검사기는 `CloudError`만 잡으므로 `ClientError`가 새면 검사기가 죽는다. 응답이 비었거나 모양이 틀리면 성공으로 읽지 않고 오류로 올린다."""
from __future__ import annotations

import re
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ReadTimeoutError

from .block_integrity import BlockRef
from .port import AccessDenied, CloudError, CloudTimeout, CloudUnavailable, NotFound

MAX_RESULTS = 10_000                                        # ListSnapshotBlocks 쪽 크기 상한(쪽 수=유료 호출 수를 줄인다)
_SNAPSHOT_ID = re.compile(r"^snap-[0-9a-f]{8,17}$")
_DENIED = frozenset({"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "UnauthorizedAccess", "AuthFailure"})   # 권한 거부 코드 — `boto3_common`의 같은 이름 집합과 같다(다른 모듈의 비공개 이름을 가져오지 않는 구조 규칙 때문에 따로 둔다)


def ebs_client(session: Any, region: str | None = None) -> Any:
    """자동 재시도를 끈 EBS direct API 클라이언트 — 재시도는 장부에 없는 호출이 되므로 한 번만 보낸다."""
    return session.client("ebs", region_name=region, config=Config(retries={"total_max_attempts": 1, "mode": "standard"}))   # `max_attempts`는 최초 요청 **뒤의** 재시도 횟수라 1이면 두 번 보낸다 — 총 시도 횟수로 고정


def _translate(exc: Exception) -> CloudError:
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _DENIED:
            return AccessDenied(code)
        if code == "ResourceNotFoundException":
            return NotFound(code)
        return CloudUnavailable(code or "unknown")
    if isinstance(exc, ReadTimeoutError):
        return CloudTimeout(type(exc).__name__)             # 응답을 못 받음 — 호출이 됐는지 모른다
    return CloudUnavailable(type(exc).__name__)             # 닿지 않음·읽다 끊김 등


def _check_snapshot_id(snapshot_id: str) -> None:
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID.match(snapshot_id):
        raise CloudUnavailable("invalid_snapshot_id")


class Boto3SnapshotBlockReader:
    def __init__(self, client: Any) -> None:
        retries = getattr(getattr(getattr(client, "meta", None), "config", None), "retries", None)
        if retries is not None and retries.get("total_max_attempts") != 1:      # 실제 botocore 클라이언트는 총 시도 1회여야 한다(재시도는 장부에 없는 호출) — `ebs_client()`로 만든다
            raise ValueError("EBS 클라이언트는 ebs_client()로 만든 총 시도 1회 설정이어야 한다")
        self._ebs = client

    def list_blocks(self, snapshot_id: str, next_token: str | None) -> tuple[list[BlockRef], str | None]:
        """한 쪽. 다음 쪽 토큰이 `None`이어야 목록의 끝이다(쪽이 비어도 토큰이 있으면 끝이 아니다)."""
        _check_snapshot_id(snapshot_id)
        kw: dict[str, Any] = {"SnapshotId": snapshot_id, "MaxResults": MAX_RESULTS}
        if next_token:
            kw["NextToken"] = next_token
        try:
            resp = self._ebs.list_snapshot_blocks(**kw)
        except (ClientError, BotoCoreError) as exc:
            raise _translate(exc) from exc
        blocks = resp.get("Blocks") if isinstance(resp, dict) else None
        if not isinstance(blocks, list):
            raise CloudUnavailable("unexpected_list_response")
        refs: list[BlockRef] = []
        for b in blocks:
            idx, tok = (b.get("BlockIndex"), b.get("BlockToken")) if isinstance(b, dict) else (None, None)
            if isinstance(idx, bool) or not isinstance(idx, int) or not isinstance(tok, str) or not tok:
                raise CloudUnavailable("unexpected_list_response")
            refs.append(BlockRef(idx, tok))
        token = resp.get("NextToken")
        return refs, (token if isinstance(token, str) and token else None)

    def read_block(self, snapshot_id: str, ref: BlockRef) -> tuple[bytes, str, str]:
        """(데이터, 공급자 체크섬(Base64), 알고리즘). 체크섬·알고리즘이 없거나 데이터 길이가 안내와 다르면 오류 — 비교할 것이 없는 읽기를 성공으로 보지 않는다."""
        _check_snapshot_id(snapshot_id)
        try:
            resp = self._ebs.get_snapshot_block(SnapshotId=snapshot_id, BlockIndex=ref.index, BlockToken=ref.token)
            body = resp.get("BlockData") if isinstance(resp, dict) else None
            data = body.read() if body is not None else None
        except (ClientError, BotoCoreError) as exc:
            raise _translate(exc) from exc
        checksum, algorithm, length = resp.get("Checksum"), resp.get("ChecksumAlgorithm"), resp.get("DataLength")
        if not isinstance(data, (bytes, bytearray)) or not isinstance(checksum, str) or not checksum \
                or not isinstance(algorithm, str) or not algorithm:
            raise CloudUnavailable("unexpected_read_response")
        if length is not None and length != len(data):
            raise CloudUnavailable("block_data_truncated")
        return bytes(data), checksum, algorithm
