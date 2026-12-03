"""앱 실행(R2, D-091 ③): 배포한 서버에서 **공개 GitHub 저장소의 앱을 받아 실행**하는 시작 스크립트를 만든다.

설계서의 서버(`instance`)에 `params.app = {"source", "workdir", "runtime", "entry", "port"?}`를 붙이면, 서버가 처음 켜질 때 이 스크립트가 돈다.
스크립트는 **정해진 틀 하나**이고 값만 바뀐다 — 값은 모두 아래 형식 검사를 통과해야 하고(설계서 변환기와 생성 게이트가 같은 함수로 검사한다),
스크립트에 넣을 때 다시 셸 인용을 거친다. 임의 명령·임의 주소·저장소 밖 경로는 받지 않는다.

- 받는 저장소: `https://github.com/<계정>/<저장소>`(공개 저장소만 — 서버는 자격 증명 없이 받는다. 비공개면 받지 못해 앱이 뜨지 않는다).
  **승인한 커밋 하나에 고정**한다(`commit`, 40자리): 설계를 준비할 때 기본 브랜치의 지금 커밋을 확정해 지문·승인 화면에 넣고, 서버는 그 커밋만 받아
  `HEAD`가 같은지 확인한다 — 승인 뒤 저장소가 바뀌어도 검토하지 않은 코드를 실행하지 않는다(#223 리뷰).
- **의존성도 승인한 커밋의 잠금 파일로만 설치한다**(`install`): Node는 `package-lock.json`(또는 `npm-shrinkwrap.json`)이 있어야 `npm ci`,
  Python은 해시가 붙은 `requirements.txt`가 있어야 `pip --require-hashes`. 의존성 파일이 없으면 설치하지 않는다(`none`). 의존성 파일은 있는데 잠금·해시가
  없으면 설치 시점의 다른 코드가 들어올 수 있으므로 앱 실행을 넣지 않는다 — 설계를 준비할 때 그 커밋의 파일로 판단한다(#223 리뷰).
- 앱과 설치 과정(`cpcapp` 사용자)은 **인스턴스 메타데이터(IMDS)에 닿지 못한다**: 방화벽(nftables, 사용자 기준)과 systemd(`IPAddressDeny`)로
  169.254.169.254·fd00:ec2::254를 막는다 — 앱이나 의존성이 침해돼도 서버 역할의 임시 자격을 가져갈 수 없다(#223 리뷰). SSM 에이전트(root)는 그대로 닿는다.
- 실행 방식: Node(`node <entry>`)·Python(`python <entry>`, `requirements.txt`가 있으면 가상환경에 설치)만. 패키지 설치는 저장소의 의존성 파일을 따른다.
- 서버의 보안 설계는 그대로다: 들어오는 연결 0개(SSM으로만 접속), 나가는 연결 443만. 앱 확인은 SSM 비대화형 세션으로 서버 안에서 `curl`을 한 번 실행한다.
- 서버에서 앱 코드가 실행된다 — 사용자 자신의 앱을 시험하려는 것이 목적이다. 서버의 권한은 SSM 접속 정책 하나뿐이다(IMDSv2 강제).
"""
from __future__ import annotations

import posixpath
import re
import shlex
from typing import Any

RUNTIMES = ("node", "python")
APP_FIELDS = frozenset({"source", "workdir", "runtime", "entry", "port", "commit", "install"})
INSTALL_MODES = {"node": ("npm-ci", "none"), "python": ("pip-hashes", "none")}
_COMMIT = re.compile(r"[0-9a-f]{40}")
IMDS_V4, IMDS_V6 = "169.254.169.254", "fd00:ec2::254"
_SOURCE = re.compile(r"https://github\.com/[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}?(?:\.git)?")
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_ENTRY = {"node": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.(?:js|mjs|cjs)"), "python": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.py")}
MAX_WORKDIR_DEPTH = 5
APP_DIR = "/opt/cpc-app"
SERVICE = "cpc-app"


def validate_app(app: Any) -> str | None:
    """형식이 맞으면 None, 아니면 거부 사유 코드(`bad_app_*`). 변환기·게이트·스크립트 생성이 모두 이 함수를 쓴다."""
    if not isinstance(app, dict) or not app:
        return "bad_app_shape"
    if set(app) - APP_FIELDS or not {"source", "runtime", "entry", "commit", "install"} <= set(app):
        return "bad_app_fields"
    source, runtime, entry, workdir = app.get("source"), app.get("runtime"), app.get("entry"), app.get("workdir", "")
    if not isinstance(source, str) or not _SOURCE.fullmatch(source) or source.rstrip("/").endswith("/.git"):
        return "bad_app_source"
    if runtime not in RUNTIMES:
        return "bad_app_runtime"
    if not isinstance(entry, str) or not _ENTRY[runtime].fullmatch(entry):
        return "bad_app_entry"
    if not isinstance(workdir, str):
        return "bad_app_workdir"
    if workdir:
        parts = workdir.split("/")
        if len(parts) > MAX_WORKDIR_DEPTH or not all(_SEGMENT.fullmatch(p) and p not in (".", "..") for p in parts):
            return "bad_app_workdir"
    port = app.get("port")
    if port is not None and (type(port) is not int or not 1024 <= port <= 65535):
        return "bad_app_port"
    if not isinstance(app.get("commit"), str) or not _COMMIT.fullmatch(app["commit"]):
        return "bad_app_commit"
    if app.get("install") not in INSTALL_MODES[runtime]:
        return "bad_app_install"
    return None


def build_app(profile: dict[str, Any], source: str, commit: str | None = None, install: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """분석 결과(진입점·런타임·포트)·저장소 주소·**확정한 커밋**으로 `app`을 만든다. (app, 오류 문장). 분석이 모르는 값은 지어내지 않는다."""
    runtime, entry_path = profile.get("runtime"), profile.get("entry")
    if runtime not in RUNTIMES:
        return None, "분석이 Node·Python 앱으로 알아보지 못해 앱 실행을 넣을 수 없어요."
    if not isinstance(entry_path, str) or entry_path in ("", "unknown"):
        return None, "분석이 앱의 시작 파일을 찾지 못해 앱 실행을 넣을 수 없어요."
    workdir, entry = posixpath.split(entry_path)
    app: dict[str, Any] = {"source": source.strip(), "workdir": workdir, "runtime": runtime, "entry": entry, "commit": commit, "install": install}
    port = profile.get("port")
    if type(port) is int and 1024 <= port <= 65535:
        app["port"] = port
    code = validate_app(app)
    if code:
        return None, {"bad_app_source": "공개 GitHub 저장소 주소(https://github.com/계정/저장소)만 받아요.",
                      "bad_app_entry": f"시작 파일({entry})을 이 방식({runtime})으로 실행할 수 없어요.",
                      "bad_app_commit": "저장소의 커밋을 확정하지 못했어요 — 공개 저장소인지 확인해 주세요.",
                      "bad_app_install": "의존성 설치 방식을 정하지 못했어요."}.get(code, f"앱 실행 정보가 올바르지 않아요({code}).")
    return app, ""


def render_user_data(app: dict[str, Any]) -> str:
    """서버가 처음 켜질 때 한 번 도는 스크립트(틀 하나). 검사를 통과하지 않은 값은 받지 않는다."""
    code = validate_app(app)
    if code:
        raise ValueError(code)
    q = shlex.quote
    src_dir = f"{APP_DIR}/src"
    work = posixpath.join(src_dir, app.get("workdir") or "")
    port_line = f"Environment=PORT={app['port']}\n" if app.get("port") else ""
    if app["runtime"] == "node":
        install = f"dnf install -y git nftables nodejs npm\n"
        deps = f"cd {q(work)}\n" + ("sudo -u cpcapp npm ci --omit=dev --no-audit --no-fund\n" if app["install"] == "npm-ci" else "")
        start = f"/usr/bin/node {q(app['entry'])}"
    else:
        install = "dnf install -y git nftables python3 python3-pip\n"
        deps = (f"sudo -u cpcapp python3 -m venv {APP_DIR}/venv\ncd {q(work)}\n"
                + (f"sudo -u cpcapp {APP_DIR}/venv/bin/pip install --no-input --require-hashes -r requirements.txt\n" if app["install"] == "pip-hashes" else ""))
        start = f"{APP_DIR}/venv/bin/python {q(app['entry'])}"
    return (
        "#!/bin/bash\n"
        "# CPC 앱 실행(R2) — 정해진 틀. 값은 CPC가 형식을 검사한 뒤 넣었다.\n"
        "set -euo pipefail\n"
        "exec >>/var/log/cpc-app-setup.log 2>&1\n"
        + install +
        "id cpcapp >/dev/null 2>&1 || useradd --system --create-home --shell /sbin/nologin cpcapp\n"
        "# cpcapp(앱·설치)은 인스턴스 메타데이터에 닿지 못한다 — 서버 역할의 임시 자격을 가져갈 수 없게(root의 SSM 에이전트는 그대로)\n"
        "nft add table inet cpc\n"
        "nft 'add chain inet cpc out { type filter hook output priority 0 ; policy accept ; }'\n"
        f"nft add rule inet cpc out meta skuid cpcapp ip daddr {IMDS_V4} reject\n"
        f"nft add rule inet cpc out meta skuid cpcapp ip6 daddr {IMDS_V6} reject\n"
        f"rm -rf {APP_DIR} && mkdir -p {APP_DIR} && chown cpcapp: {APP_DIR}\n"
        "# 승인한 커밋 하나만 받는다(기본 브랜치가 바뀌어도 그 커밋) — 받은 뒤 HEAD가 같은지 확인한다\n"
        f"sudo -u cpcapp git init -q {src_dir}\n"
        f"sudo -u cpcapp git -C {src_dir} remote add origin {q(app['source'])}\n"
        f"sudo -u cpcapp git -C {src_dir} fetch -q --depth 1 origin {app['commit']}\n"
        f"sudo -u cpcapp git -C {src_dir} checkout -q FETCH_HEAD\n"
        f"test \"$(sudo -u cpcapp git -C {src_dir} rev-parse HEAD)\" = {app['commit']}\n"
        + deps +
        f"cat > /etc/systemd/system/{SERVICE}.service <<'UNIT'\n"
        "[Unit]\nDescription=CPC app\nAfter=network-online.target\n\n"
        f"[Service]\nUser=cpcapp\nWorkingDirectory={work}\n{port_line}ExecStart={start}\nRestart=on-failure\n"
        f"IPAddressDeny={IMDS_V4} {IMDS_V6}\n\n"
        "[Install]\nWantedBy=multi-user.target\nUNIT\n"
        "systemctl daemon-reload\n"
        f"systemctl enable --now {SERVICE}\n"
    )


def check_command(app: dict[str, Any]) -> str:
    """앱 확인용 한 줄(서버 안에서 SSM 비대화형 세션으로 실행). 서비스 상태와, 포트를 알면 그 포트의 HTTP 응답 코드를 찍는다."""
    if validate_app(app):
        raise ValueError("bad_app")
    line = f"echo CPC-SERVICE=$(systemctl is-active {SERVICE} 2>/dev/null || true)"
    if app.get("port"):
        line += f"; echo CPC-HTTP=$(curl -s -o /dev/null -w '%{{http_code}}' --max-time 5 http://127.0.0.1:{int(app['port'])}/ || true)"
    return line


GITHUB_API = "https://api.github.com"


def resolve_commit(source: str, *, opener: Any = None, timeout: float = 15) -> str:
    """공개 GitHub 저장소 주소 → 기본 브랜치의 **지금 커밋**(40자리). 부르는 곳은 api.github.com 고정, 토큰 없이(공개 저장소만).
    못 읽으면 `ValueError`(한국어 문장) — 커밋을 모르면 앱 실행을 설계에 넣지 않는다."""
    import urllib.error
    import urllib.request
    if not isinstance(source, str) or not _SOURCE.fullmatch(source) or source.rstrip("/").endswith("/.git"):
        raise ValueError("공개 GitHub 저장소 주소(https://github.com/계정/저장소)만 받아요.")
    owner_repo = source[len("https://github.com/"):].removesuffix(".git")
    req = urllib.request.Request(f"{GITHUB_API}/repos/{owner_repo}/commits/HEAD",
                                 headers={"Accept": "application/vnd.github.sha", "User-Agent": "cpc-web", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with (opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout)) as res:  # noqa: S310 — 고정 주소
            sha = res.read(100).decode("ascii", "replace").strip()
    except urllib.error.HTTPError as exc:
        raise ValueError(f"저장소의 커밋을 확인하지 못했어요(HTTP {exc.code}) — 공개 저장소인지 확인해 주세요.") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"GitHub에 연결하지 못해 커밋을 확인하지 못했어요({type(exc).__name__}).") from None
    if not _COMMIT.fullmatch(sha):
        raise ValueError("GitHub가 커밋을 알려 주지 않았어요.")
    return sha


def _github_file(owner_repo: str, path: str, commit: str, *, opener: Any, timeout: float, limit: int) -> bytes | None:
    """그 커밋의 파일 내용(앞 `limit` 바이트). 없으면 None. 못 읽으면 `ValueError`."""
    import urllib.error
    import urllib.parse
    import urllib.request
    url = f"{GITHUB_API}/repos/{owner_repo}/contents/{urllib.parse.quote(path)}?ref={commit}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github.raw", "User-Agent": "cpc-web", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with (opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout)) as res:  # noqa: S310 — 고정 주소
            return res.read(limit)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise ValueError(f"저장소 파일을 확인하지 못했어요(HTTP {exc.code}).") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"GitHub에 연결하지 못해 저장소 파일을 확인하지 못했어요({type(exc).__name__}).") from None


def resolve_install(source: str, commit: str, workdir: str, runtime: str, *, opener: Any = None, timeout: float = 15) -> str:
    """승인할 커밋의 파일로 의존성 설치 방식을 정한다: Node는 잠금 파일이 있으면 `npm-ci`, Python은 해시가 붙은 requirements면 `pip-hashes`,
    의존성 파일이 없으면 `none`. 의존성 파일은 있는데 잠금·해시가 없으면 `ValueError`(설치 시점의 다른 코드가 들어올 수 있어 앱 실행을 넣지 않는다)."""
    if not isinstance(source, str) or not _SOURCE.fullmatch(source) or not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise ValueError("저장소 주소나 커밋이 올바르지 않아요.")
    if runtime not in INSTALL_MODES or not isinstance(workdir, str) or (workdir and not all(_SEGMENT.fullmatch(p) for p in workdir.split("/"))):
        raise ValueError("앱 위치나 실행 방식이 올바르지 않아요.")
    owner_repo = source[len("https://github.com/"):].removesuffix(".git")
    at = (lambda name: f"{workdir}/{name}" if workdir else name)
    get = (lambda name, limit=1: _github_file(owner_repo, at(name), commit, opener=opener, timeout=timeout, limit=limit))
    if runtime == "node":
        if get("package-lock.json") is not None or get("npm-shrinkwrap.json") is not None:
            return "npm-ci"
        if get("package.json") is not None:
            raise ValueError("package-lock.json이 없어 설치할 의존성을 고정할 수 없어요 — 잠금 파일을 커밋한 뒤 다시 준비해 주세요.")
        return "none"
    body = get("requirements.txt", MAX_REQUIREMENTS_BYTES + 1)
    if body is None:
        return "none"
    if len(body) > MAX_REQUIREMENTS_BYTES:
        raise ValueError("requirements.txt가 너무 커서 끝까지 확인하지 못했어요.")
    reqs = pinned_requirements(body.decode("utf-8", "strict"))
    return "pip-hashes" if reqs else "none"


MAX_REQUIREMENTS_BYTES = 1024 * 1024
_REQ_LINE = re.compile(r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[A-Za-z0-9,._ -]*\])?==(?P<ver>[A-Za-z0-9.!+_-]+)"
                       r"(?:\s*;[^-]*?)?(?P<hashes>(?:\s+--hash=sha256:[0-9a-f]{64})+)")
_UNLOCKED = "requirements.txt의 모든 의존성에 버전 고정(==)과 해시(--hash=sha256:)가 있어야 해요 — `pip-compile --generate-hashes`로 만든 파일을 커밋해 주세요"


def pinned_requirements(text: str) -> list[str]:
    """requirements.txt **전체**가 「버전 고정 + 해시」인지 본다(서버를 만들기 **전에**, #223 리뷰). 의존성 이름 목록을 돌려준다(없으면 빈 목록).
    줄 끝 `\\`로 이어진 줄은 합치고 `#` 뒤는 주석으로 버린다(주석 안의 해시는 세지 않는다). 다른 파일을 끌어오거나 받을 곳을 바꾸는
    옵션 줄(`-r`·`-c`·`-e`·`--index-url` 등)·잘린 줄·해시 없는 줄이 하나라도 있으면 `ValueError`."""
    if text.rstrip("\n").endswith("\\"):
        raise ValueError(f"requirements.txt가 이어지는 줄에서 끝나요(잘린 파일) — {_UNLOCKED}.")
    logical, buf, open_cont = [], "", False          # open_cont: 이어지는 줄이 열려 있다(아직 닫는 줄이 오지 않음)
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].split("\t#", 1)[0]
        if line.lstrip().startswith("#"):
            line = ""
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            open_cont = True
            continue
        open_cont = False
        buf += line
        if buf.strip():
            logical.append(" ".join(buf.split()))
        buf = ""
    if open_cont or buf.strip():                      # 마지막 줄이 이어지는 줄로 끝났다(내용이 역슬래시뿐이어도, 줄 끝 형식·뒤 공백과 상관없이) — 잘린 파일(#223 리뷰)
        raise ValueError(f"requirements.txt가 이어지는 줄에서 끝나요(잘린 파일) — {_UNLOCKED}.")
    names = []
    for req in logical:
        m = _REQ_LINE.fullmatch(req)
        if req.startswith("-") or m is None:
            raise ValueError(f"{_UNLOCKED}(확인하지 못한 줄: {req[:60]}).")
        names.append(m["name"].lower())
    return names
