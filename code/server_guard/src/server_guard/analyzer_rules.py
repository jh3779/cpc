"""①-A 규칙 분석기 — 프로젝트 폴더를 파일 이름·내용으로 분석해 ProjectProfile을 만든다.

LLM은 쓰지 않는다. 결정적 규칙만으로 판단하고, 모르면 unknown으로 남긴다(추측 금지).
S0(docs/01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md) 2·4·5절의 계약을 따른다.
"""
from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import stat
import tomllib
from collections import deque
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from .provision import slug

MAX_FILES = 200
MAX_FILE_BYTES = 20_000  # 20KB, S0 2절 규칙 ⑤
MAX_DIRS = 2000          # 방문하는 폴더 수 상한 — 파일이 하나도 없는 프로젝트에서는 파일 상한(200)이 작동하지 않는다(자동 리뷰 #72)
# 내용은 읽지 않고 존재만 기록(S0 2절 규칙 ⑥). 목록은 docs/01_canonical/보안.md의 "올리지 않는 것" + id_rsa(#43 리뷰).
_SECRET_FILE_PATTERNS = (".env*", "*.pem", "id_rsa", "credentials*.json", "*accesskeys*.csv")
IGNORED_DIR_NAMES = {".git", "node_modules", "venv", ".venv", "__pycache__"}
_PACKAGE_NAME_BOUNDARY = re.compile(r"[\s=<>!~\[;]")

_PY_DEP_FILES = ("requirements.txt", "pyproject.toml", "pipfile")
_NODE_RUNTIME_SECTIONS = ("dependencies",)                     # package.json의 실행 의존성
_NODE_ALL_SECTIONS = ("dependencies", "devDependencies")      # 프레임워크·빌드 도구(vite) 판정은 개발 의존성도 본다
_NODE_DEP_FILES = ("package.json",)
_JAVA_DEP_FILES = ("build.gradle", "build.gradle.kts", "pom.xml")
_ENTRY_FILES = {"python": ("app.py", "main.py", "manage.py", "wsgi.py"), "node": ("server.js", "index.js", "app.js")}
_FUNCTION_FILES = ("lambda_function.py", "handler.py", "serverless.yml", "serverless.yaml")
_STATIC_EXT = (".html", ".css")
_STATIC_FRONTEND_ENTRY = "index.html"
_STATIC_FRONTEND_BUILD_TOOL = "vite"                             # 「Vite류」 정적 프론트의 적극적 근거(D-090)

# D-090(결정-기록.md): python·node 웹앱/함수에 더해 Java/Spring Boot와 Vite류 정적 프론트도 범위에 넣는다(결정 3 보탬). 그래도 이 범위를 넘는 신호는 unknown으로 둔다(추측 금지).
# 런타임별 의존성 파일. `_dependency_index`가 실행 대상에 적용할 파일을 고를 때 쓴다.
_RUNTIME_DEP_FILES = {"python": _PY_DEP_FILES, "node": _NODE_DEP_FILES, "java": _JAVA_DEP_FILES}
_ALL_DEP_FILES = _PY_DEP_FILES + _NODE_DEP_FILES + _JAVA_DEP_FILES
_FRAMEWORK_MARKERS = {"flask": "flask", "django": "django", "fastapi": "fastapi", "express": "express"}
_SPRING_BOOT_MAIN_ANNOTATION = re.compile(r"@SpringBootApplication\b")
_SPRING_WEB_MARKER = "spring-boot-starter-web"
# 웹 앱 판정에 요구하는 「서버를 띄우는 코드」 근거(D-132). 진입 파일 이름과 의존성 파일만으로는 웹 앱으로 보지 않는다 —
# 데스크톱 앱(`main.py`)·React Native(`index.js`)·Firebase 함수·람다 처리기가 같은 이름을 쓴다.
_PY_WEB_MODULES = frozenset({"flask", "fastapi", "django", "starlette", "bottle", "tornado", "sanic", "falcon", "quart", "litestar", "streamlit", "gradio", "dash"})
_PY_WEB_SUBMODULES = frozenset({"aiohttp.web"})
_SPRING_WEB_SERVER_COORDS = frozenset({("org.springframework.boot", "spring-boot-starter-web"), ("org.springframework.boot", "spring-boot-starter-webflux")})   # `aiohttp`는 HTTP 클라이언트로 더 흔히 쓰여 서버 모듈(`aiohttp.web`)만 근거로 본다
# 정적 판정(D-090)을 막는 신호 — 이 중 하나라도 있으면 서버가 섞였을 수 있다. 다른 런타임은 매니페스트 파일 이름(소문자), Node 서버는 의존성 이름.
_OTHER_RUNTIME_MANIFESTS = _PY_DEP_FILES + _JAVA_DEP_FILES + ("go.mod", "gemfile", "composer.json", "cargo.toml")
_NODE_SERVER_DEPS = ("express", "fastify", "koa", "hono", "@nestjs/core", "@hapi/hapi")
_XML_COMMENT = re.compile(r"<!--.*?-->", re.S)                    # pom.xml
_C_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)                 # build.gradle(.kts)
# D-095(결정-기록.md): Java 쪽 DB 엔진 인식 — D-090(옛 D-088)이 범위 밖으로 남겼던 부분을 범위 안으로 바꾼다.
# 마커는 (그룹, 아티팩트) 좌표이고 **실행 범위 의존성 선언의 좌표와 정확히 같을 때만** 근거로 쓴다(#237 소유자 쪽 리뷰): 줄에 글자가 들어 있기만 하면
# 시험 전용 의존성(`testImplementation 'org.testcontainers:postgresql'`)·버전 속성(`postgresqlVersion`)·버전 관리 블록이 실제 DB처럼 잡힌다.
# `_DB_ENGINE_MARKERS`(python·node, ①-B 검증기가 공유)는 건드리지 않는다.
_JAVA_DB_ENGINE_MARKERS: dict[str, tuple[tuple[str, str], ...]] = {
    "postgres": (("org.postgresql", "postgresql"),),
    "mysql": (("com.mysql", "mysql-connector-j"), ("mysql", "mysql-connector-java")),
}
# NoSQL은 엔진을 구분하지 않는다(python·node의 `_NOSQL_MARKERS`와 같은 원칙) — Spring Data 스타터와 순수 드라이버 둘 다 둔다.
_JAVA_NOSQL_MARKERS: tuple[tuple[str, str], ...] = (
    ("org.springframework.boot", "spring-boot-starter-data-mongodb"), ("org.mongodb", "mongodb-driver-sync"), ("org.mongodb", "mongodb-driver-core"),
    ("org.springframework.boot", "spring-boot-starter-data-redis"), ("redis.clients", "jedis"), ("io.lettuce", "lettuce-core"),
)
# 실행에 쓰이는 Gradle 구성만 본다 — 시험(`test*`)·컴파일 전용(`compileOnly`)·주석 처리기·빌드 스크립트(`classpath`)는 실행 근거가 아니다. `compile`·`runtime`은 옛 이름.
_GRADLE_RUNTIME_CONFIGS = frozenset({"implementation", "api", "runtimeOnly", "compile", "runtime"})
_GRADLE_DEPENDENCY = re.compile(r"""^\s*(?P<conf>[A-Za-z]+)[\s(]*["'](?P<coord>[^"'\s]+)["']""")    # `[\s(]*` 하나로 — 긴 공백 줄에서 되짚기가 줄 길이의 제곱이 되지 않게
# Maven은 `<dependencyManagement>`(버전 관리만)·`<build>`(플러그인이 쓰는 의존성)·`<profiles>`(조건부)·`<reporting>` 밖의 `<dependency>`이고
# 범위가 없거나 `compile`·`runtime`일 때만 본다.
_MAVEN_NON_PROJECT_BLOCKS = re.compile(r"<(dependencyManagement|build|profiles|reporting)\b[^>]*>.*?</\1\s*>", re.S)
_MAVEN_DEPENDENCY = re.compile(r"<dependency\b[^>]*>(?P<body>.*?)</dependency\s*>", re.S)
_MAVEN_RUNTIME_SCOPES = frozenset({"compile", "runtime"})
# 결정 4(S0 0절): DB는 postgres·mysql만 엔진으로 인식한다.
_DB_ENGINE_MARKERS = {
    "postgres": ("psycopg2-binary", "psycopg2", "psycopg", "asyncpg"),
    "mysql": ("pymysql", "mysqlclient", "mysql-connector-python", "mysql2", "mysql"),
}
_NOSQL_MARKERS = ("pymongo", "redis", "mongoose")
# Node 전용 DB 드라이버(package.json에서만 본다). **위 `_DB_ENGINE_MARKERS`는 ①-B 검증기(analyzer.py)가 공유하므로 건드리지 않는다** — requirements.txt의 `pg`를 Postgres로 추측하지 않기 위해서이기도 하다.
_NODE_ONLY_DB_MARKERS = {"postgres": ("pg", "pg-promise")}
# Node 람다: 웹 신호가 없을 때 이 파일 이름들에서 핸들러 내보내기를 본다. 줄 맨 앞(공백만 허용)에서 시작해야 하므로 주석·문자열 속 문구는 맞지 않는다. `handlerFoo` 같은 이름은 `\b`로 거른다.
_NODE_FUNCTION_FILES = ("index.js", "index.mjs", "handler.js", "handler.mjs")
_NODE_HANDLER_EXPORT = re.compile(r"^[ \t]*(?:exports\.handler|module\.exports\.handler|export[ \t]+(?:const|async[ \t]+function|function)[ \t]+handler)\b[^\n]*", re.MULTILINE)
_YAML_KEY = re.compile(r"^(?P<indent> *)(?P<key>[A-Za-z0-9_.\-]+):(?P<rest>.*)$")           # `키: 값` 줄(들여쓰기는 공백만 — YAML은 탭을 허용하지 않는다)
# Node 웹 신호: 웹 진입 코드. 웹 프레임워크 의존성(express)은 `_detect_kind_and_runtime`에서 따로 본다.
_NODE_WEB_ENTRY_CODE = re.compile(r"\.listen\(|createServer\(")
_YAML_BLOCK_SCALAR = re.compile(r"^(?:[&!]\S*\s+)*[|>][+-]?[0-9]?[+-]?$")                         # 블록 문자열 표시: `|`·`>`·`|-`·`>-`·`|+`·`>2` … 앞에 앵커(`&이름`)·태그(`!!str`)가 붙어도 같다


@dataclass(frozen=True)
class Evidence:
    field: str
    path: str
    value: str
    source: str = "rule"


@dataclass
class Needs:
    db: str = "unknown"
    db_engine: str = "unknown"
    storage: str = "unknown"


@dataclass
class ProjectProfile:
    project: str
    kind: str = "unknown"
    runtime: str = "unknown"
    framework: str = "unknown"
    entry: str = "unknown"
    port: int | str = "unknown"
    needs: Needs = field(default_factory=Needs)
    evidence: list[Evidence] = field(default_factory=list)


def analyze_rules(project_dir: str | Path, *, read_pep621: bool = False, skip_dirs: Collection[str] = ()) -> ProjectProfile:
    """project_dir을 분석해 ProjectProfile을 돌려준다.

    `read_pep621`: pyproject.toml의 `[project].dependencies`도 프레임워크·DB의 근거로 읽는다(웹 API가 켠다). 기본은 끔 —
    ①-A 평가의 기준선과, 규칙이 비운 값을 ①-B가 채우는 구도를 바꾸지 않는다.

    `skip_dirs`: 늘 건너뛰는 폴더(`IGNORED_DIR_NAMES`)에 **더해서** 건너뛸 폴더 이름. 기본은 비어 있어 서비스의 판정은 그대로다.
    #417 PoC의 0안이 `poc_fields.SKIPPED_DIRS`를 넘겨 다른 방식과 같은 폴더를 읽는 데 쓴다(#487). 건너뛴 폴더의 진입 파일은 찾지 못한다.

    프로젝트 파일 속 문장(README·주석 등)은 데이터로만 읽는다(명령으로 실행하지 않음, S0 2절 규칙 ④).
    """
    root = Path(project_dir)
    profile = ProjectProfile(project=slug(root.name))
    paths = _list_files(root, skip_dirs)
    by_name = _index_by_basename(root, paths)
    _record_secret_files(root, by_name, profile)

    _detect_kind_and_runtime(root, by_name, profile, paths)
    if profile.kind in ("web_app", "function"):
        service = _dependency_index(by_name, paths, root / profile.entry, profile.runtime)
        _detect_framework(root, service, profile, read_pep621)
        _detect_port(root, by_name, profile)
        if profile.kind == "function":
            profile.needs.db = "none"
        _detect_db(root, service, profile, read_pep621)
    return profile


def _list_files(root: Path, skip_dirs: Collection[str] = ()) -> list[Path]:
    """상한(파일 200개·폴더 2000개)까지, 얕은 경로부터 넓이 우선으로 모은다(S0 2절 규칙 ⑤).

    `.git`·`node_modules` 같은 폴더는 순회에서 건너뛰고, 상한에 닿으면 바로 멈춘다.
    **링크(심볼릭 링크·정션)로 된 폴더는 따라가지 않는다** — 순환 링크로 끝나지 않거나 분석 루트 밖을 읽는 것을 막는다(DEC-011, 자동 리뷰 #72).
    이미 방문한 실제 경로도 다시 넣지 않는다.
    """
    if not root.is_dir():
        return []
    files: list[Path] = []
    queue: deque[Path] = deque([root])
    visited: set[Path] = set()
    dirs_seen = 0
    while queue and len(files) < MAX_FILES and dirs_seen < MAX_DIRS:
        current = queue.popleft()
        dirs_seen += 1
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir():
                    if entry.is_symlink() or entry.name in IGNORED_DIR_NAMES or entry.name in skip_dirs:
                        continue                                   # 링크로 된 폴더는 따라가지 않는다
                    real = entry.resolve()
                    if real in visited:
                        continue
                    visited.add(real)
                    queue.append(entry)
                elif entry.is_file():
                    files.append(entry)                            # 링크된 파일은 읽을 때 루트 밖이면 거부한다(`_read_text`)
                    if len(files) >= MAX_FILES:
                        break
            except OSError:
                continue
    return files[:MAX_FILES]


def _index_by_basename(root: Path, paths: list[Path]) -> dict[str, Path]:
    """같은 이름이 여러 번 나오면 가장 얕은(넓이 우선으로 먼저 나온) 경로를 쓴다."""
    index: dict[str, Path] = {}
    for p in paths:
        name = p.name.lower()
        index.setdefault(name, p)
    return index


def _dependency_index(by_name: dict[str, Path], paths: list[Path], entry: Path, runtime: str) -> dict[str, Path]:
    """`by_name`에서 의존성 파일만 `entry`에 적용되는 것으로 바꾼 색인. 다른 서비스 폴더의 의존성을 섞지 않는다.

    적용되는 것은 `entry`를 담은 폴더와 그 상위 폴더의 파일이고, `runtime`을 알면 그 런타임의 파일뿐이다.
    같은 이름이 그 안에 여럿이면 `_index_by_basename`과 같이 가장 얕은 것을 쓴다(`paths`는 얕은 것부터다)."""
    wanted = _RUNTIME_DEP_FILES.get(runtime, _ALL_DEP_FILES)
    index = {name: path for name, path in by_name.items() if name not in _ALL_DEP_FILES}
    for path in paths:
        name = path.name.lower()
        if name in wanted and path.parent in entry.parents:
            index.setdefault(name, path)
    return index


def is_secret_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in _SECRET_FILE_PATTERNS)


def _record_secret_files(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    """키 파일은 내용을 읽지 않지만, 존재한다는 사실은 근거로 남긴다(S0 2절 규칙 ⑥)."""
    for name, path in by_name.items():
        if is_secret_file(name):
            profile.evidence.append(Evidence("secret_file", _rel(root, path), "존재함"))


def _rel(root: Path, path: Path) -> str:
    return str(path.relative_to(root)).replace("\\", "/")


def _read_text(path: Path, root: Path) -> str:
    """20KB까지만 읽는다(글자 단위 — 기존 동작 그대로). 키 파일·루트 밖 경로는 `_open_checked`가 막는다."""
    try:
        fd = _open_checked(path, root)
        if fd is None:
            return ""
        with os.fdopen(fd, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(MAX_FILE_BYTES)
    except OSError:
        return ""


def _read_text_whole(path: Path, root: Path) -> str | None:
    """파일이 상한(`MAX_FILE_BYTES` **바이트**) 안이면 전체를, 넘으면(잘림) None을 돌려준다.

    바이트로 센다: 글자 수로 세면 한글처럼 여러 바이트인 글자가 많은 파일이 20KB를 넘어도 통과한다(자동 리뷰 #405 `85e23f9e`).
    잘린 앞부분만으로 판정하면 안 되는 검사(D-132 ① Python)용. 읽지 못하면 빈 문자열(근거 없음)."""
    try:
        fd = _open_checked(path, root)
        if fd is None:
            return ""
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except OSError:
        return ""
    if len(data) > MAX_FILE_BYTES:
        return None
    return data.decode("utf-8", errors="ignore")


def _open_checked(path: Path, root: Path) -> int | None:
    """검사를 통과한 일반 파일의 파일 기술자를 연다. 키 파일(.env 등)은 열지 않는다(S0 2절 규칙 ⑥).

    심볼릭 링크 등으로 분석 루트 밖을 가리키는 경로는 읽지 않는다(외부 입력 경계, DEC-011). `OSError`는 부르는 쪽이 처리한다.
    """
    if is_secret_file(path.name.lower()):
        return None
    real = path.resolve()
    if not real.is_relative_to(root.resolve()):
        return None
    if is_secret_file(real.name.lower()):                       # 링크의 대상이 키 파일이면 이름이 달라도 열지 않는다(D-070 보안-4)
        return None
    # 검사한 확정 경로 `real`을 연다(원래 링크 `path`를 다시 열면 검사와 열기 사이에 링크를 바꿔 우회할 수 있다, 자동 리뷰 #191).
    return _open_verified_regular_file(real)


def is_link_or_reparse_point(info: os.stat_result) -> bool:
    """심볼릭 링크와 Windows 재분석 지점(정션 포함)을 링크로 본다(`analyzer_llm`과 같은 판정을 공유한다)."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _open_verified_regular_file(path: Path) -> int | None:
    """`path`가 링크가 아닌 일반 파일이고, 연 핸들이 **열기 전에 본 바로 그 파일**일 때만 파일 기술자를 돌려준다. 아니면 None(읽지 않음).

    불변 조건: `O_NOFOLLOW` 유무와 관계없이, 검사 뒤 링크로 바뀐 경로의 대상 내용은 읽지 않는다(자동 리뷰 #191 2차).
    `O_NOFOLLOW`가 없는 플랫폼(Windows 등)에서는 `os.open`이 링크를 따라가므로, 열기 전 `lstat`(st_dev·st_ino)과 연 핸들의 `fstat`을
    대조해 다르면 닫고 읽지 않는다. st_ino가 0이라 같은 파일인지 확인할 수 없으면 역시 읽지 않는다(실패-폐쇄).
    `analyzer_llm.read_safe_bytes`와 같은 구조다(그쪽은 링크 자체를 거부하는 다른 정책이라 함수를 그대로 쓰지 않는다).
    중간 폴더를 악의적으로 동시에 바꾸는 경우까지 모두 막는 것은 아니다(같은 한계).
    """
    before = os.lstat(path)
    if is_link_or_reparse_point(before) or not stat.S_ISREG(before.st_mode) or before.st_ino == 0:
        return None
    # `O_NOFOLLOW`는 있으면 한 겹 더 막는다(없어도 아래 대조가 막는다). `O_NONBLOCK`은 FIFO를 열다 멈추지 않게 한다.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if stat.S_ISREG(opened.st_mode) and opened.st_ino != 0 and (opened.st_dev, opened.st_ino) == (before.st_dev, before.st_ino):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _find_first(by_name: dict[str, Path], names: tuple[str, ...]) -> Path | None:
    for name in names:
        if name in by_name:
            return by_name[name]
    return None


def _detect_kind_and_runtime(root: Path, by_name: dict[str, Path], profile: ProjectProfile, paths: list[Path]) -> None:
    def dep_for(entry: Path | None, runtime: str) -> Path | None:
        """진입 파일이 있으면 그 파일에 적용되는 의존성 파일, 없으면 트리에서 처음 나온 것."""
        index = by_name if entry is None else _dependency_index(by_name, paths, entry, runtime)
        return _find_first(index, _RUNTIME_DEP_FILES[runtime])

    fn_file = _find_first(by_name, _FUNCTION_FILES)
    py_entry = _find_first(by_name, _ENTRY_FILES["python"])
    node_entry = _find_first(by_name, _ENTRY_FILES["node"])
    py_dep, node_dep = dep_for(py_entry, "python"), dep_for(node_entry, "node")
    # 애너테이션이 둘 이상이면 모호해서 None(추측 금지)
    java_entry = _find_spring_boot_main_file(root, by_name) if _find_first(by_name, _JAVA_DEP_FILES) else None
    java_dep = dep_for(java_entry, "java")
    web_entry = (
        py_entry if (py_dep and py_entry)
        else node_entry if (node_dep and node_entry)
        else java_entry if (java_dep and java_entry)
        else None
    )
    node_fn = _find_node_handler_file(root, by_name)
    if node_fn is not None and (web_entry is None or web_entry == node_entry):
        if _has_node_web_signal(root, node_dep, node_entry, node_fn[0]):
            return              # 핸들러 내보내기와 웹 신호가 **함께** 있으면 함수인지 웹 서버인지 모른다 → unknown. 핸들러 파일 이름(`index.js`·`handler.mjs` …)과 상관없이 같다(자동 리뷰 #135 2차·3차)
        web_entry = None        # `package.json`+`index.js`만으로 웹 앱을 확정하지 않는다: 웹 신호 없이 핸들러를 내보내면 아래에서 Node 람다로 본다(자동 리뷰 #135)

    if fn_file and web_entry:
        return  # 웹앱·함수 신호가 함께 있으면 모호 → kind=unknown 유지(추측 금지)

    if fn_file:
        profile.kind, profile.entry = "function", _rel(root, fn_file)
        profile.runtime = "python" if fn_file.suffix == ".py" else "unknown"
        if fn_file.name.lower() in ("serverless.yml", "serverless.yaml"):
            runtime, line = _serverless_runtime(_read_text(fn_file, root))
            profile.runtime = runtime
            if runtime != "unknown":
                profile.evidence.append(Evidence("runtime", _rel(root, fn_file), line))
        value = fn_file.name
        if fn_file.suffix == ".py":
            match = re.search(r"def\s+(lambda_handler|handler)\b[^\n]*", _read_text(fn_file, root))
            if match:
                value = match.group(0).strip()
        profile.evidence.append(Evidence("kind", _rel(root, fn_file), value))
        return

    if web_entry:
        runtime = "python" if (py_dep and py_entry) else "node" if (node_dep and node_entry) else "java"
        if not _has_server_evidence(root, runtime, web_entry, java_dep):
            return  # 진입 파일 이름만으로는 웹 앱이 아니다(D-132): 서버를 띄우는 근거가 없으면 unknown — 다른 종류(함수·정적)로 바꾸지 않고 사용자에게 묻는다
        profile.kind, profile.entry = "web_app", _rel(root, web_entry)
        profile.runtime = runtime
        profile.evidence.append(Evidence("kind", _rel(root, web_entry), web_entry.name))
        return

    if node_fn is not None:                                         # 함수 파일도 웹 진입점도 없을 때만 Node 람다를 본다(웹 신호가 있으면 위에서 이미 끝났다)
        path, line = node_fn
        profile.kind, profile.runtime, profile.entry = "function", "node", _rel(root, path)
        profile.evidence.append(Evidence("kind", _rel(root, path), line))
        return

    index_html = _static_frontend_entry(root, node_dep, by_name, paths) if node_dep else None
    if index_html is not None:                                      # Vite류 정적 프론트(D-090) — Node 서버 진입점은 없음
        profile.kind, profile.runtime, profile.entry = "static_site", "node", _rel(root, index_html)
        profile.evidence.append(Evidence("kind", _rel(root, index_html), _STATIC_FRONTEND_ENTRY))
        return

    names = set(by_name)
    if names and all(n.endswith(_STATIC_EXT) or n == "favicon.ico" for n in names):
        profile.kind = "static_site"


def _has_server_evidence(root: Path, runtime: str, entry: Path, java_dep: Path | None) -> bool:
    """웹 앱 후보(의존성 파일 + 진입 파일)에 「서버를 띄우는 코드」 근거가 있는가(D-132). 이 검사는 웹 앱 판정을 **좁히기만** 한다 —
    근거가 없으면 결과는 unknown이고, 함수·정적 사이트 같은 다른 판정으로 넘어가지 않는다(그 판정들의 전제인 「웹 진입 파일이 없다」가 성립하지 않으므로)."""
    if runtime == "python":
        return _python_server_import(root, entry)
    if runtime == "node":
        return _node_server_call(root, entry)
    return java_dep is not None and _java_web_dependency(root, java_dep)


def _python_server_import(root: Path, entry: Path) -> bool:
    """Python 진입 파일이 웹 서버 프레임워크를 **가져오는가**(D-132). 문법 트리로 `import`·`from … import`만 보므로 주석·문자열·변수 이름 속 문구는 근거가 아니다.
    상대 가져오기(`from .app import app`)는 이 파일만으로 무엇인지 모르므로 근거로 보지 않는다. 파일이 상한(20KB)에서 잘렸거나 문법 오류면 근거 없음."""
    source = _read_text_whole(entry, root)
    if source is None:                                                    # 상한을 넘어 잘렸다: 읽힌 앞부분이 문법상 완전해도 근거로 보지 않는다
        return False
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in modules:
            if name.split(".", 1)[0] in _PY_WEB_MODULES or any(name == m or name.startswith(m + ".") for m in _PY_WEB_SUBMODULES):
                return True
    return False


def _node_server_call(root: Path, entry: Path) -> bool:
    """Node 진입 파일에 `.listen(`·`createServer(` 호출이 있는가(주석·문자열 속 문구 제외, D-132). 의존성에 `express`가 있다는 것만으로는 보지 않는다."""
    return _NODE_WEB_ENTRY_CODE.search(_mask_js_noncode(_read_text(entry, root))) is not None


def _java_web_dependency(root: Path, dep_file: Path) -> bool:
    """Spring Boot 앱이 웹 서버 의존성(`spring-boot-starter-web`·`-webflux`)을 **실행 범위**로 선언했는가(D-132). DB 드라이버와 같은 파서를 써서
    주석·시험 전용(`testImplementation`, Maven `test` 범위)·버전 관리 블록·플러그인 의존성은 근거로 보지 않는다. 없으면 배치·명령줄 앱일 수 있다."""
    deps = _java_runtime_dependencies(_read_text(dep_file, root), xml=dep_file.name.lower() == "pom.xml")
    return any((group, artifact) in _SPRING_WEB_SERVER_COORDS for group, artifact, _ in deps)


def _static_frontend_entry(root: Path, node_dep: Path, by_name: dict[str, Path], paths: list[Path]) -> Path | None:
    """**분석 루트 자체가 순수 Vite 프로젝트**일 때 그 `index.html`을 돌려준다(D-090). `static_site` 판정은 ①-B 보완 제안을 모두 막으므로
    (analyzer.py `static_site_rule_protected`) 근거가 하나라도 빠지면 None(→ unknown)으로 남긴다:
    루트에 `package.json`과 `index.html`이 함께 있고, 그 `package.json`이 트리에서 유일하며 `vite`를 의존성으로 두고 Node 서버 프레임워크는 없으며,
    다른 런타임의 매니페스트도 없다. 하위 폴더 프론트는 모노레포(백엔드가 다른 언어)일 수 있어 보지 않는다.
    `paths`는 상한까지만 모은 목록이라, 상한에 닿았으면 목록 밖에 서버가 있을 수 있어 「없다」를 확정하지 않는다
    (폴더 상한으로 잘린 경우는 파일이 거의 없는 폴더가 2000개 넘는 트리라 따지지 않는다)."""
    index_html = by_name.get(_STATIC_FRONTEND_ENTRY)
    if index_html is None or node_dep.parent != root or index_html.parent != root:
        return None
    if len(paths) >= MAX_FILES:
        return None
    if _find_first(by_name, _OTHER_RUNTIME_MANIFESTS) is not None:
        return None
    if sum(1 for p in paths if p.name.lower() in _NODE_DEP_FILES) != 1:
        return None
    manifest = _read_text(node_dep, root)
    if _find_line(manifest, _STATIC_FRONTEND_BUILD_TOOL) is None:
        return None
    if any(_find_line(manifest, dep) is not None for dep in _NODE_SERVER_DEPS):
        return None
    return index_html


def _has_node_web_signal(root: Path, dep_file: Path | None, entry: Path | None, handler: Path | None = None) -> bool:
    """Node 프로젝트에 웹 신호가 있는가: 웹 프레임워크 의존성(`express`) 또는 **진입 파일·핸들러 파일**의 `.listen(`·`createServer(`(주석·문자열 속 문구는 제외)."""
    if dep_file is not None and _find_line(_read_text(dep_file, root), "express") is not None:
        return True
    return any(f is not None and _NODE_WEB_ENTRY_CODE.search(_mask_js_noncode(_read_text(f, root))) is not None for f in (entry, handler))


def _mask_js_noncode(text: str) -> str:
    """JavaScript 주석(`//`·`/* */`)과 문자열(`'`·`"`·템플릿 `` ` ``)의 **내용을 공백으로 바꾼 같은 길이의 글**을 돌려준다(줄바꿈은 남긴다).
    그 안의 `exports.handler` 같은 문구를 실제 코드로 읽지 않기 위해서다. 정규식 리터럴·템플릿 안의 `${}`는 다루지 않는다 — 헷갈리면 코드를 가려 핸들러를 놓치는 쪽(unknown)으로 기운다."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and text[i:i + 2] == "//":
            j = text.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif c == "/" and text[i:i + 2] == "/*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    out[k] = " "
            i = j
        elif c in "'\"`":
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == c or (c != "`" and text[j] == "\n"):      # 작은·큰따옴표 문자열은 줄이 바뀌면 끝난 것으로 본다(이어 쓰기 `\\` 줄 제외)
                    break
                j += 1
            end = min(j + 1, n)
            for k in range(i, end):
                if text[k] != "\n":
                    out[k] = " "
            i = end
        else:
            i += 1
    return "".join(out)


def _find_node_handler_file(root: Path, by_name: dict[str, Path]) -> tuple[Path, str] | None:
    """`index.js`·`index.mjs`·`handler.js`·`handler.mjs` 중 핸들러를 내보내는 첫 파일과 그 줄(원문). 주석·문자열 속 문구는 맞지 않는다. 없으면 None(추측하지 않는다)."""
    for name in _NODE_FUNCTION_FILES:
        path = by_name.get(name)
        if path is None:
            continue
        source = _read_text(path, root)
        match = _NODE_HANDLER_EXPORT.search(_mask_js_noncode(source))
        if match:
            return path, source[match.start():match.end()].strip()
    return None


def _find_spring_boot_main_file(root: Path, by_name: dict[str, Path]) -> Path | None:
    """`@SpringBootApplication` 애너테이션이 있는 `.java` 파일 하나를 찾는다(D-090). 주석·문자열 속 문구는 제외(`_mask_js_noncode`는 C 계열 주석·문자열에 공통으로 맞는다).
    0개면 신호 없음, 2개 이상이면 모호해서 unknown(추측 금지)."""
    matches = [p for p in by_name.values() if p.suffix == ".java" and _SPRING_BOOT_MAIN_ANNOTATION.search(_mask_js_noncode(_read_text(p, root)))]
    return matches[0] if len(matches) == 1 else None


def _serverless_runtime(text: str) -> tuple[str, str]:
    """`serverless.yml`의 **`provider.runtime`과 `functions.<이름>.runtime`만** 읽어 런타임을 정한다(들여쓰기로 부모 키를 따라간다 — `custom.`·최상위·함수 환경 변수 같은 무관한 `runtime` 키는 무시).
    값이 없거나 모르는 값이거나 서로 다른 런타임이 섞이면 unknown(추측하지 않는다). 지원하지 않는 구조(리스트 항목 등)는 읽지 않는다."""
    stack: list[tuple[int, str]] = []
    found: list[tuple[str, str]] = []
    skip_indent: int | None = None                                    # 블록 문자열(`|`·`>`) 안의 들여쓴 줄은 값일 뿐 YAML 구조가 아니다
    for raw in text.splitlines():
        if skip_indent is not None:
            if not raw.strip() or len(raw) - len(raw.lstrip(" ")) > skip_indent:
                continue
            skip_indent = None
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = _YAML_KEY.match(raw)
        if m is None:
            continue
        indent, key, rest = len(m["indent"]), m["key"], m["rest"].split("#", 1)[0].strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if rest and _YAML_BLOCK_SCALAR.match(rest):
            skip_indent = indent
            continue
        path = [k for _, k in stack]
        if key == "runtime" and rest and (path == ["provider"] or (len(path) == 2 and path[0] == "functions")):
            found.append((rest.strip("'\"").lower(), raw.strip()))
        if not rest:
            stack.append((indent, key))                               # 값이 없는 키만 부모가 된다
    kinds = {"node" if v.startswith("nodejs") else "python" if v.startswith("python") else "other" for v, _ in found}
    if len(kinds) == 1 and kinds != {"other"}:
        return kinds.pop(), found[0][1]
    return "unknown", ""


def _dep_files(by_name: dict[str, Path], read_pep621: bool) -> list[Path]:
    """근거로 읽을 의존성 파일. 기본은 우선순위가 가장 높은 한 파일(①-A 평가 기준선 그대로). `read_pep621`(웹)이면 Python 의존성 파일을
    **모두** 읽는다 — `requirements.txt`에 개발 도구만 두고 실행 의존성은 `pyproject.toml`에 둔 흔한 구성을 놓치지 않게(#213 리뷰)."""
    first = _find_first(by_name, _PY_DEP_FILES + _NODE_DEP_FILES)
    if first is None:
        return []
    if read_pep621 and first.name.lower() in _PY_DEP_FILES:
        return [by_name[n] for n in _PY_DEP_FILES if n in by_name]
    return [first]


def _detect_framework(root: Path, by_name: dict[str, Path], profile: ProjectProfile, read_pep621: bool = False) -> None:
    """프레임워크 마커가 둘 이상 매칭되면(여러 파일에 걸쳐도) kind와 같은 원칙으로 unknown을 유지한다(추측 금지)."""
    if profile.runtime == "java":                                   # D-090: Java는 의존성 줄 형식이 달라 별도로 본다(build.gradle·pom.xml은 패키지명이 한 줄이 아니다)
        dep_file = _find_first(by_name, _JAVA_DEP_FILES)
        if dep_file is None:
            return
        line = _find_build_dependency_line(_read_text(dep_file, root), _SPRING_WEB_MARKER, xml=dep_file.name.lower() == "pom.xml")
        if line is not None:
            profile.framework = "spring"
            profile.evidence.append(Evidence("framework", _rel(root, dep_file), line))
        return

    matches: dict[str, tuple[Path, str]] = {}
    for dep_file in _dep_files(by_name, read_pep621):
        text = _read_text(dep_file, root)
        for framework, marker in _FRAMEWORK_MARKERS.items():
            line = _find_line(text, marker, read_pep621)
            if line is not None:
                matches.setdefault(framework, (dep_file, line))
    if len(matches) == 1:
        (framework, (dep_file, line)), = matches.items()
        profile.framework = framework
        profile.evidence.append(Evidence("framework", _rel(root, dep_file), line))


def _python_entry_port(text: str) -> tuple[int, str] | None:
    """Python 진입 파일의 `…app.run(port=<정수>)`, 없으면 `….listen(<정수>)` 호출을 문법 트리에서 찾아 (포트, 원문)을 돌려준다.
    주석·문자열 속 문구는 호출이 아니므로 근거가 되지 않는다. 같은 종류가 여럿이면 글에서 가장 앞의 것이다. 문법 오류면 None(추측하지 않는다)."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    runs: list[tuple[int, int, int, ast.Call]] = []
    listens: list[tuple[int, int, int, ast.Call]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        owner_name = owner.id if isinstance(owner, ast.Name) else owner.attr if isinstance(owner, ast.Attribute) else ""
        if node.func.attr == "run" and owner_name.endswith("app"):
            found, value = runs, next((k.value for k in node.keywords if k.arg == "port"), None)
        elif node.func.attr == "listen" and node.args:
            found, value = listens, node.args[0]
        else:
            continue
        if isinstance(value, ast.Constant) and type(value.value) is int:
            found.append((node.lineno, node.col_offset, value.value, node))
    for found in (runs, listens):
        if found:
            _, _, port, call = min(found, key=lambda item: item[:2])
            return port, ast.get_source_segment(text, call) or ""
    return None


def _js_like_entry_port(text: str) -> tuple[int, str] | None:
    """Python이 아닌 진입 파일의 포트 (포트, 원문). 주석·문자열을 가린 글에서 찾고(`_mask_js_noncode`), 근거는 같은 자리의 원문이다."""
    code = _mask_js_noncode(text)
    match = re.search(r"app\.run\([^)]*port\s*=\s*(\d+)[^)]*\)", code) or re.search(r"\.listen\(\s*(\d+)", code)
    return (int(match.group(1)), text[match.start():match.end()]) if match else None


def _detect_port(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    if profile.entry != "unknown":
        text = _read_text(root / profile.entry, root)
        read_port = _python_entry_port if profile.entry.lower().endswith(".py") else _js_like_entry_port
        found = read_port(text)
        if found is not None:
            profile.port = found[0]
            profile.evidence.append(Evidence("port", profile.entry, found[1]))
            return

    dockerfile = by_name.get("dockerfile")
    if dockerfile is None:
        return
    match = re.search(r"^\s*EXPOSE\s+(\d+)", _read_text(dockerfile, root), re.MULTILINE | re.IGNORECASE)
    if match:
        profile.port = int(match.group(1))
        profile.evidence.append(Evidence("port", _rel(root, dockerfile), match.group(0).strip()))


def _detect_db(root: Path, by_name: dict[str, Path], profile: ProjectProfile, read_pep621: bool = False) -> None:
    if profile.runtime == "java":                                  # D-095: 의존성 줄 형식이 달라 별도로 본다(`_detect_framework`의 java 분기와 같은 이유)
        _detect_db_java(root, by_name, profile)
        return

    files = [(f, _read_text(f, root)) for f in _dep_files(by_name, read_pep621)]
    found: dict[str, tuple[Path, str]] = {}
    for dep_file, text in files:
        node_only = _NODE_ONLY_DB_MARKERS if dep_file.name.lower() in _NODE_DEP_FILES else {}
        for engine, markers in _DB_ENGINE_MARKERS.items():
            for marker in markers + node_only.get(engine, ()):
                line = _find_line(text, marker, read_pep621, sections=_NODE_RUNTIME_SECTIONS)
                if line is not None:
                    found.setdefault(engine, (dep_file, line))
                    break
    if len(found) == 1:                                                # 정확히 한 엔진만 있을 때만 확정한다(여러 파일에 걸쳐도)
        (engine, (dep_file, line)), = found.items()
        profile.needs.db, profile.needs.db_engine = "sql", engine
        profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))
        profile.evidence.append(Evidence("needs.db_engine", _rel(root, dep_file), line))
        return
    if len(found) > 1:                                                 # 둘 이상이면 SQL은 맞지만 어느 엔진인지는 모른다(추측 금지, ①-B 검증기의 conflicting_evidence와 같은 원칙)
        profile.needs.db = "sql"
        dep_file, line = next(iter(found.values()))
        profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))
        return
    for dep_file, text in files:
        for marker in _NOSQL_MARKERS:
            line = _find_line(text, marker, read_pep621, sections=_NODE_RUNTIME_SECTIONS)
            if line is not None:
                profile.needs.db = "nosql"
                profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))
                return


def _java_runtime_dependencies(text: str, *, xml: bool) -> list[tuple[str, str, str]]:
    """실행 범위 의존성 선언의 `(그룹, 아티팩트, 근거 줄)` 목록(주석 밖만, D-095). 형식을 알아보지 못한 선언은 넣지 않는다(근거 없음 → unknown 쪽)."""
    lines = text.split("\n")
    out: list[tuple[str, str, str]] = []
    if not xml:
        visible = _blank_matches(text, _C_BLOCK_COMMENT)
        for original, seen in zip(lines, visible.split("\n")):
            if seen.lstrip().startswith("//"):
                continue
            m = _GRADLE_DEPENDENCY.match(seen)
            if m is None or m.group("conf") not in _GRADLE_RUNTIME_CONFIGS:
                continue
            parts = m.group("coord").split(":")
            if len(parts) >= 2:
                out.append((parts[0], parts[1], original.strip()))
        return out
    visible = _blank_matches(_blank_matches(text, _XML_COMMENT), _MAVEN_NON_PROJECT_BLOCKS)
    for dep in _MAVEN_DEPENDENCY.finditer(visible):
        body = dep.group("body")
        group, artifact, scope = (re.search(rf"<{tag}>\s*([^<\s]+)\s*</{tag}>", body) for tag in ("groupId", "artifactId", "scope"))
        if group is None or artifact is None or (scope is not None and scope.group(1) not in _MAVEN_RUNTIME_SCOPES):
            continue
        at = dep.start("body") + artifact.start()
        out.append((group.group(1), artifact.group(1), lines[visible.count("\n", 0, at)].strip()))
    return out


def _detect_db_java(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    """Gradle/Maven의 **실행 범위** 의존성 선언에서 postgres·mysql 드라이버를 찾는다(D-095). 정확히 한 엔진만 있을 때 확정, 둘 이상이면 sql이되 엔진은 모른다(추측 금지)
    — python·node와 같은 원칙(개발 의존성은 근거가 아니다). 좌표(그룹·아티팩트)가 마커와 정확히 같아야 한다."""
    dep_file = _find_first(by_name, _JAVA_DEP_FILES)
    if dep_file is None:
        return
    deps = _java_runtime_dependencies(_read_text(dep_file, root), xml=dep_file.name.lower() == "pom.xml")

    def first(markers: tuple[tuple[str, str], ...]) -> str | None:
        return next((line for group, artifact, line in deps if (group, artifact) in markers), None)
    found = {engine: line for engine, markers in _JAVA_DB_ENGINE_MARKERS.items() if (line := first(markers)) is not None}
    if len(found) == 1:
        (engine, line), = found.items()
        profile.needs.db, profile.needs.db_engine = "sql", engine
        profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))
        profile.evidence.append(Evidence("needs.db_engine", _rel(root, dep_file), line))
        return
    if len(found) > 1:
        profile.needs.db = "sql"
        profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), next(iter(found.values()))))
        return
    line = first(_JAVA_NOSQL_MARKERS)
    if line is not None:
        profile.needs.db = "nosql"
        profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))


def _find_line(text: str, marker: str, read_pep621: bool = False, *, sections: tuple[str, ...] = _NODE_ALL_SECTIONS) -> str | None:
    """package.json은 JSON으로, 그 외는 줄 단위로 찾아 원문 그대로 근거 값을 돌려준다. `sections`는 package.json에서 볼 의존성 구역이다 —
    DB 판정은 실행 의존성만 본다(개발 의존성의 드라이버는 근거가 아니다, `_detect_db_java`·①-B 검증기와 같은 원칙)."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        data = None
    if isinstance(data, dict):
        for section in sections:
            deps = data.get(section) or {}
            if marker in deps:
                return f'"{marker}": "{deps[marker]}"'
        return None
    for spec in _pep621_dependencies(text) if read_pep621 else []:   # 배열 항목은 따옴표로 감싸여 아래 줄 단위 검사에 걸리지 않는다
        if _package_name(spec) == marker.lower():
            return spec                                           # 근거는 의존성 항목 그 자체(같은 문구의 description 줄을 가리키지 않게)
    for line in text.splitlines():
        if _package_name(line) == marker.lower():
            return line.strip()
    return None


def _find_build_dependency_line(text: str, marker: str, *, xml: bool) -> str | None:
    """`build.gradle(.kts)`·`pom.xml`처럼 한 줄에 패키지 이름만 있지 않은 파일에서, 마커가 들어간 첫 **주석 밖** 줄을 원문 그대로(앞뒤 공백만 빼고) 돌려준다(D-090).
    주석은 같은 길이의 공백으로 가려 줄 위치를 지킨다: XML은 `<!-- -->`, Gradle은 `/* */`와 `//`로 시작하는 줄. 줄 끝 `//` 주석은
    URL(`https://`)과 구분하지 않으려고 가리지 않는다. 문자열 속 `/*`(예: `'**/*.java'`)는 주석으로 잘못 가려질 수 있는데, 그러면 신호를 놓치는 쪽(unknown)으로 기운다."""
    visible = _blank_matches(text, _XML_COMMENT if xml else _C_BLOCK_COMMENT)
    for original, seen in zip(text.split("\n"), visible.split("\n")):   # splitlines()는 가려진 폼피드·U+2028도 경계로 봐 두 글의 줄이 어긋난다
        if not xml and seen.lstrip().startswith("//"):
            continue
        if marker in seen:
            return original.strip()
    return None


def _blank_matches(text: str, pattern: re.Pattern[str]) -> str:
    """`pattern`에 맞은 부분을 줄바꿈만 남기고 공백으로 바꾼 같은 길이의 글(줄 번호가 원문과 맞는다)."""
    return pattern.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _pep621_dependencies(text: str) -> list[str]:
    """`[project].dependencies`(실행에 필요한 의존성)만 돌려준다. 개발·선택 의존성은 실행 환경의 근거가 아니다. TOML이 아니면 빈 목록."""
    try:
        project = tomllib.loads(text).get("project")
    except (ValueError, RecursionError):
        return []
    deps = project.get("dependencies") if isinstance(project, dict) else None
    return [d for d in deps if isinstance(d, str)] if isinstance(deps, list) else []


def _package_name(line: str) -> str | None:
    """requirements.txt·pyproject.toml·Pipfile 줄에서 패키지 이름만 뽑는다.

    빈 줄·주석(`#`)은 제외하고, `==`·`>=`·`[extras]`·공백 앞부분만 이름으로 본다.
    주석이나 부분 문자열 일치로 DB·프레임워크를 오판하지 않기 위함(S0 2절, DEC-011).
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    boundary = _PACKAGE_NAME_BOUNDARY.search(stripped)
    name = stripped[: boundary.start()] if boundary else stripped
    return name.lower() or None


# ---- 다른 모듈(`db_env`·`stack`)이 같은 규칙(상한·비밀 파일 차단·주석 가리기)을 쓰기 위한 공개 이름. 동작은 위와 같다. ----
C_BLOCK_COMMENT = _C_BLOCK_COMMENT
DB_ENGINE_MARKERS = _DB_ENGINE_MARKERS
JAVA_DB_ENGINE_MARKERS = _JAVA_DB_ENGINE_MARKERS
JAVA_DEP_FILES = _JAVA_DEP_FILES
JAVA_NOSQL_MARKERS = _JAVA_NOSQL_MARKERS
MAVEN_NON_PROJECT_BLOCKS = _MAVEN_NON_PROJECT_BLOCKS
NODE_ONLY_DB_MARKERS = _NODE_ONLY_DB_MARKERS
NODE_WEB_ENTRY_CODE = _NODE_WEB_ENTRY_CODE
PY_WEB_MODULES = _PY_WEB_MODULES
PY_WEB_SUBMODULES = _PY_WEB_SUBMODULES
SPRING_WEB_SERVER_COORDS = _SPRING_WEB_SERVER_COORDS
XML_COMMENT = _XML_COMMENT
blank_matches = _blank_matches
java_runtime_dependencies = _java_runtime_dependencies
mask_js_noncode = _mask_js_noncode
package_name = _package_name
pep621_dependencies = _pep621_dependencies
rel = _rel
open_checked = _open_checked
