"""의존성 고정의 단일 기준(D-075) — `pyproject.toml`(+ `uv.lock`)이 기준이고, pip 사용자용 `requirements*.txt`는 같은 고정 버전을 가져야 한다.

한쪽만 고치면 이 시험이 실패한다. 버전뿐 아니라 선택 기능(extra, 예: `moto[ec2,...]`)도 비교하고 같은 패키지가 두 번 나오면 거부한다.
Python 버전은 `.python-version`(3.12)과 CI 설정이 같아야 한다. 마지막 시험은 **지금 시험을 돌리는 환경**에 설치된 직접 의존성이
고정 버전과 같은지 본다 — 예전 가상환경으로 시험해 통과하는 일을 막는다(#165 자동 리뷰). 파일 대조 시험은 설치하지 않고 파일만 읽는다."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
LOCK = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
PINNED_PYTHON = "3.12"                                                          # D-075: .python-version·CI가 같은 값을 쓴다

Pin = tuple[tuple[str, ...], str]                                               # (정렬한 extra, 버전)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _extras(raw: str | None) -> tuple[str, ...]:
    return tuple(sorted(_norm(e.strip()) for e in (raw or "").strip("[]").split(",") if e.strip()))


def _pins(lines: list[str]) -> dict[str, Pin]:
    """`이름[선택]==버전` → {정규화한 이름: (정렬한 extra, 버전)}. 주석·빈 줄·`-r` 줄은 건너뛰고, 같은 패키지가 두 번 나오면 실패한다."""
    out: dict[str, Pin] = {}
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-r"):
            continue
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s;]+)", line)
        assert m, f"고정 버전(==)이 아닌 줄: {raw!r}"
        name = _norm(m.group(1))
        assert name not in out, f"같은 패키지가 두 번 나온다: {name}"
        out[name] = (_extras(m.group(2)), m.group(3))
    return out


def _req(name: str) -> dict[str, Pin]:
    return _pins((ROOT / name).read_text(encoding="utf-8").splitlines())


def _group(name: str) -> dict[str, Pin]:
    return _pins(PYPROJECT["dependency-groups"][name])


def test_requirements_txt_matches_the_dev_group():
    assert _req("requirements.txt") == _group("dev")


def test_requirements_sdk_txt_matches_the_sdk_group():
    assert _req("requirements-sdk.txt") == _group("sdk")


def test_requirements_mysql_txt_matches_the_mysql_group():
    assert _req("requirements-mysql.txt") == _group("mysql")


def test_pins_compare_extras_and_reject_duplicates():
    """선택 기능만 다른 두 줄을 같다고 보지 않는다. 같은 패키지 두 줄은 실패한다(자동 리뷰가 든 반례)."""
    assert _pins(["moto[ssm]==5.2.5"]) != _pins(["moto[ssm,s3]==5.2.5"])
    assert _pins(["moto[s3,ssm]==5.2.5"]) == _pins(["moto[ssm, s3]==5.2.5"])   # 순서·공백은 같은 것으로 본다
    with pytest.raises(AssertionError, match="두 번"):
        _pins(["boto3==1.44.5", "boto3==1.44.6"])


def test_the_lock_file_pins_the_same_versions_and_extras_as_pyproject():
    locked = {_norm(p["name"]): p["version"] for p in LOCK["package"] if "version" in p}
    project = next(p for p in LOCK["package"] if p.get("source", {}).get("virtual") == ".")
    for group in ("dev", "sdk", "mysql"):
        locked_group = {_norm(d["name"]): (_extras(",".join(d.get("extras", []))), d["specifier"].removeprefix("=="))
                        for d in project["metadata"]["requires-dev"][group]}
        assert locked_group == _group(group), f"uv.lock의 {group} 묶음이 pyproject와 다르다 — `uv lock`을 다시 돌린다"
        for name, (_, ver) in _group(group).items():
            assert locked.get(name) == ver, f"uv.lock의 {name}={locked.get(name)} ≠ pyproject {ver} — `uv lock`을 다시 돌린다"


def test_python_version_pin_is_3_12_and_matches_ci():
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert pinned == PINNED_PYTHON
    assert PYPROJECT["project"]["requires-python"] == ">=3.11,<3.16"
    ci = re.findall(r'python-version:\s*"([^"]+)"', CI_WORKFLOW.read_text(encoding="utf-8"))
    assert ci and set(ci) == {PINNED_PYTHON}, f"CI의 python-version {ci} ≠ .python-version {pinned}"


def _installed(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def test_a_different_installed_mysql_driver_is_reported(monkeypatch):
    real = _installed
    monkeypatch.setitem(globals(), "_installed", lambda name: "0.0" if name.lower() == "pymysql" else real(name))
    with pytest.raises(AssertionError, match="(?i)pymysql"):
        test_the_running_environment_has_the_pinned_versions()


def test_the_running_environment_has_the_pinned_versions():
    """시험을 돌리는 환경이 고정 버전과 다르면 실패한다 — dev 묶음은 반드시, sdk·mysql 묶음은 설치된 것만(없으면 해당 시험이 건너뛰어진다)."""
    wrong = [f"{n}: 설치 {_installed(n)} ≠ 고정 {v}" for n, (_, v) in _group("dev").items() if _installed(n) != v]
    wrong += [f"{n}: 설치 {_installed(n)} ≠ 고정 {v}" for group in ("sdk", "mysql") for n, (_, v) in _group(group).items()
              if _installed(n) is not None and _installed(n) != v]
    assert not wrong, "시험 환경이 고정 버전과 다르다 — `uv sync --locked`(또는 pip install -r requirements*.txt) 뒤 다시 돌린다:\n" + "\n".join(wrong)


# ── 웹 서버 실행용 묶음(`web`) — 배포 서버에는 이것만 설치한다 ──
def _web_file() -> dict[str, str]:
    text = (ROOT / "requirements-web.txt").read_text(encoding="utf-8")
    return {_norm(n): v for n, v in re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s;\\]+)", text, re.M)}


def test_the_web_group_and_its_exported_file_match_the_lock():
    """`requirements-web.txt`는 `web` 묶음과 그 의존성 전체를 uv.lock의 버전·해시로 고정한 파일이다."""
    group, dev, exported = _group("web"), {**_group("mysql"), **_group("dev")}, _web_file()
    assert all(dev[name] == pin for name, pin in group.items()), "시험하는 버전과 배포하는 버전이 다르다"
    packages = {_norm(p["name"]): p for p in LOCK["package"]}
    needed, queue = set(), list(group)
    while queue:
        name = queue.pop()
        if name not in needed:
            needed.add(name)
            queue += [_norm(d["name"]) for d in packages[name].get("dependencies", []) if "marker" not in d]
    assert needed <= set(exported)
    assert exported == {name: packages[name]["version"] for name in exported}
    hashes = set(re.findall(r"--hash=(sha256:[0-9a-f]{64})", (ROOT / "requirements-web.txt").read_text(encoding="utf-8")))
    for name in exported:
        assert hashes & {w["hash"] for w in packages[name]["wheels"]}, f"{name}의 해시가 없다 — 다시 내보낸다"


_BLOCKED_IMPORT = """
import re, sys
from importlib.metadata import packages_distributions
allowed = set(sys.argv[1].split(","))
blocked = {m for m, ds in packages_distributions().items() if not {re.sub(r"[-_.]+", "-", d).lower() for d in ds} & allowed}
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in blocked:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
sys.meta_path.insert(0, Block())
import server_guard.api
"""


def _import_api_with(packages: set[str]) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-c", _BLOCKED_IMPORT, ",".join(sorted(packages))], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def test_the_api_starts_with_only_the_web_packages():
    """배포 묶음에 없는 패키지를 막아도 API를 불러올 수 있다. 새 import가 묶음에 빠지면 서버가 시작하지 못한다."""
    done = _import_api_with(set(_web_file()))
    assert done.returncode == 0, done.stderr
    missing = _import_api_with(set(_web_file()) - {"httpx"})                     # 막는 장치가 실제로 막는지
    assert missing.returncode != 0 and "httpx" in missing.stderr
