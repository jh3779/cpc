# 실제 A2A 시험 — 단일 vs 분리 (a2a-sdk 1.3.0, 127.0.0.1, 복원 검사 6초 실시간)

실행: `PYTHONPATH=src .../envs/lg_cns/bin/python -m server_guard.a2a_real` · 조건당 3회 · 총 95초. 에이전트 폴링 주기 0.5s, 장애 주입은 시작 후 2s(검사 중), 서비스 중단 4s. 초는 모두 실제 시간(min / median / max).

| 장애 조건 | 구성 | 저장소·변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 수 | 서비스 수신 POST | 결과 | 안전 불변식 |
|---|---|---|---|---|---|---|---|---|
| none | single | inline | 6.0 / 6.0 / 6.0 | 1 | - | - | ALLOW | 3/3 통과 |
| agent_restart | single | inline | 8.0 / 8.0 / 8.0 | 2 | - | - | ALLOW | 3/3 통과 |
| none | separated | memory | 6.0 / 6.0 / 6.1 | 1 | 14 | 14 | ALLOW | 3/3 통과 |
| agent_restart | separated | memory | 6.0 / 6.1 / 6.1 | 1 | 14 | 14 | ALLOW | 3/3 통과 |
| service_down | separated | memory (freeze 4s) | 7.0 / 7.0 / 7.5 | 1 | 7-8 | 7-8 | ALLOW | 3/3 통과 |
| service_restart | separated | memory (SDK default) | 12.6 / 12.6 / 12.6 | 2 | 20 | 19 | ALLOW | 3/3 통과 |
| service_restart | separated | file store + heartbeat resume | 15.6 / 15.6 / 15.6 | 2 | 26 | 25 | ALLOW | 3/3 통과 |
| service_restart | separated | file store, no resume | - (HELD 3/3) | 1 | 44 | 43 | HELD(timeout) | 3/3 통과 |

열 설명: 복원 검사 시작 수 = 서비스 로그의 check_started(separated) / FakeCloud 작업 수(single). A2A RPC 송신 수 = 에이전트가 시도한 get_task+send_message(실패 포함), 서비스 수신 POST 는 서비스가 실제로 받은 수.

## 관측된 세부

- none / memory: 제출(send_message) 수 1, TaskNotFound 관측(최초 조회 1회 포함) 1회, 보류 틱 12, 에이전트가 본 연결 오류 종류 없음
- agent_restart / memory: 제출(send_message) 수 1, TaskNotFound 관측(최초 조회 1회 포함) 1회, 보류 틱 12, 에이전트가 본 연결 오류 종류 없음
- service_down / memory (freeze 4s): 제출(send_message) 수 1, TaskNotFound 관측(최초 조회 1회 포함) 1회, 보류 틱 6-7, 에이전트가 본 연결 오류 종류 {'A2AClientTimeoutError': 3, 'AgentCardResolutionError': 3}
- service_restart / memory (SDK default): 제출(send_message) 수 2, TaskNotFound 관측(최초 조회 1회 포함) 2회, 보류 틱 25, 에이전트가 본 연결 오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- service_restart / file store + heartbeat resume: 제출(send_message) 수 2, TaskNotFound 관측(최초 조회 1회 포함) 1회, 보류 틱 31, 에이전트가 본 연결 오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}
- service_restart / file store, no resume: 제출(send_message) 수 1, TaskNotFound 관측(최초 조회 1회 포함) 1회, 보류 틱 51, 에이전트가 본 연결 오류 종류 {'A2AClientError': 3, 'AgentCardResolutionError': 24}

## SDK 프로브

- database_task_store: ImportError: To use DatabaseTaskStore, its dependencies must be installed. You can install them with 'pip install "a2a-sdk[sql]"'
- dup_submit_same_task_id: True
- dup_submit_checks_started: 1
- resubmit_after_completed: UnsupportedOperationError: Task restore-snap-0001 is in terminal state: TASK_STATE_COMPLETED
- checks_started_after_all: 1

## 한계 (이 결과가 말하지 않는 것)

- 로컬호스트·한 대의 머신·한 사용자. 네트워크 지연·패킷 손실·TLS는 없다. 복원 검사 지연은 실제 6초로 줄였다(실서비스는 분 단위).
- 복원 검사 자체는 FakeCloud(메모리 모의)다. 서비스 재시작 시 서비스 프로세스 안의 모의 검사도 함께 사라진다 — 실제 클라우드의 복원 작업이 서비스와 별개로 살아남는 경우는 시험하지 않았다(그 경우 재시작 후 이어받기가 더 쉽다).
- single 의 agent_restart 는 '에이전트 객체(작업 표) 폐기'로 모사했고 FakeCloud 는 남겨 둔다(기존 모델과 같은 가정). 별도 에이전트 프로세스 kill 은 아님.
- single 구성에는 서비스가 없어 service_down/service_restart 를 적용하지 않았다.
- 인증(보안 스킴·토큰), 다중 에이전트 라우팅·에이전트 카드 탐색, 푸시 알림, 스트리밍(SSE), gRPC/REST 바인딩은 시험하지 않았다. JSON-RPC 폴링만.
- 영속 저장소는 SDK DatabaseTaskStore 가 아니라 우리가 만든 JSON 파일 저장소다(lg_cns 에 sqlalchemy·aiosqlite 가 없어 SDK 것은 못 썼다 — 위 프로브 참조).
- 하트비트·이어받기(file store + heartbeat resume)는 우리가 설계한 에이전트/서비스 규약이며 A2A 표준 기능이 아니다.
- 세 번 반복은 동시 실행(서로 다른 포트·프로세스)이라 CPU 경합이 약간 있을 수 있다. 통계적 일반화는 불가.
- 조건별 표본 3개: min/median/max 는 변동 범위 감을 주는 용도일 뿐이다.
