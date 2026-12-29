# #417 PoC 확인용 사례

분석기 평가 자료(`tests/data/projects`·`holdout`)와 섞지 않는 작은 사례다. 정답은 **검토 전 초안**이다.

- `cases/01` — FastAPI, Dockerfile이 시작 명령과 포트를 적는다.
- `cases/04` — Express, 진입 파일이 흔한 이름(`server.js`·`index.js`·`app.js`)이 아니고 `scripts.start`가 가리킨다.
- `cases/02` — FastAPI, PostgreSQL과 Redis를 함께 쓴다. 연결 코드가 두 저장소를 직접 가리킨다. Python 버전은 `.python-version`에 선언한다.
- `cases/05` — Spring Boot(Gradle), 시작 클래스 이름이 `*Application`이 아니다. 포트와 DB 접속은 `application.properties`에 적는다. `gradlew`는 자리표시자다.
- `answers/<번호>.json` — 판정 필드 11개의 정답(상태·값·근거 줄).

사례 폴더의 코드는 실행하거나 설치하지 않는다. 읽기만 한다.

0안·1안은 `scripts/run_poc_arms.py`로 돌린다. 0안 기준선은 [2026-12-29 측정](../../../../../evidence/measurements/poc-arm0-20261229/README.md)에 있다(③ 도구를 연결하기 전 값은 [2026-12-28 측정](../../../../../evidence/measurements/poc-arm0-20261228/README.md)).

## `db_candidates` 채점을 읽는 법

- 판정(`outcome`)은 DB를 쓴다고 **확정했는지**를 본다. 정답이 `confirmed`인데 `candidate`를 내면 이름이 모두 맞아도 누락이다.
- DB **이름을 찾았는지**는 상태와 상관없이 `candidates`의 값을 정답과 대조해 따로 센다([#486](https://github.com/jh3779/cpc/issues/486)). 기본 채점(`score_record`)이 이 집계를 하며, 아래 표의 건수가 그 결과다.
- 의존성 선언만 읽어 `candidate`를 내는 도구의 기대 결과:

| 사례 | 정답 이름 | 이름 대조(맞음·더 냄·빠짐) | 판정 |
|---|---|---|---|
| 02 | `postgres`, `redis` | 2 · 0 · 0 | 누락 |
| 05 | `postgres` | 1 · 0 · 0 | 누락 |
