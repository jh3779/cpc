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
        "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>"
        "<dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency>"
        "</dependencies></project>\n"
    )
    p = analyze_rules(put(tmp_path, {"pom.xml": pom, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "mysql")


def test_both_mysql_and_postgres_markers_present_is_sql_with_unknown_engine(tmp_path):
    """추측 금지: 엔진이 둘 이상 매칭되면 sql은 확정하되 어느 엔진인지는 모른다(python·node 분기와 같은 원칙)."""
    gradle = (
        "dependencies {\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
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
        "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>"
        "<dependency><groupId>redis.clients</groupId><artifactId>jedis</artifactId></dependency>"
        "</dependencies></project>\n"
    )
    p = analyze_rules(put(tmp_path, {"pom.xml": pom, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("nosql", "unknown")


def test_a_sql_engine_marker_takes_priority_over_a_nosql_marker(tmp_path):
    """SQL 엔진이 하나라도 매칭되면 그 쪽이 확정되고 NoSQL 검사로 내려가지 않는다(python·node 분기와 같은 순서)."""
    gradle = (
        "dependencies {\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
        "    runtimeOnly 'com.mysql:mysql-connector-j'\n"
        "    implementation 'org.springframework.boot:spring-boot-starter-data-redis'\n"
        "}\n"
    )
    p = analyze_rules(put(tmp_path, {"build.gradle": gradle, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "mysql")


# ---- 실행 범위 의존성 선언만 근거로 본다(#237 소유자 쪽 리뷰) ----
# 마커가 줄 어디엔가 들어 있기만 하면 근거로 쓰면, 시험 전용 의존성·버전 속성 이름·버전 관리 블록이 실제 DB처럼 잡혀
# DB 자원 제안이 나온다(추측 채움). Python 분기가 개발 의존성을 근거에서 빼는 것과 같은 원칙으로, 실행에 쓰이는 선언만 본다.
# D-132: 웹 의존성(`spring-boot-starter-web`)이 없으면 웹 앱이 아니라 unknown이 되어 DB 검사가 아예 돌지 않는다.
# 그러면 「DB는 unknown」을 기대하는 시험이 헛돌므로, 웹 의존성을 넣고 웹 앱 전제를 먼저 확인한다(DB 마커와는 무관한 줄이다).
_WEB_DEPENDENCY = {
    "build.gradle": ("dependencies {\n", "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n"),
    "build.gradle.kts": ("dependencies {\n", 'dependencies {\n    implementation("org.springframework.boot:spring-boot-starter-web")\n'),
    "pom.xml": ("<project>", "<project><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies>"),
}


def _java(tmp_path, name: str, text: str):
    if "spring-boot-starter-web" not in text:
        old, new = _WEB_DEPENDENCY[name]
        assert old in text
        text = text.replace(old, new, 1)
    p = analyze_rules(put(tmp_path, {name: text, "src/main/java/a/A.java": SPRING_MAIN}))
    assert (p.kind, p.runtime) == ("web_app", "java")
    return p


def test_a_test_only_testcontainers_postgres_module_is_not_a_runtime_db(tmp_path):
    p = _java(tmp_path, "build.gradle", "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
              "    runtimeOnly 'com.h2database:h2'\n    testImplementation 'org.testcontainers:postgresql'\n}\n")
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


def test_a_version_property_named_after_a_driver_is_not_a_dependency(tmp_path):
    p = _java(tmp_path, "build.gradle", "ext { postgresqlVersion = '42.7.3' }\ndependencies {\n"
              "    implementation 'org.springframework.boot:spring-boot-starter-web'\n}\n")
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


def test_a_test_only_redis_client_is_not_a_runtime_db(tmp_path):
    p = _java(tmp_path, "build.gradle", "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
              "    testImplementation 'redis.clients:jedis:5.1.0'\n}\n")
    assert p.needs.db == "unknown"


def test_compile_only_and_test_runtime_drivers_are_not_runtime_dbs(tmp_path):
    p = _java(tmp_path, "build.gradle", "dependencies {\n    compileOnly 'org.postgresql:postgresql'\n"
              "    testRuntimeOnly 'com.mysql:mysql-connector-j'\n}\n")
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


def test_only_the_runtime_driver_decides_the_engine_when_another_is_test_only(tmp_path):
    p = _java(tmp_path, "build.gradle", "dependencies {\n    runtimeOnly 'org.postgresql:postgresql'\n"
              "    testRuntimeOnly 'com.mysql:mysql-connector-j'\n}\n")
    assert (p.needs.db, p.needs.db_engine) == ("sql", "postgres")


def test_a_maven_test_scoped_driver_is_not_a_runtime_db(tmp_path):
    p = _java(tmp_path, "pom.xml", "<project><dependencies>\n<dependency>\n<groupId>org.postgresql</groupId>\n"
              "<artifactId>postgresql</artifactId>\n<scope>test</scope>\n</dependency>\n</dependencies></project>\n")
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


def test_a_maven_version_property_and_managed_version_are_not_dependencies(tmp_path):
    pom = ("<project>\n<properties><postgresql.version>42.7.3</postgresql.version></properties>\n"
           "<dependencyManagement><dependencies>\n<dependency><groupId>com.mysql</groupId>"
           "<artifactId>mysql-connector-j</artifactId><version>8.3.0</version></dependency>\n"
           "</dependencies></dependencyManagement>\n</project>\n")
    p = _java(tmp_path, "pom.xml", pom)
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


def test_a_maven_driver_used_only_by_a_build_plugin_is_not_a_runtime_db(tmp_path):
    pom = ("<project><build><plugins><plugin><artifactId>flyway-maven-plugin</artifactId><dependencies>\n"
           "<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>\n"
           "</dependencies></plugin></plugins></build></project>\n")
    p = _java(tmp_path, "pom.xml", pom)
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")


def test_runtime_declarations_in_other_forms_are_still_recognised(tmp_path):
    kts = _java(tmp_path / "kts", "build.gradle.kts", "dependencies {\n    runtimeOnly(\"org.postgresql:postgresql:42.7.3\")\n}\n")
    assert (kts.needs.db, kts.needs.db_engine) == ("sql", "postgres")
    old = _java(tmp_path / "old", "build.gradle", "dependencies {\n    compile 'mysql:mysql-connector-java:8.0.33'\n}\n")
    assert (old.needs.db, old.needs.db_engine) == ("sql", "mysql")
    pom = _java(tmp_path / "pom", "pom.xml", "<project><dependencies>\n<dependency>\n<groupId>com.mysql</groupId>\n"
                "<artifactId>mysql-connector-j</artifactId>\n<scope>runtime</scope>\n</dependency>\n</dependencies></project>\n")
    assert (pom.needs.db, pom.needs.db_engine) == ("sql", "mysql")
    assert any(e.field == "needs.db_engine" and "mysql-connector-j" in e.value for e in pom.evidence)


def test_only_the_exact_driver_coordinate_counts_not_an_artifact_with_the_same_name(tmp_path):
    # 실행 구성이라도 아티팩트 이름만 같은 다른 그룹(테스트컨테이너 모듈)은 드라이버가 아니다 — 그룹까지 같아야 한다
    p = _java(tmp_path, "build.gradle", "dependencies {\n    implementation 'org.testcontainers:postgresql:1.19.7'\n}\n")
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")
