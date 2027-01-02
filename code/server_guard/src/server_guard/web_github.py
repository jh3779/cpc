"""GitHub 저장소로 시작(D-092 초안): 저장소 목록을 불러와 고르면, 그 저장소의 압축 파일을 받아 임시 폴더에서 분석한다.

- 로그인(D-088)한 사람은 **그 사람의 GitHub 토큰**으로 접근할 수 있는 저장소(GitHub App이 설치된 저장소, 비공개 포함)를 본다.
  토큰은 서버 **메모리에만** 두고(DB·파일에 쓰지 않음) 로그아웃·세션 만료·서버 재시작 때 사라진다.
- 로그인하지 않은 로컬 사용은 **공개 저장소만**: 계정 이름으로 공개 저장소 목록을 보고(토큰 없이) 받는다.
- 부르는 곳은 고정: `api.github.com`, 압축 파일은 `codeload.github.com`으로의 전환만 따라간다(다른 곳으로 가면 멈춘다).
  토큰은 전환된 곳으로 넘기지 않는다(`add_unredirected_header`).
- 저장소 이름은 GitHub 형식만 받는다(경로·주소·명령을 넣을 수 없음). 브랜치는 받지 않는다 — 기본 브랜치만.
- 압축 풀기는 직접 한다: 일반 파일·폴더만, 절대 경로·`..`·링크·장치 파일은 버리고, 개수·크기 상한을 넘으면 멈춘다.
"""
from __future__ import annotations

import json
import posixpath
import re
import shutil
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

API_ROOT = "https://api.github.com"
ARCHIVE_HOST = "codeload.github.com"
HTTP_TIMEOUT_S = 20
MAX_REPOS = 100                                  # GitHub 한 쪽에 받는 수(최대값)
MAX_PAGES = 5                                    # 목록은 최근에 바뀐 순서로 최대 500개까지 — 넘으면 「잘렸다」고 알리고 이름 직접 입력을 안내한다
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 30 * 1024 * 1024             # 받는 압축 파일 상한
MAX_EXTRACT_FILES = 5000
MAX_EXTRACT_BYTES = 60 * 1024 * 1024             # 풀어 쓰는 전체 상한
MAX_SCAN_BYTES = 300 * 1024 * 1024            # 건너뛰는 파일까지 합친 압축 해제 상한(압축 폭탄 방어, #227 리뷰)
MAX_MEMBERS = 20000                              # 건너뛰는 항목까지 합친 항목 수 상한
MAX_FILE_BYTES = 2 * 1024 * 1024                 # 한 파일이 이보다 크면 분석에 쓰지 않고 건너뛴다(분석기는 설정·소스 파일만 본다)
SKIP_DIRS = frozenset({"node_modules", ".git", "dist", "build", ".next", "venv", ".venv", "__pycache__"})
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_FULL_NAME = re.compile(r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/(?P<repo>[A-Za-z0-9_.-]{1,100})")
_API_VERSION = "2022-11-28"
_COMMIT = re.compile(r"[0-9a-f]{40}")
COMPARE_PER_PAGE = 100                           # GitHub 비교 API의 per_page는 커밋 목록 페이지 크기다
COMPARE_FILES_SAFE_LIMIT = 100                   # 파일 목록은 별도 페이지 크기를 보장하지 않아 이 수 이상이면 문서 전용 판정을 보류한다


class RepoError(Exception):
    """화면에 그대로 보여 줄 한국어 문장과 HTTP 상태."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass(frozen=True)
class RepoList:
    repos: list["Repo"]
    truncated: bool                                   # 최대 쪽 수까지 다 찼다 — 더 있을 수 있다(화면이 알리고 직접 입력을 안내한다)


@dataclass(frozen=True)
class Repo:
    full_name: str
    private: bool
    html_url: str
    default_branch: str
    updated_at: str
    description: str


def valid_login(name: Any) -> bool:
    return isinstance(name, str) and bool(_LOGIN.fullmatch(name))


def valid_full_name(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    m = _FULL_NAME.fullmatch(name)
    return bool(m) and m["repo"] not in (".", "..") and not m["repo"].endswith(".git")


def _repo_from(item: Any) -> Repo | None:
    if not isinstance(item, dict):
        return None
    full, private = item.get("full_name"), item.get("private")
    if not valid_full_name(full) or not isinstance(private, bool):
        return None
    branch, updated, desc = item.get("default_branch"), item.get("updated_at"), item.get("description")
    return Repo(full_name=full, private=private, html_url=f"https://github.com/{full}",
                default_branch=branch if isinstance(branch, str) else "", updated_at=updated if isinstance(updated, str) else "",
                description=desc[:200] if isinstance(desc, str) else "")


class _ArchiveRedirect(urllib.request.HTTPRedirectHandler):
    """압축 파일 요청의 전환은 `https://codeload.github.com/...`으로만 따라간다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 — 표준 라이브러리 시그니처
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https" or parts.hostname != ARCHIVE_HOST or parts.port not in (None, 443):
            raise RepoError(502, "GitHub가 예상하지 못한 곳으로 압축 파일을 넘겨 받지 않았어요.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise RepoError(502, "GitHub 응답이 예상과 달라요(전환).")


class RepoSource(Protocol):
    def list_repos(self, *, token: str | None, user: str | None) -> RepoList: ...

    def repo(self, full_name: str, *, token: str | None) -> Repo: ...

    def head_commit(self, full_name: str, branch: str, *, token: str | None) -> str: ...

    def download(self, full_name: str, dest: Path, *, token: str | None, ref: str | None = None) -> None: ...


@dataclass(frozen=True)
class Comparison:
    paths: list[str]                                 # 바뀐 파일(이름이 바뀐 파일은 옛 경로도)
    truncated: bool                                  # 한 쪽 상한에 닿았다 — 더 있을 수 있다
    status: str                                      # GitHub 비교 상태: `ahead`(이전 머리가 지금 머리의 조상)·`diverged`·`behind`·`identical`, 모르면 빈 문자열


class RepoCompareSource(Protocol):
    def changed_files(self, full_name: str, base: str, head: str, *, token: str | None) -> Comparison: ...


class UrllibRepoSource:
    """GitHub REST를 표준 라이브러리로 부른다(고정 주소만)."""

    def __init__(self, *, json_opener: urllib.request.OpenerDirector | None = None, archive_opener: urllib.request.OpenerDirector | None = None):
        self._json_opener = json_opener or urllib.request.build_opener(_NoRedirect)
        self._archive_opener = archive_opener or urllib.request.build_opener(_ArchiveRedirect)

    @staticmethod
    def _request(url: str, token: str | None, accept: str = "application/vnd.github+json") -> urllib.request.Request:
        req = urllib.request.Request(url, headers={"Accept": accept, "X-GitHub-Api-Version": _API_VERSION, "User-Agent": "cpc-web"})
        if token:
            req.add_unredirected_header("Authorization", f"Bearer {token}")   # 전환된 곳(codeload)으로는 넘기지 않는다
        return req

    @staticmethod
    def _http_error(exc: urllib.error.HTTPError, *, signed_in: bool) -> RepoError:
        if exc.code == 401:
            return RepoError(401, "GitHub 로그인이 만료됐어요. 로그아웃한 뒤 다시 로그인해 주세요.")
        if exc.code in (403, 429) and (exc.headers.get("x-ratelimit-remaining") == "0" or exc.code == 429):
            hint = "" if signed_in else " 로그인하지 않으면 한 시간에 60번까지만 부를 수 있어요."
            return RepoError(429, "GitHub 요청 한도를 넘었어요. 잠시 뒤 다시 해 주세요." + hint)
        if exc.code in (403, 404):
            hint = "" if signed_in else " 로그인하지 않으면 공개 저장소만 볼 수 있어요."
            return RepoError(404, "저장소나 계정을 찾지 못했어요(또는 접근 권한이 없어요)." + hint)
        return RepoError(502, f"GitHub가 요청을 처리하지 못했어요(HTTP {exc.code}).")

    def _json(self, url: str, token: str | None, *, keep_status: frozenset[int] = frozenset(), oversize_status: int = 502) -> Any:
        """`keep_status`에 든 HTTP 상태는 502로 뭉개지 않고 그 숫자 그대로 `RepoError`로 올린다(비교 불가 422를 부른 쪽이 가려 쓰게)."""
        try:
            with self._json_opener.open(self._request(url, token), timeout=HTTP_TIMEOUT_S) as res:  # noqa: S310 — api.github.com 고정
                raw = res.read(MAX_JSON_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in keep_status:
                raise RepoError(exc.code, f"GitHub가 요청을 처리하지 못했어요(HTTP {exc.code}).") from None
            raise self._http_error(exc, signed_in=bool(token)) from None
        except (urllib.error.URLError, OSError) as exc:
            raise RepoError(502, f"GitHub에 연결하지 못했어요({type(exc).__name__}).") from None
        if len(raw) > MAX_JSON_BYTES:
            if oversize_status == 413:
                raise RepoError(413, "GitHub 비교 응답이 너무 커요.")
            raise RepoError(502, "GitHub 응답이 너무 커요.")
        try:
            return json.loads(raw)
        except ValueError:
            raise RepoError(502, "GitHub 응답을 읽지 못했어요.") from None

    def list_repos(self, *, token: str | None, user: str | None) -> RepoList:
        """최근에 바뀐 순서로 쪽을 넘기며 받는다(최대 `MAX_PAGES`쪽). 쪽이 덜 찼으면 끝이고, 마지막 쪽까지 다 찼으면 잘린 것으로 알린다."""
        if token:
            base = f"{API_ROOT}/user/repos?per_page={MAX_REPOS}&sort=updated"
        elif valid_login(user):
            base = f"{API_ROOT}/users/{user}/repos?per_page={MAX_REPOS}&sort=updated&type=owner"
        else:
            raise RepoError(400, "GitHub 계정 이름을 넣어 주세요(영문·숫자·하이픈).")
        repos: list[Repo] = []
        truncated = True
        for page in range(1, MAX_PAGES + 1):
            data = self._json(f"{base}&page={page}", token)
            if not isinstance(data, list):
                raise RepoError(502, "GitHub 응답 형식이 예상과 달라요.")
            repos += [r for r in (_repo_from(item) for item in data) if r is not None]
            if len(data) < MAX_REPOS:
                truncated = False
                break
        return RepoList(repos if token else [r for r in repos if not r.private], truncated)

    def repo(self, full_name: str, *, token: str | None) -> Repo:
        if not valid_full_name(full_name):
            raise RepoError(400, "저장소 이름은 「계정/저장소」 형식이어야 해요.")
        found = _repo_from(self._json(f"{API_ROOT}/repos/{full_name}", token))
        if found is None:
            raise RepoError(502, "GitHub 응답 형식이 예상과 달라요.")
        if found.private and not token:
            raise RepoError(404, "비공개 저장소는 로그인해야 받을 수 있어요.")
        return found

    def head_commit(self, full_name: str, branch: str, *, token: str | None) -> str:
        """기본 브랜치의 지금 커밋(40자리) — 분석·승인·배포가 **같은 커밋**을 쓰게 분석할 때 확정한다(#227 리뷰)."""
        if not valid_full_name(full_name) or not isinstance(branch, str) or not branch:
            raise RepoError(400, "저장소 이름이나 브랜치가 올바르지 않아요.")
        req = self._request(f"{API_ROOT}/repos/{full_name}/commits/{urllib.parse.quote(branch, safe='')}", token, accept="application/vnd.github.sha")
        try:
            with self._json_opener.open(req, timeout=HTTP_TIMEOUT_S) as res:  # noqa: S310 — api.github.com 고정
                sha = res.read(100).decode("ascii", "replace").strip()
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc, signed_in=bool(token)) from None
        except (urllib.error.URLError, OSError) as exc:
            raise RepoError(502, f"GitHub에 연결하지 못했어요({type(exc).__name__}).") from None
        if not _COMMIT.fullmatch(sha):
            raise RepoError(502, "GitHub가 커밋을 알려 주지 않았어요.")
        return sha

    def changed_files(self, full_name: str, base: str, head: str, *, token: str | None) -> Comparison:
        """두 커밋 사이에 바뀐 파일 경로(이름이 바뀐 파일은 옛 경로도), 「잘렸을 수 있음」 여부, GitHub 비교 상태(`status`). `api.github.com` 고정, 커밋은 40자리만 받는다."""
        if not valid_full_name(full_name) or not _COMMIT.fullmatch(base or "") or not _COMMIT.fullmatch(head or ""):
            raise RepoError(400, "저장소 이름이나 커밋이 올바르지 않아요.")
        data = self._json(f"{API_ROOT}/repos/{full_name}/compare/{base}...{head}?per_page={COMPARE_PER_PAGE}",
                          token, keep_status=frozenset({422}), oversize_status=413)
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            raise RepoError(502, "GitHub 응답 형식이 예상과 달라요.")
        paths: list[str] = []
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get("filename"), str):
                raise RepoError(502, "GitHub 응답 형식이 예상과 달라요.")
            paths.append(item["filename"])
            if isinstance(item.get("previous_filename"), str):
                paths.append(item["previous_filename"])
        status = data.get("status") if isinstance(data.get("status"), str) else ""
        return Comparison(paths, len(files) >= COMPARE_FILES_SAFE_LIMIT, status)

    def download(self, full_name: str, dest: Path, *, token: str | None, ref: str | None = None) -> None:
        if not valid_full_name(full_name) or (ref is not None and not _COMMIT.fullmatch(ref)):
            raise RepoError(400, "저장소 이름은 「계정/저장소」 형식이어야 해요.")
        req = self._request(f"{API_ROOT}/repos/{full_name}/tarball" + (f"/{ref}" if ref else ""), token, accept="application/vnd.github+json")
        total = 0
        try:
            with self._archive_opener.open(req, timeout=HTTP_TIMEOUT_S) as res, dest.open("wb") as out:  # noqa: S310 — 전환은 codeload만
                while chunk := res.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise RepoError(413, f"저장소 압축 파일이 너무 커요({MAX_ARCHIVE_BYTES // (1024 * 1024)}MB 넘음).")
                    out.write(chunk)
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc, signed_in=bool(token)) from None
        except (urllib.error.URLError, OSError) as exc:
            raise RepoError(502, f"저장소를 받지 못했어요({type(exc).__name__}).") from None


def extract_archive(archive: Path, dest: Path) -> int:
    """GitHub 압축 파일(tar.gz)을 `dest`에 푼다. 맨 앞 폴더(계정-저장소-커밋)는 벗긴다. 쓴 파일 수를 돌려준다.

    일반 파일·폴더만 쓴다(링크·장치 파일은 버림). 절대 경로·`..`·숨은 상위 이동은 버린다. 큰 파일·의존성 폴더는 건너뛴다.
    개수·전체 크기 상한을 넘으면 `RepoError(413)`."""
    dest = dest.resolve()
    written, total, scanned, members = 0, 0, 0, 0
    try:
        with tarfile.open(archive, mode="r:gz") as tf:
            for member in tf:
                members += 1
                scanned += max(0, member.size)
                if members > MAX_MEMBERS or scanned > MAX_SCAN_BYTES:   # 건너뛰는 항목·큰 파일도 풀어 읽어야 지나가므로 함께 센다
                    raise RepoError(413, "저장소가 너무 커서 분석하지 않았어요(압축을 푼 전체 크기·항목 수 상한).")
                parts = [p for p in member.name.replace("\\", "/").split("/") if p not in ("", ".")]
                if len(parts) < 2 or member.name.startswith("/") or ".." in parts:
                    continue                                              # 맨 앞 폴더 자체·경로 조작은 쓰지 않는다
                rel = parts[1:]
                if any(p in SKIP_DIRS for p in rel[:-1]) or (member.isdir() and rel[-1] in SKIP_DIRS):
                    continue
                target = dest.joinpath(*rel).resolve()
                if dest not in target.parents:
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isreg() or member.size > MAX_FILE_BYTES:
                    continue                                              # 링크·장치·큰 파일은 분석에 쓰지 않는다
                written += 1
                total += member.size
                if written > MAX_EXTRACT_FILES or total > MAX_EXTRACT_BYTES:
                    raise RepoError(413, "저장소가 너무 커서 분석하지 않았어요(파일 수·크기 상한).")
                src = tf.extractfile(member)
                if src is None:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
                if member.mode & 0o100:
                    target.chmod(0o755)                                   # 시작 스크립트를 실행할 수 있는지 볼 때 쓴다. 푼 파일을 실행하지는 않는다
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise RepoError(502, f"저장소 압축 파일을 풀지 못했어요({type(exc).__name__}).") from None
    return written


def repo_folder_name(full_name: str) -> str:
    """분석 폴더 이름 = 저장소 이름(프로젝트 이름이 된다)."""
    return posixpath.basename(full_name)
