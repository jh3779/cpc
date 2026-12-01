"""의존성 고정의 단일 기준(D-074) — `pyproject.toml`(+ `uv.lock`)이 기준이고, pip 사용자용 `requirements*.txt`는 같은 고정 버전을 가져야 한다.

한쪽만 고치면 이 시험이 실패한다. 실제 설치는 하지 않는다(파일만 읽는다)."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
LOCK = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pins(lines: list[str]) -> dict[str, str]:
    """`이름[선택]==버전` → {정규화한 이름: 버전}. 주석·빈 줄·`-r` 줄은 건너뛴다."""
    out: dict[str, str] = {}
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-r"):
            continue
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s;]+)", line)
        assert m, f"고정 버전(==)이 아닌 줄: {raw!r}"
        out[_norm(m.group(1))] = m.group(3)
    return out


def _req(name: str) -> dict[str, str]:
    return _pins((ROOT / name).read_text(encoding="utf-8").splitlines())


def test_requirements_txt_matches_the_dev_group():
    assert _req("requirements.txt") == _pins(PYPROJECT["dependency-groups"]["dev"])


def test_requirements_sdk_txt_matches_the_sdk_group():
    assert _req("requirements-sdk.txt") == _pins(PYPROJECT["dependency-groups"]["sdk"])


def test_the_lock_file_pins_the_same_versions_as_pyproject():
    locked = {_norm(p["name"]): p["version"] for p in LOCK["package"] if "version" in p}
    for group in ("dev", "sdk"):
        for name, version in _pins(PYPROJECT["dependency-groups"][group]).items():
            assert locked.get(name) == version, f"uv.lock의 {name}={locked.get(name)} ≠ pyproject {version} — `uv lock`을 다시 돌린다"


def test_the_python_version_pin_is_inside_the_supported_range():
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    major, minor = (int(x) for x in pinned.split(".")[:2])
    assert PYPROJECT["project"]["requires-python"] == ">=3.11,<3.16" and (3, 11) <= (major, minor) < (3, 16)
