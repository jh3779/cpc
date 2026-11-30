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
| G07 성공 | 132 실제 요청/응답 | 22사례 × 2방식 × 3회. 모델 반환 gpt-6-luna |
| G07 최초 인증 실패 | 1 실제 요청, E1/U131 | 정상 132회와 분리. 누적 물리 요청133회 |

### 동일 응답의 별칭 조건별 정확도

동일한 정형 평가 96행의 저장된 기대 Reply와 실제 Reply를 독립 비교했다. intent·keep_until·condition은 정확값, preserve는 동일 별칭을 양쪽에 적용한 문자열 집합 일치이며, 네 필드가 모두 일치해야 Matched다.

| 조건 | 과거 정형 기록 | G07 Direct | G07 Hybrid | G07 전체 |
| --- | ---: | ---: | ---: | ---: |
| T1 별칭 없음 | 120/163 | 37/48 (77.08%) | 33/48 (68.75%) | 70/96 (72.92%) |
| T2 설정 파일→설정만 | 122/163 | 37/48 (77.08%) | 33/48 (68.75%) | 70/96 (72.92%) |
| T3 설정·업로드 별칭(기존 v1.1) | 123/163 | 40/48 (83.33%) | 38/48 (79.17%) | 78/96 (81.25%) |

과거 213행 중 미평가 44행과 정성 검토 대상 6행을 제외한 163행을 비교했다. T1→T2에서 H11 Direct·Hybrid 2행, T2→T3에서 G02 Hybrid 1행의 전체 판정이 달라졌다. 기록된 v1.0의 121/163에는 G02 Hybrid의 실제 `업로드 파일`을 `업로드`로 변환해 Matched로 기록한 결과가 포함된다. 기존 v1.0→v1.1의 121/163→123/163에서 달라진 행은 H11 2행이다. 각 조건은 동일 응답에 다른 채점 규칙을 적용한 비교다. [과거 Hybrid](historical/기존-루나-혼합.json) · [v1.0](historical/재채점-v10.json) · [v1.1](historical/재채점-v11.json) · [통합 검증](historical/통합-검증.json) · [시험 데이터](D5-시험데이터-v01-20261128.json)

정형 신규 문장 16개를 방식별로 3회 평가했다. Track B의 별도 문장 6개에서 나온 응답 36행은 정성 검토 대상으로, 위 정확도 분모에서 제외했다.

G07은 원본 계획·파싱된 응답 JSON·최종 Reply·채점 및 오류 기록을 보존한다. HTTP 응답 전문/인증 헤더는 보존하지 않는다. 최초 실패는 녹화 응답으로 재생할 수 없다. 당시 사용량 50,730 입력/14,354 출력 토큰(성공 기록, 출력에 reasoning 9,283 포함).

### 실제 호출 승인 및 실행 기록

G07 평가는 2026-11-28에 합성 시험 데이터와 기준선 모델 `gpt-6-luna`로 실행했다. 저장된 기록상 실제 요청은 133회(성공 132회, 최초 인증 실패 1회)다.

소유자는 2026-11-29에 이 133회를 승인 범위로 기록했다. 2026-11-28 실행 당시의 사전 승인 여부는 미확인이다. 실제 호출 주체, API 키 출처, 실제 비용 및 호출 한도도 저장소 기록 기준 미확인이다. [G07 소유자 승인 기록](https://github.com/jh3779/server-guard/pull/75#issuecomment-7247798555)

팀 전체 합의는 미확인이며 PR #75의 최종 리뷰 승인도 남아 있다. #59의 78회 승인은 ①-B 평가 범위에 한정된다. #65의 D5 독립 개선 실험은 별도 계획이다. [#79 소유자 결정](https://github.com/jh3779/server-guard/issues/79#issuecomment-7247731969) · [#59 호출 승인](https://github.com/jh3779/server-guard/issues/59#issuecomment-7247798108) · [#65 실험 협의](https://github.com/jh3779/server-guard/issues/65#issuecomment-7236997453)

### 별칭이 판정에 미친 영향

T3의 기존 전체 Reply 판정 96/96 및 필드별 판정 384/384가 독립 비교와 일치했다. 업로드 파일→업로드 별칭은 A06·A13의 preserve 12행을 일치로 바꾸며, 그중 A13 6행과 A06 Hybrid 2행의 전체 판정도 일치로 바뀐다. 나머지 A06 4행은 날짜 불일치가 남는다. 전체 +8.33%p는 동일 응답의 채점 규칙 차이이며 모델 개선이 아니다. 설정 별칭 단독 효과는 이번 G07에서 0행이다.

| 사례 | 원문 | 기대 `preserve` | 실제 `preserve` (사례별 6행) |
| --- | --- | --- | --- |
| A06 | 다음 팀에서 확인할 자료가 있어서 이번 주 토요일 시연이 끝나면 서버는 꺼 주시고, 로그와 업로드 파일은 남겨 주세요. | 로그, 업로드 | 로그, 업로드 파일 |
| A13 | 서버는 지금 중지해도 되고, 업로드 파일은 남겨 주세요. | 업로드 | 업로드 파일 |

| 별칭 검토 사례 | 원문 보존 대상 | 기존 Gold |
| --- | --- | --- |
| G02 (old15) | 업로드 파일 | 업로드 |
| A06 (G07) | 로그, 업로드 파일 | 로그, 업로드 |
| A13 (G07) | 업로드 파일 | 업로드 |

[#61 협의](https://github.com/jh3779/server-guard/issues/61#issuecomment-7220888157)의 설정/설정 파일 인정 범위에 근거해 T2를 비교 지표로 제안한다. 업로드 관련 별칭은 팀 공통 승인 미확인으로 채택을 보류하며 T3는 기존 기록으로 보존한다. A06·A13 원문의 업로드 파일을 Gold에서도 그대로 사용하는 가상 비교(T4, 설정 별칭만)에서는 40/48·38/48·78/96이 산출됐다. 이는 라벨 변경 가능성 검토이지 새 Gold 채택이 아니다. 실제 보존 자원 매핑의 동일성 및 독립 정성 검토는 별도이며 기존 Gold·scorer·응답을 수정하지 않는다.

기존 별칭을 유지하면 v1.1의 과거 점수를 그대로 비교할 수 있지만 실제 보존 자원에서 두 표현을 같은 대상으로 처리해도 되는지 확인이 필요하다. Gold를 바꾸면 이 두 문장의 원문 표현과 기대값을 맞출 수 있지만 데이터 버전과 분모, 적용 기준을 명시하고 과거 결과를 같은 조건에서 다시 비교해야 한다. 이번 제출은 기존 Gold와 T3 기록을 보존하고 T2를 비교 지표로 병기한다. 팀 공통 기준은 협의 후 확정한다.

#61에서 `업로드`는 조사 제거를 설명하는 사례였다. 팀이 명시적으로 협의한 별칭은 `설정 파일`과 `설정`이다. 기존 채점 기록에는 `업로드 파일`과 `업로드`를 같게 처리한 사례가 있다. [#61 협의](https://github.com/jh3779/server-guard/issues/61#issuecomment-7220888157) · [#79 추가 검토](https://github.com/jh3779/server-guard/issues/79#issuecomment-7256870591)

#65에서는 신규 평가에 한해 G02·A06·A13의 Gold를 원문 표현에 맞춘 별도 버전으로 만들고 설정 관련 별칭만 유지하는 안을 제안했다. 이 안은 팀 협의 대기 상태이며 이번 비교에는 기존 Gold와 채점 기준을 사용했다. [#65 제안](https://github.com/jh3779/server-guard/issues/65#issuecomment-7256960430) · [#79 검산 회신](https://github.com/jh3779/server-guard/issues/79#issuecomment-7257347820)

근거: [고정 데이터](D5-시험데이터-v01-20261128.json), [성공 기록](g07/성공-기록.json), [평가 기준](D5-평가기준-v01-20261128.md), [#75 리뷰](https://github.com/jh3779/server-guard/pull/75#pullrequestreview-6098429514). 이번 독립 비교는 저장된 JSON의 재채점이며 Python 원본 scorer 또는 raw 변환의 신규 실행이 아니다.

## 3. 재현 환경과 버전

기준 소스 reference_commit `190cdf8eaa2b3917c2a09539316d5481610d1bf8`, 실제 G07 checkout `2225d21debae65fa9439c4f2cf3b780acc2b999a`, scorer `d5-lex-local-v1.1`, 데이터 `d5-v1.0`, raw diagnostics `d5-raw-v1.1`. Direct는 기존 direct-v2, Hybrid는 LLM 의미 추출 후 코드 날짜 변환(해석 호출에서 RuleInterpreter 호출 안 함). [Hybrid 코드](https://github.com/jh3779/server-guard/blob/2225d21debae65fa9439c4f2cf3b780acc2b999a/code/server_guard/src/server_guard/llm_arm2.py#L55-L109).

스냅샷 10개 파일은 기존 저장소의 필요한 의존 모듈 전체를 포함하는 독립 설치물이 아니다. 반드시 당시 고정 커밋의 별도 worktree에서 사용한다. 기존 운영 소스/다른 사람 worktree에 덮어쓰지 않는다. 스냅샷 내부 7개 해석·평가 소스는 실제 G07 계획의 바이트 해시와 일치한다(Windows CRLF 포함); 압축 내부 원래 상대 경로 유지. Git checkout의 자동 줄바꿈 변환 후에는 해시가 달라질 수 있으므로 ZIP을 그대로 풀어 사용한다. 복사 파일을 커밋하지 않아야 기존 checkout HEAD가 보존된다.

### 평가 모델과 Hybrid 표현 범위

G07 요청 및 기록상 반환 모델은 gpt-6-luna(성공 132/132)다. [#59](https://github.com/jh3779/server-guard/issues/59#issuecomment-7234708471)의 gpt-6-sol 지정은 ①-B 공식 평가 협의에 해당한다. #65 D5 후속 실험의 모델 확정은 별도이며, 서로 다른 모델의 점수 차이를 해석기 개선 효과로 해석하지 않는다. 후속 실험은 동일 모델·동일 조건 기준선과 개선군을 비교하는 방향이다.

기존 Hybrid의 `anchor.type`은 `weekday`, `today`, `tomorrow`, `day_after_tomorrow`, `month_end`, `none`을 지원한다. `resolve_date()`의 일반적인 임의 상대 일수 및 절대 날짜 표현·변환은 지원되지 않는다. A01(절대 날짜) 및 A09(3일 뒤)는 Hybrid 각각 3/3에서 anchor.type=none 및 날짜 누락을 관찰했다. A01은 2/3에서 preserve에 서버도 추가됐다. 특정 날짜가 기존 요일로 표현 가능하더라도 일반적 해결이 보장되지 않는다. A02·A06의 요일과 사건 결합은 기존 표현 범위 내이며 총 12회 중 날짜 누락 7회(Direct 6/6, Hybrid 1/6)를 확인했다. 이는 IMP-07 프롬프트 개선 후보이고 실제 개선 효과는 미검증이다. A11은 날짜 오류가 아니라 Hybrid 3/3의 불필요한 preserve 서버 추가(IMP-08)다. 기존 출력 구조와 해석기 코드는 변경하지 않으며 구조 확장은 별도 검토한다.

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

⬜ SUB-02/03 당시 전체 팀 CI 및 다른 팀원의 환경은 확인하지 못했다. 이후 저장소 소유자는 별도 임시 worktree에서 고정 커밋을 독립 재현했고 성공 기록 checked 132/skipped 0/차이 0, 최초 실패 기록 checked 0/skipped 132/차이 0을 확인했다. [#75 소유자 리뷰](https://github.com/jh3779/server-guard/pull/75#pullrequestreview-6098429514) 오프라인은 사용자 확인과 Python 감사 안전장치 기록에 근거하며 OS 수준 네트워크 격리 증명은 아니다. 당시 #63은 미병합 기준으로 검토했다. PR63 수정 후 기존 D5 고정 기준선 시험 1개가 11→13 개선 때문에 실패(IMP)하는 것이 별도 검증에서 확인되었으므로, 이 스냅샷의 시험을 팀 기본 tests에 즉시 편입하지 않는다. 정식 통합 전 시험 기댓값 관리 방식 별도 협의 필요. 실제 운영 연결 검증, 실제 사용자 문장 분포, 다중 턴, 다른 모델 일반화 및 안전 보장 없음. A/B 추가 개선·검증 자료는 후속 제출 범위. 팀 공통 승인, PR 병합, 실제 API는 별도 결정.

### 2026-11-29 추가 검증 및 해석 한계

정형 55개 의도 분포는 keep_until 26, stop_after_event 6, stop_now 7, keep 4, unclear 12다(Track B6 제외). 즉시 중지 및 운영 유지 표본이 제한적이며 실제 사용자 분포·전체 운영 안전성을 대표하지 않는다.

- [#75 리뷰](https://github.com/jh3779/server-guard/pull/75#pullrequestreview-6098429514)에서 리뷰어가 고정 2225d21의 새 worktree로 독립 재생하여 성공 checked132/skipped0/차이0, 최초 실패 checked0/skipped132/차이0을 확인했다.
- 사용자 WSL 검증에서 최초 제출 원본·PR·결합 후보 16/16, manifest 15/15, checkout 263/263, 실행 모드 6/6 일치. 2026-11-29 00:53, main 15700a03과 기존 PR 09222bb 결합 후보 e16e880의 공식 local_ci.sh 문서 검사 통과, 1310 passed/4 skipped, 외부 네트워크 격리 PASS, 종료코드0, CLEAN을 확인했다. 해당 결과는 사용자 실행 요약에 근거하며 전체 로그 독립 재실행이나 skip 사유 검증은 아니다.
- 위 공식 검사 결과는 e16e880에 한정된다. 이후 보완 Commit의 공식 검사는 별도다. SUB-02/03의 한계와 기존 평가 원본은 그대로 보존한다. #63은 이후 병합됐으나 기존 스냅샷의 고정 기대값 관리 문제와 팀 기본 시험 편입 판단은 별개다.
