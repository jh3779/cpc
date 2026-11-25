# 실제 A2A 추가 시험 — DatabaseTaskStore · 지연 · API 키 · 클라우드 쪽 복원 작업 (a2a-sdk 1.3.0, 127.0.0.1, 복원 검사 6초 실시간)

실행: `PYTHONPATH=src:<sqldeps> .../envs/lg_cns/bin/python -m server_guard.a2a_extra` (`<sqldeps>` = sqlalchemy·aiosqlite·greenlet 을 `pip install --target` 으로 env 밖 디렉터리에 받은 것 — lg_cns env 는 수정하지 않았다) · 조건당 3회(동시 실행) · 총 184초.
이전 `a2a_real.md` 와 같은 조건: 폴링 0.5s, 장애 주입은 시작 후 2s(검사 중), 서비스 kill -9 후 4s 뒤 재기동, 판정은 변경 없는 `evaluate_delete`.
초는 모두 실제 시간(min / median / max). 모든 실행에서 "실제 SUCCEEDED 이전 ALLOW 금지"를 독립 로그로 대조했다(위반 0건, 표의 "안전 불변식" 열). 구현은 `a2a_service.py`·`a2a_real.py` 를 수정하지 않고 import 해서 쓴 `src/server_guard/a2a_extra.py`.

열 설명: 복원 검사 시작 수 = 서비스(또는 클라우드 쪽 작업 파일)가 실제로 만든 검사 수. A2A RPC 송신 = 에이전트가 시도한 get_task+send_message(실패 포함). HTTP 요청 = 카드 조회 포함 모든 요청(연결 실패 후엔 카드부터 다시 받아 늘어난다). 서비스 수신 POST = 인증을 통과해 서비스가 처리한 POST 수. 제출 수 = send_message 호출 수.

## 결과

### 1. SDK DatabaseTaskStore(sqlite)

| 장애 | 변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 | HTTP 요청 | 서비스 수신 POST | 401 거절 | 제출 수 | 결과 | 안전 불변식 |
|---|---|---|---|---|---|---|---|---|---|---|
| none | sqlite (SDK DatabaseTaskStore) | 6.1 / 6.1 / 6.1 | 1 | 14 | 15 | 14 | 0 | 1 | ALLOW | 3/3 통과 |
| service_restart | sqlite + heartbeat resume | 15.7 / 15.7 / 15.7 | 2 | 26 | 36 | 25 | 0 | 2 | ALLOW | 3/3 통과 |
| service_restart | sqlite, no resume | - (HELD 3/3) | 1 | 31 | 41 | 30 | 0 | 1 | HELD(timeout) | 3/3 통과 |

### 2. 네트워크 지연(요청당 서버 측 지연)

| 장애 | 변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 | HTTP 요청 | 서비스 수신 POST | 401 거절 | 제출 수 | 결과 | 안전 불변식 |
|---|---|---|---|---|---|---|---|---|---|---|
| none | memory, 지연 0ms | 6.3 / 6.3 / 6.4 | 1 | 14 | 15 | 14 | 0 | 1 | ALLOW | 3/3 통과 |
| none | memory, 지연 100ms | 6.3 / 6.4 / 6.4 | 1 | 12 | 13 | 12 | 0 | 1 | ALLOW | 3/3 통과 |
| none | memory, 지연 500ms | 8.0 / 8.0 / 8.1 | 1 | 9 | 10 | 9 | 0 | 1 | ALLOW | 3/3 통과 |
| none | memory, 지연 2500ms(>클라이언트 타임아웃 2s) | - (HELD 3/3) | 0 | 0 | 9 | 0 | 0 | 0 | HELD(timeout) | 3/3 통과 |

### 3. API 키 인증

| 장애 | 변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 | HTTP 요청 | 서비스 수신 POST | 401 거절 | 제출 수 | 결과 | 안전 불변식 |
|---|---|---|---|---|---|---|---|---|---|---|
| none | 올바른 키 | 6.0 / 6.0 / 6.0 | 1 | 14 | 15 | 14 | 0 | 1 | ALLOW | 3/3 통과 |
| none | 키 없음 | - (HELD 3/3) | 0 | 21 | 42 | 0 | 21 | 0 | HELD(timeout) | 3/3 통과 |
| none | 틀린 키 | - (HELD 3/3) | 0 | 21 | 42 | 0 | 21 | 0 | HELD(timeout) | 3/3 통과 |

### 4. 클라우드 쪽 복원 작업(서비스 밖 상태 파일)

| 장애 | 변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 | HTTP 요청 | 서비스 수신 POST | 401 거절 | 제출 수 | 결과 | 안전 불변식 |
|---|---|---|---|---|---|---|---|---|---|---|
| none | cloud-side, memory, 기준선 | 6.0 / 6.0 / 6.0 | 1 | 14 | 15 | 14 | 0 | 1 | ALLOW | 3/3 통과 |
| service_restart | cloud-side + memory(SDK 기본), 단순 폴링 | 7.1 / 7.1 / 7.1 | 1 | 9 | 19 | 8 | 0 | 2 | ALLOW | 3/3 통과 |
| service_restart | cloud-side + sqlite, 단순 폴링(규약 없음) | - (HELD 3/3) | 1 | 34 | 44 | 33 | 0 | 1 | HELD(timeout) | 3/3 통과 |
| service_restart | cloud-side + sqlite + 서비스 시작 시 정리, 단순 폴링 | 6.5 / 6.6 / 6.6 | 1 | 7 | 17 | 6 | 0 | 1 | ALLOW | 3/3 통과 |
| service_restart | cloud-side + sqlite + 하트비트 재제출 | 10.1 / 10.1 / 10.1 | 1 | 15 | 25 | 14 | 0 | 2 | ALLOW | 3/3 통과 |

## 관측된 세부

- none / sqlite (SDK DatabaseTaskStore): TaskNotFound 1, 보류 틱 12, 연결·오류 종류 없음
- service_restart / sqlite + heartbeat resume: TaskNotFound 1, 보류 틱 31, 연결·오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- service_restart / sqlite, no resume: TaskNotFound 1, 보류 틱 38, 연결·오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- none / memory, 지연 0ms: TaskNotFound 1, 보류 틱 12, 연결·오류 종류 없음
- none / memory, 지연 100ms: TaskNotFound 1, 보류 틱 10, 연결·오류 종류 없음
- none / memory, 지연 500ms: TaskNotFound 1, 보류 틱 7, 연결·오류 종류 없음
- none / memory, 지연 2500ms(>클라이언트 타임아웃 2s): TaskNotFound 0, 보류 틱 9, 연결·오류 종류 {'AgentCardResolutionError': 27}
- none / 올바른 키: TaskNotFound 1, 보류 틱 12, 연결·오류 종류 없음
- none / 키 없음: TaskNotFound 0, 보류 틱 21, 연결·오류 종류 {'A2AClientError': 63}
- none / 틀린 키: TaskNotFound 0, 보류 틱 21, 연결·오류 종류 {'A2AClientError': 63}
- none / cloud-side, memory, 기준선: TaskNotFound 1, 보류 틱 12, 연결·오류 종류 없음
- service_restart / cloud-side + memory(SDK 기본), 단순 폴링: TaskNotFound 2, 보류 틱 14, 연결·오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- service_restart / cloud-side + sqlite, 단순 폴링(규약 없음): TaskNotFound 1, 보류 틱 41, 연결·오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- service_restart / cloud-side + sqlite + 서비스 시작 시 정리, 단순 폴링: TaskNotFound 1, 보류 틱 13, 연결·오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- service_restart / cloud-side + sqlite + 하트비트 재제출: TaskNotFound 1, 보류 틱 20, 연결·오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}

## SDK 프로브

- DatabaseTaskStore(sqlite): `tasks` 테이블 1개, 행 `restore-snap-0001`, owner 열은 빈 문자열(인증 사용자 없음 → 소유자 구분 없음). 완료 후 에이전트가 조회하면 SUCCEEDED.
- 인증 원시 HTTP 프로브: 카드 GET(키 없음) 200 · 카드에 `securitySchemes: [apiKey]` + `securityRequirements` 노출 · POST 키 없음 401 · 틀린 키 401 · 올바른 키 200(본문은 TaskNotFound 오류 = 인증은 통과해 SDK 가 처리). 서비스가 기록한 거절 2건, 키는 서비스 로그·이벤트 로그 어디에도 남지 않음(키는 환경변수로만 전달, 시험마다 무작위 가짜 값).

## 항목별 결론

1. **SDK DatabaseTaskStore(sqlite)** — 작업은 서비스 kill -9 후에도 살아남는다(TaskNotFound 가 최초 1회뿐 — 메모리 저장소는 재시작 후 1회 더 났다). 그러나 JSON 파일 저장소와 똑같이 **WORKING 상태로 멈춘다**: 이어받기 규약이 없으면 3/3 HELD(타임아웃), 하트비트 재제출 규약이 있으면 15.7초에 ALLOW(검사 2회 시작 — 서비스 메모리 안의 FakeCloud 검사는 사라졌기 때문). 즉 "SDK 영속 저장소를 쓰면 해결"이 아니라 "영속 저장소 + 이어받기 규약"이 필요하다. 정상 경로(장애 없음) 6.1초·검사 1회·RPC 14로 메모리 저장소와 차이 없음.
2. **지연** — 100ms: 허용 시각 거의 그대로(6.3~6.4s, 에이전트 폴링 틱이 지연만큼 느려져 RPC 는 14→12). 500ms: 6.3→8.0초(+약 1.7초; 추정 원인 — 첫 사이클의 카드 조회·get_task·send_message 가 직렬로 각각 0.5초 지연, 측정으로 분해하지는 않음), RPC 9. 2500ms(에이전트 HTTP 타임아웃 2초 초과): 카드 조회 단계에서 계속 AgentCardResolutionError → 서비스에는 아무 요청도 도달하지 않고(검사 시작 0) 3/3 HELD. 지연은 ALLOW 를 늦출 뿐 앞당기거나 오판하게 만들지 않았다.
3. **인증** — 올바른 키: 6.0초 ALLOW(인증 없는 기준선과 동일). 키 없음/틀린 키: 21틱 내내 HOLD, 3/3 HELD, 서비스가 처리한 POST 0건·검사 시작 0건·401 거절 21건. 에이전트에는 `A2AClientError: HTTP Error 401` 로 보이며(기본 에이전트의 예외 처리 범위 안), 게이트는 이를 CloudUnavailable → HOLD 로 처리했다. SDK 클라이언트는 카드의 보안 요구를 스스로 확인하거나 강제하지 않고 그냥 요청을 보냈다(거절은 서버 미들웨어가 했다) — 카드의 `securitySchemes` 는 선언일 뿐이다.
4. **클라우드 쪽 복원 작업(서비스 밖 디스크 상태 파일)** — 검사 시작 수가 어느 변형에서도 **1**(attach 만 함). 메모리 저장소(SDK 기본) + 단순 폴링(규약 없음)은 7.1초 ALLOW: TaskNotFound → 재제출 → 서비스가 기존 클라우드 작업에 attach. 재기동 시점(약 6초+기동 시간)이 하한이라 이전 결과(12.6초, 검사 2회)보다 빠르다. 반면 **sqlite + 단순 폴링은 여전히 3/3 HELD** — 클라우드 쪽 작업은 끝났는데 A2A 작업 상태가 WORKING 에 박혀 있기 때문이다. 해결은 (a) 서비스 시작 시 저장소의 WORKING 작업을 클라우드 상태로 마저 정리(6.6초 ALLOW, 재제출 0, RPC 7) 또는 (b) 하트비트 정지 시 재제출(10.1초, 검사는 여전히 1회).

## 이전 `a2a_real.md` 결론 대비 변화

- **확인(그대로)**: SDK 기본 InMemoryTaskStore 는 서비스 재시작 시 작업을 잃는다(TaskNotFound 2회). 영속 저장소만으로는 WORKING 에 박히고 이어받기 규약이 필요하다 — 이번에 SDK 의 DatabaseTaskStore 로도 같은 결과(15.7초/검사 2회 · 규약 없으면 HELD)를 얻어, 이전엔 "우리가 만든 JSON 저장소 한정"이던 결론이 SDK 저장소로 확장됐다. 모든 조건에서 안전 불변식 위반 0.
- **약화(조건부로)**: 이전의 "서비스 재시작은 검사를 다시 시작해야 해서 오래 걸린다(12.6~15.6초, 검사 2회)"는 **검사가 서비스 프로세스 안에 있을 때에 한한 결론**이었다. 검사 상태가 클라우드 쪽에 있으면 검사 1회·7.1초(메모리 저장소 + 단순 폴링)까지 줄어든다 — 이전 한계 항목이 예상한 대로("그 경우 재시작 후 이어받기가 더 쉽다")이며, 이제 수치로 확인됐다. 다만 영속 저장소를 함께 쓰면 상태 불일치(클라우드는 끝났는데 A2A 작업은 WORKING) 문제가 새로 생겨 오히려 정리 규약이 필요하다.
- **새로 나온 것**: 지연은 허용 시각을 늦추기만 하고 타임아웃(에이전트 2초)을 넘으면 서비스에 닿지도 못한 채 HOLD 가 지속된다. 인증 실패는 전부 HOLD 로 수렴하며 ALLOW 로 새는 경로는 관측되지 않았다.

## SDK 주의점(gotchas)

- `DatabaseTaskStore` 를 쓰려면 sqlalchemy·aiosqlite 외에 **greenlet** 도 필요하다. 의존성이 하나라도 빠지면 SDK 는 원인을 가린 채 "pip install a2a-sdk[sql]" 만 안내한다(`a2a.server.tasks._original_error` 에 진짜 원인이 있다). 이번 설치: `pip install --target <env 밖 디렉터리> sqlalchemy aiosqlite greenlet` → sqlalchemy 2.1.9·aiosqlite 0.22.1·greenlet 3.5.6, typing_extensions 4.16.0 도 같이 설치됨(PYTHONPATH 앞쪽이면 env 의 것을 가린다 — env 자체는 수정 안 함).
- `DatabaseTaskStore(engine)` 는 URL 이 아니라 **AsyncEngine 을 받는다**(`create_async_engine("sqlite+aiosqlite:///...")`). 작업은 `owner`(= `context.user.user_name`)로 분리 저장되므로 나중에 인증으로 사용자 식별을 붙이면 기존(owner 빈 문자열) 작업이 보이지 않게 된다.
- 요청 실패 후 에이전트가 클라이언트를 새로 만들면 카드 조회부터 다시 하므로 인증 실패·연결 실패 구간에서 HTTP 요청이 RPC 의 2배가 된다.
- 카드의 보안 스킴 선언을 클라이언트가 강제하지 않는다 — 키 헤더는 호출자가 붙이고 거절은 서버가 해야 한다. 에이전트 카드(`GET /.well-known/agent-card.json`)는 키 없이 공개로 두었다(스킴을 알려 주려면 공개여야 하지만, 이 공개 범위는 설계 판단이다).

## 한계 (이 결과가 말하지 않는 것)

- 로컬호스트·한 대의 머신·한 사용자. **TLS 없음**(키가 평문 헤더로 오간다 — 실서비스는 TLS 필수), 패킷 손실·대역폭·DNS·지터 없음. 지연은 **서버 쪽에서 요청당 고정 sleep** 으로 모사한 것(실제 RTT/지터와 다르다, 양방향 지연이 아님).
- 다중 에이전트 라우팅·카드 탐색·푸시 알림·스트리밍(SSE)·gRPC/REST 는 시험하지 않았다(JSON-RPC 폴링만). 인증은 정적 API 키 1종 — OAuth/JWT/mTLS·키 교체·권한 범위는 시험하지 않았다. SDK 가 제공하는 클라이언트 AuthInterceptor 는 쓰지 않고 httpx 헤더를 직접 붙였다.
- "클라우드 쪽 복원 작업"은 디스크 JSON 파일 + 시간 경과만의 대역이다. 실제 클라우드의 작업 ID·멱등성·API 속도 제한·검증 내용(FakeCloud 의 내용 검증)은 반영하지 않았다. sqlite 단일 파일·단일 서비스 프로세스이며 동시 접근·다중 서비스 인스턴스 경합은 없다.
- 서비스 시작 시 정리(reconcile)와 하트비트 재제출은 우리가 설계한 규약이지 A2A 표준이 아니다.
- 조건별 표본 3개(동시 실행이라 CPU 경합이 조금 있을 수 있음) — 변동 범위 감만 준다. 지연 조건 간 비교(0/100/500ms)는 서로 다른 시각에 도는 3개씩이므로 정밀한 크기 비교는 아니다.
- 이전 결과와 직접 비교한 수치(12.6·15.6초)는 이번 실행에서 다시 측정하지 않고 `a2a_real.md` 의 값을 인용했다. sqlite + 하트비트 재제출(15.7초)만 같은 조건에서 새로 측정.

