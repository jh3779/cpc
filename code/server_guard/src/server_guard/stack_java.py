"""① 판정의 Java 부분: Spring Boot 의존성과 선언한 버전. 확정할지는 필드 모듈이 정한다."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .analyzer_rules import C_BLOCK_COMMENT, SPRING_WEB_SERVER_COORDS, XML_COMMENT, blank_matches, java_runtime_dependencies
from .poc_fields import evidence
from .stack_base import Found, Proof, _Files, _Language, _pinned

_GRADLE_VERSION = re.compile(r"JavaLanguageVersion\.of\(\s*[\"']?(\d+)|"
                             r"\b(?:source|target)Compatibility\s*=?\s*(?:JavaVersion\.VERSION_)?[\"']?(\d+(?:[._]\d+)?)")
_MAVEN_VERSION = re.compile(r"<(java\.version|maven\.compiler\.(?:release|source|target))>\s*([^<\s]+)\s*</\1>")


def _java_dependencies(files: _Files) -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for path in ("build.gradle", "build.gradle.kts", "pom.xml"):
        text = files.text(path)
        if text is None:
            continue
        lines = [line.strip() for line in text.split("\n")]
        out += [(group, artifact, evidence(path, lines.index(line) + 1))
                for group, artifact, line in java_runtime_dependencies(text, xml=path == "pom.xml")]
    return out


def _spring_web(files: _Files) -> dict[str, Any] | None:
    return next((proof for group, artifact, proof in _java_dependencies(files) if (group, artifact) in SPRING_WEB_SERVER_COORDS), None)


def _java_frameworks(files: _Files) -> tuple[Found, Found]:
    spring = [proof for group, artifact, proof in _java_dependencies(files)
              if group == "org.springframework.boot" and artifact.startswith("spring-boot-starter")]
    return {"spring": spring[:1]} if spring else {}, {}


def _java_imported(files: _Files, entries: list[str]) -> tuple[Found, Found]:
    """프레임워크는 의존성으로만 본다. 읽지 못하는 진입 파일은 다른 언어처럼 errors에 남긴다."""
    for path in entries:
        files.text(path)
    return {}, {}


def _java_serves(files: _Files, path: str) -> tuple[dict[str, Any] | None, bool]:
    return _spring_web(files), True


def _java_guessed(files: _Files, path: str) -> dict[str, Any] | None:
    files.text(path)
    return _spring_web(files)


def _java_versions(files: _Files) -> list[tuple[Any, str, int]]:
    out = _pinned(files, ".java-version")
    for path, comment, pattern in (("build.gradle", C_BLOCK_COMMENT, _GRADLE_VERSION),
                                   ("build.gradle.kts", C_BLOCK_COMMENT, _GRADLE_VERSION),
                                   ("pom.xml", XML_COMMENT, _MAVEN_VERSION)):
        visible = blank_matches(files.text(path) or "", comment)
        for number, line in enumerate(visible.split("\n"), 1):
            if line.lstrip().startswith("//"):
                continue
            for match in pattern.finditer(line):
                value = match.group(2) if path == "pom.xml" else (match.group(1) or match.group(2)).replace("_", ".")
                out.append((value, path, number))
    return out


def _java_dialects(files: _Files, sources: Mapping[str, str], proof: Proof) -> tuple[Found, str | None]:
    if ".kt" not in sources:
        return {"java": proof}, None
    return {"java": proof, "kotlin": [evidence(sources[".kt"], 1)]}, "kotlin_present"


def _java_newer_runs(declared: str, image: str) -> bool:
    """Java는 더 높은 버전이 낮은 버전의 코드를 실행한다(`1.8`은 8이다)."""
    return int(declared.removeprefix("1.").split(".")[0]) <= int(image.removeprefix("1.").split(".")[0])


JAVA = _Language(
    name="java",
    manifests=frozenset({"pom.xml", "build.gradle", "build.gradle.kts"}),
    suffixes=frozenset({".java", ".kt"}),
    programs=frozenset({"java"}),
    images=frozenset({"eclipse-temurin", "amazoncorretto", "openjdk"}),
    dependencies=_java_frameworks, imports=_java_imported, serves=_java_serves, guessed=_java_guessed, versions=_java_versions,
    dialects=_java_dialects, newer_runs=_java_newer_runs)
