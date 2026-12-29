# #417 PoC 결과 취합

## 문제와 빠진 결과

- 문제 없음
- 빠진 결과: 01_arm1, 01_arm2, 01_arm3, 02_arm1, 02_arm2, 02_arm3, 04_arm1, 04_arm2, 04_arm3, 05_arm1, 05_arm2, 05_arm3

## 사례·방식별

정답 칸은 `version`을 뺀 수다.

| 사례 | 안 | run_status | stop_reason | correct | wrong_confirmed | missed | correct_abstain | needs_review | execution_error | version |
|---|---|---|---|---|---|---|---|---|---|---|
| 01 | 0 | success | - | 9 | 0 | 1 | 0 | 0 | 0 | needs_review |
| 02 | 0 | success | - | 9 | 0 | 1 | 0 | 0 | 0 | correct |
| 04 | 0 | success | - | 8 | 0 | 1 | 1 | 0 | 0 | correct_abstain |
| 05 | 0 | success | - | 9 | 0 | 1 | 0 | 0 | 0 | correct |

## 시간·자원·비용

| 사례 | 안 | elapsed_ms | cpu_ms | max_memory_mb | calls | input_tokens | output_tokens | cost_usd | unmeasured_calls |
|---|---|---|---|---|---|---|---|---|---|
| 01 | 0 | 5 | 5 | 40.7 | 0 | 0 | 0 | 0 | 0 |
| 02 | 0 | 6 | 6 | 40.7 | 0 | 0 | 0 | 0 | 0 |
| 04 | 0 | 5 | 5 | 40.7 | 0 | 0 | 0 | 0 | 0 |
| 05 | 0 | 9 | 9 | 40.8 | 0 | 0 | 0 | 0 | 0 |

## 필드별

| 필드 | 안 | 사례 수 | correct | wrong_confirmed | missed | correct_abstain | needs_review | execution_error |
|---|---|---|---|---|---|---|---|---|
| is_server | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| language | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| version | 0 | 4 | 2 | 0 | 0 | 1 | 1 | 0 |
| framework | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| entry | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| port | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| env_names | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| db_candidates | 0 | 4 | 0 | 0 | 4 | 0 | 0 | 0 |
| build_tool | 0 | 4 | 3 | 0 | 0 | 1 | 0 | 0 |
| build_command | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| start_command | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |

## DB 이름 대조

확정이든 후보든 찾은 이름을 정답과 대조한 수다. 판정은 DB를 쓴다고 확정했는지까지 본다.

| 사례 | 안 | 맞음 | 더 냄 | 빠짐 | 판정 |
|---|---|---|---|---|---|
| 01 | 0 | 0 | 0 | 0 | missed |
| 02 | 0 | 2 | 0 | 0 | missed |
| 04 | 0 | 0 | 0 | 0 | missed |
| 05 | 0 | 1 | 0 | 0 | missed |

방식별 합계. 사례 목록이 다른 방식끼리는 점수를 바로 비교하지 않는다(사례 수가 같아도 마찬가지다).

| 안 | 사례 | 사례 수 | 맞음 | 더 냄 | 빠짐 | 정밀도 | 재현율 | F1 |
|---|---|---|---|---|---|---|---|---|
| 0 | 01, 02, 04, 05 | 4 | 3 | 0 | 0 | 1.00 | 1.00 | 1.00 |

## 변화표 0안 → 1안

비교한 사례: 없음 · 같은 칸 0 · 달라진 칸 0

## 변화표 1안 → 2안

비교한 사례: 없음 · 같은 칸 0 · 달라진 칸 0

## 변화표 2안 → 3안

비교한 사례: 없음 · 같은 칸 0 · 달라진 칸 0

