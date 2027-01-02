"""GitHub 저장소로 시작(D-092 초안) — 목록·받기·압축 풀기·토큰 취급. GitHub는 가짜로 대신한다(네트워크 없음)."""
from __future__ import annotations

import io
import sqlite3
import tarfile
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_auth as wa, web_backend as wb, web_github as wg, web_history as wh  # noqa: E402

PUBLIC_URL = "http://127.0.0.1:5173"
A = (101, "alice")
NODE_APP = {"package.json": b'{"name":"shop","main":"server.js","dependencies":{"express":"^4"}}',
            "server.js": b"const express = require('express'); const app = express(); app.listen(3000)\n"}


# ---- 만들기 도우미 ----
def tgz(files: dict[str, bytes], *, prefix: str = "jh-shop-abc123/", extra: list[tarfile.TarInfo] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        root = tarfile.TarInfo(prefix.rstrip("/"))
        root.type = tarfile.DIRTYPE
        tf.addfile(root)
        for name, data in files.items():
            info = tarfile.TarInfo(prefix + name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tf.addfile(info, io.BytesIO(b"x" * info.size) if info.isreg() else None)
    return buf.getvalue()


def repo(full: str, private: bool = False) -> wg.Repo:
    return wg.Repo(full_name=full, private=private, html_url=f"https://github.com/{full}", default_branch="main", updated_at="2026-12-03T00:00:00Z", description="")


class FakeRepos:
    """저장소 이름 → (공개 여부, 압축 파일). 받은 토큰을 기록한다."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[bool, bytes]] = {}
        self.tokens: list[str | None] = []
        self.truncated = False
        self.commit = "ab" * 20
        self.refs: list[str | None] = []

    def list_repos(self, *, token, user):
        self.tokens.append(token)
        if token is None and not wg.valid_login(user):
            raise wg.RepoError(400, "계정 이름")
        return wg.RepoList([repo(n, p) for n, (p, _) in self.items.items() if token or not p], self.truncated)

    def repo(self, full_name, *, token):
        self.tokens.append(token)
        if full_name not in self.items or (self.items[full_name][0] and not token):
            raise wg.RepoError(404, "없음")
        return repo(full_name, self.items[full_name][0])

    def head_commit(self, full_name, branch, *, token):
        self.tokens.append(token)
        return self.commit

    def download(self, full_name, dest: Path, *, token, ref=None):
        self.tokens.append(token)
        self.refs.append(ref)
        dest.write_bytes(self.items[full_name][1])


class FakeGitHub:
    def exchange(self, code, redirect_uri, *, code_verifier=None):
        return f"ghu_secret_{code}"

    def user(self, token):
        return A


@pytest.fixture
def local(monkeypatch, tmp_path):
    fake = FakeRepos()
    monkeypatch.setattr(api, "REPOS", fake)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth(enabled=False))
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env({wh.ENV_WEB_DB: str(tmp_path / "web.db")}))
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    return fake


@pytest.fixture
def signed(monkeypatch, tmp_path):
    fake = FakeRepos()
    env = {wa.ENV_AUTH: "github", wa.ENV_CLIENT_ID: "Iv1.testclient", wa.ENV_CLIENT_SECRET: "s" * 40, wa.ENV_ALLOWED: str(A[0]),
           wa.ENV_PUBLIC_URL: PUBLIC_URL, wh.ENV_WEB_DB: str(tmp_path / "web.db")}
    monkeypatch.setattr(api, "REPOS", fake)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=FakeGitHub()))
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    return fake, tmp_path / "web.db"


def client() -> TestClient:
    return TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, follow_redirects=False)


def login(c: TestClient) -> None:
    r = c.get("/api/auth/login")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    assert c.get("/api/auth/callback", params={"code": "c1", "state": state}).status_code == 302


# ---- ① 이름 형식: 경로·주소·명령을 넣을 수 없다 ----
@pytest.mark.parametrize("name", ["jh3779/Stutee", "a/b", "my-org/repo.name_2"])
def test_github_style_repository_names_are_accepted(name):
    assert wg.valid_full_name(name)


@pytest.mark.parametrize("name", ["", "jh3779", "jh3779/Stutee/tree/main", "../etc/passwd", "a/..", "a/.", "-bad/x", "a/b.git",
                                  "a/b?x=1", "https://github.com/a/b", "a/b c", "a/" + "x" * 101, None, 3])
def test_anything_else_is_refused(name):
    assert not wg.valid_full_name(name)


@pytest.mark.parametrize("login", ["", "a/b", "../x", "-x", "x" * 40, "a b", None])
def test_bad_account_names_are_refused(login):
    assert not wg.valid_login(login)


# ---- ② 압축 풀기: 일반 파일만, 저장소 폴더 안에만 ----
def _member(name, kind, size=0, link=""):
    info = tarfile.TarInfo(name)
    info.type, info.size, info.linkname = kind, size, link
    return info


def test_extract_writes_only_regular_files_inside_the_folder(tmp_path):
    out = tmp_path / "shop"
    out.mkdir()
    bad = [_member("jh-shop-abc123/link", tarfile.SYMTYPE, link="/etc/passwd"),
           _member("jh-shop-abc123/hard", tarfile.LNKTYPE, link="jh-shop-abc123/server.js"),
           _member("jh-shop-abc123/../escape.txt", tarfile.REGTYPE, size=3),
           _member("/abs.txt", tarfile.REGTYPE, size=3),
           _member("jh-shop-abc123/node_modules/x/index.js", tarfile.REGTYPE, size=3),
           _member("jh-shop-abc123/fifo", tarfile.FIFOTYPE),
           _member("jh-shop-abc123/big.bin", tarfile.REGTYPE, size=wg.MAX_FILE_BYTES + 1)]
    archive = tmp_path / "a.tgz"
    archive.write_bytes(tgz(NODE_APP, extra=bad))
    assert wg.extract_archive(archive, out) == 2
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == ["package.json", "server.js"]
    assert not (tmp_path / "escape.txt").exists() and not any(p.is_symlink() for p in tmp_path.rglob("*"))


def test_extract_keeps_only_whether_a_file_can_be_run(tmp_path):
    """시작 스크립트를 판정할 때 쓴다. 특수 권한(setuid)과 다른 사람의 쓰기 권한은 남기지 않는다."""
    run, plain = _member("jh-shop-abc123/run.sh", tarfile.REGTYPE, size=3), _member("jh-shop-abc123/plain.sh", tarfile.REGTYPE, size=3)
    run.mode, plain.mode = 0o6777, 0o664
    archive, out = tmp_path / "a.tgz", tmp_path / "o"
    archive.write_bytes(tgz(NODE_APP, extra=[run, plain]))
    wg.extract_archive(archive, out)
    assert (out / "run.sh").stat().st_mode & 0o7777 == 0o755 and not (out / "plain.sh").stat().st_mode & 0o111


def test_extract_stops_at_the_file_count_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(wg, "MAX_EXTRACT_FILES", 1)
    archive = tmp_path / "a.tgz"
    archive.write_bytes(tgz(NODE_APP))
    with pytest.raises(wg.RepoError) as err:
        wg.extract_archive(archive, tmp_path / "o")
    assert err.value.status == 413


def test_a_broken_archive_is_an_error_not_a_crash(tmp_path):
    archive = tmp_path / "a.tgz"
    archive.write_bytes(b"not a tarball")
    with pytest.raises(wg.RepoError) as err:
        wg.extract_archive(archive, tmp_path / "o")
    assert err.value.status == 502


# ---- ③ 부르는 곳·토큰: api.github.com 고정, 전환은 codeload만, 토큰은 전환된 곳으로 가지 않는다 ----
def test_the_token_is_not_forwarded_on_redirect():
    req = wg.UrllibRepoSource._request("https://api.github.com/repos/a/b/tarball", "ghu_secret")
    assert req.unredirected_hdrs.get("Authorization") == "Bearer ghu_secret"
    assert "Authorization" not in req.headers
    nxt = wg._ArchiveRedirect().redirect_request(req, None, 302, "Found", Message(), "https://codeload.github.com/a/b/legacy.tar.gz/main")
    assert nxt is not None and nxt.get_header("Authorization") is None and nxt.host == "codeload.github.com"


@pytest.mark.parametrize("target", ["https://evil.example/a.tgz", "http://codeload.github.com/a", "https://codeload.github.com:8443/a",
                                    "https://codeload.github.com.evil.example/a", "file:///etc/passwd"])
def test_archive_redirects_elsewhere_are_refused(target):
    req = wg.UrllibRepoSource._request("https://api.github.com/repos/a/b/tarball", None)
    with pytest.raises(wg.RepoError):
        wg._ArchiveRedirect().redirect_request(req, None, 302, "Found", Message(), target)


class _Res(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeOpener:
    def __init__(self, body: bytes = b"[]", error: urllib.error.HTTPError | None = None):
        self.body, self.error, self.urls = body, error, []

    def open(self, req: urllib.request.Request, timeout=None):
        self.urls.append(req.full_url)
        if self.error:
            raise self.error
        return _Res(self.body)


def _http_error(code: int, **headers) -> urllib.error.HTTPError:
    msg = Message()
    for k, v in headers.items():
        msg[k.replace("_", "-")] = v
    return urllib.error.HTTPError("https://api.github.com/x", code, "x", msg, None)


def test_listing_without_login_uses_the_public_endpoint_and_drops_private_items():
    body = b'[{"full_name":"jh/a","private":false},{"full_name":"jh/b","private":true},{"full_name":"../x","private":false},{"bad":1}]'
    op = FakeOpener(body)
    listed = wg.UrllibRepoSource(json_opener=op).list_repos(token=None, user="jh")
    repos = listed.repos
    assert [r.full_name for r in repos] == ["jh/a"] and repos[0].html_url == "https://github.com/jh/a" and listed.truncated is False
    assert op.urls == ["https://api.github.com/users/jh/repos?per_page=100&sort=updated&type=owner&page=1"]


def test_listing_with_login_uses_the_users_token_endpoint():
    op = FakeOpener(b'[{"full_name":"jh/b","private":true}]')
    repos = wg.UrllibRepoSource(json_opener=op).list_repos(token="ghu_x", user="ignored").repos
    assert [r.private for r in repos] == [True] and op.urls == ["https://api.github.com/user/repos?per_page=100&sort=updated&page=1"]


def test_a_bad_account_name_never_reaches_github():
    op = FakeOpener()
    with pytest.raises(wg.RepoError) as err:
        wg.UrllibRepoSource(json_opener=op).list_repos(token=None, user="../../user")
    assert err.value.status == 400 and op.urls == []


@pytest.mark.parametrize(("error", "status"), [(_http_error(401), 401), (_http_error(404), 404),
                                               (_http_error(403, x_ratelimit_remaining="0"), 429), (_http_error(500), 502)])
def test_github_errors_become_plain_messages(error, status):
    with pytest.raises(wg.RepoError) as err:
        wg.UrllibRepoSource(json_opener=FakeOpener(error=error)).list_repos(token=None, user="jh")
    assert err.value.status == status


def test_a_private_repository_needs_login():
    op = FakeOpener(b'{"full_name":"jh/b","private":true}')
    with pytest.raises(wg.RepoError) as err:
        wg.UrllibRepoSource(json_opener=op).repo("jh/b", token=None)
    assert err.value.status == 404


def test_a_too_large_archive_stops_downloading(tmp_path, monkeypatch):
    monkeypatch.setattr(wg, "MAX_ARCHIVE_BYTES", 10)
    with pytest.raises(wg.RepoError) as err:
        wg.UrllibRepoSource(archive_opener=FakeOpener(b"x" * 11)).download("jh/a", tmp_path / "a.tgz", token=None)
    assert err.value.status == 413


# ---- ④ API: 로그인 없이(로컬)는 공개 저장소만 ----
def test_local_listing_needs_an_account_name(local):
    c = client()
    assert c.get("/api/github/repos").status_code == 400
    local.items = {"jh/shop": (False, tgz(NODE_APP)), "jh/secret": (True, b"")}
    r = c.get("/api/github/repos", params={"user": "jh"})
    assert r.status_code == 200 and r.json()["signed_in"] is False
    assert [x["full_name"] for x in r.json()["repos"]] == ["jh/shop"]


def test_a_public_repository_is_analysed_like_a_folder(local):
    local.items = {"jh/shop": (False, tgz(NODE_APP))}
    r = client().post("/api/analyze/github", json={"full_name": "jh/shop"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["profile"]["project"] == "shop" and body["profile"]["runtime"] == "node" and body["profile"]["entry"] == "server.js"
    assert body["source_url"] == "https://github.com/jh/shop"                     # 앱 실행 칸에 미리 채울 주소(공개라서)
    items = client().get("/api/history").json()["items"]
    assert items[0]["kind"] == "analysis" and items[0]["detail"]["source"] == "github"
    assert local.tokens == [None, None, None]
    assert body["source_commit"] == "ab" * 20 and local.refs == ["ab" * 20]          # 분석한 커밋을 정하고 그 커밋을 받았다


def test_a_private_repository_is_refused_without_login(local):
    local.items = {"jh/secret": (True, tgz(NODE_APP))}
    assert client().post("/api/analyze/github", json={"full_name": "jh/secret"}).status_code == 404


def test_a_bad_name_is_refused_before_anything_is_fetched(monkeypatch, local):
    monkeypatch.setattr(api, "REPOS", wg.UrllibRepoSource(json_opener=FakeOpener(), archive_opener=FakeOpener()))
    r = client().post("/api/analyze/github", json={"full_name": "../../etc"})
    assert r.status_code == 400


def test_an_empty_repository_is_reported(local):
    local.items = {"jh/empty": (False, tgz({}))}
    r = client().post("/api/analyze/github", json={"full_name": "jh/empty"})
    assert r.status_code == 400 and "파일이 없어요" in r.json()["detail"]


# ---- ⑤ 로그인했을 때: 그 사람의 토큰으로, 토큰은 메모리에만 ----
def test_signed_in_users_see_their_repositories_with_their_token(signed):
    fake, _ = signed
    fake.items = {"jh/shop": (False, tgz(NODE_APP)), "jh/secret": (True, tgz(NODE_APP))}
    c = client()
    assert c.get("/api/github/repos").status_code == 401                         # 로그인 전에는 열리지 않는다
    login(c)
    r = c.get("/api/github/repos", params={"user": "someone-else"})
    assert r.status_code == 200 and r.json()["signed_in"] is True
    assert sorted(x["full_name"] for x in r.json()["repos"]) == ["jh/secret", "jh/shop"]
    a = c.post("/api/analyze/github", json={"full_name": "jh/secret"})
    assert a.status_code == 200 and a.json()["source_url"] is None                # 비공개는 앱 실행(공개만) 칸에 채우지 않는다
    assert set(fake.tokens) == {"ghu_secret_c1"}


def test_the_github_token_is_never_written_to_disk(signed):
    fake, db = signed
    c = client()
    login(c)
    assert api.AUTH.github_token_for(c.cookies[wa.SESSION_COOKIE]) == "ghu_secret_c1"
    raw = db.read_bytes()
    assert b"ghu_secret" not in raw
    with sqlite3.connect(db) as conn:
        dump = "\n".join(conn.iterdump())
    assert "ghu_secret" not in dump


def test_logout_and_expiry_forget_the_github_token(signed, monkeypatch):
    fake, _ = signed
    c = client()
    login(c)
    session = c.cookies[wa.SESSION_COOKIE]
    assert c.post("/api/auth/logout").status_code == 200
    assert api.AUTH._gh_tokens == {}                                             # 로그아웃이 바로 지운다(조회 때 지우는 것과 별개)
    assert api.AUTH.github_token_for(session) is None
    login(c)
    session = c.cookies[wa.SESSION_COOKIE]
    monkeypatch.setattr(wa, "_now", lambda: wa.datetime.now(wa.timezone.utc) + wa.SESSION_TTL + wa.timedelta(seconds=1))
    assert api.AUTH.github_token_for(session) is None and api.AUTH._gh_tokens == {}


def test_after_a_server_restart_the_user_is_asked_to_log_in_again(signed, monkeypatch):
    fake, _ = signed
    c = client()
    login(c)
    monkeypatch.setattr(api.AUTH, "_gh_tokens", {})                              # 재시작하면 메모리의 토큰이 없다(세션은 DB에 남음)
    r = c.get("/api/github/repos")
    assert r.status_code == 401 and "다시 로그인" in r.json()["detail"]
    assert fake.tokens == []


def test_login_off_never_hands_out_a_token():
    assert wa.WebAuth(enabled=False).github_token_for("anything") is None


# ---- ⑥ #227 리뷰: 토큰은 그 세션으로 다시 오지 않아도 지운다 · 100개 넘는 목록 · 잘림 안내 ----
def test_an_expired_sessions_token_is_dropped_even_if_nobody_asks_for_it(signed, monkeypatch):
    c = client()
    login(c)
    assert len(api.AUTH._gh_tokens) == 1
    later = wa.datetime.now(wa.timezone.utc) + wa.SESSION_TTL + wa.timedelta(seconds=1)
    monkeypatch.setattr(wa, "_now", lambda: later)
    other = client()
    login(other)                                                                  # 다른 사람(같은 허용 ID)이 새로 로그인만 했다
    assert len(api.AUTH._gh_tokens) == 1                                          # 옛 세션의 토큰은 사라지고 새 것 하나만
    assert api.AUTH.github_token_for(other.cookies[wa.SESSION_COOKIE]) == "ghu_secret_c1"


def test_removing_someone_from_the_allow_list_drops_their_token_on_the_next_request(signed, monkeypatch):
    c = client()
    login(c)
    monkeypatch.setattr(api.AUTH, "allowed", frozenset())
    assert c.get("/api/history").status_code == 401
    assert api.AUTH._gh_tokens == {}


class SeqOpener:
    def __init__(self, bodies: list[bytes]):
        self.bodies, self.urls = list(bodies), []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        return _Res(self.bodies.pop(0))


def _page(n: int, start: int = 0) -> bytes:
    import json as _j
    return _j.dumps([{"full_name": f"jh/r{start + i}", "private": False} for i in range(n)]).encode()


def test_more_than_one_page_is_followed_until_a_short_page(monkeypatch):
    monkeypatch.setattr(wg, "MAX_REPOS", 3)
    op = SeqOpener([_page(3), _page(2, 3)])
    listed = wg.UrllibRepoSource(json_opener=op).list_repos(token="ghu_x", user=None)
    assert [r.full_name for r in listed.repos] == [f"jh/r{i}" for i in range(5)] and listed.truncated is False
    assert [u.rsplit("&page=", 1)[1] for u in op.urls] == ["1", "2"]


def test_hitting_the_page_limit_is_reported_as_truncated(monkeypatch):
    monkeypatch.setattr(wg, "MAX_REPOS", 2)
    monkeypatch.setattr(wg, "MAX_PAGES", 2)
    op = SeqOpener([_page(2), _page(2, 2)])
    listed = wg.UrllibRepoSource(json_opener=op).list_repos(token=None, user="jh")
    assert len(listed.repos) == 4 and listed.truncated is True and len(op.urls) == 2


def test_the_api_passes_the_truncated_flag_to_the_screen(local):
    local.items = {"jh/shop": (False, tgz(NODE_APP))}
    local.truncated = True
    r = client().get("/api/github/repos", params={"user": "jh"})
    assert r.status_code == 200 and r.json()["truncated"] is True



# ---- #227 리뷰 선택 개선: 분석한 커밋 = 승인할 커밋, 압축 폭탄 ----
def test_the_app_is_pinned_to_the_commit_that_was_analysed(local, monkeypatch):
    def must_not_resolve(source):
        raise AssertionError("분석한 커밋이 있으면 지금 기본 브랜치를 다시 보지 않는다")
    monkeypatch.setattr(api, "COMMIT_RESOLVER", must_not_resolve)
    monkeypatch.setattr(api, "INSTALL_RESOLVER", lambda source, commit, workdir, runtime: "npm-ci")
    local.items = {"jh/shop": (False, tgz(NODE_APP))}
    a = client().post("/api/analyze/github", json={"full_name": "jh/shop"}).json()
    d = client().post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"],
                                                    "app_source": a["source_url"], "app_commit": a["source_commit"]})
    assert d.status_code == 200, d.text
    app = next(s for s in d.json()["specs"] if s["kind"] == "instance")["params"]["app"]
    assert app["commit"] == "ab" * 20
    bad = client().post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"],
                                                      "app_source": a["source_url"], "app_commit": "main"})
    assert bad.status_code == 400


def test_the_head_commit_is_read_from_github_only():
    op = FakeOpener(("cd" * 20).encode())
    assert wg.UrllibRepoSource(json_opener=op).head_commit("jh/shop", "main", token=None) == "cd" * 20
    assert op.urls == ["https://api.github.com/repos/jh/shop/commits/main"]
    with pytest.raises(wg.RepoError):
        wg.UrllibRepoSource(json_opener=FakeOpener(b"<html>")).head_commit("jh/shop", "main", token=None)
    with pytest.raises(wg.RepoError):
        wg.UrllibRepoSource(archive_opener=FakeOpener()).download("jh/shop", Path("/nonexistent/x"), token=None, ref="main")


def test_skipped_files_still_count_toward_the_unpack_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(wg, "MAX_SCAN_BYTES", 1000)
    big = [_member(f"jh-shop-abc123/big{i}.bin", tarfile.REGTYPE, size=wg.MAX_FILE_BYTES + 1) for i in range(1)]
    archive = tmp_path / "a.tgz"
    archive.write_bytes(tgz(NODE_APP, extra=big))
    with pytest.raises(wg.RepoError) as err:
        wg.extract_archive(archive, tmp_path / "o")
    assert err.value.status == 413


def test_the_screen_parser_keeps_every_field_of_the_analysis_response():
    """화면 파서(frontend/src/api/analyze.ts)가 서버 분석 응답의 필드를 하나도 버리지 않는다 — 분석한 커밋을 버려 다른 커밋을 승인하던 결함(#227 리뷰)."""
    import pathlib
    ts = (pathlib.Path(__file__).resolve().parents[3] / "frontend/src/api/analyze.ts").read_text(encoding="utf-8")
    parser = ts[ts.index("async function parseAnalyzeResponse"):]
    parser = parser[:parser.index("\n}\n")]
    missing = [f for f in api.AnalyzeResponse.model_fields if f"body.{f}" not in parser]
    assert missing == []
