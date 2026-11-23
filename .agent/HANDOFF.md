# Agent Handoff

<!--
  이 문서는 항상 "현재 상태"만 담는다. 과거 세션 기록을 계속 덧붙이지 않는다.
  매 체크포인트마다 아래 섹션 전체를 다시 쓴다(append가 아니라 overwrite).
  지나간 기록이 필요하면 SESSION_LOG.md 또는 git history를 본다.
-->
_갱신: 2026-11-23(월) 12:30 — 체크포인트 #6 (GCP 실행 시험 2종, 시험 기록·미시험 목록 문서, 실험 준비물)_

## Current Objective
**11-24(화) 팀 모임에서 "방향 안건 5개"(타겟·가치 주장·구현 수준·기존 대기 항목·인터뷰 후속)와 역할 분담을 정하고, PR #12(기획서 정합)의 처분(병합·수정)을 정한다.** 이슈 #4 의견 마감은 오늘 11-23(월).
> ⚠️ 방향 안건은 2026-11-21(토) 사용자가 강사님 피드백을 공유하며 지시했다. 이 목표 문장을 사용자가 최종 확정했는지는 ⬜.

## Current Phase
미정 — `PROJECT_CONTEXT.md`의 Phases를 사용자가 의도적으로 비워 둠(자동 phase 전환 없음, 체크포인트는 제안으로만).

## Completed
- (11-23(월) 오전까지) 이슈 #4·`.agent/` 초기화·기획서 v03·D-009·보안관제 인터뷰·역할 사용처 가상 AWS 시험(DEC-004)·PR #12(기획서 정합·축약·D-010/D-011 분리, Codex 자동 리뷰 7건 반영)·체크포인트 #1~#5(PR #7·#10·#13·#14). 강사 피드백은 두 번(ⓐ 11-19 수업 ⓑ 11-20 정경님 별도)이다.
- 2026-11-23(월) **GCP 검토와 실행 시험**(사용자 요청 "구글 클라우드를 사용한다면?" → "GCP 실행 시험해줘"):
  - 코드 읽기와 공식 문서 조사: GCP 전환은 비권장(동결 8일 전, 계정·시험 환경·정책 재작성), 판정 로직은 `CloudPort` 뒤라 이식 가능.
  - **사용자가 범위("우리 게이트를 GCP에서 실행")와 프로젝트("새 임시 프로젝트 생성")를 선택·승인**해 실제 GCP에서 실행(DEC-006). 전용 임시 프로젝트 2개를 만들고 결제를 연결해 시험한 뒤 **삭제 요청**(`describe` 기준 `DELETE_REQUESTED`, 결제 해제).
  - **시험 1(디스크·스냅샷)**: 5건 통과(격리 장치, T-1 백업 없음 거부, 성공 경로 허용·삭제·디스크 소멸·스냅샷 잔존, T-2 오래된 백업 보류, 범위 밖 거부).
  - **시험 2(서비스 계정·Cloud Run, T-4·T-5 대응)**: 5건 통과·1건 `xfail`. 첫 실행은 삭제 직후 목록이 이전 상태여서 1건 실패(IAM 반영 지연) → 지연 대기를 넣어 재실행. T-5 빈칸이 GCP에서도 재현되고 **이번에는 실제 삭제가 실행**됨. `svc-b`: 설정은 삭제된 계정을 가리키고 기존 리비전은 계속 `Ready`, **새 리비전은 `actAs` 거부로 실패**, 감사 로그의 고유 ID로 `undelete`하면 태그(설명)까지 복구되고 새 리비전 성공.
  - **수동 확인**: 스냅샷 휴지통 72시간(기본 3일, **beta 경로만 응답**), 디스크 휴지통 API 404, 서비스 계정 삭제·복구, 사용자 정의 로그 버킷 `DELETE_REQUESTED`→복구, **서비스별 로그 버킷 없음**(GCP엔 "함수 삭제 뒤 남은 로그 그룹" 장면이 없음).
  - **게이트·실행기·백업 검증기·모델·포트·탐지기 수정 0개.** 어댑터 274줄(AWS 261줄), 시험 217줄. 정정: 잔존 로그 그룹 탐지는 `/aws/lambda/`를 고정해 **일부는 AWS 전용**(`detectors.py:39`).
  - 문서 2개(로컬 커밋, **미푸시**): `docs/alternatives/gcp-live-test-20261123.md`(시험 기록·AWS·GCP 안전장치 비교), `docs/alternatives/untested-experiments-20261123.md`(미시험 항목과 실험 준비) + README 연결. 브랜치 `docs/gcp-live-test-record`(`acc814b`·`cff91fe`).
  - **실험 준비물**(로컬 전용, **미실행**): 임시 프로젝트 수명 관리 스크립트(기본 점검 모드, `--execute` 필요, 접두어·결제 계정 환경변수 가드), G-1(IAM 반영 지연 분포)·G-2(스냅샷 휴지통 복구) 시험 코드(환경변수 `SG_GCP_EXPERIMENT=1`과 프로젝트 가드 필요). 브랜치 `research/shared-role-gate-test`(`853c6d8`·`09360ce`·`db77660`).

## Last Work
- 문서 조사로 해소된 ⬜: 서비스 계정은 라벨 대신 태그를 쓴다는 안내(⚠️), 스냅샷 복구 API(`recoverableSnapshots.recover`, beta)가 공개 API 설명서에 있음(✅), GCP용 가상 서버가 오픈소스로 있음(Vera GCP 등, ⚠️ 성숙도 미확인).
- 미시험 항목을 해소된 것·실험 필요(GCP 9개 G-1~G-9, AWS·공통 7개 A-1~A-2·C-1~C-5)·기다려야 하는 것으로 분류하고 12-01(화) 동결 전 우선순위를 제안(문서 5절).
- 사용자 환경 보호: 전용 gcloud 설정만 사용(시험 후 삭제), 기본 설정·기존 프로젝트 11개·설치된 gcloud 구성요소는 변경 없음(`beta` 설치를 요구하는 명령은 중단하고 REST로 대체).

## Current State
- (2026-11-23(월) 12:10 조회) `main` = `origin/main` = `66367d8`. 열린 PR은 **#12 하나**(Ready, `CLEAN`, 사용자가 요청한 리뷰어 Moreumi·jeonggyoungkim 지정 유지, head `11d2e38`, **팀원 응답 0**, 댓글 8개는 모두 Codex 자동 리뷰). 이슈 #4 댓글 5개, 11-22(일) 19:49 KST 이후 팀원 새 응답 없음.
- 로컬 브랜치: `chore/agent-checkpoint-6`(이 체크포인트, 미푸시), `docs/gcp-live-test-record`(2커밋, **미푸시**), `research/shared-role-gate-test`(3커밋 추가, **로컬 전용·push 금지**), `docs/instructor-feedback-and-value-scope`(= origin).
- **GCP 임시 프로젝트 2개**는 삭제 요청 상태(문서상 영구 삭제는 30일 뒤 ⚠️)이고 목록 조회에는 한동안 ACTIVE로 보였다(반영 지연). **청구액은 확인하지 못했다**(추정 1달러 미만 ⚠️, 사용자의 결제 콘솔 확인 필요).
- main의 `PLAN.md`·결정 기록은 아직 PR #12 이전 버전. 로컬 검사(main 기준) 링크 63개 문서·비밀값 통과.
- 시험 재현: 가상 AWS는 가짜 자격증명 환경변수와 conda 환경 `lgcns-server-guard`(167 통과·4 건너뜀·1 `xfail`). GCP는 임시 폴더의 가상환경(`google-cloud-compute`·`google-api-python-client`)과 `SG_GCP_PROJECT`가 필요하며 임시 프로젝트가 없으므로 **지금은 재실행 불가**.

## Open Issues
- **팀 응답 대기**: 오늘 11-23(월)이 이슈 #4 마감인데 두 팀원의 새 응답이 없다. 쟁점은 안건 1(대상 문장, 비전공자 포함 여부). 11-24(화) 모임에서 결정. 담당 칸은 전부 "미지정".
- **PR #12 처분**: 큰 변경이라 팀원 1명 이상 응답 후 병합(`CONTRIBUTING.md:59`). 병합 전 main의 PLAN·D-010·D-011은 구버전.
- **GCP 문서 2개 push·PR**: 사용자 확인 대기(리뷰 요청은 사용자가 지시할 때만, DEC-001 보탬). 문서의 "시험 코드는 이 저장소에 없음"은 의도(DEC-004·DEC-006).
- **실험 실행은 사용자 승인 대기**: G-1~G-7(실제 GCP, 새 임시 프로젝트 필요)·G-9(다른 프로젝트 읽기라 사용자 결정), A-1(AWS 읽기 전용 키·CloudShell 시드는 사용자가 만들어야 함, 일정 11-26~30). 팀 결정 필요: A-2(①-A 표시 vs 보류, 권장 보류), C-1(시나리오 구간), C-2(수강생 테스트 설계).
- **교수님 통화는 아직**(사용자 말씀). 통화 메모는 바탕화면(저장소 밖). 결과는 전문가 일반 의견(E4)으로 구분해 기록하고 팀 공유 허락을 확인한다.
- 설계 빈칸 ①-A(역할 사용처, 권장: 사용 중이거나 확인 불가면 보류), ①-B(키·배치, 범위 밖)는 팀 결정 ⬜. 관찰: GCP IAM 목록은 삭제 직후 이전 상태를 돌려줄 수 있어 **삭제 후 확인은 폴링이 필요**하다(분포는 G-1 전에는 모름).
- 그 외 팀 결정: 모니터링 범위, 수강생 10분 테스트, 기성 도구 비교, 기획서 추가 축약, CI/CD 연동. 대상 약점(1인 승인 = 자기 승인 등)은 PLAN 2절에 있다.
- **이슈 #4 본문**의 낡은 "15분 합류 확인" 문장 수정과 월요일 일정 변경의 `decisions.md` 기록은 사용자 확인 대기. **팀 합의 ⬜**: D-003·D-007·D-009·D-010·D-011. 디스코드 공지 발송 여부 ⬜.

## Important Decisions
- 프로젝트(기획) 결정 원본: `docs/collaboration/decisions.md`(main에는 D-001~D-009, PR #12에 D-010·D-011).
- 에이전트 권한·검증 습관: [DEC-001](DECISIONS.md)(리뷰 요청은 사용자 지시 시에만) · [DEC-002](DECISIONS.md)(PLAN은 절 이름 인용, 전후 비교는 기준선 명시, **코드 속성은 키워드가 아니라 분기·시험으로 확인**) · [DEC-003](DECISIONS.md) · [DEC-004](DECISIONS.md) · [DEC-005](DECISIONS.md) · [DEC-006](DECISIONS.md)(**실제 클라우드 실행 시험은 사용자 승인 후 전용 임시 프로젝트에서 보호장치와 정리 확인을 갖출 때만**)

## Failed Attempts
1. **새 파일을 만들고 `git add` 전에 링크 검사를 돌려 "통과"를 믿음.** 새 파일 추가 직후 문서 수가 그대로면 스테이징 후 재실행해 +1을 확인한다. (→ DEC-002)
2. **`.agent/`를 `git add` 했더니 "ignored" 오류**(전역 `~/.gitignore:13`). `git check-ignore -v`로 출처를 확인하고, 사용자 의도가 명확할 때만 `git add -f`.
3. **PR 본문의 집계 숫자를 눈으로 세어 틀림.** 개수·합계는 명령 출력으로 센다. (→ DEC-002)
4. **세션 초반에 조회한 외부 상태를 "현재"로 적어 낡음.** 공지·HANDOFF의 초대/PR/CI 상태는 쓰는 시점에 `gh`로 재조회한다. (→ DEC-003)
5. **`file:line` 인용을 추정해 틀리고 PLAN 줄 인용이 수정·축약으로 다시 어긋남.** 줄은 직접 열어 확인하고 PLAN은 절 이름으로 인용한다. (→ DEC-002)
6. **작업 디렉터리의 HEAD와 열린 PR이 세션 사이에 바뀌었는데 HANDOFF는 낡아 있었음.** 세션 재개·편집·커밋 전에 `git branch --show-current`·`git status -sb`·`gh pr list`를 먼저 실행해 대조한다. (→ DEC-003)
7. **같은 사실을 여러 곳에 적고 한 곳만 갱신함**(대상 문장, 시험 ✅ 근거 부재). 같은 결론을 바꾸면 모든 위치를 `grep`으로 찾아 같은 PR에서 맞추고 ✅는 근거 문서가 있을 때만 올린다. (→ DEC-005)
8. **축약 수치를 기준선 없이 보고함**(직전 버전 대비 −10%, 원본 대비 +14%). 전후 비교는 원본과 직전 버전을 모두 재고 함께 적는다. (→ DEC-002)
9. **"PR 만들어줘"를 리뷰 요청까지 포함하는 것으로 해석함**(리뷰어 지정·`@멘션`). 요청받지 않은 알림 동작은 하지 않는다. (→ DEC-001)
10. **zsh의 특수 변수 `path`를 반복문 변수로 써서 `PATH`가 깨짐**(`curl`·`tail`을 찾지 못하고 프로젝트 삭제 명령이 한 번 실패). `path`는 `PATH`와 묶인 배열이다. 상태를 확인한 뒤 변수명을 바꿔 재실행했다. 쉘 명령에서는 `path`·`status`·`prompt` 같은 특수 이름을 변수로 쓰지 않는다.
11. **"판정 로직은 클라우드 중립"을 키워드 빈도(AWS 용어가 몇 번 나오는지)로 단정함.** GCP 실행 시험 뒤 정독해 보니 탐지기에 `/aws/lambda/` 고정 분기가 있었다(`detectors.py:39`). 코드의 성질은 키워드 빈도가 아니라 **실제 분기를 열어 확인하거나 시험으로 증명**한다. (→ DEC-002 보탬)

## Relevant Files
- 이슈·일정: 이슈 #4, `docs/collaboration/roles-and-schedule.md`, `docs/collaboration/decisions.md`
- 기획: `PLAN.md`(main은 구버전, PR #12 브랜치가 최신 128줄), `docs/alternatives/problem-definition-v03-20261120.md`
- PR #12 문서: `docs/alternatives/instructor-feedback-answers-20261123.md`, `docs/alternatives/gate-shared-role-test-20261122.md`
- **GCP 문서(브랜치 `docs/gcp-live-test-record`, 미푸시)**: `docs/alternatives/gcp-live-test-20261123.md`, `docs/alternatives/untested-experiments-20261123.md`
- 인터뷰: `docs/alternatives/interview-security-ops-20261121.md`
- 코드(읽기 전용, 저장소 밖): `lgcns-ai-campus/practice/agentic-part/미니_프로젝트/server_guard/` — `gate.py`, `detectors.py`, `compare_env/`
- 시험 복사본(로컬 전용): 브랜치 `research/shared-role-gate-test`의 `sandbox/server_guard/src/server_guard/gcp_cloud.py`, `tests/test_gcp_live.py`·`test_gcp_roles_live.py`·`test_gcp_experiments_prepared.py`, `sandbox/scripts/gcp_temp_project.sh`
- 규칙: `CONTRIBUTING.md`, `docs/collaboration/document-rules.md`

## Next Action
1. **11-23(월) 마감 후 이슈 #4 댓글·PR #12 응답을 확인** → 11-24(화) 모임 결과를 `decisions.md`(D-012~)·`roles-and-schedule.md`·`PLAN.md`에 반영하는 PR 준비(push·PR은 사용자 확인 후, 리뷰 요청은 지시 시에만).
2. **사용자 확인 대기**: ① GCP 문서 2개를 push·PR할지 ② 실행을 승인할 실험(권장 순서: G-8·A-2·G-1 → G-2·G-3, 문서 5절) ③ 교수님 통화 결과 ④ 청구액·프로젝트 삭제 상태(결제·리소스 콘솔) ⑤ 이슈 #4 본문 문장·월요일 일정 기록.
3. 실험 실행 시에는 DEC-006 절차(승인 → 전용 임시 프로젝트 → 가드 → 정리·삭제 확인)를 지키고, 결과는 시험 기록 문서로 남긴 뒤 PLAN의 ✅를 올린다(DEC-005).
4. PR #12 병합 후: `PROJECT_CONTEXT.md` 목적·대상 서술과 이 HANDOFF의 "main PLAN은 구버전" 서술 갱신. 11-25(수) 성공 기준 수치는 결과를 보기 **전**에 고정.

## Definition of Done
- 이슈 #4에서 방향 안건과 역할 분담이 결정되어 `roles-and-schedule.md`의 "미지정"이 채워지고, `decisions.md`에 기록(팀 합의 상태 포함)되며, PR #12의 처분(병합·수정·닫기)이 정해지고, 이 HANDOFF가 새 상태로 갱신된다.
