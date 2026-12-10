# 정답지 v2 — 바뀐 칸과 근거 (사후 수정)

작성 2026-12-05(토) · 결정: 소유자 `jh3779`(#260 댓글) · 적용: 측정 쪽(Claude Code) · **결과를 본 뒤의 수정이므로 주 결론은 v1, v2는 민감도 분석**

- v1: `ai_answers.csv`(호출 전 고정, 해시는 `run/plan_frozen.json`) — 그대로 보존
- v2: `ai_answers_v2.csv` SHA-256 `1b1163b492f9f6d1947beaf75394d0c5ccf4ff446ce01febaf726fb30de1797e`(저장소에 저장된 그대로, LF 줄 끝·BOM 포함)
- 기준: `../answer_guide_v2.md`의 「v2 보탬」 A·B·C. B는 근거 대조 검토(GPT-6 Astra)가 제안하고 소유자가 채택했다(피평가 모델과 같은 제공사, 피평가 모델 점수를 올리는 방향)

## 바뀐 칸 (6칸)

| # | 필드 | v1 | v2 | 결정 | 근거(고정 커밋) |
|---|---|---|---|---|---|
| 05 | kind | `web_app` | `unknown` | A | [vercel.json:3-12](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/vercel.json#L3-L12) `@vercel/python` 함수 배포 + [langcorn/__main__.py:14-15](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/__main__.py#L14-L15) uvicorn 서버 → 규칙 4 |
| 08 | kind | `web_app` | `unknown` | A | [vercel.json:2-9](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/vercel.json#L2-L9) functions + [api/index.js:22](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/api/index.js#L22) 핸들러 + [express.js:36](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L36) 서버 → 규칙 4 |
| 08 | entry | `express.js` | `unknown` | A | 위와 같음 → 규칙 4(kind와 entry를 함께 unknown) |
| 09 | entry | `unknown` | `cli/bin.js` | B | [package.json:32](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L32) `bin`의 두 이름이 모두 `cli/bin.js`(별칭은 후보 하나). [main](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L5) `index.js`는 `module.exports = {};`뿐 |
| 10 | entry | `unknown` | `bin/fdx.js` | B | [package.json:12](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L12) `bin` `fdx` → `bin/fdx.js`. main은 라이브러리 재수출 |
| 19 | entry | `unknown` | `tabulate/cli.py` | B | [pyproject.toml:32-33](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L32-L33) `tabulate.cli:_main`, `tabulate/__main__.py`도 같은 `_main`(별칭은 후보 하나) |

## 같은 기준을 20개 전체에 적용하며 확인한 칸 (값 그대로)

| # | 칸 | 확인 | v2 |
|---|---|---|---|
| 01 | entry | `project.scripts` `run = wsgi:app` → `wsgi.py`, v1과 같음 | `wsgi.py` |
| 05 | entry | `project.scripts` `langcorn`이 있으나 A로 규칙 4가 적용돼 kind와 함께 `unknown` | `unknown` |
| 06 | entry | `project.scripts` `movienight.cli:main` → v1이 이미 이 방식 | `src/movienight/cli.py` |
| 07 | entry | 명시된 실행 설정 `npm start` → pm2 `ecosystem.config.json`의 `script: src/index.js`가 우선. `bin/createNodejsApp.js`는 프로젝트 생성 도구 | `src/index.js` |
| 13 | entry | 실행 근거(`bin`·`scripts`)가 없어 라이브러리 main을 마지막 대안으로 허용(소유자 결정) | `index.js` |
| 20 | entry | `project.scripts`가 저장소 밖 패키지(`pyrig_runtime`, 의존성 `pyrig-runtime`)를 가리켜 저장소 안 파일이 아님 | `unknown` |

## 값은 그대로이고 사유만 바꾼 칸

| # | 칸 | v1 사유 | v2 사유 |
|---|---|---|---|
| 09 | port | 근거 없음 | 보조 서버 제외(`cli/commands/http.js`의 서버는 평가 대상 앱이 아님, 규칙 C) |

07·13·20의 판단은 소유자 결정을 측정 쪽이 적용한 것이며, 사람 정답 검토에서 함께 확인한다 ⬜.
