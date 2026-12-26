# #417 PoC 확인용 사례

분석기 평가 자료(`tests/data/projects`·`holdout`)와 섞지 않는 작은 사례다. 정답은 **검토 전 초안**이다.

- `cases/01` — FastAPI, Dockerfile이 시작 명령과 포트를 적는다.
- `cases/04` — Express, 진입 파일이 흔한 이름(`server.js`·`index.js`·`app.js`)이 아니고 `scripts.start`가 가리킨다.
- `cases/02` — FastAPI, PostgreSQL과 Redis를 함께 쓴다. 연결 코드가 두 저장소를 직접 가리킨다.
- `cases/05` — Spring Boot(Gradle), 시작 클래스 이름이 `*Application`이 아니다. 포트와 DB 접속은 `application.properties`에 적는다. `gradlew`는 자리표시자다.
- `answers/<번호>.json` — 판정 필드 11개의 정답(상태·값·근거 줄).

사례 폴더의 코드는 실행하거나 설치하지 않는다. 읽기만 한다.
