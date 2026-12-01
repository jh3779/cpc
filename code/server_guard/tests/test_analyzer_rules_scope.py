"""D-086(결정-기록.md): ①-A 규칙 분석기 범위 확장 시험 — ① Vite류 정적 프론트(`package.json`+`index.html`) ② Java/Spring Boot(`build.gradle`/`pom.xml`+`@SpringBootApplication`).

원칙은 그대로다: 결정적 규칙만, 모르면 unknown, 추측 금지."""
from __future__ import annotations

import json
from pathlib import Path

from server_guard.analyzer_rules import analyze_rules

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


# ---- ① Vite류 정적 프론트 ----
def test_a_vite_frontend_without_a_node_server_entry_is_a_static_site(tmp_path):
    p = analyze_rules(put(tmp_path, {"package.json": pkg(react="^18.0.0"), "index.html": "<html></html>", "src/main.tsx": "console.log('x');\n"}))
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
    pom = "<project><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n"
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
    """같은 폴더 안에 Java 백엔드와 Vite 프론트가 함께 있으면, 실제로 서버를 올리는 백엔드 쪽을 web_app으로 판정한다(우선순위: python>node 서버>java). 프론트는 별도 자원으로 다루지 않는다(범위 밖, D-086)."""
    p = analyze_rules(put(tmp_path, {
        "backend/build.gradle": SPRING_WEB_BUILD_GRADLE,
        "backend/src/main/java/com/example/demo/DemoApplication.java": SPRING_MAIN,
        "frontend/package.json": pkg(react="^18.0.0"),
        "frontend/index.html": "<html></html>",
    }))
    assert (p.kind, p.runtime, p.framework) == ("web_app", "java", "spring")
