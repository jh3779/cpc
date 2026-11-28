# D5 사용자 말 해석 — 기존 평가 근거 v1.1

기준일 2026-11-28(토). 담당 Moreumi. 관련 #24, #61, #63, #65. 기존 평가 자료를 팀에서 직접 열람·검증할 수 있도록 공유하는 중간 제출이다. 해석기·기존 채점·운영 흐름·기본 pytest 수집 대상은 변경하지 않는다. A/B 후속 개선 완료 또는 팀 채택을 의미하지 않는다.

## 1. 먼저 읽을 자료

- [평가 기준](D5-평가기준-v01-20261128.md), [시험 데이터 및 기대값](D5-시험데이터-v01-20261128.json)
- [실제 G07 계획](g07/실행-계획.json), [성공 기록](g07/성공-기록.json), [최초 실패 기록](g07/최초-실패-기록.json)
- [과거 재채점 v1.0](historical/재채점-v10.json), [v1.1](historical/재채점-v11.json), [통합 검증 원본](historical/통합-검증.json)
- [실행 코드 스냅샷](D5-러너-스냅샷-v01-20261128.zip), [무결성·출처 및 이번 검증 기록](manifest.json)

## 2. 확인한 수치와 분모 (✅ 기존 기록 및 이번 독립 대조)

| 영역 | 결과 | 해석 |
| --- | --- | --- |
| 데이터 | 기존39 + 신규16 = 정식55, Track B6 별도 | 합성 텍스트, 기준일별 사례, 실사용 분포 미확인 |
| 역사 기록 동일 출력 재채점 | 121/163→123/163 (74.23→75.46%) | v1.1 별칭 추가, H11 두 행만 변경. 모델 성능 개선 아님 |
| 기존 213행 | M123/X40/U44/RP6/E0 | 14세트, 평가 가능한 정형163. 다른 방식/데이터 섞인 집계, 모델 비교 지표 아님 |
| G07 Direct | 40/48 (83.33%) | new16 × 3회 |
| G07 Hybrid | 38/48 (79.17%) | new16 × 3회 |
| G07 전체 정형 | 78/96 (81.25%) | Track B36행은 RP, 정확도 제외 |
| G07 성공 | 132 실제 요청/응답 | 22사례 × 2방식 × 3회. 모델 반환 gpt-6-luna |
| G07 최초 인증 실패 | 1 실제 요청, E1/U131 | 정상 132회와 분리. 누적 물리 요청133회 |

G07은 원본 계획·파싱된 응답 JSON·최종 Reply·채점 및 오류 기록을 보존한다. HTTP 응답 전문/인증 헤더는 보존하지 않는다. 최초 실패는 녹화 응답으로 재생할 수 없다. 당시 사용량 50,730 입력/14,354 출력 토큰(성공 기록, 출력에 reasoning 9,283 포함). 실제 비용·한도는 미확인. 과거 API 기록은 새 호출 승인이 아니다. 실제 호출은 소유자 원칙 및 별도 승인(#65) 대상이다.

## 3. 재현 환경과 버전

기준 소스 reference_commit `190cdf8eaa2b3917c2a09539316d5481610d1bf8`, 실제 G07 checkout `2225d21debae65fa9439c4f2cf3b780acc2b999a`, scorer `d5-lex-local-v1.1`, 데이터 `d5-v1.0`, raw diagnostics `d5-raw-v1.1`. Direct는 기존 direct-v2, Hybrid는 LLM 의미 추출 후 코드 날짜 변환(해석 호출에서 RuleInterpreter 호출 안 함). [Hybrid 코드](https://github.com/jh3779/server-guard/blob/2225d21debae65fa9439c4f2cf3b780acc2b999a/code/server_guard/src/server_guard/llm_arm2.py#L55-L109).

스냅샷 10개 파일은 기존 저장소의 필요한 의존 모듈 전체를 포함하는 독립 설치물이 아니다. 반드시 당시 고정 커밋의 별도 worktree에서 사용한다. 기존 운영 소스/다른 사람 worktree에 덮어쓰지 않는다. 스냅샷 내부 7개 해석·평가 소스는 실제 G07 계획의 바이트 해시와 일치한다(Windows CRLF 포함); 압축 내부 원래 상대 경로 유지. Git checkout의 자동 줄바꿈 변환 후에는 해시가 달라질 수 있으므로 ZIP을 그대로 풀어 사용한다. 복사 파일을 커밋하지 않아야 기존 checkout HEAD가 보존된다.

## 4. API 없이 정확한 동일 코드 재생(팀용 절차)

아래는 **원본 커밋이 로컬 Git 객체로 확보된 경우**의 절차다. Git 객체 확보는 별도 읽기 작업이며, 이미 확보된 경우 네트워크가 필요 없다. 먼저 파일과 내부 항목 해시를 manifest와 대조하고, 새 임시 경로에만 작업한다. 기존 환경의 Python을 사용하며 키 없는 격리 환경, 인터넷 차단 상태에서 수행한다. 라이브 모드/승인 파일/실제 AWS·LLM 호출 금지. 예시는 Bash, 경로와 Python 실행기는 본인 환경에 맞춘다.

```bash
# 이 PR 자료를 열람할 수 있는 checkout에서 저장소 루트 기준으로 실행
EVIDENCE="$(pwd)/code/server_guard/results/d5-baseline-v1.1"
PIN=2225d21debae65fa9439c4f2cf3b780acc2b999a
# 오프라인 실행 전 로컬 객체 존재 확인. 없는 경우 중단.
git cat-file -e "$PIN^{commit}" || exit 1
# 새 경로만 사용. 이미 존재하는 경로 사용 금지.
WORK="$(mktemp -d)/d5-pinned"
git worktree add --detach "$WORK" "$PIN" || exit 1
# 승인된 10개 스냅샷을 새 worktree에만 추출 (기존 파일 3개도 정확 바이트로 복원)
python -m zipfile -e "$EVIDENCE/D5-러너-스냅샷-v01-20261128.zip" "$WORK"
cd "$WORK/code/server_guard" || exit 1
# Python 표준 라이브러리 및 저장소의 기존 의존 모듈, 별도 환경 이용
# API 키/실계정 자격증명 없이 오프라인 상태에서 실행
PYTHONPATH=src python -B - "$EVIDENCE" <<'PYCODE'
import json, sys, pathlib, hashlib
from server_guard.d5_live import code_identity, recheck_saved
from server_guard.d5_eval import validate_frozen_datasets
p = pathlib.Path(sys.argv[1])
plan = json.loads((p / 'g07/실행-계획.json').read_bytes())
assert code_identity() == plan['code'], 'HEAD 또는 소스 해시 불일치: 중단'
validate_frozen_datasets()
for name, expected in [('성공-기록.json', (132,0)), ('최초-실패-기록.json', (0,132))]:
    result = json.loads((p / 'g07' / name).read_bytes())
    assert result['plan'] == plan
    checked = recheck_saved(result)
    print(name, checked)
    assert (checked['checked'], checked['skipped']) == expected and not checked['differences']
PYCODE
```

위 정확한 HEAD 재생의 기대값은 성공 checked132/skipped0/differences0, 최초 실패 checked0/skipped132/differences0이다. SUB-02에서는 재구성 HEAD 불일치로 원본 함수가 정상 거부했다. **SUB-03(2026-11-28)에서는 사용자 Windows PC의 별도 로컬 복제 저장소에서 정확한 HEAD와 소스 해시, 원본 실행 계획을 대조한 뒤 원본 recheck_saved를 실행해 위 기대값을 모두 확인했다(✅).** 아래 Bash 예시 자체를 실행한 것은 아니며, 동일 함수를 호출하는 별도 격리 실행기를 사용했다. 실패 시 조건 변경 없이 중단한다.

### 과거 기록 재채점

원본 평가 JSON 5개와 INT01 전후 보고서는 이름 대응 및 원본 해시를 manifest에 보존했다. 저장된 raw JSON과 고정 기대 Reply로 별도 변환·재채점할 수 있다. 원래 제공자 전체 녹화 파일은 이 패키지에 중복 포함하지 않는다. 기존 저장소 `llm_record_v1.json`, `llm_record_v2.json`이 있는 checkout에서만 역사 initial15 원본 replay를 시도한다. 예시(새 결과 경로 필수):

```bash
PYTHONPATH=src python -B -m server_guard.d5_eval --mode replay --dataset old15 --record results/llm_record_v2.json --interpreter direct --model gpt-4o-mini --run 0 --prompt-version 2 --legacy-initial15 --out /tmp/d5-replay-v2-new.json
```

v1은 record 파일 및 prompt-version만 1로 변경한다. Luna 역사 기록 원래 입력 파일(`llm_record2_luna.json`)의 재현은 해당 원본이 필요하며 이번 패키지에는 그 전체 입력 파일이 없다. 기록되지 않은 raw는 Gold에서 만들어 내지 않는다. 위 원본 CLI 재생 명령은 이번 SUB-02에서 직접 실행하지 않았다. 대신 저장된 raw 108행과 Rule 61행을 동일 로컬 코드로 다시 평가하여 총169행의 비교 필드 일치를 직접 확인했다. U44는 그대로 유지했다.

## 5. 이번 패키지 검증과 남은 한계

✅ 재구성 임시 환경 Python3.13.5 / pytest9.0.2에서 D5 98개 통과. 고정 데이터 4개 fingerprint 일치, G07 계획 132 job 일치, 파일7/7 일치, 성공 raw132건 변환·채점 결과 일치, 역사 raw108+Rule61 결과 일치, 미평가44 유지. 원래 HEAD와 다른 환경에서 recheck_saved가 성공/실패 원본 모두 거부. G07의 raw가 없는 최초 실패 132행은 재생 불가로 분리. Python audit 기반 기존 guard로 네트워크 및 허용 밖 파일쓰기/프로세스 실행 차단, 차단 이벤트0. OS 수준 완전 격리 증명은 아님. 이번 신규 실제 API 호출0. 세부 결과는 manifest의 validation에 있다.

✅ SUB-03 실제 고정 HEAD 재생: Python 3.12.10, HEAD 2225d21, 소스 7/7·계획 132 jobs 일치. 원본 recheck_saved 성공 132/132, 차이 0, 최초 실패 0개 재생·132개 제외, 신규 실제 API 호출 0, 안전장치 차단 0. 원본 저장소 HEAD/status 및 선택 파일 10개 전후 일치, 격리 복제 사후 검사 통과. 원본 증빙 ZIP의 해시와 실행 결과는 manifest의 pinned_replay_validation 참조. SUB-02의 거부 기록은 기존 검증 이력으로 보존한다.

⬜ 전체 팀 CI 및 다른 팀원의 환경은 아직 확인하지 못했다. 오프라인은 사용자 확인과 Python 감사 안전장치 기록에 근거하며 OS 수준 네트워크 격리 증명은 아니다. #63은 미병합 기준으로 검토. PR63 수정 후 기존 D5 고정 기준선 시험 1개가 11→13 개선 때문에 실패(IMP)하는 것이 별도 검증에서 확인되었으므로, 이 스냅샷의 시험을 팀 기본 tests에 즉시 편입하지 않는다. 정식 통합 전 시험 기댓값 관리 방식 별도 협의 필요. 실제 운영 연결 검증, 실제 사용자 문장 분포, 다중 턴, 다른 모델 일반화 및 안전 보장 없음. A/B 추가 개선·검증 자료는 후속 제출 범위. 팀 공통 승인, PR 병합, 실제 API는 별도 결정.
