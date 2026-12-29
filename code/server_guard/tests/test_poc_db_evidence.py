"""모델이 DB를 확정할 때 댄 줄이 그 DB의 연결 코드나 설정인지(`poc_db_evidence.connects`)."""
from __future__ import annotations

import time
import tomllib

import pytest

from server_guard import poc_db_evidence
from server_guard.poc_db_evidence import connects


def _shows(engine, path, text, *lines, alone=False):
    return connects(engine, path, text, lines or range(1, text.count("\n") + 2), alone=alone)


@pytest.mark.parametrize("engine, path, text, line", [
    ("postgres", "a.py", "import psycopg\nwith psycopg.connect(URL) as conn:", 2),
    ("postgres", "a.py", "import asyncpg\napp.pool = await asyncpg.create_pool(\n    URL)", 2),
    ("postgres", "a.py", "from psycopg2 import connect as go\ngo(URL)", 2),
    ("postgres", "a.py", "from psycopg_pool import (\n    ConnectionPool,\n)\npool = ConnectionPool(URL)", 4),
    ("postgres", "server.js", "var express = require('express'),\n    { Pool } = require('pg');\nvar pool = new Pool({", 3),
    ("postgres", "db.ts", "import pg from 'pg';\nconst pool = new pg.Pool()", 2),
    ("postgres", "db.ts", "import { Pool as P } from \"pg\";\nconst pool = new P()", 2),
    ("postgres", "db.ts", "import postgres from 'postgres';\nconst sql = postgres(url)", 2),
    ("postgres", "x.properties", "spring.datasource.url=jdbc:postgresql://${DB_HOST}:5432/inventory", 1),
    ("postgres", "docker-compose.yml", "environment:\n  DB: \"postgresql+asyncpg://u@db/x\"", 2),
    ("postgres", "schema.prisma", "datasource db {\n  provider = \"postgresql\"", 2),
    ("postgres", "settings.py", "DATABASES = {'default': {\n 'ENGINE': 'django.db.backends.postgresql',", 2),
    ("postgres", "main.go", "db, err := sql.Open(\"postgres\", dsn)", 1),
    ("mysql", "db.js", "const mysql = require('mysql2/promise');\nconst db = mysql.createPool(cfg)", 2),
    ("mysql", "a.py", "import mysql.connector\nmysql.connector.connect(host=H)", 2),
    ("mysql", "app.yml", "url: jdbc:mysql://localhost/x", 1),
    ("mongodb", "db.ts", "import mongoose, { ConnectOptions } from 'mongoose';\nmongoose.connect(this.url)", 2),
    ("mongodb", "server.ts", "const c = new SafeMongooseConnection({\n  mongoUrl: process.env.MONGO_URL ?? '',", 2),
    ("mongodb", "a.py", "from motor.motor_asyncio import AsyncIOMotorClient\nAsyncIOMotorClient(URL)", 2),
    ("mongodb", "x.properties", "spring.data.mongodb.uri=${MONGO}", 1),
    ("redis", "app.py", "from redis import Redis\ng.redis = Redis(host=\"redis\", db=0)", 2),
    ("redis", "a.py", "import redis\ncache = redis.Redis.from_url(os.environ[\"REDIS_URL\"])", 2),
    ("redis", "a.py", "import redis.asyncio as aioredis\naioredis.from_url(u)", 2),
    ("redis", "a.js", "const Redis = require('ioredis');\nconst r = new Redis(6379)", 2),
    ("redis", "A.java", "JedisPool pool = new JedisPool(host);", 1),
    ("redis", "Dockerfile", "ENV REDIS_HOST=cache", 1),
    ("postgres", "a.py", "URL = os.getenv(\"DATABASE_URL\", \"postgresql://app@db/x\")", 1),
    ("postgres", "a.py", "engine = create_engine(\n    f\"postgresql+psycopg://{USER}@db/x\",\n)", 2),
    ("postgres", "a.py", "class Settings(BaseSettings):\n    dsn: str = 'postgres://db/x'", 2),
    ("postgres", "a.js", "const url = process.env.DATABASE_URL || 'postgres://db/x'", 1),
    ("postgres", "a.js", "app.listen(80, () => {\n  const url = 'postgres://db/x'\n})", 2),                  # 함수 몸통은 바깥 호출의 인수가 아니다
    ("postgres", "a.ts", "TypeOrmModule.forRoot({\n  type: 'postgres',\n  url: 'postgres://db/x' })", 3),
    ("postgres", "a.ts", "TypeOrmModule.forRoot({\n  type: 'postgres' })", 2),
    ("postgres", "a.js", "app.listen(80, () => {\n  const main = 'postgres://db/x'\n})", 2),
    ("postgres", "a.js", "console.log(() => { x() })\nconst url = 'postgres://db/x'", 2),                     # 몸통이 끝나면 바깥 호출도 끝난다
    ("postgres", "a.py", "url = given or 'postgres://db/x'", 1),
    ("postgres", "a.py", "url = given if given else 'postgres://db/x'", 1),
    ("postgres", "A.java", "Connection c = DriverManager.getConnection(\"jdbc:postgresql://db/x\", u, p);", 1),
    ("postgres", "A.java", "config.setJdbcUrl(\"jdbc:postgresql://db/x\");", 1),
    ("postgres", "x.json", "{\n  \"url\": \"postgres://db/x\"\n}", 2),
    ("redis", "a.py", "url = os.environ[\"REDIS_URL\"]", 1),
    ("redis", "a.py", "REDIS_HOST = 'cache'", 1),
    ("redis", "a.py", "REDIS_URL: str = f\"redis://{os.getenv('HOST', 'cache')}\"", 1),
    ("redis", "a.py", "REDIS_URL = build(HOST, PORT)", 1),
    ("redis", "a.py", "REDIS_HOST = f\"{os.getenv('HOST', 'cache')}\"", 1),
    ("postgres", "a.py", "context_url = 'postgres://db/x'", 1),
    ("redis", "A.java", "@Value(\"${spring.data.redis.host}\") String host;", 1),
    ("postgres", "x.properties", "spring.datasource.url jdbc:postgresql://db/x", 1),                       # 공백도 구분자다
    ("postgres", "x.properties", "spring.datasource.url : jdbc:postgresql://db/x", 1),
    ("redis", "x.properties", "spring.data.redis.host\tcache", 1),
    ("redis", "Dockerfile", "ENV REDIS_HOST cache", 1),
    ("postgres", "Dockerfile", "ENV DATABASE_URL postgres://db/x", 1),
    ("postgres", "a.py", "url = f\"postgresql://{os.getenv('DB_HOST')}/x\"", 1),                              # 끼워 넣은 값 안의 따옴표와 공백
    ("postgres", "a.py", "url = f\"postgresql://{os.getenv('DB_USER', 'app')}@{cfg['db']['host']}/x\"", 1),
    ("postgres", "a.py", "engine = create_engine(f\"postgresql://{os.environ['DB_HOST']}/x\")", 1),
    ("postgres", "a.js", "const url = `postgres://${process.env['DB_HOST'] || \"db\"}/x`", 1),
    ("postgres", "a.js", "const url = `postgres://${pick({ a: 'x' })}/x`", 1),
    ("postgres", "a.kt", "val url = \"postgres://${cfg.host}/x\"", 1),
    ("postgres", "a.py", "url = 'postgres://{host/x'", 1),
    ("h2", "x.properties", "spring.datasource.url=jdbc:h2:mem:x", 1),
    ("postgres", "x.json", "{\n  \"redis\": 1,\n  \"db.type\": \"postgres\",\n}", 3),
    ("redis", "x.json", "{\n  \"redis_url\": \"cache\"\n}", 2),
    ("postgres", "x.yml", "  - DATABASE_URL=postgres://db/x", 1),
    ("postgres", "x.yml", "  - \"DATABASE_URL=postgres://db/x\"", 1),
    ("postgres", "x.yml", "\"url\": 'postgres://db/x'   # 운영", 1),
    ("redis", "x.yml", "url: ${REDIS_URL:?REDIS_URL is required}", 1),
    ("redis", "x.yml", "url: ${REDIS_URL:-redis://${HOST:-cache}:6379}", 1),
    ("postgres", "x.yml", "db:\n  type: postgres", 2),
    ("postgres", "x.yml", "steps: |\n  echo\nurl: postgres://db/x", 3),                                     # 여러 줄 글이 끝난 뒤
    ("postgres", "x.toml", "url = \"postgres://db/x\"", 1),
    ("postgres", "x.xml", "<property name=\"url\" value=\"jdbc:postgresql://db/x\"/>", 1),
    ("postgres", "x.xml", "<property name=\"url\"\n    value='jdbc:postgresql://db/x'/>", 2),
    ("postgres", "x.xml", "<dataSource url=\"jdbc:postgresql://db/x\">", 1),
    ("postgres", "x.xml", "<property value=\"jdbc:postgresql://db/x\" name=\"url\"/>", 1),  # 값을 받는 이름은 구조로 찾는다
    ("postgres", "x.xml", "<property name=\"url\" value=\"jdbc:postgresql://db/x\" title=\"운영\"/>", 1),
    ("postgres", "x.xml", "<property name=\"type\" value=\"postgres\"/>", 1),
    ("redis", "x.xml", "<entry key=\"redis.host\"\n  value=\"cache\"/>", 2),
    ("postgres", "x.xml", "<r><example url=\"a\"/>\n<dataSource url=\"jdbc:postgresql://db/x\"/></r>", 2),
    ("postgres", "x.xml", "<r><examples><a url=\"b\"/></examples><dataSource url=\"jdbc:postgresql://db/x\"/></r>", 1),
    ("postgres", "x.yml", "stores:\n  - note: |\n      예시\n    url: postgres://db/x", 4),
    ("postgres", "x.yml", "stores:\n  - |\n    예시\n  - url: postgres://db/x", 4),
    ("postgres", "x.yml", "a:\n  - - note: >-\n        예시\n      url: postgres://db/x", 4),
    ("postgres", "x.yml", "note: \"예시\n  끝\"\nurl: postgres://db/x", 3),
    ("postgres", "x.yml", "examples:\n  - a: 1\ndb:\n  url: postgres://db/x", 4),
    ("postgres", "x.yml", "services:\n  docs:\n    environment:\n      DATABASE_URL: postgres://db/x", 4),  # 이름이 docs인 서비스의 실제 설정
    ("postgres", "x.yml", "- name: DATABASE_URL\n  value: postgres://db/x", 2),
    ("redis", "x.yml", "- name: REDIS_HOST\n  value: cache", 2),
    ("redis", "x.yml", "- name: EXAMPLE\n- value: cache\n  name: REDIS_HOST", 2),
    ("postgres", "x.json", "{\n  \"examples\": {\"a\": 1},\n  \"url\": \"postgres://db/x\"\n}", 3),
    ("postgres", "x.toml", "[examples]\na = 1\n[db]\nurl = \"postgres://db/x\"", 4),
    ("postgres", "x.ini", "[db]\n  user = a\n  url = postgres://db/x", 3),
    ("postgres", "x.properties", "a=C:\\\\\nurl=postgres://db/x", 2),  # 짝수 개의 역슬래시는 이어 쓰기가 아니다
    ("postgres", "Dockerfile", "RUN a \\\n  b\nENV DATABASE_URL=postgres://db/x", 3),
    ("postgres", "a.js", "const stores = [{ label: 'primary', url: 'postgres://db/x' }];", 1),
    ("postgres", "a.js", "const stores = [{ label: 'primary', name: 'a', url: 'postgres://db/x' }];", 1),
    ("postgres", "a.py", "stores = {'label': 'primary', 'url': 'postgres://db/x'}", 1),
    ("postgres", "a.py", "s = Store(label='primary', url='postgres://db/x')", 1),
    ("postgres", "a.py", "s = Store({'label': 1}, url='postgres://db/x')", 1),
    ("postgres", "a.py", "if message: url = 'postgres://db/x'", 1),
    ("postgres", "a.js", "switch (a) { case 'text': url = 'postgres://db/x' }", 1),
    ("postgres", "a.jsx", "<Db label='a' url='postgres://db/x' />", 1),
    ("postgres", "a.py", "help: str\nurl: str = 'postgres://db/x'", 2),
    ("postgres", "a.js", "const help = 1\nconst url =\n  'postgres://db/x'", 3),
    ("postgres", "a.js", "const env = [{ name: 'DATABASE_URL', value: 'postgres://db/x' }]", 1),
    ("postgres", "a.py", "url: Dict[str, str] = 'postgres://db/x'", 1),
    ("postgres", "a.py", "import a\nif x:\n    url = 'postgres://db/x'", 3),
    ("postgres", "a.py", "help = 'a'\n\nurl = 'postgres://db/x'", 3),
    ("postgres", "a.js", "const help = () => { return 1 }\nconst url = 'postgres://db/x'", 2),
    ("postgres", "a.js", "function help() {\n  const url = 'postgres://db/x'\n}", 2),
    ("postgres", "a.js", "const help = { a: 1 }\nconst url = 'postgres://db/x'", 2),
    ("postgres", "a.js", "const help = [1]\nconst url = 'postgres://db/x'", 2),
    ("postgres", "a.js", "const help = `a\nb`\nconst url = 'postgres://db/x'", 3),
    ("postgres", "a.py", "class A:\n    label: str = 'a'\n    url: str = 'postgres://db/x'", 3),
    ("postgres", "A.java", "String help = \"a\"; String url = \"jdbc:postgresql://db/x\";", 1),
    ("postgres", "a.ts", "class A { help = 1; url = 'postgres://db/x' }", 1),
    ("postgres", "a.py", "x = dict(help=f(1, 2), url='postgres://db/x')", 1),
    ("postgres", "a.js", "f({ help: g(1), url: 'postgres://db/x' })", 1),
    ("postgres", "a.js", "const help = a\n  .b()\nconst url = 'postgres://db/x'", 3),
    ("postgres", "a.kt", "val help = 1\nval url = \"postgres://db/x\"", 2),
    ("postgres", "a.js", "if (help) {\n url = 'postgres://db/x' }", 2),
    ("postgres", "a.js", "const message = 1; module.exports = { url: 'postgres://db/x' }", 1),
    ("postgres", "a.yml", "message: a\nerror: b\nurl: postgres://db/x", 3),
    ("postgres", "a.yml", "a: '예시'\nurl: postgres://db/x", 2),
    ("postgres", "a.yml", "a: it's\nurl: postgres://db/x", 2),
    ("postgres", "a.yml", "a: \"x\" \nb: [\n 1]\nurl: postgres://db/x", 4),
    ("postgres", "a.json", "{\n \"example\": \"a\",\n \"url\": \"postgres://db/x\"\n}", 3),
    ("postgres", "a.xml", "<r><example/>\n<a url='jdbc:postgresql://db/x'/></r>", 2),
    ("postgres", "a.xml", "<r><example>a</example>\n<a url='jdbc:postgresql://db/x'/></r>", 2),
    ("postgres", "a.ini", "[a]\nx=1\n[db]\nurl=postgres://db/x", 4),
    ("postgres", "a.xml", "<r><example a=\"b\"/>\n<d url=\"jdbc:postgresql://db/x\"/>\n<example>a</example></r>", 2),
    ("postgres", "a.ini", "[a]\nx = 1\n[db]\n  url = postgres://db/x", 4),
    ("postgres", "a.yml", "- value: postgres://db/x\n- name: EXAMPLE", 1),
    ("postgres", "a.py", "help = connect('postgres://db/x')", 1),
    ("postgres", "a.js", "if (a) { help = 1 } url = 'postgres://db/x'", 1),
    ("postgres", "x.xml", "<?app hint='a'?>\n<!DOCTYPE r [<!ELEMENT r ANY>]>\n<r><s url=\"jdbc:postgresql://db/x\"/></r>", 3),
    ("postgres", "x.xml", "<r t='한글'>글\n<s\n  url=\"jdbc:postgresql://db/x?a=1&amp;b=2\"/></r>", 3),
    ("postgres", "x.yml", "display:\n  name: example\nvalue: postgres://db/x", 3),
    ("postgres", "x.yml", "- name: DATABASE_URL\n  # 설명\n  required: true\n  value: postgres://db/x", 4),
    ("postgres", "x.yml", "a: \"x # y\"\nurl: postgres://db/x", 2),
    ("postgres", "x.yml", "a:\n  note: b # it's\n# 주석\n  url: postgres://db/x", 4),
    ("postgres", "x.yml", "examples:\n  a: 1\n---\nurl: postgres://db/x", 4),
    ("postgres", "x.yml", "a: !!str |\n  글\nurl: postgres://db/x", 3),
    ("postgres", "x.yml", "a: x |\nurl: postgres://db/x", 2),
    ("postgres", "x.json", "{\n  // 주석\n  \"a\": [1, 2,],\n  \"url\": \"postgres://db/x\", /* 끝 */\n}", 4),
    ("postgres", "x.json", "{\n  \"display\": {\"name\": \"example\"},\n  \"value\": \"postgres://db/x\"\n}", 3),
    ("postgres", "x.toml", "[[env]]\nname = \"DATABASE_URL\"\nvalue = \"postgres://db/x\"  # 운영", 3),
    ("postgres", "x.toml", "db.url = \"postgres://db/x\"", 1),
    ("postgres", "x.ini", "user = a\n[db]\n  a = 1\n  url = postgres://db/x", 4),
    ("postgres", "Dockerfile", "LABEL description=\"Example: <<EOF\"\nENV DATABASE_URL=postgres://db/x", 2),
    ("postgres", "Dockerfile", "RUN echo \"use <<EOF\"\nENV DATABASE_URL=postgres://db/x", 2),
    ("postgres", "Dockerfile", "RUN echo $((1 << 3))\nENV DATABASE_URL=postgres://db/x", 2),
    ("postgres", "Dockerfile", "RUN cat <<A <<-'B'\na\nA\nb\nB\nENV DATABASE_URL=postgres://db/x", 6),
    ("redis", "Dockerfile", "ENV REDIS_HOST=cache\n# 주석 \\\nENV A=b", 1),
    ("postgres", "a.py", "s = Store(url=(given or 'postgres://db/x'))", 1),
    ("postgres", "a.py", "s = Store(url=((a if b else 'postgres://db/x')))", 1),
    ("postgres", "a.py", "help = (Store(url='postgres://db/x'))", 1),
    ("cassandra", "app.yml", "cassandra_hosts: a\ncassandra_host: b", 2),                        # 표에 없는 DB도 이름이 든 접속 설정이면 받는다
    # 여러 줄에 걸친 구조에서도 실제 항목은 놓치지 않는다
    ("postgres", "a.json", '{\n"name": "label",\n"url": "postgres://db/x"\n}', 3),
    ("redis", "a.properties", "tip=a \\\n#x\nredis.url=redis://c", 3),
    ("redis", "Dockerfile", "ENV TIP <<EOF\nENV REDIS_URL redis://c", 2),
    ("redis", "a.yml", "- name: REDIS_URL\n# 설명\n  value: cache", 3),
    ("redis", "a.yml", "- name: REDIS_URL\n{{ if x }}\n  value: cache", 3),
    ("redis", "a.yml", "example:\n  a: 1\n---\n  redis_url: redis://c", 4),
    ("redis", "a.yml", "- example: 1\n- redis_url: redis://c", 2),
    ("postgres", "a.yml", "url: postgres://db/x  # 운영", 1),
    ("postgres", "a.js", "const sample = () => {\n  [new Client('postgres://db/x')].map(run);\n}", 2),
])
def test_a_connection_of_that_database_is_shown(engine, path, text, line):
    assert _shows(engine, path, text, line)


POOL = "const { Pool } = require('pg');\nconst mysql = require('mysql2');\nnew Pool(cfg);\nmysql.createPool(cfg);"


@pytest.mark.parametrize("engine, path, text, line", [
    ("postgres", "Dockerfile", "FROM eclipse-temurin:21-jdk", 1),
    ("postgres", "docker-compose.yml", "db:\n  image: postgres:16", 2),
    ("postgres", "docker-compose.yml", "environment:\n  POSTGRES_USER: app", 2),
    ("postgres", "docker-compose.yml", "environment:\n  POSTGRES_HOST_AUTH_METHOD: trust", 2),
    ("postgres", "a.py", "import psycopg", 1),
    ("redis", "a.py", "from redis import Redis", 1),
    ("redis", "a.py", "from app.config import redis_url", 1),
    ("redis", "a.ts", "import { redisUrl } from './config'", 1),
    ("postgres", "server.js", "const { Pool } = require('pg');", 1),
    ("postgres", "db.js", POOL, 4),                                                                 # 다른 DB의 연결
    ("mysql", "db.js", POOL, 3),
    ("redis", "x.properties", "spring.datasource.url=jdbc:postgresql://db/x", 1),
    ("postgres", "a.js", "const { Pool } = require('./workers');\nnew Pool(4)", 2),                  # 드라이버에서 온 이름이 아니다
    ("postgres", "a.py", "import psycopg\nraise psycopg.OperationalError()", 2),
    ("postgres", "a.py", "import psycopg\nprint('psycopg.connect(URL) failed')", 2),                    # 글자로만 적은 호출
    ("postgres", "a.js", "const pg = require('pg');\nlog(`use pg.connect(url)`)", 2),
    ("mongodb", "a.ts", "import mongoose from 'mongoose';\nexport default mongoose.model('B', S)", 2),
    ("postgres", "a.py", "import psycopg\n# psycopg.connect(URL)", 2),
    ("postgres", "a.py", "\"\"\"\npostgres://u@db/x\n\"\"\"", 2),
    ("postgres", "a.js", "const pg = require('pg');\n// new pg.Pool()\n/* postgres://db */", 0),
    ("postgres", "app.yml", "# url: postgres://db/x", 1),
    ("postgres", "pom.xml", "<url>jdbc:postgresql://db/x</url>", 1),
    ("postgres", "README.md", "DATABASE_URL=postgres://db/x", 1),
    ("postgres", "requirements.txt", "psycopg[binary] @ postgres://x", 1),
    ("postgres", "tests/conftest.py", "import psycopg\npsycopg.connect(URL)", 2),
    ("redis", "package.json", "\"redis\": \"^4\"", 1),
    ("postgres", "x.properties", "  ! spring.datasource.url=jdbc:postgresql://db/x", 1),                    # 파일마다 다른 주석
    ("postgres", "x.ini", "; url = postgres://db/x", 1),
    ("postgres", "x.kts", "// val url = \"postgres://db/x\"", 1),
    ("postgres", "x.sql", "-- postgres://db/x", 1),                                                         # 주석 규칙을 모르는 파일
    ("postgres", "x.php", "# $url = 'postgres://db/x'", 1),
    ("postgres", ".env.example", "DATABASE_URL=postgres://db/x", 1),
    ("postgres", "A.java", "log.info(\"jdbc:postgresql://db/x\");", 1),                                     # 안내·오류 문구
    ("postgres", "A.java", "log.info(\n    \"example\",\n    \"jdbc:postgresql://db/x\");", 3),
    ("postgres", "a.py", "logger.info('postgres://db/x')", 1),
    ("postgres", "a.py", "logger.info('at', url='postgres://db/x')", 1),
    ("postgres", "a.py", "raise ValueError('postgres://db/x')", 1),
    ("postgres", "a.py", "help_text = 'set it to postgres://db/x'", 1),
    ("postgres", "a.py", "help_text = 'postgres://db/x is the default'", 1),
    ("postgres", "a.py", "show('postgres://db/x')", 1),
    ("postgres", "a.js", "console.log({ url: 'postgres://db/x' })", 1),
    ("postgres", "a.js", "console.log(`postgres://db/x`)", 1),
    ("redis", "a.py", "print('REDIS_URL is not set')", 1),
    ("redis", "a.py", "print(os.environ['REDIS_URL'])", 1),
    ("redis", "a.py", "logger.info(REDIS_URL)", 1),
    ("redis", "a.py", "if redis_url == 'x':", 1),
    ("postgres", "Dockerfile", "RUN echo postgres://db/x", 1),
    ("postgres", "Dockerfile", "url=postgres://db/x", 1),
    ("postgres", "pyproject.toml", "url = 'postgres://db/x'", 1),
    ("postgres", "a.py", "start = \"Try url='postgres://db/x'\"\nprint(start)", 1),                            # 안내 문구 안의 설정 모양
    ("postgres", "a.py", "start = \"Try 'postgres://db/x'\"", 1),
    ("postgres", "a.js", "const start = `Try { url: 'postgres://db/x' }`", 1),
    ("postgres", "a.js", "const start = \"set type: 'postgres'\"", 1),
    ("postgres", "a.go", "start := `sql.Open(\"postgres\", dsn)`", 1),
    ("redis", "a.py", "start = \"use os.environ['REDIS_URL']\"", 1),
    ("redis", "a.js", "const start = \"add 'REDIS_URL': 'x'\"", 1),
    ("postgres", "x.json", "{\"start\": \"postgres://db/x 형식으로 적습니다\"}", 1),                            # 여러 값을 한 줄에 쓴 JSON은 후보로 남긴다
    ("postgres", "x.json", "{\"db\": {\"url\": \"postgres://db/x\"}, \"port\": 1}", 1),
    ("redis", "x.json", "{\"a\": 1, \"redis_url\": \"cache\"}", 1),
    ("postgres", "a.py", "start = f\"postgresql://{os.getenv('DB_HOST')}/x 형식으로 적습니다\"", 1),
    ("postgres", "a.py", "start = f\"{name}: postgresql://{os.getenv('DB_HOST')}/x\"", 1),
    ("postgres", "a.py", "logger.info(f\"postgresql://{os.getenv('DB_HOST')}/x\")", 1),
    ("postgres", "a.js", "const start = `postgres://${process.env['DB_HOST']}/x 를 씁니다`", 1),
    ("postgres", "x.json", "{\"start\": \"use {\\\"url\\\": \\\"postgres://db/x\\\"}\"}", 1),
    ("postgres", "x.json", "{\"start\":\"예시는 value=postgres://db/x\",\"port\":1}", 1),                     # 값 안에 적힌 설정 모양은 어느 파일에서도 받지 않는다
    ("postgres", "x.json", "{\n  \"start\": \"value=postgres://db/x\"\n}", 2),
    ("postgres", "x.json", "{\n  \"start\": \"type: postgres\"\n}", 2),
    ("postgres", "x.yml", "start: 예시는 value=postgres://db/x", 1),
    ("postgres", "x.yml", "start: \"set type: postgres\"", 1),
    ("postgres", "x.yml", "start: value=postgres://db/x", 1),
    ("redis", "x.yml", "start: ${REDIS_URL} 를 적습니다", 1),
    ("postgres", "x.yml", "start: |\n  url: postgres://db/x", 2),                                           # 여러 줄 글 안의 줄
    ("postgres", "x.yml", "a:\n  - start: >-\n      예시\n\n      url: postgres://db/x", 5),
    ("postgres", "x.toml", "start = \"\"\"\nurl = 'postgres://db/x'\n\"\"\"", 2),
    ("postgres", "x.toml", "start = \"set value=postgres://db/x\"", 1),
    ("postgres", "x.toml", "db = { url = \"postgres://db/x\" }", 1),
    ("postgres", "x.properties", "start=value=postgres://db/x", 1),
    ("postgres", "x.properties", "start=type=postgres", 1),
    ("postgres", "x.xml", "<note>value=postgres://db/x</note>", 1),
    ("postgres", "x.xml", "<note start=\"value='postgres://db/x'\"/>", 1),
    ("postgres", "Dockerfile", "ENV START=\"value=postgres://db/x\"", 1),
    ("postgres", "x.json", "{\n  \"url\": \"postgres://db/x\", \"a\": 1\n}", 2),
    ("postgres", "x.xml", "예시 value=\"jdbc:postgresql://db/x\"", 1),
    ("postgres", "x.properties", "jdbc:postgresql://db/x", 1),                                             # 이름 없이 주소만 적은 줄
    ("postgres", "x.yml", "url: \"postgres://db/x", 1),                                                     # 닫히지 않은 따옴표
    ("postgres", "x.yml", "start: postgres", 1),
    ("redis", "x.properties", "redis.url.max=3", 1),
    ("redis", "x.properties", "redis.url=", 1),
    ("redis", "x.yml", "redis_url: \"\"", 1),
    ("postgres", "a.go", "start := `postgres://${여기에 주소}/x`", 1),
    ("postgres", "a.jsx", "<input placeholder='postgres://db/x' />", 1),                                    # 안내용 이름에 넣은 값
    ("postgres", "a.py", "help = 'postgres://db/x'", 1),
    ("postgres", "a.py", "tip = 'postgres://db/x'", 1),
    ("postgres", "a.py", "urlHelp: str = 'postgres://db/x'", 1),
    ("postgres", "a.py", "x = Field(description='postgres://db/x')", 1),
    ("postgres", "a.py", "x = Field(examples=['postgres://db/x'])", 1),
    ("postgres", "x.yml", "example: postgres://db/x", 1),
    ("postgres", "x.xml", "<field title=\"jdbc:postgresql://db/x\"/>", 1),
    ("redis", "a.py", "REDIS_URL_HELP = '주소'", 1),
    ("redis", "a.py", "ERRORS = {'REDIS_URL': 'REDIS_URL이 없습니다'}", 1),                                 # 값이 문장이다
    ("redis", "a.js", "const messages = { redis_url: '주소를 적으세요' }", 1),
    ("redis", "a.py", "REDIS_URL = 'Set the address first'", 1),
    ("redis", "x.yml", "redis_url: 주소를 적으세요", 1),
    ("redis", "x.yml", "redis_url:", 1),                                                                    # 값이 없다
    ("postgres", "x.sh", "cat <<EOF\nDATABASE_URL=postgres://db/x\nEOF", 2),
    ("postgres", "a.py", "start = 'postgresql://{여기에 서버 주소를 입력하세요}/x'", 1),                       # 값을 끼워 넣는 문자열이 아니다
    ("postgres", "a.py", "start = r'postgresql://{여기에 주소}/x'", 1),
    ("postgres", "a.py", "start = f'postgresql://{{여기에 주소}}/x'", 1),
    ("postgres", "a.py", "url = 'postgres://{{ host }}/x'", 1),
    ("postgres", "a.js", "const start = 'postgres://${여기에 주소}/x'", 1),
    ("postgres", "a.js", "const start = `postgres://{여기에 주소}/x`", 1),
    ("postgres", "a.js", "const start = `postgres://\\${여기에 주소}/x`", 1),
    ("postgres", "A.java", "String start = \"postgres://${여기에 주소}/x\";", 1),
    ("postgres", "x.yml", "start: \"Try url=postgres://db/x\"", 1),
    ("postgres", "x.yml", "use postgres://db/x", 1),                                                        # 공백으로 가르지 않는 파일
    ("postgres", "x.yml", "start: 'x, \"url\": \"postgres://db/x\"'", 1),
    ("postgres", "x.properties", "start Try url=postgres://db/x", 1),
    ("postgres", "x.yml", "name: a\nurl: postgres://db/x", 1),
    ("postgres", "a.js", "throw 'postgres://db/x'", 1),
    ("redis", "a.py", "usage = 'run with redis_url=x'", 1),
    ("postgres", "x.yml", "run: echo use postgres://db/x", 1),
    ("postgres", "x.sh", "echo url=postgres://db/x", 1),
    ("postgres", "a.js", "console.log(a, () => { x() }, 'postgres://db/x')", 1),
    ("postgres", "a.py", "show_url('postgres://db/x')", 1),
    ("redis", "x.yml", "note: set REDIS_URL first", 1),
    ("postgres", "x.xml", "<property value=\"jdbc:postgresql://db/x\" name=\"example\"/>", 1),  # 값을 받는 이름이 안내용이다
    ("postgres", "x.xml", "<property name=\"example\"\n  value=\"jdbc:postgresql://db/x\"/>", 2),
    ("postgres", "x.xml", "<property\n  value=\"jdbc:postgresql://db/x\"\n  name=\"example\"/>", 2),
    ("postgres", "x.xml", "<entry key=\"help\" value=\"jdbc:postgresql://db/x\"/>", 1),
    ("postgres", "x.xml", "<description value=\"jdbc:postgresql://db/x\"/>", 1),
    ("postgres", "x.xml", "<field name=\"a\" placeholder=\"jdbc:postgresql://db/x\"/>", 1),
    ("postgres", "x.xml", "<example>\n  <property name=\"url\" value=\"jdbc:postgresql://db/x\"/>\n</example>", 2),
    ("postgres", "x.xml", "<a><![CDATA[\n<b url=\"jdbc:postgresql://db/x\"/>\n]]></a>", 2),
    ("redis", "x.xml", "<property name=\"redis.url.help\" value=\"cache\"/>", 1),
    ("postgres", "x.yml", "stores:\n  - note: |\n      url: postgres://db/x\n    a: 1", 3),
    ("postgres", "x.yml", "- |\n  url: postgres://db/x", 2),
    ("postgres", "x.yml", "note: \"예시\n  url: postgres://db/x\n  끝\"", 2),
    ("postgres", "x.yml", "note: '예시는 it''s\n  url: postgres://db/x\n  끝'", 2),
    ("postgres", "x.yml", "example:\n  url: postgres://db/x", 2),
    ("postgres", "x.yml", "examples:\n- url: postgres://db/x", 2),
    ("postgres", "x.yml", "examples:\n\n  - a:\n      url: postgres://db/x", 4),
    ("postgres", "x.yml", "- name: EXAMPLE\n  value: postgres://db/x", 2),
    ("postgres", "x.yml", "- value: postgres://db/x\n  name: EXAMPLE", 1),
    ("postgres", "x.json", "{\n  \"example\": {\n    \"url\": \"postgres://db/x\"\n  }\n}", 3),
    ("postgres", "x.json", "{\n  \"examples\":\n  [\n    {\"a\": {}},\n    \"url\": \"postgres://db/x\"\n  ]\n}", 5),
    ("postgres", "x.json", "{\n  \"name\": \"example\",\n  \"value\": \"postgres://db/x\"\n}", 3),
    ("postgres", "x.toml", "[examples.db]\nurl = \"postgres://db/x\"", 2),
    ("postgres", "x.ini", "[example]\nurl = postgres://db/x", 2),
    ("postgres", "x.ini", "note = 예시\n  url = postgres://db/x", 2),
    ("postgres", "x.properties", "docs.example.url=jdbc:postgresql://db/x", 1),
    ("postgres", "x.properties", "note=예시 \\\nurl=postgres://db/x", 2),
    ("postgres", "Dockerfile", "RUN echo \\\nENV url=postgres://db/x", 2),
    ("postgres", "Dockerfile", "RUN cat <<EOF\nENV url=postgres://db/x\nEOF", 2),
    ("postgres", "a.js", "const a = [{ url: 'x', label: 'postgres://db/x' }];", 1),
    ("postgres", "a.js", "const a = { example: { url: 'postgres://db/x' } };", 1),
    ("postgres", "a.py", "examples = [{'url': 'postgres://db/x'}]", 1),
    ("postgres", "a.js", "const a = { name: 'example', value: 'postgres://db/x' }", 1),
    ("postgres", "a.js", "const a = { value: 'postgres://db/x', name: 'example' }", 1),
    ("postgres", "a.py", "help = given or 'postgres://db/x'", 1),
    ("postgres", "a.js", "const help = a ? b : 'postgres://db/x'", 1),
    ("postgres", "a.js", "const help =\n  'postgres://db/x'", 2),
    ("postgres", "a.py", "help = ('postgres://db/x')", 1),
    ("postgres", "a.jsx", "const a = <input name='url' placeholder='postgres://db/x' />", 1),
    ("postgres", "a.jsx", "const a = <input placeholder={'postgres://db/x'} />", 1),
    ("postgres", "A.java", "private static final String HELP = \"jdbc:postgresql://db/x\";", 1),
    ("postgres", "a.ts", "const help: Record<string> = 'postgres://db/x'", 1),
    ("redis", "a.py", "examples = {'redis_url': 'cache'}", 1),
    ("postgres", "a.py", "label = ((given or 'postgres://db/x'))", 1),
    ("postgres", "a.py", "s = Store(dsn=a == 'postgres://db/x')", 1),
    ("postgres", "a.py", "s = Store(url=show('postgres://db/x'))", 1),
    ("postgres", "x.yml", "- name: 'it''s example'\n  value: postgres://db/x", 2),
    ("postgres", "x.xml", "<?app hint='<setting url=\"jdbc:postgresql://db/x\"/>'?>\n<settings/>", 1),
    ("postgres", "x.xml", "<!DOCTYPE a [<!ATTLIST a b CDATA '<s url=\"jdbc:postgresql://db/x\"/>'>]>\n<a/>", 1),
    ("postgres", "x.xml", "<!DOCTYPE a [<!ENTITY u \"jdbc:postgresql://db/x\">]>\n<a url=\"&u;\"/>", 2),
    ("postgres", "x.xml", "<a b='<s url=\"jdbc:postgresql://db/x\"/>'/>", 1),
    ("postgres", "x.yml", "- name: EXAMPLE\n  # 설명\n  required: true\n  value: postgres://db/x", 4),
    ("postgres", "x.yml", "- value: postgres://db/x\n  required: true\n  name: EXAMPLE", 1),
    ("redis", "x.yml", "redis_url: |\n  글", 1),
    ("redis", "x.yml", "redis_url: ~", 1),
    ("postgres", "x.yml", "example:\n{{- if .Values.a }}\n  url: postgres://db/x", 3),
    ("postgres", "x.json", "{\n  \"value\": \"postgres://db/x\",\n  \"a\": 1,\n  \"name\": \"example\"\n}", 2),
    ("postgres", "x.json", "{\n  \"url\": \"postgres://db/x\"", 2),
    ("postgres", "x.toml", "[[env]]\nvalue = \"postgres://db/x\"\nname = \"example\"", 2),
    ("postgres", "x.toml", "url = \"postgres://db/x\"\n= 1", 1),
    ("postgres", "x.ini", "[a]\nnote = b\n; 주석\n  url = postgres://db/x", 4),
    ("postgres", "x.properties", "note=a \\\n#b \\\nurl=postgres://db/x", 3),
    ("postgres", "Dockerfile", "RUN echo \\\n# 주석\n\nENV url=postgres://db/x", 4),
    ("postgres", "Dockerfile", "RUN a \\\n  && cat <<-'EOF'\nENV url=postgres://db/x\nEOF", 3),
    ("postgres", "Dockerfile", "COPY <<EOF /a\nENV url=postgres://db/x\nEOF", 2),
    ("postgres", "a.json", "{\n  \"examples\": {\n    \"a\": {\n      \"url\": \"postgres://db/x\"", 4),
    ("postgres", "a.ini", "note = a\n  b\n  url = postgres://db/x", 3),
    ("postgres", "a.py", "title = ('postgres://db/x')", 1),
    ("postgres", "a.py", "title = ['postgres://db/x']", 1),
    ("postgres", "a.py", "a = 1\nhelp = f(1) or 'postgres://db/x'", 2),
    ("redis", "a.xml", "<property name=\"redis.url\" value=\"\"/>", 1),
    ("postgres", "a.yml", "a: 1\nexample: {url: postgres://db/x}", 2),
    ("postgres", "a.yml", "x-example:\n  url: postgres://db/x", 2),
    ("postgres", "a.js", "const a = {help: {deep: [{url: 'postgres://db/x'}]}}", 1),
    ("postgres", "a.js", "const label = 'a', tip = 'postgres://db/x'", 1),
    ("postgres", "a.py", "def f(a, help='postgres://db/x'):", 1),
    ("postgres", "a.py", "d['help'] = 'postgres://db/x'", 1),
    ("postgres", "a.js", "obj.help = 'postgres://db/x'", 1),
    ("postgres", "a.go", "help := \"postgres://db/x\"", 1),
    ("postgres", "a.ts", "class A {\n  help = 'postgres://db/x'\n}", 2),
    ("postgres", "a.kt", "val help: String = \"postgres://db/x\"", 1),
    ("postgres", "a.py", "help = (\n  'postgres://db/x'\n)", 2),
    ("postgres", "a.py", "help = given if given else 'postgres://db/x'", 1),
    ("postgres", "a.py", "help = url = 'postgres://db/x'", 1),
    ("postgres", "a.xml", "<a name='example' default='jdbc:postgresql://db/x'/>", 1),
    ("postgres", "a.xml", "<ns:example>\n<a url='jdbc:postgresql://db/x'/></ns:example>", 2),
    ("postgres", "a.prisma", "datasource db {\n  help = \"postgres://db/x\"\n}", 2),
    ("postgres", "a.py", "x = {'examples': ['a', {'url': 'postgres://db/x'}]}", 1),
    ("postgres", "a.py", "p.add_argument('--db', default='postgres://db/x', help='a')", 1),
    # 여러 줄에 걸친 글과 예시 안의 줄은 실제 항목이 아니다
    ("redis", "Dockerfile", "RUN cat <<A <<B\nA\nENV REDIS_URL=redis://c\nB", 3),
    ("redis", "Dockerfile", "RUN echo \\ \nENV REDIS_URL=redis://c", 2),
    ("redis", "a.yml", 'note: "a\n  b\n  redis_url: redis://c\n  d"', 3),
    ("redis", "a.yml", "example:\n  - REDIS_URL=redis://c", 2),
    ("postgres", "a.yml", "url: \"postgres://db/x\" 'y'", 1),
    ("postgres", "a.properties", "db.url=postgres://db/x\nname=a", 2),
    ("postgres", "a.properties", 'db.url="postgres://db/x', 1),
])
def test_a_line_that_is_not_its_connection_is_not_enough(engine, path, text, line):
    assert not _shows(engine, path, text, *([line] if line else []))
    assert not _shows(engine, path, text, *([line] if line else []), alone=True)


@pytest.mark.parametrize("path, line", [
    ("x.properties", "spring.datasource.url=${DB_URL}"), ("x.properties", "spring.datasource.url ${DB_URL}"), ("a.py", "engine = create_engine(url)"), ("a.py", "engine = sa.create_async_engine(url)"),
    ("a.py", "url = os.environ['DATABASE_URL']"), ("A.java", "DriverManager.getConnection(url)"), ("a.js", "new Sequelize(process.env.DATABASE_URL)"),
])
def test_a_line_that_does_not_name_the_database_counts_only_for_the_one_declared(path, line):
    assert _shows("postgres", path, line, alone=True)
    assert not _shows("postgres", path, line)
    assert not _shows("redis", path, line, alone=True)                                               # SQL 연결이다


@pytest.mark.parametrize("line", ["create_engine('mysql://db/x')", "create_engine('sqlite:///x.db')"])
def test_a_line_that_names_another_database_never_counts(line):
    assert not _shows("postgres", "a.py", line, alone=True)


@pytest.mark.parametrize("path, text", [
    ("a.py", "engine = create_engine(\n    'mysql+pymysql://db/x')"), ("a.py", "url = 'mysql://db/x'\n\nengine = create_engine(url)"),
    ("a.py", "engine = create_engine(\"\"\"mysql+pymysql://db/x\"\"\")"), ("a.py", "engine = create_engine(\n    \'\'\'mysql://db/x\'\'\')"),
    ("A.java", "DriverManager.getConnection(\"\"\"\n    jdbc:mysql://db/x\"\"\")"), ("a.js", "new Sequelize(`\nmysql://db/x`)"),
    ("a.js", "import mysql from 'mysql2'\n\nnew Sequelize(url)"), ("a.py", "import pymysql\n\nengine = create_engine(url)"), ("a.py", "engine = create_engine(\n    URL.create(drivername='mysql+pymysql'))"), ("a.js", "new Sequelize(\n  { dialect: 'mysql' })"),
    ("x.properties", "spring.datasource.url=${DB_URL}\nspring.datasource.driver-class-name=com.mysql.cj.jdbc.Driver"),
])
def test_an_unnamed_connection_does_not_count_when_the_file_names_another_sql_database(path, text):
    """인용한 줄이 호출의 첫 줄뿐이어도, 이어지는 줄이나 파일의 다른 곳에 있는 DB 이름을 본다."""
    for lines in ([n] for n in range(1, text.count("\n") + 2)):
        assert not _shows("postgres", path, text, *lines, alone=True)
    assert not _shows("postgres", path, text, alone=True)


@pytest.mark.parametrize("path, text", [
    ("a.py", "engine = create_engine(url)\ncache = os.environ['REDIS_URL']"),
    ("x.properties", "spring.datasource.url=${DB_URL}\n! spring.datasource.url=jdbc:mysql://db/x"),
])
def test_an_unnamed_connection_counts_next_to_a_cache_or_a_comment(path, text):
    assert _shows("postgres", path, text, 1, alone=True)


@pytest.mark.parametrize("path, text, shown, live", [                  # 같은 이름과 주소가 두 곳에 있다
    ("a.json", '{"example": {\n"url": "postgres://db/x"\n},\n"live": {\n"url": "postgres://db/x"\n}}', 2, 5),
    ("a.json", '{"live": {\n"url": "postgres://db/x"\n},\n"example": {\n"url": "postgres://db/x"\n}}', 5, 2),
    ("a.json", '{\n"url": "postgres://db/x",\n"url": "postgres://db/x"\n}', 2, 3),                     # 뒤의 것이 앞의 것을 덮는다
    ("a.json", '/* 예시\n"url": "postgres://db/x"\n*/ {\n"url": "postgres://db/x"\n}', 2, 4),
    ("a.toml", '[example]\nurl = "postgres://db/x"\n[live]\nurl = "postgres://db/x"', 2, 4),
    ("a.toml", '[live]\nurl = "postgres://db/x"\n[example]\nurl = "postgres://db/x"', 4, 2),
    ("a.toml", 'start = """\nurl = "postgres://db/x"\n"""\n[database]\nurl = "postgres://db/x"', 2, 5),
    ("a.toml", "start = '''\nurl = 'postgres://db/x' # 끝 '''\n[database]\nurl = 'postgres://db/x' # 운영", 2, 4),
    ("a.toml", '[[env]]\nname = "example"\nvalue = "postgres://db/x"\n[[env]]\nname = "DATABASE_URL"\nvalue = "postgres://db/x"', 3, 6),
    ("a.ini", "[example]\nurl = postgres://db/x\n[live]\nurl = postgres://db/x", 2, 4),
    ("a.ini", "note = 예시\n  url = postgres://db/x\nurl = postgres://db/x", 2, 3),
    ("a.cfg", "[live]\nurl = postgres://db/x\n[example]\nurl = postgres://db/x", 4, 2),
    ("a.json", '{"example": {\n"url": "postgres://db/x"\n},\n"url": "cited-line2",\n"dsn": "postgres://db/x"\n}', 2, 5),   # 안에서 쓰는 표시와 같은 글자
    ("a.json", '{"example": {\n"url": "postgres://db/x"\n},\n"url": "\\u0063ited-line2",\n"dsn": "postgres://db/x"\n}', 2, 5),
    ("a.toml", '[example]\nurl = "postgres://db/x"\n[live]\nurl = "\\u0063ited-line2"\ndsn = "postgres://db/x"', 2, 5),
    ("a.toml", 'start = """\n글\nurl = \'x""" # it\'\n[database]\nurl = "postgres://db/x"', 3, 5),                 # 설명을 닫는 따옴표가 값처럼 보이는 줄
    ("a.toml", "start = \'\'\'\n글\nurl = \"x\'\'\' # it\"\n[database]\nurl = \"postgres://db/x\"", 3, 5),
    ("a.toml", 'start = """\n\\"""\nurl = "postgres://db/x"\n""""\n[database]\nurl = "postgres://db/x"', 3, 6),               # 글 속의 `\"""`와 네 따옴표로 닫는 글
    ("a.toml", "start = '''\nurl = 'postgres://db/x'\n'''''\nurl = 'postgres://db/x'", 2, 4),
])
def test_a_shown_line_does_not_borrow_the_live_item_with_the_same_value(path, text, shown, live):
    assert [_shows("postgres", path, text, *lines) for lines in ([shown], [live], [shown, live])] == [False, True, True]


@pytest.mark.parametrize("path, text, line", [
    ("a.toml", 'description = """\n글\n"""\n[database]\nurl = "postgres://db/x"', 5),
    ("a.toml", "description = '''글'''\nurl = 'postgres://db/x'", 2),
    ("a.toml", 'ports = [\n  1,  # "\n]\nurl = "postgres://db/x"', 4),
    ("a.toml", "path = 'C:\\'  # '\"\"\"\nurl = 'postgres://db/x'", 2),                        # 작은따옴표 글에서는 `\`가 보통 글자다
    ("a.toml", 'url = """postgres://db/x"""', 1),
    ("a.toml", 'a = 1\nurl = "postgres://db/x"\nb = """\n글\n"""', 2),
    ("a.toml", 'a = """\n글\n"""\nb = """\n글\n"""\nurl = "postgres://db/x"', 7),
    ("a.toml", 'a = """\n글"""" # """"\nurl = "postgres://db/x"', 3),                                  # 글의 마지막 글자가 따옴표다
    ("a.toml", "a = '''\n글'''' # ''''\nurl = 'postgres://db/x'", 3),
    ("a.toml", "a = '''\n글''글\n'''\nurl = 'postgres://db/x'", 4),
    ("a.ini", 'url = "postgres://db/x"', 1),
    ("a.ini", "URL = postgres://db/x\nurl = a", 1),                        # 대소문자가 다르면 다른 이름이다
])
def test_an_address_after_a_long_text_is_still_shown(path, text, line):
    assert _shows("postgres", path, text, line)


def test_the_mark_cannot_be_written_in_the_file_beforehand(monkeypatch):
    read, parsed = [], poc_db_evidence._parsed
    monkeypatch.setattr(poc_db_evidence, "_parsed", lambda kind, text: read.append(text) or parsed(kind, text))
    assert all(_shows("postgres", "a.ini", "url = postgres://db/x", 1) for _ in range(2))
    assert len(set(read)) == 2


def test_the_whole_dotted_name_is_judged():
    assert _shows("redis", "a.toml", 'redis.host = "cache"', 1)


@pytest.mark.parametrize("path, text", [
    ("a.ini", "url = postgres://db/x\n= 1"), ("a.json", '{\n"url": "postgres://db/x\\q"\n}'), ("a.toml", '\nurl = "postgres://db/x\\q"'),
    ("a.json", '{\n"url": "postgres://db/x",\n"a":' + '{"a":' * 100_000),
], ids=["ini", "json_escape", "toml_escape", "deep"])
def test_a_file_that_cannot_be_read_shows_nothing(path, text):
    assert not _shows("postgres", path, text, 1, 2)


def test_citing_the_name_and_the_value_together_keeps_both():
    text = '[[env]]\nname = "%s"\nvalue = "postgres://db/x"'
    assert _shows("postgres", "a.toml", text % "DATABASE_URL", 2, 3)
    assert not _shows("postgres", "a.toml", text % "example", 2, 3)


@pytest.mark.parametrize("path, text", [("a.json", '{\n"postgres_host": "%s"\n}'), ("a.toml", '\npostgres_host = "%s"')])
@pytest.mark.parametrize("quotes", ["'''", r"\u0027\u0027\u0027", r'\"\"\"'])
def test_quotes_inside_a_value_do_not_hide_the_connection(path, text, quotes):
    assert _shows("postgres", path, text % f"/run/{quotes}/pg", 2)


@pytest.mark.parametrize("path, text", [("a.json", '{\n"redis_url": "%s"\n}'), ("a.toml", '\nredis_url = "%s"')])
def test_an_escaped_space_is_read_as_a_space(path, text):
    assert _shows("redis", path, text % "cache", 2)
    assert not _shows("redis", path, text % "see\\nthe\\tguide", 2)


def test_only_the_cited_lines_are_judged():
    text = "import psycopg\nPORT = 1\npsycopg.connect(URL)"
    assert [_shows("postgres", "a.py", text, n) for n in (1, 2, 3, 99)] == [False, False, True, False]
    assert _shows("postgres", "a.py", text, 1, 2, 3)
    assert not _shows("postgres", "a.py", "URL = 'postgres://db/x'\nPORT = 1", 2)


_FORMATS = ("a.py", "a.js", "a.yml", "a.properties", "a.json", "a.xml", "a.toml", "a.ini", "Dockerfile")
_LONG = 64 * 1024


def _cpu(path, text):
    """판정에 든 CPU 시간. 다른 일로 바쁜 컴퓨터에서 기다린 시간은 세지 않는다.
    표준 라이브러리의 TOML 해석기는 파이썬 판에 따라 `a.a.a…`에 제곱으로 느리다. 파일 전체를 한 번 읽는 데 든 시간은 우리 코드의 것이 아니라 뺀다."""
    parse, parsing = tomllib.loads, []

    def loads(written):
        start = time.process_time()
        try:
            return parse(written)
        finally:
            if len(written) > len(text) // 2:                    # 한 줄의 값만 읽을 때도 부른다
                parsing.append(time.process_time() - start)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tomllib, "loads", loads)
        start = time.process_time()
        _shows("redis", path, text)
        return time.process_time() - start - sum(parsing[:1])


def _too_slow(spent):
    """길이보다 훨씬 빠르게 시간이 느는 파일 형식. 느린 컴퓨터에서는 정상인 코드도 오래 걸리므로, 합계가 5초를 넘을 때만 4분의 1 길이와 형식마다 견준다.
    길이에 비례하면 4배, 제곱으로 늘면 16배쯤이다. 0.5초가 안 되는 형식은 재는 오차가 커서 보지 않는다."""
    took = {path: spent(path, _LONG) for path in _FORMATS}
    if sum(took.values()) < 5:
        return []
    return [path for path, seconds in took.items() if seconds >= 0.5 and seconds >= 8 * spent(path, _LONG // 4)]


@pytest.mark.parametrize("piece", ["redis", "import ", "import\n", "{", "from x import (", "a.", "a = ", "\"\"\"", "/*", "'", "redis url", "a (", " ", "(", "{", "f({", "redis_url=", ',"a', "['redis_url']",
                                   "'redis://{", "'redis://{a'", "'redis://{{", "'redis://{a}' ", "{a}", "{{a}", "${a}", "${", "\\\\", "\"a\": \"b\", ", "<a b='c' ", " b='c'", "- ", "- a: |\n", "- a: \"\n", "<example>", "<example a='b'>", "{\"example\":", "a: 1\n", "[example]\n", "\\\n", ",", ";", "help = ", "<a ", '""', '"""a"""\n', '\\"""', "a = '''\n", "a = \"'''\"\n"])
@pytest.mark.parametrize("before", ["", "x = 'redis://", "x = f'redis://", "x = `redis://", "url: ${REDIS_URL:-", "- url: |\n"],
                         ids=["file", "address", "f_string", "template", "default", "block"])
def test_a_long_file_is_judged_quickly(piece, before):
    assert _too_slow(lambda path, size: _cpu(path, before + piece * (size // len(piece)))) == []


@pytest.mark.parametrize("speed", [1, 7, 30])
def test_a_slow_computer_is_not_mistaken_for_slow_code(speed):
    assert _too_slow(lambda path, size: speed * 0.2 * size / _LONG) == []


@pytest.mark.parametrize("slow", ["a.json", "a.toml", "Dockerfile"])
def test_one_slow_format_is_not_hidden_by_the_others(slow):
    """합계는 1초에서 7초로 7배만 늘지만, 한 형식은 16배 늘었다."""
    assert _too_slow(lambda path, size: 4 * (size / _LONG) ** 2 if path == slow else 3 / 8 * size / _LONG) == [slow]


@pytest.mark.parametrize("ours, times, found", [(lambda part: 0.5 * part, 1, []), (lambda part: 4 * part ** 2, 1, ["a.toml"]), (lambda part: 0, 2, ["a.toml"])],
                         ids=["normal", "slow_code", "parsed_twice"])
def test_a_slow_toml_parser_does_not_hide_our_slow_code(monkeypatch, ours, times, found):
    """표준 해석기가 제곱으로 느린 파이썬에서, 우리 코드가 정상일 때와 함께 느릴 때와 파일을 거듭 읽을 때."""
    now = [0.0]

    def pass_by(seconds):
        now[0] += seconds

    def judge(engine, path, text):
        part = len(text) / _LONG
        pass_by(ours(part) if path == "a.toml" else 0.5 * part)
        for _ in range(times if path == "a.toml" else 0):
            tomllib.loads(text)
    monkeypatch.setattr(time, "process_time", lambda: now[0])
    monkeypatch.setattr(tomllib, "loads", lambda text: pass_by(7 * (len(text) / _LONG) ** 2))
    monkeypatch.setitem(globals(), "_shows", judge)
    assert _too_slow(lambda path, size: _cpu(path, "a" * size)) == found
