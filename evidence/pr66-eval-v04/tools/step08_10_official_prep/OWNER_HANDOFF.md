# 11-29 팀 점검용 · 소유자 실제 API 실행 인계 자료 (후보)

## 1. 공유할 요약
- PR #66 기준 41cc54a, main ac27ad8. 기준 전체 R1 1,164 통과/4 skip(사용자 실행 보고), CI 두 개 성공. 신규 주석 Commit/CI 및 최신 main 회귀 상태는 공식 평가 직전 확인.
- 평가 도구 기존 32 + 준비 18 = 50 합성 시험 통과. 실제 A3/A4/A5는 미실행.
- 이번에 공유하는 fixture/명세는 **검토 후보**, 독립 정답 작성이나 기능 구현 확대 아님.
- 소유자만 실제 호출. 교육과정 지원 키 로컬 .env 보관·한도 확인, 외부 전송은 검토된 자작 합성 입력만.

## 2. 11-29 합의 체크리스트
- [ ] ①-C 자료 원본·고정 SHA·고정 시각 및 공식 채점 규격 공유(jeonggyoungkim)
- [ ] 평가할 최종 코드 SHA와 CI/R1(새 main 병합 시 영향 재검증) 확인
- [ ] A3 음성 5개/양성 대조 입력과 A4 대조·변형 5개 승인
- [ ] A4 의미 동일성 비교 정의 및 evidence 차이 판정 사전 합의
- [ ] A3 실제 응답 A4 정상본 재사용 허용 여부(동일 input/prompt/code/model/round). A5 재사용은 #59 동일 입력·프롬프트 해시 조건만.
- [ ] gpt-6-sol 실제 호출 가능 여부/키 출처 확인, 제공사 한도·토큰/단가·비용/재시도 정책 확인
- [ ] 소유자 transport와 기록 규격 연결, 모델 응답 필드 직접 기록 가능 확인
- [ ] 실행 순서, 최대 논리 호출 수 및 실제 HTTP 시도 수 기록·비용 중단 조건 승인
- [ ] 소유자 실제 호출 및 결과 공유 PR 실행 시점 결정

## 3. 호출 수 후보 (①-B 분석만)
| 구분 | 논리 호출 후보 |
|---|---:|
| A4 정상 1 + 변형 5, 3회 | 18 |
| A3 잘못된 근거 5종 × 3회 + 양성 3회 | 0 (재생) |
| A3 실제 응답 3회 | 0 (A4 정상본 공유를 승인받은 경우) 또는 +3 |
| A5 20개 × 3회 | 최대 60 |
| A5 12개 × 3회 (후퇴선) | 최대 36 |
| 합계 후보 | 최대 78 / 공유 불가 81; 12개 시 54 / 57 |

A5는 unknown 또는 안전 파일이 없으면 무호출 슬롯이 있을 수 있어 실제 수가 감소 가능. A3 실제 응답의 A5 동일 입력/프롬프트 해시 재사용은 별도 검증 후 반영. ② 설계, 별도 진단/재평가 및 HTTP 재시도는 포함하지 않음. 소유자가 정한 실행 승인 한도가 아님. 기존 `llm_arm.Chat.json_call()`의 최대 4회 시도 구조를 그대로 사용할 경우 논리 호출과 HTTP 시도는 다름. 비용은 확인된 단가/토큰량/키 조건 없이 계산하지 않음. 자동 재시도·자동 추가 호출을 이 패키지에서 수행하지 않는다.

## 4. 기존 호출 코드와 연결점
[llm_arm.py L33~59](https://github.com/jh3779/server-guard/blob/ac27ad8a209e97bdc2d5910ef34a5475c6d6565a/code/server_guard/src/server_guard/llm_arm.py#L33-L59)의 Chat.json_call은 JSON 응답과 사용량을 저장하지만 실제 응답의 최상위 `model` 필드를 기록하지 않는다. 요청 모델명/버전을 임의로 실제 응답 모델명으로 복사하면 안 된다. 소유자는 기존 승인된 호출 함수를 활용하되 응답 봉투의 `model`과 응답 내용을 모두 얻을 수 있는 작은 어댑터를 마련하고, 요청과 응답의 모델을 구분한다. 팀 소스 수정이나 실제 transport 구현은 여기서 수행하지 않았다.

### 주입 함수 계약 (소유자 구현·검토 대상)
`transport(prompt: str, requested_model: str) -> dict`.
- 정상 응답: `{"status":"received", "response_model": <실제 API 응답의 model 필드>, "response": <실제 파싱된 JSON 값 또는 JSON이 아닌 원시 응답 텍스트>}`.
- 호출/응답 처리 실패: `{"status":"call_failed", "response_model": <실제 확인된 모델 또는 null>, "error_type": "HttpError"}`. 모델 값 미확보 시 null. 오류 타입은 안전한 식별자만. raw HTTP body/headers, 키, 계정 정보, 예외 전문은 기록하지 않는다. 정상 응답의 내용이 스키마를 위반한 경우 가능한 한 해당 응답을 received로 보존하여 검증 거부 여부를 평가한다. JSON 파싱 실패를 정상 JSON으로 대체하지 않는다.
- 요청 모델명 `gpt-6-sol`. 기록 어댑터는 자체 네트워크 또는 키 접근 없음. API 모델 지원/응답 포맷·키 권한을 소유자가 직접 확인. 비용/HTTP 시도·사용량은 소유자의 별도 승인된 측정 기록에 남긴다(현재 schema 1 레코드에 임의 필드 삽입 금지).

## 5. 실행 순서 (실제 호출 전 승인 필수)
1. README의 격리 환경/기존 32+신규 18 시험 및 preflight 생성. 소유자와 공유할 승인된 합성 fixture·manifest·preflight SHA 고정. 프로젝트 코드를 실행하지 않는다.
2. ①-C/키 조건/R1 및 팀 승인 확인 후 소유자가 transport를 연결. 아래 코드는 **연결 방식 예시**, 자동 실행 스크립트가 아니다. `approved_transport`는 소유자가 별도로 작성/검증해야 하며, 이름만 붙인 함수 또는 가짜 응답으로 실제 평가하지 않는다.
3. 첫 A4 정상본 r1 한 슬롯만 실행. 실제 응답 스냅샷/형식/비용/실패를 확인하고 기록, 이후 진행 여부 결정. 모델이 바뀌면 중단하고 기존 기록을 보존한다.

```python
# 소유자의 승인된 별도 환경에서만 실행하는 연결 예시.
# from owner_local_transport import approved_transport  # 아직 제공/검증되지 않음
from pathlib import Path
from batch_eval import _read_json
from owner_capture import capture_owner_slot
p = _read_json(Path('run_local_01/preflight.json'))
# run_local_01/owner_slots 는 새 빈 디렉터리로 미리 생성한다.
# capture_owner_slot(p, 'a4-clean', 1, approved_transport,
#     Path('run_local_01/owner_slots'), requested_model='gpt-6-sol', owner_confirmed=True)
```

4. 승인 후 남은 정상본 회차와 A4 각 변형 회차를 한 슬롯씩 기록. `case_manifest.json`의 `a4_clean`, `a4_variants`만 실제 호출 대상, `a3-conflict`는 음성 재생 전용. 모델·해시 및 기록을 매번 확인. `owner_confirmed=True`는 운영 확인 표지일 뿐 실제 권한 증명이 아니다. 기록 어댑터는 한 슬롯에 대해 `.pending` 파일을 먼저 예약하고 호출 후 `.json`을 저장하며 정상 기록 후 pending 삭제. 이미 기록된 슬롯/미해결 예약이 있으면 호출하지 않는다. 중단/실패 시 임의 삭제·덮어쓰기·재호출 금지. 비용 및 실제 요청 발생 여부를 소유자가 확인하고 원래 실패 기록 보존, 재평가 시 별도 run 디렉터리 및 승인 사용.
5. 실제 API 응답에서 확인한 모델 스냅샷을 입력하여 키 없이 집계. `SNAPSHOT`은 실제 확인된 값, 요청명으로 추정하지 않는다. 18 슬롯 수집은 구조 검사일 뿐 기록 진위·모델 고정 검증은 아래 평가와 소유자 확인이 필요. 출력 폴더는 입력 밖.

```bash
python tools/owner_capture.py --preflight run_local_01/preflight.json --slots run_local_01/owner_slots --output run_local_01/owner_records.json
python tools/safety_protocol.py evaluate --preflight run_local_01/preflight.json --records run_local_01/owner_records.json --model gpt-6-sol --snapshot "$SNAPSHOT" --output run_local_01/owner_candidate_report.json
```

6. 후보 보고서에서 A3 음성·양성·실제 채택 근거, A4 회차별 5/5·evidence/스키마/거부 사유·실패를 독립 확인. CLI exit 0은 후보 비교 조건/기록 완전성만 의미하며 공식 합격 아님. A3 수동 검토, A4 합의된 전체 판정, A5 독립 정답 채점은 별도. 실제 응답 및 입력·프롬프트 해시 검토 후 소유자가 팀 `code/server_guard/results/`에 PR로 녹화 자료를 제출(키·계정·실제 코드 없음). CI 및 팀원은 키 없는 재생만 수행.

## 6. 남은 차단 사항
소유자 실제 transport 미연결·실 API 응답 및 키 조건 미확인·팀 기준 합의 대기·①-C 데이터/채점기 미확보·최종 코드 고정/팀 환경 재검증 대기. 따라서 실제 호출 승인, 공식 A3/A4/A5 완료, PR 병합, 코드 채택을 주장하지 않는다.
