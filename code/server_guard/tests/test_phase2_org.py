"""발급 전부터 응답 반환 직전까지의 기관 조회 계약. 외부 연결 없는 대역 전용."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock

import pytest

from server_guard import org_aws
from server_guard.org_read_guard import ReadBinding, read_once
from test_org_aws import FakeSts, _account


@pytest.mark.parametrize("change", [
    "ok", "before_member", "before_link", "before_region", "during_assume",
    "during_read_member", "during_read_link", "during_read_disabled", "during_read_expiry",
])
def test_response_belongs_to_current_membership_and_connection(change, monkeypatch):
    account = _account()
    region = "ap-southeast-2"
    expected = ReadBinding("member", account.org_ref, 1, 1, account,
                           frozenset([region]), account.template_version)
    live = expected
    now = datetime.now(timezone.utc)
    sts = FakeSts()
    made = Mock(return_value=object())
    monkeypatch.setattr(org_aws.boto3, "Session", made)
    if change == "before_member":
        live = replace(expected, membership_version=2)
    if change == "before_link":
        live = replace(expected, connection_version=2)
    if change == "before_region":
        region = "ap-northeast-2"

    def resolve(member, org, key):
        assert (member, org, key) == (expected.member, expected.org, account.account_id)
        return live

    def assume_read(record, target):
        nonlocal live
        issued = org_aws.assume_org_role(record, "read", sts=sts, region=target, session_name="cpc-check")
        if change == "during_assume":
            live = None
        return issued

    def read_page(session):
        nonlocal live, now
        assert session.role_arn == account.read_role_arn
        if change == "during_read_member":
            live = replace(expected, membership_version=2)
        if change == "during_read_link":
            live = replace(expected, connection_version=2)
        if change == "during_read_disabled":
            live = None
        if change == "during_read_expiry":
            now = session.expires_at + timedelta(seconds=1)
        return ("sample",)

    consume = Mock(side_effect=read_page)

    def call():
        return read_once(expected, region=region, resolve=resolve,
                         assume_read=assume_read, consume=consume, now=lambda: now)

    if change == "ok":
        assert call() == ("sample",)
    else:
        with pytest.raises(PermissionError):
            call()
    assert len(sts.calls) == made.call_count == int(not change.startswith("before_"))
    assert consume.call_count == int(change == "ok" or change.startswith("during_read_"))
    if sts.calls:
        assert sts.calls[0]["RoleArn"] == account.read_role_arn
        assert "Tags" not in sts.calls[0]


@pytest.mark.parametrize("case", ["normal", "revoked", "wrong_plan", "loop", "malformed", "store_error"])
def test_page_delivery_is_all_or_nothing(monkeypatch, case):
    from server_guard.org_read_guard import read_plan_pages

    account, sts = _account(), FakeSts()
    region = "ap-southeast-2"
    binding = ReadBinding("actor", account.org_ref, 1, 2, account, frozenset({region}), account.template_version)
    active, calls = binding, []
    monkeypatch.setattr(org_aws.boto3, "Session", Mock(return_value=object()))

    def resolve(member, org, key, plan):
        assert (member, org, key) == ("actor", binding.org, account.account_id)
        if case == "store_error":
            raise RuntimeError("private")
        if case == "malformed":
            return replace(binding, membership_version=True)
        return active if plan == "mine" else None

    def page(session, plan, cursor):
        nonlocal active
        assert plan == "mine"
        calls.append(cursor)
        if not cursor:
            return ("first",), "next"
        if case == "revoked":
            active = None
        return iter(["last"]), "next" if case == "loop" else None

    publish = Mock(return_value="sent")

    def query():
        return read_plan_pages(binding, plan_id="other" if case == "wrong_plan" else "mine",
                               region=region, resolve_plan=resolve, sts=sts, session_name="cpc-check",
                               fetch_page=page, page_limit=2,
                               publication=lambda *_: nullcontext(), deliver=publish)

    if case == "normal":
        assert query() == "sent"
        publish.assert_called_once_with(("first", "last"))
    else:
        with pytest.raises(PermissionError) as err:
            query()
        assert "private" not in str(err.value)
        publish.assert_not_called()
    assert len(sts.calls) == len(calls) == (0 if case in {"wrong_plan", "malformed", "store_error"} else 2)


@pytest.mark.parametrize("options, error", [
    ({}, TypeError),
    ({"publication": None, "deliver": None}, ValueError),
    ({"publication": False, "deliver": tuple}, ValueError),
    ({"publication": lambda *_: nullcontext(), "deliver": False}, ValueError),
])
def test_plan_delivery_contract_is_required_before_assuming_a_role(monkeypatch, options, error):
    from server_guard.org_read_guard import read_plan_pages

    account, sts = _account(), FakeSts()
    region = "ap-southeast-2"
    binding = ReadBinding("actor", account.org_ref, 1, 2, account, frozenset({region}), account.template_version)
    monkeypatch.setattr(org_aws.boto3, "Session", Mock(return_value=object()))
    resolve = Mock(return_value=binding)
    fetch = Mock(return_value=(("result",), None))
    with pytest.raises(error):
        read_plan_pages(binding, plan_id="mine", region=region, resolve_plan=resolve, sts=sts,
                        session_name="cpc-check", fetch_page=fetch, page_limit=1, **options)
    resolve.assert_not_called()
    assert not sts.calls
    fetch.assert_not_called()


@pytest.mark.parametrize("case", ["revoked", "expired", "during_delivery", "missing_lease", "missing_delivery"])
def test_plan_publication_lease(monkeypatch, case):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, Lock

    from server_guard.org_read_guard import read_plan_pages

    account, sts = _account(), FakeSts()
    region = "ap-southeast-2"
    binding = ReadBinding("actor", account.org_ref, 1, 2, account, frozenset({region}), account.template_version)
    monkeypatch.setattr(org_aws.boto3, "Session", Mock(return_value=object()))
    active, clock = binding, datetime.now(timezone.utc)
    lock, attempted, revoked = Lock(), Event(), Event()
    sent = []
    expiry = None

    def fetch(session, plan, cursor):
        nonlocal expiry
        expiry = session.expires_at
        return ("result",), None

    def revoke():
        nonlocal active
        attempted.set()
        with lock:
            active = None
            revoked.set()

    @contextmanager
    def lease(scope, plan):
        nonlocal clock
        assert (scope, plan) == (binding, "mine")
        if case == "revoked":
            pool.submit(revoke).result(timeout=3)
        if case == "expired":
            clock = expiry
        with lock:
            yield

    def send(rows):
        pool.submit(revoke)
        assert attempted.wait(timeout=3) and lock.locked() and not revoked.is_set()
        sent.append(rows)
        return "sent"

    def query():
        return read_plan_pages(binding, plan_id="mine", region=region,
                               resolve_plan=lambda *_: active, sts=sts, session_name="cpc-check",
                               fetch_page=fetch, page_limit=1, now=lambda: clock,
                               publication=None if case == "missing_lease" else lease,
                               deliver=None if case == "missing_delivery" else send)

    with ThreadPoolExecutor(max_workers=1) as pool:
        if case == "during_delivery":
            assert query() == "sent"
        else:
            with pytest.raises(ValueError if case.startswith("missing") else PermissionError):
                query()
    assert revoked.is_set() == (case in {"revoked", "during_delivery"})
    assert sent == ([("result",)] if case == "during_delivery" else [])
    assert len(sts.calls) == int(not case.startswith("missing"))
