# 협업 가이드

이 저장소는 **세 명(GitHub 계정 `jh3779`, `Moreumi`, `jeonggyoungkim`)** 이 12월 5일 최종 발표까지 기획서와 근거를 함께 다듬는 곳이다. 규칙은 **가볍게, 그러나 기록과 근거는 남기게** 만들었다. 상세는 `docs/collaboration/`에 있다.

## 핵심 규칙 8개

1. **`main`에 직접 올리지 않는다.** 모든 변경은 브랜치 → Pull Request(PR) → 병합이다. (GitHub 설정으로 강제됨)
2. **브랜치 이름**: `<종류>/<짧은-영문-설명>` — 종류는 `docs` `research` `feat` `fix` `chore` `decision`. 예: `docs/update-plan-schedule`. 자세한 규칙은 [브랜치 규칙](docs/collaboration/BRANCHING.md).
3. **리뷰는 필수지만 승인 수는 0이다.** PR은 반드시 만들고 팀원에게 리뷰를 **요청**하지만, 승인 버튼이 병합 조건은 아니다. 대신 **코멘트가 남아 있으면 모두 해결(resolve)해야 병합**된다. 병합 시점 규칙은 [브랜치 규칙 5절](docs/collaboration/BRANCHING.md).
4. **큰 변경은 팀원 한 명 이상의 응답을 받고 병합한다**: `PLAN.md`의 결론·성공 기준·범위, 포지셔닝 문장, 발표 대본. (규칙으로만 지킴)
5. **PR 하나는 한 가지 주제만.** 파일 여러 개를 고쳐도 목적이 하나면 된다. 너무 크면 나눈다.
6. **수치와 주장에는 출처를 붙인다.** `✅ 확인 / ⚠️ 2차·벤더 / 🟡 가정 / ⬜ 미확인` 표기를 지킨다. [문서 작성 규칙](docs/collaboration/DOCUMENT_RULES.md)
7. **키·계정 번호·개인정보를 올리지 않는다.** 올리기 전 `scripts/check_secrets.sh`를 돌린다. [보안 규칙](docs/collaboration/SECURITY.md)
8. **결정은 기록한다.** 방향·범위·수치를 바꾸는 결정은 [결정 기록](docs/collaboration/DECISIONS.md)에 한 줄 남기고, 팀원 합의 여부를 적는다.

## 작업 흐름 (처음 한 번 읽기)

```bash
git clone https://github.com/jh3779/server-guard.git && cd server-guard
bash scripts/install_hooks.sh                 # 커밋 전 비밀값 검사(선택, 권장)

git switch main && git pull --ff-only          # 최신 main에서 시작
git switch -c docs/short-description           # 브랜치 만들기
# ... 문서 수정 ...
git add -A && git commit                        # 메시지 규칙은 아래
git push -u origin docs/short-description
gh pr create --fill                             # 또는 GitHub 웹에서 PR 만들기
```
PR을 만들면 템플릿이 열린다. **리뷰할 사람을 태그하고 "리뷰 요청드립니다"를 적는다.** 병합은 **Squash and merge**를 쓰고, 병합한 브랜치는 자동 삭제된다.

## 커밋 메시지
- 한국어, 첫 줄은 **무엇을 바꿨는지** 한 줄(50자 안팎), 필요하면 빈 줄 뒤에 **왜**와 **근거**를 적는다.
- AI(Claude 등)의 도움을 받아 작성했으면 마지막에 `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`를 남긴다.
- 커밋 메시지에는 날짜를 따로 쓰지 않는다(커밋 자체에 기록됨).

## 일정에 맞춘 규칙
| 시기 | 규칙 |
|---|---|
| 지금 ~ 11-30(월) | 문서·조사·시험 추가 자유. 큰 변경은 응답 받고 병합 |
| **12-01(화)부터** | **신규 기능·범위 추가 금지**(`freeze` 라벨). 설명·측정 보완과 오류 수정만 |
| 12-02(수) 사전 발표 이후 | 피드백 반영만, 범위 추가 없음 |
| **12-05(토)** | 최종 발표 |

## 문서 지도
- [`PLAN.md`](PLAN.md) 정리된 기획서(충돌하면 `docs/`의 근거 문서가 우선) · [`README.md`](README.md) 읽는 순서
- [`docs/collaboration/`](docs/collaboration/) 브랜치 규칙 · 리뷰 가이드 · 문서 작성 규칙 · 결정 기록 · 역할과 일정 · 보안 규칙
