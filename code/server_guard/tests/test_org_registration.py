"""기관 AWS 계정 연결의 등록 흐름(`org_registration`, D-137 ①·⑥). 실제 AWS·네트워크를 쓰지 않는다."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

import test_org_aws_check as aws
from server_guard import org_aws, org_connect
from server_guard import org_registration as reg
from server_guard.org_aws import CheckFinding, CloudAccountConflict, ConnectionCheck, OrgAwsError
from server_guard.org_connect import connect_check
from server_guard.org_registration import InMemoryConnectionStore, disconnect, issue, register, reopen, template_parameters

ORG_A, ORG_B, NOW = "org_aaaa1111", "org_bbbb2222", datetime(2026, 12, 26, tzinfo=timezone.utc)
ACCT, ACCT_2 = "3" * 12, "4" * 12
PASSED = ConnectionCheck((), ("read", "delete", "tag"), True, False)
FAILED = ConnectionCheck((CheckFinding("assume_failed", "read", "x"),), ())


class Owners:
    def __init__(self, error=None):
        self.error = error

    def issued_owner_ids(self, org_ref):
        if self.error:
            raise self.error
        return frozenset({f"own_{org_ref}"})


def _arns(account=ACCT, prefix="cpc-"):
    return {p: f"arn:aws:iam::{account}:role/{prefix}{p}" for p in ("read", "delete", "tag")}


@pytest.fixture
def store():
    return InMemoryConnectionStore()


@pytest.fixture
def checks(monkeypatch):
    """`check_connection`을 가로챈다. `answer`를 바꾸면 결과가 바뀌고, `during`은 점검하는 사이에 일어난 일이다."""
    class Checks:
        answer, during, seen = PASSED, None, []

    Checks.seen = []

    def fake(account, **kwargs):
        Checks.seen.append((account, kwargs))
        if Checks.during:
            Checks.during()
        return Checks.answer
    monkeypatch.setattr(reg, "check_connection", fake)
    return Checks


def _register(store, connection, org=ORG_A, arns=None, **over):
    options = dict(region="ap-southeast-2", store=store, owners=Owners(), sts=object(), broker_principal_arn=aws.BROKER,
                   session_name="connect-check", now=NOW)
    return register(org, connection.connection_id, _arns() if arns is None else arns, **{**options, **over})


def _usable(store, org=ORG_A, account=ACCT):
    return _register(store, issue(org, "cpc-", store=store), org, _arns(account)).connection


# ---- 발급 ----

def test_every_connection_gets_its_own_external_id_and_asking_again_keeps_it(store, checks):
    first, other = issue(ORG_A, "cpc-", store=store), issue(ORG_B, "cpc-", store=store)
    assert issue(ORG_A, "cpc-", store=store) == first and first.state == "pending"
    _register(store, first)
    second = issue(ORG_A, "cpc-", store=store)                          # 한 기관의 둘째 계정
    assert len({c.external_id for c in (first, other, second)}) == 3 and second.connection_id != first.connection_id


def test_the_parameters_are_the_ones_the_template_asks_for(store, checks):
    connection = issue(ORG_A, "cpc-", store=store)
    assert template_parameters(connection, aws.BROKER) == {"ExternalId": connection.external_id, "TagPrefix": "cpc-", "BrokerPrincipalArn": aws.BROKER}
    with pytest.raises(OrgAwsError):
        template_parameters(_register(store, connection).connection, aws.BROKER)


@pytest.mark.parametrize("org,prefix", [("short", "cpc-"), ("kim@example.com", "cpc-"), (ORG_A, "CPC-"), (ORG_A, "toolong-"), (ORG_A, None)])
def test_a_wrong_organization_or_prefix_stores_nothing(store, org, prefix):
    with pytest.raises(OrgAwsError):
        issue(org, prefix, store=store)
    assert store.connections(org) == []


@pytest.mark.parametrize("before", ["pending", "usable", "disconnected"])
def test_an_organization_keeps_its_first_prefix_whatever_happened_to_that_connection(store, checks, before):
    """접두어는 기관마다 하나다(D-117 ④) — 계정마다 다르면 태그를 붙이는 쪽과 역할이 기대하는 키가 어긋난다."""
    first = issue(ORG_A, "cpc-", store=store)
    if before != "pending":
        _register(store, first)
    if before == "disconnected":
        disconnect(ORG_A, first.connection_id, store=store, now=NOW)
    with pytest.raises(OrgAwsError):
        issue(ORG_A, "abc-", store=store)
    assert len(store.connections(ORG_A)) == 1 and issue(ORG_A, "cpc-", store=store).tag_prefix == "cpc-"
    assert issue(ORG_B, "abc-", store=store).tag_prefix == "abc-"


def test_the_repr_shows_neither_the_external_id_nor_the_account(store, checks):
    connection = _usable(store)
    assert connection.external_id not in repr(connection) and ACCT not in repr(connection)


# ---- 등록 ----

def test_a_passed_check_makes_the_account_usable_for_that_organization_only(store, checks):
    pending = issue(ORG_A, "cpc-", store=store)
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_A, ACCT)
    done = _register(store, pending).connection
    assert (done.state, done.region, done.checked_at, done.version) == ("usable", "ap-southeast-2", NOW, 2)
    assert store.resolve(ORG_A, ACCT) == done.account and done.account.external_id == pending.external_id
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_B, ACCT)
    (account, options), = checks.seen
    assert account == done.account and options["issued_owner_ids"] == {f"own_{ORG_A}"} and options["broker_principal_arn"] == aws.BROKER


def test_a_failed_check_stores_no_account_so_nobody_can_claim_one_by_typing_it(store, checks):
    checks.answer = FAILED
    pending = issue(ORG_B, "cpc-", store=store)
    result = _register(store, pending, ORG_B)
    assert result.connection == pending and result.check is FAILED and store.get(ORG_B, pending.connection_id) == pending
    checks.answer = PASSED
    assert _usable(store, ORG_A).state == "usable"                      # 진짜 주인은 그대로 연결한다


def test_an_unfinished_check_is_not_a_pass(store, checks):
    checks.answer = ConnectionCheck((), ("read", "delete", "tag"), False, False)
    assert _register(store, issue(ORG_A, "cpc-", store=store)).connection.state == "pending"


@pytest.mark.parametrize("same_org", [True, False])
def test_an_account_already_connected_is_refused_and_only_after_the_check_passed(store, checks, same_org):
    _usable(store, ORG_A)
    org = ORG_A if same_org else ORG_B
    late = issue(org, "cpc-", store=store)
    checks.answer = FAILED
    assert _register(store, late, org).check is FAILED                  # 그 계정의 관리자가 아니면 연결 여부를 알 수 없다
    checks.answer = PASSED
    with pytest.raises(CloudAccountConflict) as error:
        _register(store, late, org)
    assert ACCT not in str(error.value) and store.get(org, late.connection_id) == late


@pytest.mark.parametrize("arns", [
    {}, {"read": _arns()["read"]}, {**_arns(), "admin": _arns()["read"]}, {**_arns(), "tag": None}, {**_arns(), "read": None}, {**_arns(), "tag": 7}, list(_arns().values()), None,
    {**_arns(), "read": "cpc-read"}, {**_arns(), "delete": _arns(ACCT_2)["delete"]}, _arns(prefix="abc-"),
    {**_arns(), "read": _arns()["delete"], "delete": _arns()["read"]},
])
def test_wrong_roles_are_refused_before_the_check(store, checks, arns):
    pending = issue(ORG_A, "cpc-", store=store)
    with pytest.raises(OrgAwsError) as error:
        register(ORG_A, pending.connection_id, arns, region="ap-southeast-2", store=store, owners=Owners(), sts=object(),
                 broker_principal_arn=aws.BROKER, session_name="connect-check", now=NOW)
    assert checks.seen == [] and ACCT not in str(error.value) and store.get(ORG_A, pending.connection_id) == pending


def test_owner_id_lookup_failure_or_a_naive_time_stops_before_the_check(store, checks):
    pending = issue(ORG_A, "cpc-", store=store)
    for over in ({"owners": Owners(RuntimeError(f"db down for {ACCT}"))}, {"now": datetime(2026, 12, 26)}, {"now": None}):
        with pytest.raises(OrgAwsError) as error:
            _register(store, pending, **over)
        assert ACCT not in str(error.value)
    assert checks.seen == []


def test_a_usable_connection_is_not_registered_again(store, checks):
    done = _usable(store)
    with pytest.raises(OrgAwsError):
        _register(store, done, arns=_arns(ACCT_2))
    assert len(checks.seen) == 1 and store.get(ORG_A, done.connection_id) == done


# ---- 다른 기관 ----

def test_another_organizations_connection_looks_like_a_missing_one(store, checks):
    connection, messages = issue(ORG_A, "cpc-", store=store), set()
    ghost = replace(connection, connection_id="missing")
    for target in (connection, ghost):
        for work in (lambda: _register(store, target, ORG_B), lambda: disconnect(ORG_B, target.connection_id, store=store, now=NOW),
                     lambda: reopen(ORG_B, target.connection_id, store=store)):
            with pytest.raises(OrgAwsError) as error:
                work()
            messages.add(str(error.value))
    assert len(messages) == 1 and checks.seen == [] and store.connections(ORG_B) == [] and store.get(ORG_A, connection.connection_id) == connection


def test_a_store_that_returns_another_organizations_connection_is_refused(store, checks):
    foreign = issue(ORG_A, "cpc-", store=store)

    class Broken(InMemoryConnectionStore):
        get = lambda self, org_ref, connection_id: foreign
        open_pending = lambda self, new: foreign
        swap = lambda self, new, *, expected_version: None

    for work in (lambda: issue(ORG_B, "cpc-", store=Broken()), lambda: _register(Broken(), foreign, ORG_B),
                 lambda: disconnect(ORG_A, "other", store=Broken(), now=NOW)):
        with pytest.raises(OrgAwsError):
            work()
    assert checks.seen == []


# ---- 끊기·다시 열기 ----

def test_a_disconnected_connection_no_longer_resolves(store, checks):
    done = _usable(store)
    closed = disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    assert closed.state == "disconnected" and disconnect(ORG_A, done.connection_id, store=store, now=NOW) == closed
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_A, ACCT)
    with pytest.raises(OrgAwsError):
        _register(store, closed)


def test_reopening_issues_a_new_external_id_and_accepts_only_the_same_account(store, checks):
    done = _usable(store)
    with pytest.raises(OrgAwsError):
        reopen(ORG_A, done.connection_id, store=store)                  # 쓰는 중에는 열지 않는다
    disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, done.connection_id, store=store)
    assert (again.state, again.version, again.checked_at) == ("pending", 4, None) and again.external_id != done.external_id
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_A, ACCT)
    with pytest.raises(OrgAwsError):
        _register(store, again, arns=_arns(ACCT_2))
    assert len(checks.seen) == 1
    assert _register(store, again).connection.account.external_id == again.external_id
    assert store.resolve(ORG_A, ACCT).external_id == again.external_id


def test_a_waiting_connection_does_not_block_disconnecting_or_reopening_another_account(store, checks):
    done = _usable(store)
    waiting = issue(ORG_A, "cpc-", store=store)
    disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, done.connection_id, store=store)
    assert _register(store, again).connection.state == "usable" and issue(ORG_A, "cpc-", store=store) == waiting


def test_a_disconnected_account_still_belongs_to_its_organization(store, checks):
    done = _usable(store)
    disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    with pytest.raises(CloudAccountConflict):
        _usable(store, ORG_B)


def test_a_new_connection_is_not_mixed_up_with_a_reopened_one(store, checks):
    done = _usable(store)
    disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, done.connection_id, store=store)
    fresh = issue(ORG_A, "cpc-", store=store)
    assert fresh.connection_id != again.connection_id and _register(store, fresh, arns=_arns(ACCT_2)).connection.state == "usable"


def test_asking_again_keeps_the_connection_whose_stack_is_being_made(store):
    """계정을 묶기 전에 끊은 연결을 다시 열어 대기 연결이 둘이 되면, 다시 발급할 때 어느 것을 줄지 알 수 없다."""
    dropped = issue(ORG_A, "cpc-", store=store)
    closed = disconnect(ORG_A, dropped.connection_id, store=store, now=NOW)
    current = issue(ORG_A, "cpc-", store=store)
    with pytest.raises(OrgAwsError, match="기다리는"):
        reopen(ORG_A, dropped.connection_id, store=store)
    assert store.get(ORG_A, dropped.connection_id) == closed and issue(ORG_A, "cpc-", store=store) == current
    issue(ORG_B, "cpc-", store=store)
    disconnect(ORG_A, current.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, dropped.connection_id, store=store)           # 기다리는 연결이 없으면 다시 연다(다른 기관의 대기는 상관없다)
    assert again.state == "pending" and issue(ORG_A, "cpc-", store=store) == again


def test_a_connection_made_for_a_retired_template_says_to_reopen_it(store, checks, monkeypatch):
    """서버가 새 템플릿으로 바뀌면 옛 버전의 스택으로는 점검을 통과하지 못한다. 그 연결의 매개변수를 더 내주지 않고 다시 열게 한다."""
    old = issue(ORG_A, "cpc-", store=store)
    for module in (reg, org_aws):
        monkeypatch.setattr(module, "TEMPLATE_VERSIONS", frozenset({"org-setup-v99"}))
    for work in (lambda: issue(ORG_A, "cpc-", store=store), lambda: template_parameters(old, aws.BROKER), lambda: _register(store, old)):
        with pytest.raises(reg.ConnectionStateError, match="끊고 다시"):
            work()
    assert checks.seen == [] and store.get(ORG_A, old.connection_id) == old
    disconnect(ORG_A, old.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, old.connection_id, store=store)
    assert again.template_version == "org-setup-v99"
    assert template_parameters(again, aws.BROKER)["ExternalId"] == again.external_id != old.external_id
    assert _register(store, again).connection.state == "usable"


@pytest.mark.parametrize("step", ["register", "check again"])
def test_a_disconnect_before_the_role_is_assumed_makes_no_aws_call(store, checks, monkeypatch, step):
    connection = issue(ORG_A, "cpc-", store=store)
    if step == "check again":
        _register(store, connection)
        checks.seen.clear()
        monkeypatch.setattr(org_connect, "check_connection", reg.check_connection)

    class Slow(Owners):
        def issued_owner_ids(self, org_ref):
            disconnect(ORG_A, connection.connection_id, store=store, now=NOW)
            return super().issued_owner_ids(org_ref)

    with pytest.raises(OrgAwsError):
        if step == "register":
            _register(store, connection, owners=Slow())
        else:
            connect_check(ORG_A, ACCT, accounts=store, owners=Slow(), sts=object(), broker_principal_arn=aws.BROKER,
                          session_name="connect-check", region="ap-southeast-2")
    assert checks.seen == []


@pytest.mark.parametrize("then_reopen", [False, True])
def test_a_disconnect_during_the_check_wins(store, checks, then_reopen):
    pending = issue(ORG_A, "cpc-", store=store)

    def during():
        disconnect(ORG_A, pending.connection_id, store=store, now=NOW)
        if then_reopen:
            reopen(ORG_A, pending.connection_id, store=store)

    checks.during = during
    with pytest.raises(OrgAwsError):
        _register(store, pending)
    assert store.get(ORG_A, pending.connection_id).account is None
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_A, ACCT)


def test_two_organizations_checking_the_same_account_at_once_leave_one_winner(store, checks):
    first, second = issue(ORG_A, "cpc-", store=store), issue(ORG_B, "cpc-", store=store)

    def during():
        checks.during = None
        _register(store, second, ORG_B)

    checks.during = during
    with pytest.raises(CloudAccountConflict):
        _register(store, first)
    assert store.resolve(ORG_B, ACCT) and store.get(ORG_A, first.connection_id).state == "pending"


# ---- 저장 ----

def test_the_store_answers_only_for_the_organization_and_the_account_asked_for(store, checks):
    first, second = _usable(store), _usable(store, account=ACCT_2)
    assert store.resolve(ORG_A, ACCT).account_id == ACCT and store.resolve(ORG_A, ACCT_2).account_id == ACCT_2
    assert sorted(store.connections(ORG_A), key=lambda c: c.account_id) == [first, second] and store.connections(ORG_B) == []
    for ask in (lambda: store.resolve(ORG_A, "5" * 12), lambda: store.get(ORG_B, first.connection_id), lambda: store.get(ORG_A, "missing")):
        with pytest.raises(OrgAwsError):
            ask()


def test_the_store_refuses_a_reused_external_id_and_a_stale_or_skipped_version(store):
    first, second = issue(ORG_A, "cpc-", store=store), issue(ORG_B, "cpc-", store=store)
    with pytest.raises(CloudAccountConflict):
        store.swap(replace(second, version=2, external_id=first.external_id), expected_version=1)
    with pytest.raises(CloudAccountConflict):
        store.open_pending(replace(first, connection_id="c" * 32, org_ref="org_cccc3333"))
    with pytest.raises(CloudAccountConflict):
        store.open_pending(replace(first, org_ref="org_cccc3333", external_id="x" * 43))
    for new, expected in ((replace(first, version=2), 2), (replace(first, version=3), 1), (replace(first, version=1), 1),
                          (replace(first, version=2, org_ref="org_cccc3333"), 1), (replace(first, version=2, connection_id="missing"), 1)):
        with pytest.raises(OrgAwsError):
            store.swap(new, expected_version=expected)
    assert store.get(ORG_A, first.connection_id) == first and store.get(ORG_B, second.connection_id) == second


def test_store_errors_do_not_carry_their_message(checks):
    class Down(InMemoryConnectionStore):
        def _down(self, *_, **__):
            raise RuntimeError(f"duplicate entry {ACCT}")

    for name in ("open_pending", "get", "swap"):
        store = Down()
        pending = InMemoryConnectionStore.open_pending(store, issue(ORG_A, "cpc-", store=InMemoryConnectionStore()))
        setattr(store, name, store._down)
        with pytest.raises(OrgAwsError) as error:
            issue(ORG_A, "cpc-", store=store) if name == "open_pending" else _register(store, pending)
        assert ACCT not in str(error.value) and error.value.__suppress_context__ and error.value.__cause__ is None


# ---- 실제 템플릿으로 만든 역할 ----

def test_roles_built_from_the_real_template_with_the_issued_values_register_and_check_again(store):
    connection = issue(ORG_A, "cpc-", store=store)
    given = template_parameters(connection, aws.BROKER)
    iam = aws.FakeIam(aws._template_roles(prefix=given["TagPrefix"], external_id=given["ExternalId"], broker=given["BrokerPrincipalArn"]))
    sts = aws.FakeSts()
    factories = dict(iam_factory=lambda _: iam, tagging_factory=lambda _: aws.FakeTagging())
    result = _register(store, connection, arns=_arns(aws.ACCT), sts=sts, region="ap-northeast-2", **factories)
    assert result.check.ok, result.check.findings
    assert result.connection.state == "usable" and [c["ExternalId"] for c in sts.calls] == [connection.external_id]
    again = connect_check(ORG_A, aws.ACCT, accounts=store, owners=Owners(), sts=sts, broker_principal_arn=aws.BROKER,
                          session_name="connect-check", region="ap-northeast-2", **factories)
    assert again.ok, again.findings


def test_roles_made_with_another_organizations_external_id_do_not_register(store):
    theirs, mine = issue(ORG_B, "cpc-", store=store), issue(ORG_A, "cpc-", store=store)
    iam = aws.FakeIam(aws._template_roles(external_id=theirs.external_id))
    result = _register(store, mine, arns=_arns(aws.ACCT), sts=aws.FakeSts(), region="ap-northeast-2",
                       iam_factory=lambda _: iam, tagging_factory=lambda _: aws.FakeTagging())
    assert {f.code for f in result.check.findings} == {"trust_external_id_mismatch"} and result.connection == mine
