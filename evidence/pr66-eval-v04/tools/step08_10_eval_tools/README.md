# STEP 08-10-1 · B-04-4 / B-05-5 평가 도구 보완본

2026-11-28 · 개인 검증 산출물. 공식 A3/A4/A5 평가 결과가 아니다.

## 범위
- 기존 `replay_eval.py`, `profile_replay.py`를 재사용. `replay_eval.py`는 실제 응답이 없는 실패 기록에서 모델 스냅샷이 null인 경우만 허용하도록 변경. 기존 6개 시험 유지(어댑터 시험 import 경로만 조정).
- `record_contract.py`: 신규 기록 스키마 1, 엄격한 회차 타입, 시간대 있는 일시, 모델/스냅샷/기록 출처, 입력·코드·프롬프트 해시, 성공/실패 응답 형식 검사.
- `freeze_plan.py`: 명시적 샘플 목록과 실제 사용 중인 소스 및 입력 파일 지문을 고정.
- `batch_eval.py`: 3회차 전체 슬롯 생성, 중복/누락/예상 밖 기록 검출, 실제 무호출 구분, 규칙·제안·결합 및 거부/채택 결과 집계. 정답 채점은 미연결. `coverage_complete`는 재생 또는 정상 무호출 슬롯의 완전성이지 안전성/정확도 합격이 아님. 형식이 잘못된 제안도 재생 자체는 성공할 수 있다.
- `make_demo.py`: 순수 합성 예제 생성, 실제 호출 없음.
- 구현 소스, 공식 평가 정답, 팀 저장소, 기존 ZIP 변경 없음. 본 ZIP에는 평가 도구/시험/합성 예제 및 로그만 포함. 제품 소스는 포함하지 않음.

## 로컬 실행 (WSL, Python 3.12 팀 환경 권장)
PR #66의 평가 대상 코드가 준비된 별도 검증 환경에서, 압축 해제 폴더로 이동한다. 기존 main 기준본이나 실제 제출용 저장소에 파일을 복사하지 않는다. `$REPO`는 분석 모듈이 포함된 고정된 검증용 저장소 절대 경로로 직접 설정한다. `PYTHONPATH`는 실제 경로를 사용한다.

```bash
export PYTHONPATH="$PWD/evaluation:$REPO/code/server_guard/src"
python -m pytest -q tests
python evaluation/make_demo.py demo_local
python evaluation/batch_eval.py demo_local/projects --plan demo_local/plan.json --records demo_local/records.json --output demo_local/report.json --reviewed-synthetic
```

데모는 새 디렉터리에만 생성한다. 보고서 역시 새 파일에만 쓴다. `evidence/demo`는 제한 환경에서 생성된 예시로, 다른 소스 지문에서는 그대로 재생할 수 없다. 새 환경에서는 데모를 새로 생성한다. 실제 팀 전체 코드/환경으로 재실행한 결과는 별도 기록한다.

## 입력 및 기록 형식
샘플 매핑 JSON은 `[ {"sample_id":"sample-01","folder":"project-01"} ]` 같은 목록이다. 폴더는 projects_root 아래 직접 위치한 디렉터리. 샘플 ID 및 폴더 이름은 영숫자/점/밑줄/하이픈만 사용, 중복 금지. 파일 및 폴더 전체의 상대 경로와 바이트 해시, 루트 폴더 이름을 입력 지문에 포함한다. 비밀 파일 이름 패턴/.git/링크/하드링크/특수 파일은 거부. 입력 지문 상한 4096 항목·16 MiB는 이 도구의 로컬 제한이며 S0의 LLM 전송 제한과 별개다. 합성 데이터만 사용한다.

```bash
python evaluation/freeze_plan.py /path/to/reviewed_synthetic_projects --mapping mapping.json --revision-label <verified-commit-or-local-label> --model <requested-model> --model-version <verified-snapshot-or-stub-version> --origin synthetic_stub --output plan.json --reviewed-synthetic
```

실제 소유자 평가 계획은 호출 전 입력·코드 지문을 고정하고, 소유자가 첫 응답에서 스냅샷을 확인한 뒤 실제 모델 버전으로 최종 계획을 정리해야 한다. 이전 입력·코드 지문과 일치 여부를 비교하고, 임의 변경하지 않는다. owner_api 라벨은 기록 출처를 선언하는 값일 뿐 소유자 호출의 증명은 아니다. 이 도구에는 실제 API 호출/소유자 기록 어댑터가 없다. 실제 기록을 임의로 synthetic_stub에서 owner_api로 변환하지 않는다.

신규 records.json은 레코드 배열이다. 예시는 evidence/demo/records.json. 기존 기록은 그대로 신규 스키마에 적합하다고 간주하지 않는다. `schema_version`, `sample_id`, `round_no`, `input_sha256`, `code_sha256`, `model`, `model_version`, `model_version_source`, `record_origin`, `called_at`, `prompt_hash`, `status` 필드가 필요하다. received이면 `response` 필수, call_failed이면 `error_type` 필수 및 response 금지. 실패 당시 응답 스냅샷 미확보 시 `model_version: null`, `model_version_source: unavailable`. 합성은 synthetic_fixture, 소유자 실제 응답은 response_model. 모델 스냅샷은 계획의 기대값과 일치해야 한다. 응답 자체의 스키마/근거 검증은 기존 분석기에서 수행한다. 실제 무호출인 경우 레코드가 없어도 별도 no_call 결과를 기록한다. 호출이 필요한 슬롯의 레코드 누락은 실패이며, 임의로 기본 응답을 생성하지 않는다.

## 검증 결과 및 제한
- Python 3.13.5/pytest 9.0.2, 별도 제한 환경: 32개 통과(기존 6 + 신규 26).
- 합성 데모: 두 프로젝트 × 3회 = 6 슬롯, 실제 재생 3/정상 무호출 3. 누락 대조: 1개 필수 기록 누락 → exit 1, coverage_complete false. 정상 CLI exit 0.
- PR #66의 analyzer.py/analyzer_llm.py 및 기준 main의 analyzer_rules.py 해시 비교 근거는 evidence/source_sha256.txt. 부분 복사본 환경의 전체 코드 지문은 실제 팀 전체 저장소의 지문과 다를 수 있음.
- 소스 파일 지문은 Git 커밋 서명, 실제 로드된 bytecode, 환경 전체, 기록의 진위, 동시 수정 공격을 증명하지 않는다. 사용자가 검토한 합성 입력과 정지된 신뢰 가능한 작업 환경을 전제로 한다. 파일 내용 속 비밀값을 자동 발견하지 못한다. 해시와 출처 라벨은 기록 위조 방지 수단이 아니다.
- 공식 ①-C 데이터/채점기, 실제 모델 스냅샷, API 키 조건, 소유자 응답 전달 및 최종 코드 SHA/CI가 아직 필요하다. 실제 API 및 AWS 호출 금지, 키 불필요. A3/A4 비교 판정 및 공식 A5 채점·3회 점수 평균/범위 계산은 아직 별도 작업이다.

## STEP 08-10-1C 진단 저장 보완본 (2026-11-28, A안 승인)

원본 ZIP을 보존하고 별도 버전으로 작성했다. `evaluation/replay_eval.py`의 `replay_one()` 반환값에 `target_fields`, `skipped_files`(경로·사유 코드), `transmitted_files`(수집된 입력 파일의 상대경로만), `remaining_unknown_fields`(추가 분석 대상 중 최종 unknown)만 추가했다. 기존 반환 필드·레코드 계약·공식 판정·`batch_eval.py`·`safety_protocol.py`·제품 소스는 변경하지 않았다. 새 필드는 로컬 재생에서 관찰한 정보이지 외부 전송 성공 또는 보류의 단일 원인을 증명하지 않는다. `skipped_files`는 중복 사유/경로를 그대로 보존한다. 검증 단계에서 행 생성 자체가 실패하면 진단 필드가 없을 수 있으므로 누락을 0/빈 목록으로 해석하지 않는다. 파일 본문을 새 진단 필드에 추가하지 않는다. 기존 합성 입력 전용 제약은 유지한다.

**최종 보류 비율 및 인과 판정은 미구현·미확정(08-10-1D).** 이 버전은 ①-C 자료, 실제 API 및 공식 점수 없이 보조 관찰의 원시 자료만 보존한다. `evidence/`의 기존 결과는 원본 버전의 과거 증적이며 이번 변경 후 결과가 아니다. 이번 변경 근거는 `evidence/diagnostic_capture/`에 별도로 저장했다.

검증 현황: Python 3.13.5/pytest 9.0.2 환경에서 통제된 분석기 응답을 사용한 신규 계약 시험 5건 및 기존 녹화·재생 독립 시험 3건 통과. 실제 제품 분석기 모듈이 이 실행 환경에 없어 기존 50건과 신규 실제 분석기 연결 시험 전체 실행은 수집 단계에서 차단됐다. Python 3.12 환경도 미확보. 팀의 실제 고정 코드로 아래 명령을 실행해야 회귀 확인이 완료된다(기존 50 + 신규 6 = 예상 56건).

```bash
# EVAL: 이 보완 ZIP 압축 해제 폴더(README.md 위치)
# PREP: 기존 step08_10_official_prep.zip 압축 해제 폴더(README.md 위치)
# REPO: PR #66 평가 대상 코드가 준비된 검증용 저장소 절대경로
# 실행 전 실제 SHA·환경·경로를 확인; 팀 원본/원본 ZIP 덮어쓰기 금지.
git -C "$REPO" rev-parse HEAD
python3.12 --version
PYTHONPATH="$PREP/tools:$EVAL/evaluation:$REPO/code/server_guard/src" \
  python3.12 -m pytest -q "$EVAL/tests" "$PREP/tests"
```

공식 A3/A4/A5는 이 도구 시험과 별개이며 실제 API 실행은 소유자 승인 조건 충족 이후에만 수행한다.
