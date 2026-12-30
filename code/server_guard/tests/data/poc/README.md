# #417 PoC 확인용 사례

분석기 평가 자료(`tests/data/projects`·`holdout`)와 섞지 않는 작은 사례다. 정답은 **검토 전 초안**이다.

- `cases/01` — FastAPI, Dockerfile이 시작 명령과 포트를 적는다.
- `cases/04` — Express, 진입 파일이 흔한 이름(`server.js`·`index.js`·`app.js`)이 아니고 `scripts.start`가 가리킨다.
- `cases/02` — FastAPI, PostgreSQL과 Redis를 함께 쓴다. 연결 코드가 두 저장소를 직접 가리킨다. Python 버전은 `.python-version`에 선언한다.
- `cases/05` — Spring Boot(Gradle), 시작 클래스 이름이 `*Application`이 아니다. 포트와 DB 접속은 `application.properties`에 적는다. `gradlew`는 자리표시자다.
- `cases/03` — Express, 진입 파일이 흔한 이름(`server.js`)이고 포트는 코드의 상수에 숫자로 적는다. Node 버전은 `engines`에 선언한다. `package-lock.json`은 express까지만 적은 축약본이다.
- `cases/06` — Spring Boot(Gradle), 시작 클래스는 `NoticeApplication`이다. 시작 명령은 Dockerfile의 ENTRYPOINT와 CMD에 나눠 적고, 포트는 `${PORT:8090}`으로 받는다. `gradlew`는 자리표시자다.
- `answers/<번호>.json` — 판정 필드 11개의 정답(상태·값·근거 줄).

사례 폴더의 코드는 실행하거나 설치하지 않는다. 읽기만 한다.

0안·1안은 `scripts/run_poc_arms.py`로 돌린다. 1안은 사례별 예산(호출·토큰·비용 상한과 모델 가격)을 모두 넣어야 시작한다. 0안 기준선은 [2026-12-29 측정](../../../../../evidence/measurements/poc-arm0-20261229/README.md)에 있다(③ 도구를 연결하기 전 값은 [2026-12-28 측정](../../../../../evidence/measurements/poc-arm0-20261228/README.md)). 두 측정 모두 사례 01·02·04·05로 쟀다.

사례는 01~06 여섯 개다. 서비스 루트는 모두 `cases/<번호>` 자체(`.`)이고, 정답은 그 밖의 `answers/`에 있어 분석 입력에 들어가지 않는다.

## 사례 03·06에서 볼 것

| 사례 | 비슷한 사례와 다른 점 | 확정하지 않는 필드 | 틀리게 확정하기 쉬운 것 |
|---|---|---|---|
| 03 | 04는 진입 파일 이름이 흔하지 않고 버전 선언과 잠금 파일이 없다. 03은 셋 다 있다 | 없음 | `LOG_LEVEL`을 읽는다고 포트까지 환경변수로 보는 것 |
| 06 | 05는 포트가 숫자(`8081`)이고 CMD만 쓰며 DB가 있다. 06은 포트가 환경변수이고 ENTRYPOINT와 CMD를 함께 쓰며 DB가 없다 | `port` | 기본값이나 `EXPOSE`만 보고 `8090`을 확정하는 것, 시작 명령에서 CMD의 인자를 빠뜨리는 것 |

- **06의 `port`는 `candidate` 8090이다.** `PORT`를 넣지 않으면 8090이지만, 저장소에는 `PORT`를 정한 곳이 없어 실행할 때의 값은 알 수 없다. `EXPOSE 8090`은 앱이 여는 포트의 근거로 쓰지 않는다.
- **06의 `start_command`는 ENTRYPOINT 뒤에 CMD를 이어 붙인 명령 하나다.** 둘 다 배열 형식이라 Docker가 그대로 잇는다.
- 03·06은 DB를 쓰지 않으므로 `db_candidates` 정답이 `not_applicable`이다([#486](https://github.com/jh3779/cpc/issues/486)). 분석하는 쪽은 근거가 없으면 `unknown`을 내기로 했으므로 이 칸은 모든 안에서 누락이 된다.
- 교차 검토가 필요한 필드: 03의 `version`(`engines`에 적힌 `22`를 그대로 씀), 06의 `port`와 `start_command`.

## `db_candidates` 채점을 읽는 법

- 판정(`outcome`)은 DB를 쓴다고 **확정했는지**를 본다. 정답이 `confirmed`인데 `candidate`를 내면 이름이 모두 맞아도 누락이다.
- DB **이름을 찾았는지**는 상태와 상관없이 `candidates`의 값을 정답과 대조해 따로 센다([#486](https://github.com/jh3779/cpc/issues/486)). 기본 채점(`score_record`)이 이 집계를 하며, 아래 표의 건수가 그 결과다.
- 의존성 선언만 읽어 `candidate`를 내는 도구의 기대 결과:

| 사례 | 정답 이름 | 이름 대조(맞음·더 냄·빠짐) | 판정 |
|---|---|---|---|
| 02 | `postgres`, `redis` | 2 · 0 · 0 | 누락 |
| 05 | `postgres` | 1 · 0 · 0 | 누락 |
