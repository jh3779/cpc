"""배포한 저장소를 운영 변경 알림에 연결한다: 배포 뒤 감시 대상 등록, 「새 커밋 확인」 한 번.

- 저장소와 커밋은 **실행한 배포의 앱 정보**(`params.app`의 `source`·`commit`)에서만 읽는다. 앱 없이 서버만 만든 배포는 볼 커밋이 없다.
- GitHub 호출은 `web_github`, 바뀐 종류의 판정은 `repo_change`, 저장은 `ops_watch`가 한다. 이 모듈은 순서만 정한다.
- 분석기는 주입한다(#417 PoC 결과 형식을 돌려주는 함수). 정해지기 전에는 모의 결과 파일만 쓸 수 있고, 응답의 `analysis`로 드러낸다.
- 새 커밋을 분석하지 못했으면 「본 커밋」을 옮기지 않는다 — 옮기면 다음 확인이 그 변화를 놓친다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Mapping

from . import repo_change as rc
from .ops_watch import CLOSED, OpsWatchStore
from .web_github import RepoError, RepoSource

Analyzer = Callable[..., Mapping[str, Any]]        # (저장소, 커밋, token=...) → PoC 결과 형식
ENV_MOCK_ANALYSIS = "SERVER_GUARD_OPS_MOCK_ANALYSIS"
OFF, MOCK = "off", "mock"
UNREACHABLE = "unreachable"
_GITHUB = "https://github.com/"
_SHA = re.compile(r"[0-9a-f]{40}")
_log = logging.getLogger(__name__)


class ConnectError(Exception):
    """화면에 그대로 보여 줄 한국어 문장과 HTTP 상태."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _valid_result(result: Any) -> bool:
    return isinstance(result, Mapping) and result.get("run_status") in ("success", "partial_failure", "failure") \
        and isinstance(result.get("fields"), Mapping) and all(isinstance(v, Mapping) for v in result["fields"].values())


def mock_analyzer(path: Path) -> Analyzer:
    """모의 분석: `{"default": 결과, "<커밋 40자리>": 결과}` 파일. 저장소를 읽지 않는다. 파일이 틀리면 서버 시작 때 멈춘다."""
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{ENV_MOCK_ANALYSIS} 파일을 읽지 못했다({type(exc).__name__})") from None
    if not isinstance(table, dict) or not table or not all(
            (key == "default" or _SHA.fullmatch(key)) and _valid_result(value) for key, value in table.items()):
        raise ValueError(f"{ENV_MOCK_ANALYSIS} 파일의 형식이 올바르지 않다")

    def analyze(_repo: str, sha: str, *, token: str | None) -> Mapping[str, Any]:
        return table[sha] if sha in table else table["default"]
    return analyze


class OpsConnect:
    def __init__(self, analyzer: Analyzer | None = None, *, analysis: str = OFF):
        self.analyzer, self.analysis = analyzer, analysis
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> "OpsConnect":
        raw = os.environ.get(ENV_MOCK_ANALYSIS, "").strip()
        return cls(mock_analyzer(Path(raw)), analysis=MOCK) if raw else cls()

    @contextmanager
    def _one_at_a_time(self, plan_id: str) -> Iterator[None]:
        """같은 계획의 확인이 겹치면 늦게 끝난 옛 분석이 새 분석을 덮을 수 있다 — 하나씩만 받는다."""
        with self._lock:
            if plan_id in self._busy:
                raise ConnectError(409, "이미 확인하고 있어요. 잠시 뒤 다시 봐 주세요.")
            self._busy.add(plan_id)
        try:
            yield
        finally:
            with self._lock:
                self._busy.discard(plan_id)

    def _analyze(self, repo: str, sha: str, token: str | None) -> Mapping[str, Any]:
        assert self.analyzer is not None
        try:
            result = self.analyzer(repo, sha, token=token)
        except Exception as exc:                                    # 원문에 저장소 내용이 섞일 수 있어 종류만 알린다
            raise ConnectError(502, f"저장소를 분석하지 못했어요({type(exc).__name__}).") from None
        if not _valid_result(result):
            raise ConnectError(502, "분석 결과의 형식이 예상과 달라요.")
        return result

    def _register(self, store: OpsWatchStore, source: RepoSource, plan_id: str, user_id: str,
                  app: Mapping[str, Any] | None, token: str | None, backend: str | None = None) -> None:
        """감시 대상이 없으면 만든다. 기준은 **배포한 커밋**의 분석이다. 이미 있으면 GitHub도 분석기도 부르지 않는다."""
        if store.target(plan_id) is not None:
            return
        if app is None:
            raise ConnectError(404, "이 계획에 연결한 저장소가 없어요.")
        if self.analyzer is None:
            raise ConnectError(409, "저장소 분석이 아직 연결되지 않아 변경을 비교할 수 없어요.")
        repo = source.repo(app["source"].removeprefix(_GITHUB).removesuffix(".git"), token=token)
        result = self._analyze(repo.full_name, app["commit"], token)
        if result["run_status"] == "failure":                       # 기준이 비면 다음 확인에서 모든 항목이 「바뀜」으로 나온다
            raise ConnectError(502, "배포한 커밋을 분석하지 못해 비교 기준을 만들지 못했어요. 다시 확인해 주세요.")
        store.register(plan_id=plan_id, user_id=user_id, repo=repo.full_name, branch=repo.default_branch,
                       baseline_sha=app["commit"], result=result, public=not repo.private, backend=backend)

    def register_deployed(self, store: OpsWatchStore, source: RepoSource, plan_id: str, user_id: str,
                          app: Mapping[str, Any], token: str | None, backend: str | None = None) -> None:
        """배포 응답을 보낸 뒤 부른다. 실패해도 배포 결과는 그대로이고, 「새 커밋 확인」을 누르면 다시 등록한다."""
        if self.analyzer is None:
            return
        try:
            with self._one_at_a_time(plan_id):
                self._register(store, source, plan_id, user_id, app, token, backend)
        except Exception as exc:
            _log.warning("배포한 저장소를 운영 확인에 등록하지 못했다(%s)", type(exc).__name__)

    def check(self, store: OpsWatchStore, source: RepoSource, plan_id: str, user_id: str,
              app: Mapping[str, Any] | None, token: str | None, backend: str | None = None) -> dict[str, Any]:
        """지금 커밋을 한 번 확인하고, 코드가 바뀌었으면 분석해 알림까지 반영한다."""
        try:
            with self._one_at_a_time(plan_id):
                self._register(store, source, plan_id, user_id, app, token, backend)
                return self._check(store, source, plan_id, token)
        except RepoError as exc:
            raise ConnectError(exc.status, exc.message) from None

    def _check(self, store: OpsWatchStore, source: RepoSource, plan_id: str, token: str | None) -> dict[str, Any]:
        target = store.target(plan_id)
        assert target is not None
        if target["state"] == CLOSED:
            raise ConnectError(409, "되돌렸거나 서버가 사라진 배포라 저장소를 더 확인하지 않아요.")
        watch_id, full_name = target["watch_id"], target["repo"]
        try:
            repo = source.repo(full_name, token=token)
        except RepoError as exc:
            if exc.status != 404:                                   # 한도·연결 오류로는 「볼 수 없음」으로 바꾸지 않는다
                raise
            store.record_repo(watch_id, public=None)
            return {"kind": UNREACHABLE, "head_sha": None, "analyzed": False}
        if repo.private:
            store.hide(watch_id)
        out, ok = self._check_head(store, source, target, token)
        if ok:                                                      # 커밋 확인과 분석까지 성공한 뒤에만 다시 연다
            store.record_repo(watch_id, public=not repo.private, was=target["state"])
        return out

    def _check_head(self, store: OpsWatchStore, source: RepoSource, target: Mapping[str, Any],
                    token: str | None) -> tuple[dict[str, Any], bool]:
        """(응답에 담을 확인 결과, 확인이 끝까지 성공했는가). 분석기가 돌려준 실패·일부 실패는 알림으로 남기되 성공으로 세지 않는다."""
        watch_id, full_name = target["watch_id"], target["repo"]
        change = rc.check_head_change(source, _LastSeen(target["last_seen_sha"]), full_name, target["branch"], token=token)
        out = {"kind": change.kind, "head_sha": change.current, "analyzed": False}
        same = (change.kind in (rc.UNCHANGED, rc.DOCS_ONLY) and not target["retry"]
                and not self._left_the_analysed_commit(source, target, change.current, token))
        base, failed = self._baseline_again(target, token, required=same and not target["compared"])
        if same:
            if failed:                                              # 있던 비교는 그대로다 — 다시 열거나 본 커밋을 옮기지 않고 다음에 다시 한다
                store.record_head(watch_id)
                return out, False
            if base is not None:
                store.refill_baseline(watch_id, target["baseline_sha"], base)
            store.record_head(watch_id, seen=change.current)
            return {**out, "analyzed": base is not None}, True
        store.record_head(watch_id)
        if self.analyzer is None:                                   # 새 커밋이 있다는 것만 알린다. 분석하지 못했으니 저장소를 다시 열지 않는다
            return out, False
        if base is not None and change.current == target["baseline_sha"]:      # 방금 읽은 커밋이다 — 두 번 분석하지 않는다
            result = base
        else:
            result = self._analyze(full_name, change.current, token)
        # 채운 기준과 지금 분석을 한 번에 저장한다 — 기준만 먼저 저장하면 옛 분석과 비교한 알림이 그사이 봇에 나간다
        store.apply_analysis(watch_id, change.current, result, baseline=None if base is None else (target["baseline_sha"], base),
                             seen=not failed)                       # 배포한 커밋을 다시 읽지 못했으면 비교는 하되 본 커밋을 옮기지 않는다
        return {**out, "analyzed": True}, result["run_status"] == "success" and not failed

    def _left_the_analysed_commit(self, source: RepoSource, target: Mapping[str, Any], current: str, token: str | None) -> bool:
        """본 커밋을 옮기지 못한 분석이 저장돼 있는데 지금 코드가 그 분석의 것과 다른가(브랜치가 되돌아간 경우).

        본 커밋과만 비교하면 「변화 없음」이 되어, 지금은 없는 변경의 알림이 남거나 「확인」한 뒤 되돌아간 변화를 놓친다."""
        latest = target["latest_sha"]
        if latest is None or latest in (current, target["last_seen_sha"]):
            return False
        pinned = SimpleNamespace(head_commit=lambda *_, **__: current, changed_files=getattr(source, "changed_files", None))
        since = rc.check_head_change(pinned, _LastSeen(latest), target["repo"], target["branch"], token=token)
        return since.kind not in (rc.UNCHANGED, rc.DOCS_ONLY)

    def _baseline_again(self, target: Mapping[str, Any], token: str | None, *,
                        required: bool) -> tuple[Mapping[str, Any] | None, bool]:
        """배포한 커밋의 분석이 일부 실패로 남았으면 그 커밋을 다시 분석한다. (성공한 결과 또는 None, 해 봤지만 실패했는가). 저장하지 않는다.

        지금 커밋의 분석으로 반영하면 코드가 그대로인데 「바뀜」 알림이 나온다(배포 때 못 읽은 값을 이번에 읽은 것뿐이다) — 그래서 기준을 채운다.
        `required`는 이번 확인에서 이 분석 말고는 한 일이 없을 때다(코드가 그대로이고 비교한 분석도 없다): 실패를 「변화 없음」으로 답하지 않고 502를 낸다.
        아니면 실패해도 있던 기준으로 이어 가고 다음 확인에서 다시 한다."""
        if not target["refill"] or self.analyzer is None:
            return None, False
        try:
            result = self._analyze(target["repo"], target["baseline_sha"], token)
        except ConnectError:
            if required:
                raise
            return None, True
        if result["run_status"] == "success":
            return result, False
        if required:
            raise ConnectError(502, "배포한 커밋을 다시 분석했지만 일부를 읽지 못했어요. 잠시 뒤 다시 확인해 주세요.")
        return None, True

class _LastSeen:
    """`repo_change`에 넘기는 「이전 머리」 — 저장소 단위 표(`repo_heads`)가 아니라 이 감시 대상이 마지막으로 본 커밋이다."""

    def __init__(self, sha: str):
        self.sha = sha

    def get(self, _full_name: str, _branch: str) -> str:
        return self.sha
