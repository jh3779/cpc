"""D-100 S2 — 실제 EBS direct API 읽기 어댑터(`Boto3SnapshotBlockReader`)의 **형식·오류 번역** 시험. 실제 AWS를 부르지 않는다(DEC-006) —
botocore `Stubber`가 서비스 모델로 응답 모양을 검증하고, moto는 한 쪽(목록→읽기→체크섬)을 끝까지 확인한다.

시험이 지키는 것: ① 쪽마다 호출 한 번(검사기가 쪽마다 예약한다) ② 최대 쪽 크기 요청 ③ 체크섬·알고리즘을 공급자가 준 그대로 돌려줌 ④ 모든 실패는 `CloudError`로
번역(그래야 검사기가 실패로 닫는다 — 새어 나간 `ClientError`는 검사기를 죽인다) ⑤ 응답이 비었거나 모양이 틀리면 성공으로 읽지 않음."""
from __future__ import annotations

import base64
import hashlib
import io

import boto3
import pytest
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError
from botocore.response import StreamingBody
from botocore.stub import Stubber
from moto import mock_aws

from server_guard.block_integrity import BlockRef, check_block_integrity
from server_guard.boto3_ebs import MAX_RESULTS, Boto3SnapshotBlockReader
from server_guard.port import AccessDenied, CloudError, CloudTimeout, CloudUnavailable, NotFound
from server_guard.restore_budget import InMemoryBudgetLedger

SNAP = "snap-0123456789abcdef0"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)


def _b64sha(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def _stubbed():
    client = boto3.client("ebs", region_name="ap-northeast-2")
    return client, Stubber(client)


def _body(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


# ---- 목록 ----
def test_list_blocks_asks_for_the_maximum_page_size_and_returns_refs_and_token():
    client, st = _stubbed()
    st.add_response("list_snapshot_blocks",
                    {"Blocks": [{"BlockIndex": 0, "BlockToken": "t0"}, {"BlockIndex": 7, "BlockToken": "t7"}],
                     "NextToken": "n1", "BlockSize": 524288, "VolumeSize": 1},
                    {"SnapshotId": SNAP, "MaxResults": MAX_RESULTS})
    with st:
        blocks, nxt = Boto3SnapshotBlockReader(client).list_blocks(SNAP, None)
    assert blocks == [BlockRef(0, "t0"), BlockRef(7, "t7")] and nxt == "n1"
    assert MAX_RESULTS == 10000                                     # 공식 상한(최소 100)


def test_list_blocks_passes_the_next_token_and_one_call_per_page():
    client, st = _stubbed()
    st.add_response("list_snapshot_blocks", {"Blocks": [], "NextToken": "n2", "BlockSize": 524288, "VolumeSize": 1},
                    {"SnapshotId": SNAP, "MaxResults": MAX_RESULTS, "NextToken": "n1"})
    with st:
        blocks, nxt = Boto3SnapshotBlockReader(client).list_blocks(SNAP, "n1")
        st.assert_no_pending_responses()                            # 한 번만 불렀다
    assert blocks == [] and nxt == "n2"                             # 빈 쪽인데 토큰이 있으면 계속 읽어야 한다 — 끝 신호는 토큰 없음뿐


def test_list_blocks_last_page_has_no_token():
    client, st = _stubbed()
    st.add_response("list_snapshot_blocks", {"Blocks": [{"BlockIndex": 1, "BlockToken": "t"}], "BlockSize": 524288, "VolumeSize": 1},
                    {"SnapshotId": SNAP, "MaxResults": MAX_RESULTS})
    with st:
        blocks, nxt = Boto3SnapshotBlockReader(client).list_blocks(SNAP, None)
    assert nxt is None and len(blocks) == 1


# ---- 읽기 ----
def test_read_block_returns_data_checksum_and_algorithm_as_the_provider_gave_them():
    data = b"x" * 1024
    client, st = _stubbed()
    st.add_response("get_snapshot_block",
                    {"DataLength": len(data), "BlockData": _body(data), "Checksum": _b64sha(data), "ChecksumAlgorithm": "SHA256"},
                    {"SnapshotId": SNAP, "BlockIndex": 3, "BlockToken": "tok"})
    with st:
        got = Boto3SnapshotBlockReader(client).read_block(SNAP, BlockRef(3, "tok"))
    assert got == (data, _b64sha(data), "SHA256")


@pytest.mark.parametrize("drop", ["Checksum", "ChecksumAlgorithm"])
def test_read_block_without_a_checksum_or_algorithm_is_an_error_not_a_pass(drop):
    data = b"abc"
    resp = {"DataLength": 3, "BlockData": _body(data), "Checksum": _b64sha(data), "ChecksumAlgorithm": "SHA256"}
    del resp[drop]
    client, st = _stubbed()
    st.add_response("get_snapshot_block", resp, {"SnapshotId": SNAP, "BlockIndex": 0, "BlockToken": "t"})
    with st, pytest.raises(CloudUnavailable):
        Boto3SnapshotBlockReader(client).read_block(SNAP, BlockRef(0, "t"))


def test_read_block_with_a_truncated_body_is_an_error():
    data = b"abcdef"
    client, st = _stubbed()
    st.add_response("get_snapshot_block",
                    {"DataLength": 6, "BlockData": _body(data[:3]), "Checksum": _b64sha(data), "ChecksumAlgorithm": "SHA256"},
                    {"SnapshotId": SNAP, "BlockIndex": 0, "BlockToken": "t"})
    with st, pytest.raises(CloudUnavailable):
        Boto3SnapshotBlockReader(client).read_block(SNAP, BlockRef(0, "t"))


def test_a_body_read_failure_becomes_a_cloud_error():
    class Broken:
        def read(self, *a):
            raise ReadTimeoutError(endpoint_url="x")
    client, st = _stubbed()
    st.add_response("get_snapshot_block",
                    {"DataLength": 3, "BlockData": Broken(), "Checksum": "c", "ChecksumAlgorithm": "SHA256"},
                    {"SnapshotId": SNAP, "BlockIndex": 0, "BlockToken": "t"})
    st.activate()
    with pytest.raises(CloudTimeout):
        Boto3SnapshotBlockReader(client).read_block(SNAP, BlockRef(0, "t"))


# ---- 오류 번역 ----
@pytest.mark.parametrize("code,expected", [
    ("AccessDeniedException", AccessDenied), ("AccessDenied", AccessDenied), ("UnauthorizedOperation", AccessDenied),
    ("ResourceNotFoundException", NotFound),
    ("ThrottlingException", CloudUnavailable), ("RequestThrottledException", CloudUnavailable),
    ("ServiceQuotaExceededException", CloudUnavailable), ("InternalServerException", CloudUnavailable),
    ("ValidationException", CloudUnavailable), ("SomethingNew", CloudUnavailable)])
@pytest.mark.parametrize("op", ["list", "read"])
def test_every_client_error_becomes_a_cloud_error(code, expected, op):
    client, st = _stubbed()
    if op == "list":
        st.add_client_error("list_snapshot_blocks", service_error_code=code, expected_params={"SnapshotId": SNAP, "MaxResults": MAX_RESULTS})
    else:
        st.add_client_error("get_snapshot_block", service_error_code=code, expected_params={"SnapshotId": SNAP, "BlockIndex": 0, "BlockToken": "t"})
    r = Boto3SnapshotBlockReader(client)
    with st, pytest.raises(expected) as ei:
        r.list_blocks(SNAP, None) if op == "list" else r.read_block(SNAP, BlockRef(0, "t"))
    assert type(ei.value) is expected                               # AccessDenied가 CloudUnavailable로 뭉개지거나 그 반대가 아니다


def test_timeouts_split_unknown_from_not_delivered():
    client = boto3.client("ebs", region_name="ap-northeast-2")

    def read_timeout(**kw): raise ReadTimeoutError(endpoint_url="x")
    def connect_timeout(**kw): raise ConnectTimeoutError(endpoint_url="x")
    r = Boto3SnapshotBlockReader(client)
    client.list_snapshot_blocks = read_timeout
    with pytest.raises(CloudTimeout):
        r.list_blocks(SNAP, None)
    client.list_snapshot_blocks = connect_timeout
    with pytest.raises(CloudUnavailable):
        r.list_blocks(SNAP, None)


@pytest.mark.parametrize("resp", [{}, {"Blocks": None}, {"Blocks": [{"BlockIndex": 1}]}, {"Blocks": [{"BlockToken": "t"}]},
                                  {"Blocks": [{"BlockIndex": "1", "BlockToken": "t"}]},
                                  {"Blocks": [{"BlockIndex": True, "BlockToken": "t"}]}, {"Blocks": [{"BlockIndex": 1, "BlockToken": ""}]}])
def test_a_malformed_list_response_is_an_error(resp):
    class C:
        def list_snapshot_blocks(self, **kw): return resp
    with pytest.raises(CloudUnavailable):
        Boto3SnapshotBlockReader(C()).list_blocks(SNAP, None)


def test_a_missing_snapshot_id_is_refused_before_any_call():
    class C:
        def list_snapshot_blocks(self, **kw): raise AssertionError("호출하면 안 된다")
        def get_snapshot_block(self, **kw): raise AssertionError("호출하면 안 된다")
    r = Boto3SnapshotBlockReader(C())
    for bad in ("", "vol-0123", "snap-"):
        with pytest.raises(CloudError):
            r.list_blocks(bad, None)
        with pytest.raises(CloudError):
            r.read_block(bad, BlockRef(0, "t"))


# ---- moto: 목록 → 읽기 → 체크섬 → 검사기 ----
@mock_aws
def test_end_to_end_against_moto_through_the_integrity_checker():
    client = boto3.client("ebs", region_name="ap-northeast-2")
    snap = client.start_snapshot(VolumeSize=1)["SnapshotId"]
    blocks = {0: b"a" * 512, 5: b"b" * 512}
    for idx, data in blocks.items():
        client.put_snapshot_block(SnapshotId=snap, BlockIndex=idx, BlockData=data, DataLength=len(data),
                                  Checksum=_b64sha(data), ChecksumAlgorithm="SHA256")
    client.complete_snapshot(SnapshotId=snap, ChangedBlocksCount=2)
    res = check_block_integrity(Boto3SnapshotBlockReader(client), InMemoryBudgetLedger(), volume_id="vol-1", snapshot_id=snap,
                                day="2026-12-07", account="111122223333", region="ap-northeast-2")
    assert (res.check.status, res.check.level, res.blocks_read, res.blocks_total) == ("SUCCEEDED", "block_integrity", 2, 2), res
