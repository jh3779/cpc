"""D-095(결정-기록.md): ①-A 규칙 분석기 — Java/Spring Boot의 DB 엔진 인식.

D-090(이전 번호 D-088)은 이 부분을 "범위 밖"으로 남겼다(Java 쪽 DB 엔진·NoSQL 인식). 실제 샘플(ClipRoute,
backend/build.gradle의 `runtimeOnly 'com.mysql:mysql-connector-j'`)이 MySQL을 쓰는데도
needs.db가 계속 unknown으로 나와 RDS 제안이 되지 않는 문제를 D-095으로 범위 안에 넣는다.
NoSQL(MongoDB·Redis)도 python·node의 `_NOSQL_MARKERS`와 같은 원칙으로 D-095에 함께 넣는다
(엔진은 구분하지 않는다 — S0 `needs.db_engine` 허용값이 postgres·mysql뿐이라서).

원칙은 그대로다: 결정적 규칙만, 모르면 unknown, 추측 금지(엔진이 둘 이상이면 sql이되 엔진은 모른다)."""
from __future__ import annotations

from pathlib import Path

from server_guard.analyzer_rules import analyze_rules

SPRING_MAIN = (
    "package com.example.demo;\n\n"
    "import org.springframework.boot.autoconfigure.SpringBootApplication;\n\n"
    "@SpringBootApplication\n"
    "public class DemoApplication {\n"
    "    public static void main(String[] args) {}\n"
    "}\n"
)


def put(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def test_a_gradle_mysql_connector_is_recognised_as_sql_mysql(tmp_path):
    gradle = (
        "dependencies {\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
        "    runtimeOnly 'com.mysql:mysql-connector-j'\n"
        "}\n"
    )
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "mysql")
    assert any(e.field == "needs.db_engine" and "mysql-connector-j" in e.value for e in p.evidence)


def test_a_gradle_postgresql_driver_is_recognised_as_sql_postgres(tmp_path):
    gradle = (
        "dependencies {\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
        "    runtimeOnly 'org.postgresql:postgresql'\n"
        "}\n"
    )
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "postgres")


def test_a_pom_xml_mysql_connector_is_recognised_as_sql_mysql(tmp_path):
    pom = (
        "<project><dependencies>"
        "<dependency><artifactId>spring-boot-starter-web</artifactId></dependency>"
        "<dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency>"
        "</dependencies></project>\n"
    )
    p = analyze_rules(put(tmp_path, {"pom.xml": pom, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "mysql")


def test_both_mysql_and_postgres_markers_present_is_sql_with_unknown_engine(tmp_path):
    """추측 금지: 엔진이 둘 이상 매칭되면 sql은 확정하되 어느 엔진인지는 모른다(python·node 분기와 같은 원칙)."""
    gradle = (
        "dependencies {\n"
        "    runtimeOnly 'com.mysql:mysql-connector-j'\n"
        "    runtimeOnly 'org.postgresql:postgresql'\n"
        "}\n"
    )
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "unknown")


def test_a_java_project_without_a_db_driver_leaves_db_unknown(tmp_path):
    gradle = "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n}\n"
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


# ---- NoSQL(MongoDB·Redis) — 엔진은 구분하지 않는다 ----
def test_a_gradle_spring_data_mongodb_starter_is_recognised_as_nosql(tmp_path):
    gradle = (
        "dependencies {\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-data-mongodb'\n"
        "}\n"
    )
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("nosql", "unknown")
    assert any(e.field == "needs.db" and "mongodb" in e.value for e in p.evidence)


def test_a_pom_xml_redis_client_is_recognised_as_nosql(tmp_path):
    pom = (
        "<project><dependencies>"
        "<dependency><artifactId>spring-boot-starter-web</artifactId></dependency>"
        "<dependency><groupId>redis.clients</groupId><artifactId>jedis</artifactId></dependency>"
        "</dependencies></project>\n"
    )
    p = analyze_rules(put(tmp_path, {"pom.xml": pom, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("nosql", "unknown")


def test_a_sql_engine_marker_takes_priority_over_a_nosql_marker(tmp_path):
    """SQL 엔진이 하나라도 매칭되면 그 쪽이 확정되고 NoSQL 검사로 내려가지 않는다(python·node 분기와 같은 순서)."""
    gradle = (
        "dependencies {\n"
        "    runtimeOnly 'com.mysql:mysql-connector-j'\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-data-redis'\n"
        "}\n"
    )
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "mysql")
