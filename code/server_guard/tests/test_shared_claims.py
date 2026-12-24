"""웹 정리 실행 앞의 공용 선점. 기본은 SQLite, SERVER_GUARD_TEST_MYSQL_URL(전용 시험 MySQL의 관리 계정)이 있으면 MySQL도 돈다."""
import hashlib
import json
import os
import socket
import threading
import uuid
from multiprocessing import get_context
from urllib.parse import urlsplit

import pytest

from server_guard import shared_claims as sc
from server_guard.port import AccessDenied, CloudTimeout, NotPermitted
from server_guard.recovery_barrier import Record
from server_guard.web_backend import CleanupBackend, engine_world, make_backend

MYSQL = os.environ.get("SERVER_GUARD_TEST_MYSQL_URL", "")


def _mysql_database():
    import pymysql
    parts = urlsplit(MYSQL)
    name = "t_" + uuid.uuid4().hex
    admin = pymysql.connect(host=parts.hostname, port=parts.port or 3306, user=parts.username, password=parts.password or "", autocommit=True)
    with admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE {name}")
    return admin, name, f"mysql://{parts.netloc}/{name}?ssl=disabled"


@pytest.fixture(params=["sqlite", "mysql"])
def env(request, tmp_path):
    head = tmp_path / "head.json"
    head.write_text(json.dumps({"generation": 1, "tail": 0}))
    admin = None
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'claims.db'}"
    elif not MYSQL:
        pytest.skip("SERVER_GUARD_TEST_MYSQL_URL이 없다")
    else:
        admin, name, url = _mysql_database()
    values = {sc.ENV_DB: url, sc.ENV_SCOPE: "test-scope", sc.ENV_HEAD: str(head), sc.ENV_TIMEOUT: "3"}
    claims = sc.from_env(values)
    claims.initialize_schema()
    assert claims.cutover(1, [], verified_tail=0, identities_restored=True, notifications_restored=True) == "ready"
    yield values
    if admin is not None:
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {name}")                  # 이 시험이 만든 임시 DB만
        admin.close()


class Cloud:
    def __init__(self, error=None):
        self.calls, self.error, self.marker = [], error, "inner"

    def delete(self, resource_id, kind=None):
        self.calls.append(resource_id)
        if self.error is not None:
            raise self.error


def wrap(env, cloud):
    return sc.ClaimingCloud(cloud, sc.open_checked(env), "engine/p1")


def test_one_resource_is_deleted_once_across_two_servers(env):
    first, second = Cloud(), Cloud()
    wrap(env, first).delete("vol-1")
    with pytest.raises(NotPermitted):
        wrap(env, second).delete("vol-1")
    assert (first.calls, second.calls) == (["vol-1"], [])
    state = sc.from_env(env).status()
    assert state["claims"] == 1 and state["inflight"] == []


def test_unreadable_store_calls_nothing(env):
    cloud = Cloud()
    guarded = wrap(env, cloud)
    guarded._claims.connect = lambda: (_ for _ in ()).throw(OSError("db down"))
    with pytest.raises(NotPermitted):
        guarded.delete("vol-1")
    assert cloud.calls == []


def test_confirmed_refusal_releases_and_unknown_outcome_keeps_the_claim(env):
    with pytest.raises(AccessDenied):
        wrap(env, Cloud(AccessDenied("no"))).delete("vol-1")
    ok = Cloud()
    wrap(env, ok).delete("vol-1")
    assert ok.calls == ["vol-1"]

    with pytest.raises(CloudTimeout):
        wrap(env, Cloud(CloudTimeout("?"))).delete("vol-2")
    again = Cloud()
    with pytest.raises(NotPermitted):
        wrap(env, again).delete("vol-2")
    assert again.calls == []
    assert [row["state"] for row in sc.from_env(env).status()["inflight"]] == ["unknown"]


def test_a_lost_commit_answer_calls_nothing_and_closes_this_process(env):
    cloud = Cloud()
    guarded = wrap(env, cloud)
    real = guarded._claims.persist

    def committed_but_unheard(*args):
        assert real(*args) is True
        raise OSError("answer lost")
    guarded._claims.persist = committed_but_unheard
    with pytest.raises(NotPermitted):
        guarded.delete("vol-1")
    guarded._claims.persist = real
    with pytest.raises(NotPermitted):
        guarded.delete("vol-9")                                     # 같은 프로세스는 닫혔다
    restarted = Cloud()
    with pytest.raises(NotPermitted):
        wrap(env, restarted).delete("vol-1")                        # 저장된 점유는 남는다
    wrap(env, restarted).delete("vol-9")
    assert cloud.calls == [] and restarted.calls == ["vol-9"]


@pytest.mark.parametrize("head", [{"generation": 2, "tail": 0}, {"generation": 1, "tail": 1}, {"generation": "1", "tail": 0}, None])
def test_a_head_that_moved_or_cannot_be_read_calls_nothing(env, head):
    cloud = Cloud()
    guarded = wrap(env, cloud)
    path = env[sc.ENV_HEAD]
    if head is None:
        os.unlink(path)
    else:
        with open(path, "w") as handle:
            json.dump(head, handle)
    reached = []
    guarded._claims.persist = lambda *args: reached.append(args)    # 진입에서 막혀야 한다 — 처리 중 행도 만들지 않는다
    with pytest.raises(NotPermitted):
        guarded.delete("vol-1")
    assert cloud.calls == [] and reached == []


def test_cutover_needs_a_freeze_and_no_call_in_flight(env, tmp_path):
    claims = sc.from_env(env)
    with open(env[sc.ENV_HEAD], "w") as handle:
        json.dump({"generation": 1, "tail": 0}, handle)
    events = [Record(1, "a", "approved", ("engine/p1/vol-7",)), Record(2, "a", "unknown")]
    done = dict(verified_tail=2, identities_restored=True, notifications_restored=True, namespaces=("engine",))
    assert claims.cutover(2, events, **done) == "not_frozen"
    with pytest.raises(CloudTimeout):
        wrap(env, Cloud(CloudTimeout("?"))).delete("vol-1")
    assert claims.freeze_for_cutover(1, 0)
    blocked = Cloud()
    with pytest.raises(NotPermitted):
        wrap(env, blocked).delete("vol-2")                          # 동결 중
    with open(env[sc.ENV_HEAD], "w") as handle:
        json.dump({"generation": 2, "tail": 2}, handle)
    assert claims.cutover(2, events, **done) == "inflight"
    [row] = claims.status()["inflight"]
    assert claims.confirm_stopped(row["claim"])
    assert claims.cutover(2, events, **done) == "ready"
    for used in ("vol-1", "vol-7"):                                  # 이전 점유와 원장에서 불명이던 자원
        with pytest.raises(NotPermitted):
            wrap(env, blocked).delete(used)
    wrap(env, blocked).delete("vol-2")
    assert blocked.calls == ["vol-2"]


def _frozen(env):
    claims = sc.from_env(env)
    assert claims.freeze_for_cutover(1, 0)
    return claims


def _head(env, generation, tail):
    with open(env[sc.ENV_HEAD], "w") as handle:
        json.dump({"generation": generation, "tail": tail}, handle)


def test_ledger_resources_are_already_claimed_when_the_store_reopens(env):
    claims = _frozen(env)
    _head(env, 2, 2)
    events = [Record(1, "a", "approved", ("engine/p1/vol-7",)), Record(2, "a", "unknown")]
    reopen, seen = claims.restore, Cloud()

    def request_arrives_right_after_reopening(*args, **kwargs):
        gate = reopen(*args, **kwargs)
        with pytest.raises(NotPermitted):
            wrap(env, seen).delete("vol-7")
        return gate
    claims.restore = request_arrives_right_after_reopening
    assert claims.cutover(2, events, verified_tail=2, identities_restored=True, notifications_restored=True, namespaces=("engine",)) == "ready"
    assert seen.calls == []


def test_a_long_ledger_resource_stays_blocked_and_so_do_the_ones_after_it(env):
    claims = _frozen(env)
    _head(env, 2, 2)
    group = "/aws/lambda/" + "x" * 300
    events = [Record(1, "a", "approved", (f"engine/p1/{group}", "engine/p1/zz-last")), Record(2, "a", "unknown")]
    assert claims.cutover(2, events, verified_tail=2, identities_restored=True, notifications_restored=True, namespaces=("engine",)) == "ready"
    cloud = Cloud()
    for resource in (group, "zz-last"):
        with pytest.raises(NotPermitted):
            wrap(env, cloud).delete(resource)
    assert cloud.calls == []


def test_a_rejected_ledger_leaves_no_claim_and_stays_closed(env):
    claims = _frozen(env)
    _head(env, 2, 1)
    events = [Record(1, "a", "unknown", ("engine/p1/vol-7",))]
    assert claims.cutover(2, events, verified_tail=1, identities_restored=False, notifications_restored=True) == "rejected"
    state = claims.status()
    assert state["claims"] == 0 and state["epoch"]["ready"] == 0


def test_mysql_needs_an_explicit_transport_choice():
    pytest.importorskip("pymysql")
    for url in ("mysql://u:p@127.0.0.1:1/d", "mysql://u:p@db.internal:1/d", "mysql://u:p@db.internal:1/d?ssl=disabled"):
        with pytest.raises(sc.ClaimConfigError):
            sc.connector(url, 1)
    assert sc.connector("mysql://u:p@localhost:1/d?ssl=disabled", 1)[1] == "mysql"


_DIGEST = hashlib.sha256(b"engine/p1/vol-7").hexdigest()


@pytest.mark.parametrize("resource", ["vol-7", "engine/vol-7", "aws/ap-northeast-2/vol-7", "p1/vol-7", "engine/p1/",
                                      "sha256:" + hashlib.sha256(b"vol-7").hexdigest(),          # 자원 ID만 해시
                                      "sha256:" + hashlib.sha256(b"aws/r/vol-7").hexdigest(),     # 다른 이름공간의 해시
                                      "sha256:" + _DIGEST])                                       # 원문을 확인할 수 없다
def test_a_ledger_resource_outside_the_stated_namespace_keeps_the_store_closed(env, resource):
    claims = _frozen(env)
    _head(env, 2, 2)
    events = [Record(1, "a", "approved", (resource,)), Record(2, "a", "unknown")]
    assert claims.cutover(2, events, verified_tail=2, identities_restored=True, notifications_restored=True,
                          namespaces=("engine",)) == "rejected"
    state = claims.status()
    assert state["claims"] == 0 and state["epoch"]["ready"] == 0


def test_the_test_schema_command_is_refused_for_a_database_on_another_computer(tmp_path, capsys):
    pytest.importorskip("pymysql")
    values = {sc.ENV_DB: "mysql://u:p@db.internal:3306/d?ssl_ca=" + str(tmp_path / "ca.pem"), sc.ENV_SCOPE: "s", sc.ENV_HEAD: str(tmp_path / "h")}
    (tmp_path / "ca.pem").write_text("x")
    assert sc.main(["init-test-schema"], values) == 2
    assert "D-131" in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["guard_request", "guard_claim", "guard_inflight", "guard_epoch"])
def test_a_missing_table_refuses_to_start(env, missing):
    claims = sc.from_env(env)
    with claims._transaction() as cur:
        cur.execute(f"DROP TABLE {missing}")                        # 이 시험이 만든 임시 DB의 표만
    with pytest.raises(sc.ClaimConfigError):
        sc.open_checked(env)


def _contend(values, barrier, out):
    cloud = Cloud()
    guarded = wrap(values, cloud)
    barrier.wait(timeout=20)
    try:
        guarded.delete("vol-race")
    except NotPermitted:
        pass
    out.put(len(cloud.calls))


def test_two_processes_racing_make_at_most_one_call(env):
    ctx = get_context("spawn")
    barrier, out = ctx.Barrier(2), ctx.Queue()
    jobs = [ctx.Process(target=_contend, args=(env, barrier, out)) for _ in range(2)]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join(60)
        assert job.exitcode == 0
    assert sum(out.get(timeout=5) for _ in jobs) == 1


def _approve(env):
    cloud, clock = engine_world("p1")
    guard = make_guard(env)
    backend = CleanupBackend(lambda _pid: (cloud, clock), guard_cloud=guard)
    backend.backup("p1")
    backend.submit("p1", "approve", True, "initial")
    session = backend.session("p1")
    return [r for r in session.results.values() if r.action == "delete"]


def make_guard(env):
    claims = sc.open_checked(env)
    return lambda plan_id, cloud: sc.ClaimingCloud(cloud, claims, f"engine/{plan_id}")


def test_the_web_cleanup_flow_deletes_once_for_two_servers(env):
    first, second = _approve(env), _approve(env)
    deleted = {r.resource_id for r in first if r.outcome == "EXECUTED"}
    assert deleted
    assert {(r.outcome, r.code) for r in second if r.resource_id in deleted} == {("DENIED", "not_permitted")}
    assert not [r for r in second if r.outcome == "EXECUTED"]


def test_engine_backend_reads_the_setting_and_stays_as_before_without_it(env):
    plain = make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"})
    assert plain.cleanup._guard_cloud is None
    configured = make_backend({"SERVER_GUARD_WEB_BACKEND": "engine", **env})
    assert isinstance(configured.cleanup.session("p1").pipeline.cloud, sc.ClaimingCloud)


@pytest.mark.parametrize("broken", [
    {sc.ENV_SCOPE: ""},
    {sc.ENV_HEAD: ""},
    {sc.ENV_DB: "postgres://u@h/d"},
    {sc.ENV_TIMEOUT: "0"},
    {sc.ENV_DB: "sqlite:////nonexistent-dir/claims.db"},
])
def test_a_partial_or_unusable_setting_refuses_to_start(tmp_path, broken):
    head = tmp_path / "head.json"
    head.write_text("{}")
    values = {sc.ENV_DB: f"sqlite:///{tmp_path / 'empty.db'}", sc.ENV_SCOPE: "s", sc.ENV_HEAD: str(head), **broken}
    with pytest.raises(sc.ClaimConfigError):
        make_backend({"SERVER_GUARD_WEB_BACKEND": "engine", **values})


@pytest.mark.parametrize("query", ["ssl=off", "ssl_ca=/nonexistent", "ssl=disabled&charset=latin1"])
def test_unknown_mysql_options_refuse(query):
    pytest.importorskip("pymysql")
    with pytest.raises(sc.ClaimConfigError):
        sc.connector(f"mysql://u:p@127.0.0.1:1/d?{query}", 1)


def test_long_resource_names_fit_the_key():
    assert sc.resource_key("engine/p1", "vol-1") == "engine/p1/vol-1"
    long = sc.resource_key("aws/r", "/aws/lambda/" + "x" * 500)
    assert long.startswith("sha256:") and len(long.encode()) <= 255


def test_operator_commands(tmp_path, capsys):
    head = tmp_path / "head.json"
    head.write_text(json.dumps({"generation": 1, "tail": 0}))
    events = tmp_path / "events.json"
    events.write_text("[]")
    values = {sc.ENV_DB: f"sqlite:///{tmp_path / 'c.db'}", sc.ENV_SCOPE: "s", sc.ENV_HEAD: str(head)}
    restore = ["restore", "--generation", "1", "--events", str(events)]
    assert sc.main(["init-test-schema"], values) == 0
    confirmed = ["--identities-restored", "--notifications-restored"]
    assert sc.main(restore, values) == 1                            # 사람·알림 복구 확인 표시 없이는 열지 않는다
    assert sc.main(restore + confirmed, values) == 0
    head.write_text(json.dumps({"generation": 2, "tail": 0}))
    restore[2] = "2"
    assert sc.main(restore + confirmed, values) == 1                # 동결하지 않은 채로는 새 세대를 열지 않는다
    head.write_text(json.dumps({"generation": 1, "tail": 0}))
    assert sc.main(["freeze", "--generation", "1", "--tail", "0"], values) == 0
    head.write_text(json.dumps({"generation": 2, "tail": 0}))
    assert sc.main(restore + confirmed, values) == 0
    assert sc.main(["status"], values) == 0
    assert '"ready": 1' in capsys.readouterr().out
    assert sc.main(["freeze", "--generation", "2", "--tail", "0"], values) == 0
    assert sc.main(["status"], {}) == 2


class CommitDropper:
    """MySQL 앞의 TCP 중계. 켜면 COMMIT을 서버에 넘긴 뒤 응답을 돌려주지 않고 연결을 끊는다."""

    def __init__(self, host, port):
        self.target, self.drop = (host, port), 0
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            upstream = socket.create_connection(self.target)
            lost = threading.Event()
            threading.Thread(target=self._client, args=(client, upstream, lost), daemon=True).start()
            threading.Thread(target=self._server, args=(upstream, client, lost), daemon=True).start()

    def _client(self, source, target, lost):
        try:
            while data := source.recv(65536):
                if self.drop and b"\x03COMMIT" in data:            # COM_QUERY COMMIT만("SET AUTOCOMMIT"은 아니다)
                    self.drop -= 1
                    if self.drop == 0:
                        lost.set()
                target.sendall(data)
        except OSError:
            pass
        target.close()

    def _server(self, source, target, lost):
        try:
            while data := source.recv(65536):
                if lost.is_set():
                    break
                target.sendall(data)
        except OSError:
            pass
        source.close()
        target.close()


@pytest.mark.skipif(not MYSQL, reason="SERVER_GUARD_TEST_MYSQL_URL이 없다")
@pytest.mark.parametrize("commit, claims_left", [(1, 0), (2, 1)])
def test_mysql_commit_answer_lost_on_the_wire_calls_nothing(tmp_path, commit, claims_left):
    admin, name, url = _mysql_database()
    parts = urlsplit(url)
    proxy = CommitDropper(parts.hostname, parts.port or 3306)
    head = tmp_path / "head.json"
    head.write_text(json.dumps({"generation": 1, "tail": 0}))
    try:
        direct = {sc.ENV_DB: url, sc.ENV_SCOPE: "s", sc.ENV_HEAD: str(head)}
        sc.from_env(direct).initialize_schema()
        assert sc.from_env(direct).cutover(1, [], verified_tail=0, identities_restored=True, notifications_restored=True) == "ready"
        through = f"mysql://{parts.netloc.rsplit('@', 1)[0]}@127.0.0.1:{proxy.port}/{name}?ssl=disabled"   # 중계가 COMMIT을 보려면 평문
        cloud = Cloud()
        guarded = wrap({**direct, sc.ENV_DB: through, sc.ENV_TIMEOUT: "3"}, cloud)
        proxy.drop = commit                                          # 1 = 처리 중 행 커밋, 2 = 선점 커밋
        with pytest.raises(NotPermitted):
            guarded.delete("vol-1")
        assert cloud.calls == []
        assert sc.from_env(direct).status()["claims"] == claims_left
    finally:
        proxy.server.close()
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {name}")
        admin.close()
