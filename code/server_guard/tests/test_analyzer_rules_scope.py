"""D-090(결정-기록.md): ①-A 규칙 분석기 범위 확장 시험 — ① Vite류 정적 프론트(`package.json`+`index.html`) ② Java/Spring Boot(`build.gradle`/`pom.xml`+`@SpringBootApplication`).

원칙은 그대로다: 결정적 규칙만, 모르면 unknown, 추측 금지."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.analyzer_rules import MAX_FILES, analyze_rules

SPRING_MAIN = (
    "package com.example.demo;\n\n"
    "import org.springframework.boot.SpringApplication;\n"
    "import org.springframework.boot.autoconfigure.SpringBootApplication;\n\n"
    "@SpringBootApplication\n"
    "public class DemoApplication {\n"
    "    public static void main(String[] args) {\n"
    "        SpringApplication.run(DemoApplication.class, args);\n"
    "    }\n"
    "}\n"
)
SPRING_WEB_BUILD_GRADLE = (
    "plugins {\n    id 'org.springframework.boot' version '3.3.0'\n}\n"
    "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n}\n"
)


def put(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def pkg(**deps: str) -> str:
    return json.dumps({"name": "x", "dependencies": deps})


def dev_pkg(**deps: str) -> str:
    """Vite는 보통 `devDependencies`에 둔다."""
    return json.dumps({"name": "x", "devDependencies": deps})


# ---- ① Vite류 정적 프론트 ----
def test_a_vite_frontend_without_a_node_server_entry_is_a_static_site(tmp_path):
    p = analyze_rules(put(tmp_path, {"package.json": dev_pkg(vite="^5.0.0", react="^18.0.0"), "index.html": "<html></html>", "src/main.tsx": "console.log('x');\n"}))
    assert (p.kind, p.runtime, p.entry) == ("static_site", "node", "index.html")


def test_a_package_json_with_a_recognised_node_server_entry_is_still_a_web_app(tmp_path):
    """서버 진입 파일이 있으면 기존 규칙(웹앱) 그대로 — 정적 프론트 규칙에 밀리지 않는다."""
    p = analyze_rules(put(tmp_path, {"package.json": pkg(express="^4.0.0"), "index.html": "<html></html>", "server.js": 'const e=require("express");\ne().listen(3000);\n'}))
    assert p.kind == "web_app" and p.entry == "server.js"


def test_a_package_json_without_index_html_stays_unknown(tmp_path):
    """`index.html`이 없으면 이 규칙은 적용되지 않는다(추측 금지) — 기존처럼 unknown."""
    p = analyze_rules(put(tmp_path, {"package.json": pkg(react="^18.0.0"), "src/main.tsx": "console.log('x');\n"}))
    assert p.kind == "unknown"


# ---- ② Java/Spring Boot ----
def test_a_spring_boot_main_class_with_build_gradle_is_a_web_app(tmp_path):
    p = analyze_rules(put(tmp_path, {"build.gradle": SPRING_WEB_BUILD_GRADLE, "src/main/java/com/example/demo/DemoApplication.java": SPRING_MAIN}))
    assert (p.kind, p.runtime, p.framework) == ("web_app", "java", "spring")
    assert p.entry == "src/main/java/com/example/demo/DemoApplication.java"
    assert any(e.field == "framework" and "spring-boot-starter-web" in e.value for e in p.evidence)


def test_a_pom_xml_with_a_spring_boot_main_class_is_a_web_app(tmp_path):
    pom = "<project><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n"
    p = analyze_rules(put(tmp_path, {"pom.xml": pom, "src/main/java/com/example/demo/DemoApplication.java": SPRING_MAIN}))
    assert (p.kind, p.runtime, p.framework) == ("web_app", "java", "spring")


def test_build_gradle_without_a_spring_boot_annotated_class_stays_unknown(tmp_path):
    """애너테이션 신호가 없으면 추측하지 않는다 — Java 전부를 Spring Boot로 보지 않는다."""
    p = analyze_rules(put(tmp_path, {"build.gradle": "dependencies {}\n", "src/main/java/com/example/demo/Main.java": "public class Main { public static void main(String[] a) {} }\n"}))
    assert p.kind == "unknown"


def test_two_spring_boot_annotated_classes_are_ambiguous_so_the_kind_stays_unknown(tmp_path):
    p = analyze_rules(put(tmp_path, {
        "build.gradle": SPRING_WEB_BUILD_GRADLE,
        "src/main/java/a/A.java": SPRING_MAIN.replace("DemoApplication", "A"),
        "src/main/java/b/B.java": SPRING_MAIN.replace("DemoApplication", "B"),
    }))
    assert p.kind == "unknown"


def test_a_commented_out_spring_boot_annotation_is_not_a_main_class(tmp_path):
    """주석·문자열 속 애너테이션 문구는 신호로 보지 않는다(Node 핸들러 탐지와 같은 원칙)."""
    code = "// @SpringBootApplication\npublic class A {\n    String note = \"@SpringBootApplication is documented elsewhere\";\n}\n"
    p = analyze_rules(put(tmp_path, {"build.gradle": SPRING_WEB_BUILD_GRADLE, "src/main/java/a/A.java": code}))
    assert p.kind == "unknown"


# ---- 모노레포(Java 백엔드 + Vite 프론트) ----
def test_a_java_backend_alongside_a_vite_frontend_in_the_same_tree_is_recognised_as_the_web_app(tmp_path):
    """같은 폴더 안에 Java 백엔드와 Vite 프론트가 함께 있으면, 실제로 서버를 올리는 백엔드 쪽을 web_app으로 판정한다(우선순위: python>node 서버>java). 프론트는 별도 자원으로 다루지 않는다(범위 밖, D-090)."""
    p = analyze_rules(put(tmp_path, {
        "backend/build.gradle": SPRING_WEB_BUILD_GRADLE,
        "backend/src/main/java/com/example/demo/DemoApplication.java": SPRING_MAIN,
        "frontend/package.json": pkg(react="^18.0.0"),
        "frontend/index.html": "<html></html>",
    }))
    assert (p.kind, p.runtime, p.framework) == ("web_app", "java", "spring")


# ---- 정적 판정의 경계(D-090 보완) — `static_site`는 LLM 보완을 모두 막으므로(analyzer.py `static_site_rule_protected`) 웹 서버 신호가 있으면 정적으로 단정하지 않는다 ----
def test_an_index_html_in_a_subfolder_of_a_node_project_is_not_a_static_site(tmp_path):
    """Vite는 `index.html`을 `package.json` 옆에 둔다. `public/index.html`만 있으면(`public/`은 Vite에서 정적 자산 폴더, 서버가 내주는 폴더일 수도 있다)
    정적으로 단정하지 않는다 — `vite`가 있고 서버 프레임워크도 없어 다른 조건으로는 걸러지지 않는 경우다."""
    p = analyze_rules(put(tmp_path, {
        "package.json": dev_pkg(vite="^5.0.0"),
        "src/server.ts": "import http from 'node:http';\nhttp.createServer(() => {}).listen(3000);\n",
        "public/index.html": "<html></html>",
    }))
    assert p.kind == "unknown"


def test_an_express_dependency_next_to_a_root_index_html_is_not_a_static_site(tmp_path):
    """웹 서버 의존성(`express`)은 서버 신호다 — `index.html`이 같은 폴더에 있어도 정적으로 단정하지 않는다."""
    p = analyze_rules(put(tmp_path, {
        "package.json": json.dumps({"name": "x", "dependencies": {"express": "^4.19.0"}, "devDependencies": {"vite": "^5.0.0"}}),
        "index.html": "<html></html>",
        "src/server.ts": 'import express from "express";\nexpress().listen(3000);\n',
    }))
    assert p.kind == "unknown"


def test_a_vite_frontend_in_a_subfolder_is_not_judged_static(tmp_path):
    """정적 판정은 분석 루트 자체가 Vite 프로젝트일 때만이다 — 하위 폴더 프론트는 모노레포일 수 있어(백엔드가 다른 언어) 범위 밖(D-090)."""
    p = analyze_rules(put(tmp_path, {"web/package.json": dev_pkg(vite="^5.0.0"), "web/index.html": "<html></html>"}))
    assert p.kind == "unknown"


def test_a_root_index_html_with_the_vite_package_json_only_in_a_subfolder_is_not_judged_static(tmp_path):
    """`index.html`과 `package.json`이 **둘 다** 분석 루트에 있어야 한다 — 루트 정적 페이지와 하위 폴더 도구 패키지가 섞인 구성을 Vite로 보지 않는다."""
    p = analyze_rules(put(tmp_path, {"index.html": "<html></html>", "tools/package.json": dev_pkg(vite="^5.0.0")}))
    assert p.kind == "unknown"


def test_a_vite_dependency_in_dependencies_also_counts(tmp_path):
    p = analyze_rules(put(tmp_path, {"package.json": pkg(vite="^5.0.0"), "index.html": "<html></html>"}))
    assert (p.kind, p.entry) == ("static_site", "index.html")


def test_a_package_json_and_index_html_without_vite_are_not_a_static_site(tmp_path):
    """Vite라는 적극적 근거(`vite` 의존성)가 없으면 정적으로 단정하지 않는다 — 다른 빌드 도구이거나 규칙이 모르는 서버일 수 있다."""
    p = analyze_rules(put(tmp_path, {"package.json": pkg(react="^18.0.0"), "index.html": "<html></html>", "src/main.ts": "import http from 'node:http';\n"}))
    assert p.kind == "unknown"


def test_a_second_package_json_elsewhere_in_the_tree_blocks_the_static_verdict(tmp_path):
    """루트가 Vite여도 하위 폴더에 다른 Node 패키지(예: `server/` Express)가 있으면 풀스택일 수 있어 정적으로 단정하지 않는다."""
    p = analyze_rules(put(tmp_path, {
        "package.json": dev_pkg(vite="^5.0.0"), "index.html": "<html></html>",
        "server/package.json": pkg(express="^4.19.0"), "server/src/main.ts": "app.listen(3000);\n",
    }))
    assert p.kind == "unknown"


def test_a_python_dependency_file_beside_a_vite_frontend_blocks_the_static_verdict(tmp_path):
    """진입 파일 이름이 규칙 목록 밖인 Python 백엔드(`run.py`)와 Vite 프론트가 같은 루트에 있으면 정적으로 단정하지 않는다."""
    p = analyze_rules(put(tmp_path, {
        "requirements.txt": "flask\n", "run.py": "from flask import Flask\n",
        "package.json": dev_pkg(vite="^5.0.0"), "index.html": "<html></html>",
    }))
    assert p.kind == "unknown"


def test_a_java_build_file_without_a_recognised_main_class_blocks_the_static_verdict(tmp_path):
    """Kotlin Spring(`.kt` 진입 클래스는 이 규칙이 읽지 않는다)과 Vite 프론트가 같은 루트에 있으면 정적으로 단정하지 않는다."""
    p = analyze_rules(put(tmp_path, {
        "build.gradle.kts": SPRING_WEB_BUILD_GRADLE, "src/main/kotlin/App.kt": "@SpringBootApplication\nclass App\n",
        "package.json": dev_pkg(vite="^5.0.0"), "index.html": "<html></html>",
    }))
    assert p.kind == "unknown"


def test_a_go_backend_manifest_beside_a_vite_frontend_blocks_the_static_verdict(tmp_path):
    """Python·Java 밖의 다른 런타임(Go 등)도 매니페스트 파일이 있으면 정적으로 단정하지 않는다."""
    p = analyze_rules(put(tmp_path, {"go.mod": "module x\n", "main.go": "package main\n", "package.json": dev_pkg(vite="^5.0.0"), "index.html": "<html></html>"}))
    assert p.kind == "unknown"


def test_a_non_express_node_server_framework_beside_vite_blocks_the_static_verdict(tmp_path):
    """`vite`가 있어도 Node 서버 프레임워크(fastify 등)가 함께 있으면 정적으로 단정하지 않는다."""
    p = analyze_rules(put(tmp_path, {
        "package.json": json.dumps({"name": "x", "dependencies": {"fastify": "^4.0.0"}, "devDependencies": {"vite": "^5.0.0"}}),
        "index.html": "<html></html>", "src/main.ts": "app.listen({ port: 3000 });\n",
    }))
    assert p.kind == "unknown"


@pytest.mark.parametrize("manifest", ["requirements.txt", "pyproject.toml", "Pipfile", "build.gradle", "build.gradle.kts", "pom.xml",
                                      "go.mod", "Gemfile", "composer.json", "Cargo.toml"])
def test_every_other_runtime_manifest_at_the_root_blocks_the_static_verdict(tmp_path, manifest):
    """막는 매니페스트 목록의 항목마다 — 목록에서 하나를 지우면 이 시험이 실패한다(목록이 곧 명세)."""
    p = analyze_rules(put(tmp_path, {manifest: "x\n", "package.json": dev_pkg(vite="^5.0.0"), "index.html": "<html></html>"}))
    assert p.kind == "unknown"


@pytest.mark.parametrize("server_dep", ["express", "fastify", "koa", "hono", "@nestjs/core", "@hapi/hapi"])
def test_every_node_server_framework_beside_vite_blocks_the_static_verdict(tmp_path, server_dep):
    p = analyze_rules(put(tmp_path, {
        "package.json": json.dumps({"name": "x", "dependencies": {server_dep: "1.0.0"}, "devDependencies": {"vite": "^5.0.0"}}),
        "index.html": "<html></html>",
    }))
    assert p.kind == "unknown"

def test_a_file_listing_cut_at_the_cap_blocks_the_static_verdict(tmp_path):
    """목록이 파일 상한에서 잘리면 목록 밖에 서버(`server/package.json` 등)가 있을 수 있다 — 「없다」를 확정하지 않는다."""
    files = {"package.json": dev_pkg(vite="^5.0.0"), "index.html": "<html></html>",
             "server/package.json": pkg(express="^4.19.0"), "server/src/main.ts": "app.listen(3000);\n"}
    files.update({f"assets/a{i:03d}.png": "x" for i in range(MAX_FILES)})   # 이름순 넓이 우선이라 assets/가 server/보다 먼저 상한을 채운다
    p = analyze_rules(put(tmp_path, files))
    assert p.kind == "unknown"

# ---- Spring 의존성 줄의 주석(D-090 보완) ----
def test_a_commented_out_spring_web_dependency_in_build_gradle_is_not_a_framework_signal(tmp_path):
    """주석 처리된 웹 의존성은 프레임워크 근거도, 웹 앱 근거도 아니다(D-132 — 웹 의존성이 없는 Spring Boot는 배치·명령줄 앱일 수 있어 unknown)."""
    gradle = "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter'\n    // implementation 'org.springframework.boot:spring-boot-starter-web'\n}\n"
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/App.java": SPRING_MAIN}))
    assert (p.kind, p.runtime, p.framework) == ("unknown", "unknown", "unknown")


def test_a_spring_web_dependency_inside_a_gradle_block_comment_is_not_a_framework_signal(tmp_path):
    gradle = "dependencies {\n    /*\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n    */\n}\n"
    p = analyze_rules(put(tmp_path, {"build.gradle.kts": gradle, "src/main/java/a/App.java": SPRING_MAIN}))
    assert (p.kind, p.framework) == ("unknown", "unknown")  # 주석 속 웹 의존성은 웹 앱 근거도 아니다(D-132)


def test_a_spring_web_dependency_inside_an_xml_comment_in_pom_xml_is_not_a_framework_signal(tmp_path):
    pom = "<project><dependencies>\n<!--\n<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>\n-->\n</dependencies></project>\n"
    p = analyze_rules(put(tmp_path, {"pom.xml": pom, "src/main/java/a/App.java": SPRING_MAIN}))
    assert (p.kind, p.framework) == ("unknown", "unknown")  # 주석 속 웹 의존성은 웹 앱 근거도 아니다(D-132)


def test_the_framework_evidence_is_the_original_dependency_line(tmp_path):
    """주석을 걷어내고 찾되, 근거 값은 파일에 적힌 원래 줄이다(앞뒤 공백만 뺀다)."""
    gradle = "/* web starter below */\ndependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web' /* REST API */\n}\n"
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/App.java": SPRING_MAIN}))
    assert p.framework == "spring"
    assert [e.value for e in p.evidence if e.field == "framework"] == ["implementation 'org.springframework.boot:spring-boot-starter-web' /* REST API */"]


def test_the_framework_evidence_stays_aligned_when_a_comment_holds_another_line_break_character(tmp_path):
    """`str.splitlines()`가 줄 경계로 보는 문자(폼피드·U+2028)가 주석 안에 있어도 가린 글과 원문의 줄이 어긋나지 않는다 — 근거가 엉뚱한 줄을 가리키지 않게."""
    gradle = "/* page\x0cbreak \u2028 note */\ndependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n}\n"
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/App.java": SPRING_MAIN}))
    assert [e.value for e in p.evidence if e.field == "framework"] == ["implementation 'org.springframework.boot:spring-boot-starter-web'"]
