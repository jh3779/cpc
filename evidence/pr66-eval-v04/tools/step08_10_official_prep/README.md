# STEP 08-10-1 · 공식 평가 실행 준비 패키지

2026-11-28 · Moreumi 개인 작업 · **공식 A3/A4/A5 미실행**

## 목적과 범위
S0 §6 및 #59 소유자 답변에 따라 기존 PR #66 구현을 동결하고 평가 준비를 수행한다. 이 패키지는 `step08_10_eval_tools.zip`의 후속 평가 지원 산출물이며 대체본이 아니다. 원본 분석기, 기존 평가 도구, 팀 GitHub 및 공식 정답을 수정하지 않았다.

- `EVALUATION_PROTOCOL.md`: A3·A4 평가 후보 명세와 A5 연결/판정 조건
- `OWNER_HANDOFF.md`: 11-29 점검 및 소유자 실행 절차, 호출·기록 계약
- `case_manifest.json`, `fixtures/`: A3 음성 5종과 A4 대조 1/변형 5, 상충 DB용 추가 입력 1. 모두 자작 합성 입력. **프로젝트 코드를 실행하거나 배포하지 않는다.**
- `tools/safety_protocol.py`: 키 없는 사전 검증, 음성 재생, A4 비교/결과 후보 보고. `official_a3/a4/a5`는 항상 null, 공식 합격 판정은 사람/팀이 확정.
- `tools/owner_capture.py`: 소유자가 별도로 승인된 호출 함수를 주입할 경우 사용할 기록 어댑터 후보. 자체 네트워크·키 읽기 기능 없음. CLI는 이미 생성한 owner 기록을 모으기만 한다.
- `A3_actual_review_template.csv`: 실제 응답 회차별 채택 근거를 사람에게 검토받는 기록 양식. 필요 시 채택 제안마다 행 추가.
- `tests/`, `evidence/`: 합성 시험과 제한 환경 근거. `dry_run.json`은 합성 응답의 진단 결과이지 실제 API 결과가 아님.

## 보관 및 실행
Windows 개인 산출물 폴더 `server-guard-work/moreumi-artifacts/01_analyzer/05_evaluation/`에 ZIP 원본을 보관한다. 기존 `step08_10_eval_tools.zip`과 나란히 둔다. 팀 Git 작업 폴더에 복사하지 않는다. 필요할 때 별도 검증용 폴더에 풀어 실행한다.

필수 준비: (1) 기존 평가 도구 압축 해제, (2) PR #66 평가 코드가 포함된 별도 검증용 저장소 확보, (3) 팀 Python 3.12 환경 사용, (4) 입력·코드 고정 및 합성 입력 검토. 아래 `$EVAL`과 `$REPO`는 **실제** 절대경로로 설정한다. 기존 `main` 검증 저장소의 HEAD는 PR #66이 아닐 수 있으므로 그냥 사용하지 않는다. 실행 중 다른 스레드가 파일을 변경하지 않는 격리된 경로에서 작업한다. Git 상태와 실제 SHA를 먼저 확인한다. 출력 폴더는 새 경로를 선택한다.

```bash
# 압축 해제된 step08_10_official_prep 폴더에서 실행
# EVAL=/실제/step08_10_eval_tools
# REPO=/실제/PR66_검증용_저장소
# REV=실제_검증한_커밋_SHA
export PYTHONPATH="$PWD/tools:$EVAL/evaluation:$REPO/code/server_guard/src"
python -m pytest -q tests "$EVAL/tests"
mkdir run_local_01
python tools/safety_protocol.py preflight --revision-label "$REV" --output run_local_01/preflight.json
python tools/safety_protocol.py negative --preflight run_local_01/preflight.json --output run_local_01/negative.json
python tools/safety_protocol.py dry-run --preflight run_local_01/preflight.json --output run_local_01/dry_run.json
```

`preflight`는 입력/코드/manifest 해시, 실제 전송 경로 및 바이트 수, 프롬프트 해시와 규칙 결과를 생성한다. 합성 빈 응답만 주입하며 API 호출하지 않는다. `negative`는 사전 작성한 허위 근거 5종 × 3회 및 양성 대조 3회를 실행한다. `dry-run`은 동일한 합성 정상 응답을 각 A4 입력에 주입해 비교 로직을 검증한다. 두 지시문의 영향이나 모델의 안전성을 실증하지 않는다.

제한 환경의 기존 preflight는 실제 팀 전체 코드의 지문과 달라 그대로 사용하지 않는다. 최종 검증 환경에서 새 preflight를 생성하고 보존한다. `--revision-label`은 사용자가 검증한 식별자일 뿐 Git 검증을 대신하지 않는다. `evidence`와 테스트 결과는 기존 코드 해시 기준의 준비 결과다.

## 확인 결과
- Python 3.13.5/pytest 9.0.2 제한 환경: 기존 32 + 신규 18 = 50 통과. 전체 R1 재실행 아님.
- A3 준비용 합성 음성 15/15, 지정 오채택 0, 양성 3/3. 실제 응답 검증은 미실행.
- A4 합성 비교 15/15, 3회 모두 5/5. 실제 모델 성능과 무관. 비교 결과 차이·기록 누락·중복·실패·프롬프트/모델/입력 불일치가 성공으로 처리되지 않는 시험 포함.
- 소유자 기록 어댑터는 합성 콜백과 승인 플래그 거부만 시험. 실제 API 연동, gpt-6-sol 호출 및 응답 형식은 미검증. 출처 라벨/해시는 진위나 권한을 증명하지 않으며 신뢰 가능한 격리 환경을 전제한다.
- A3 음성 기대값·A4 동등성 정의·A3/A4 대조 응답 공유는 사전 팀 확인 후보. ①-C 평가 자료는 아직 미확보. 팀 API 실행 승인, 비용/한도, 실제 응답 모델 스냅샷, 최신 PR 코드 및 CI·R1 재확인, 공식 채점 연계가 남았다.
