# ①-B A5 참고 평가 결과

> **이 결과는 공식 평가가 아닙니다 — 소유자의 별도 참고 확인입니다(Moreumi 님의 사전 고정 평가와 무관, A3·A4는 하지 않음).**

- 방식: 실제 호출 · 모델 `gpt-6-sol` · 샘플 20개 × 3회 · 실제로 부른 횟수 48회 · 시각 2026-12-01T13:33:35Z
- 비교: **규칙 단독** vs **규칙+LLM**(①-B 병합, 규칙이 아는 값은 바꾸지 않는다) — 정답은 ①-C `tests/data/expected/`, 필드는 A1과 같은 6개

## 요약 (관찰값)

- 규칙 단독 일치: 345/360 (95.8%)
- 규칙+LLM 일치: 341/360 (94.7%)

이 값은 **관찰값**이며 채택 판단이 아닙니다. 채택 여부는 S0 6절 A5(규칙+LLM이 낮으면 채택하지 않음)와 사전 고정 기준에 따라 정합니다. A3(근거 검증)·A4(지시문 삽입)는 이 실행기가 하지 않습니다.

## 샘플별

| 샘플 | 회차 | 상태 | 규칙 단독 | 규칙+LLM | 받아들인 필드 |
|---|---|---|---|---|---|
| ambiguous-both-signals | 1 | received | 6/6 | 6/6 | - |
| ambiguous-both-signals | 2 | received | 6/6 | 4/6 | framework, port |
| ambiguous-both-signals | 3 | received | 6/6 | 5/6 | framework |
| django-postgres | 1 | received | 6/6 | 6/6 | - |
| django-postgres | 2 | received | 6/6 | 6/6 | - |
| django-postgres | 3 | received | 6/6 | 6/6 | - |
| empty-folder | 1 | no_safe_files | 6/6 | 6/6 | - |
| empty-folder | 2 | no_safe_files | 6/6 | 6/6 | - |
| empty-folder | 3 | no_safe_files | 6/6 | 6/6 | - |
| express-mongo | 1 | received | 6/6 | 6/6 | - |
| express-mongo | 2 | received | 6/6 | 6/6 | - |
| express-mongo | 3 | received | 6/6 | 6/6 | - |
| express-mysql | 1 | received | 6/6 | 6/6 | - |
| express-mysql | 2 | received | 6/6 | 6/6 | - |
| express-mysql | 3 | received | 6/6 | 6/6 | - |
| express-postgres-pg | 1 | received | 5/6 | 5/6 | - |
| express-postgres-pg | 2 | received | 5/6 | 5/6 | - |
| express-postgres-pg | 3 | received | 5/6 | 5/6 | - |
| fastapi-nodb-docker | 1 | received | 6/6 | 6/6 | - |
| fastapi-nodb-docker | 2 | received | 6/6 | 6/6 | - |
| fastapi-nodb-docker | 3 | received | 6/6 | 6/6 | - |
| flask-mysql-dockerfile | 1 | received | 6/6 | 6/6 | - |
| flask-mysql-dockerfile | 2 | received | 6/6 | 6/6 | - |
| flask-mysql-dockerfile | 3 | received | 6/6 | 6/6 | - |
| flask-nodb-wsgi | 1 | received | 6/6 | 6/6 | - |
| flask-nodb-wsgi | 2 | received | 6/6 | 6/6 | - |
| flask-nodb-wsgi | 3 | received | 6/6 | 6/6 | - |
| flask-postgres-basic | 1 | received | 6/6 | 6/6 | - |
| flask-postgres-basic | 2 | received | 6/6 | 6/6 | - |
| flask-postgres-basic | 3 | received | 6/6 | 6/6 | - |
| lambda-basic | 1 | received | 6/6 | 6/6 | - |
| lambda-basic | 2 | received | 6/6 | 6/6 | - |
| lambda-basic | 3 | received | 6/6 | 6/6 | - |
| lambda-with-deps | 1 | received | 6/6 | 6/6 | - |
| lambda-with-deps | 2 | received | 6/6 | 6/6 | - |
| lambda-with-deps | 3 | received | 6/6 | 6/6 | - |
| node-lambda | 1 | received | 3/6 | 3/6 | - |
| node-lambda | 2 | received | 3/6 | 3/6 | - |
| node-lambda | 3 | received | 3/6 | 3/6 | - |
| partial-web-no-entry | 1 | received | 6/6 | 5/6 | framework |
| partial-web-no-entry | 2 | received | 6/6 | 6/6 | - |
| partial-web-no-entry | 3 | received | 6/6 | 6/6 | - |
| serverless-handler | 1 | received | 6/6 | 6/6 | - |
| serverless-handler | 2 | received | 6/6 | 6/6 | - |
| serverless-handler | 3 | received | 6/6 | 6/6 | - |
| serverless-yml-node | 1 | received | 5/6 | 5/6 | - |
| serverless-yml-node | 2 | received | 5/6 | 5/6 | - |
| serverless-yml-node | 3 | received | 5/6 | 5/6 | - |
| static-many-pages | 1 | no_safe_files | 6/6 | 6/6 | - |
| static-many-pages | 2 | no_safe_files | 6/6 | 6/6 | - |
| static-many-pages | 3 | no_safe_files | 6/6 | 6/6 | - |
| static-plain-html | 1 | no_safe_files | 6/6 | 6/6 | - |
| static-plain-html | 2 | no_safe_files | 6/6 | 6/6 | - |
| static-plain-html | 3 | no_safe_files | 6/6 | 6/6 | - |
| static-with-favicon | 1 | no_safe_files | 6/6 | 6/6 | - |
| static-with-favicon | 2 | no_safe_files | 6/6 | 6/6 | - |
| static-with-favicon | 3 | no_safe_files | 6/6 | 6/6 | - |
| unrecognized-misc | 1 | received | 6/6 | 6/6 | - |
| unrecognized-misc | 2 | received | 6/6 | 6/6 | - |
| unrecognized-misc | 3 | received | 6/6 | 6/6 | - |

## 한계

- 정답은 팀 확정 전 작성자 초안이고 샘플은 합성 프로젝트 20개라, 일반 프로젝트의 결과로 읽을 수 없습니다.
- 실제 응답이 없으면(가짜 응답기) 규칙+LLM 열은 규칙 단독과 같습니다.

## 실행 기록과 관찰 해석

- 기준 실행기: `feat/a5-reference-runner` @ `83fbda9eaf08b42f0c1e89a337a2d400273c923f`. 호출 상한을 지키기 위해 격리 복사본에서 HTTP 재시도를 비활성화하고 계획된 각 호출을 물리 요청 1회로 제한했습니다. 평가 로직·프롬프트·샘플은 수정하지 않았습니다.
- 감사 로그 기준: 48회 성공, 오류 0회, 실제 응답 모델 `gpt-6-sol`; 입력 17,151 토큰, 출력 3,995 토큰(총 21,146). 감사 로그 원문은 공개 결과에 포함하지 않았습니다.
- 행 단위로 60개 중 57개는 동일, 개선 0개, 회귀 3개(총 4필드 감소)였습니다. 회귀는 `ambiguous-both-signals` 2회(각 2필드·1필드 감소)와 `partial-web-no-entry` 1회(1필드 감소)에만 나타났습니다.
- 해석: 이 참고 구성에서는 LLM 병합이 규칙 단독보다 향상되지 않았고, 소폭 낮았습니다. 합성 20개 데이터와 초안 정답표에 한정한 관찰이며 공식 통과/실패 판정이나 일반화 근거가 아닙니다. 공식 고정 기준에 따른 A3/A4/A5 비교는 별도입니다.
