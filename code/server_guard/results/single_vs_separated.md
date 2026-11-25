# 단일 vs 분리(B3·B4) — 복원 검사 20분, 같은 승인·시계·장애 조건 (모의, 서비스 영속 가정)

| 장애 조건 | 구성 | 삭제 허용까지(분) | 복원 검사 시작 수 | 에이전트→검사 호출 수 | 결과 |
|---|---|---|---|---|---|
| none | single | 20 | 1 | 22 | ALLOW |
| none | separated | 20 | 1 | 22 | ALLOW |
| agent_restart | single | 25 | 2 | 28 | ALLOW |
| agent_restart | separated | 20 | 1 | 23 | ALLOW |
| service_down | single | 20 | 1 | 22 | ALLOW |
| service_down | separated | 20 | 1 | 22 | ALLOW |

한계: 실제 A2A·네트워크·프로세스 분리는 시험하지 않았다. 재시작 결과는 '서비스가 작업 표를 보관하고 같은 스냅샷 요청에 멱등'이라는 모델링 가정에서 나온 구조적 성질이다.
