# ①-A 규칙 분석기 일반화 점검 — 샘플 밖 프로젝트 측정 (2026-12-01(화))

> **2026-12-21(월) 보탬**: 같은 유형의 다른 실제 프로젝트 10개로 이 측정의 코드(`240f164`)와 그때의 `main`(`bea47c18`)을 함께 다시 잰 기록은 [재측정](rule_analyzer_generalization_20261221.md)에 있다. 아래 원인 1(웹 앱 오판)은 그 시점의 `main`에도 남아 있었다.

> **한 줄 요약**: 조정에 쓴 샘플 20개에서는 120/120이지만, 조정에 쓰지 않은 실제 프로젝트 8개에서는 48항목 중 **32개 일치(67%)**, 정직한 `unknown` 11개, **틀린 값 5개**였다. 틀린 값은 모두 "웹 앱이 아닌 프로젝트를 웹 앱으로 판정"한 경우(또는 진입 파일을 잘못 고른 경우)다. 파이썬·Node 밖의 언어는 인식하지 못한다.
> 이 기록은 D-062의 "일반 프로젝트의 성능은 보증하지 않는다"를 숫자로 보인 것이며, 분석기 코드를 바꾸지 않았다.

## 방법
1. 이 컴퓨터에 있던 프로젝트 8개를 골라(종류가 다르도록) **분석기를 돌리기 전에** 매니페스트·진입 파일·Dockerfile을 읽어 정답을 적었다(`.env*`는 읽지 않음).
2. `analyze_rules`(`origin/main` `240f164`)를 읽기 전용으로 돌려 6개 필드(`kind`·`runtime`·`framework`·`entry`·`port`·`db_engine`)를 비교했다.
3. 판정은 세 가지다: **일치(✓)** · **정직한 unknown(○, 정답이 있는데 모른다고 답함)** · **틀린 값(✗, 다른 값을 채움)**.
4. 추가로 합성 프로젝트(작성자가 직접 만든 최소 구성) 7개와 다른 언어 8개를 같은 방식으로 돌렸다.

## 결과 1 — 실제 프로젝트 8개 (프로젝트 이름은 비공개라 유형으로 적음)
| 유형 | ✓ | ○ | ✗ | 비고 |
|---|---|---|---|---|
| A 파이썬 웹(Streamlit + FastAPI 혼합) | 3 | 2 | 1 | 프레임워크·DB unknown, 진입 파일을 잘못 고름 |
| B 파이썬 웹(FastAPI + Postgres + Docker + 스케줄러) | 4 | 2 | 0 | 프레임워크·DB unknown |
| C 파이썬 웹(FastAPI + Postgres) | 4 | 2 | 0 | 프레임워크·DB unknown |
| D 파이썬 스크립트 모음 | 5 | 1 | 0 | 런타임 unknown |
| E Node 디스코드 봇 | 4 | 0 | 2 | **웹 앱으로 오판**, 진입 `src/index.js` 채움 |
| F Astro 정적 사이트 | 4 | 2 | 0 | 종류·런타임 unknown |
| G Vite + React SPA | 4 | 2 | 0 | 종류·런타임 unknown |
| H 파이썬 데스크톱 앱(PySide6) | 4 | 0 | 2 | **웹 앱으로 오판**, 진입 `app/main.py` 채움 |
| **합계(48칸)** | **32** | **11** | **5** | 일치율 67% |

## 결과 2 — 합성 프로젝트 7개(파이썬·Node, 샘플과 다른 배치)
23/42(55%), 틀린 값 0, 나머지는 모두 unknown이었다.

## 결과 3 — 다른 언어 8개(작성자가 만든 최소 구성)
| # | 구성 | 결과 |
|---|---|---|
| 1~6 | Java(Spring)·Go(net/http)·Ruby(Rails)·PHP(Laravel)·.NET·Rust, 각각 매니페스트·진입 파일·DB 드라이버 포함 | **전부 전 필드 unknown**(6개 모두) |
| 7 | Java 백엔드 + React 프런트(`package.json`·`src/index.js`)가 같은 저장소 | **`web_app / node / frontend/src/index.js`로 오판**(백엔드 언어를 놓치고 프런트를 앱으로 봄) |
| 8 | Go + Dockerfile(`EXPOSE 9090`) | 전 필드 unknown — **Dockerfile의 포트도 읽지 않음** |

합계 8개 중 인식 0개, 틀린 값 1개(7번), 정직한 unknown 7개.

## 원인 (코드로 확인)
1. **웹 앱 오판**: `analyzer_rules.py`의 `web_entry = py_entry if (py_dep and py_entry) else (node_entry if (node_dep and node_entry) else None)` — 웹 프레임워크 확인 없이 의존성 파일과 `main.py`·`index.js` 같은 파일 이름만 있으면 웹 앱으로 확정한다. 20개 샘플에는 "프레임워크 없이 `main.py`만 있는 파이썬 프로젝트"가 없어 드러나지 않았다.
2. **`pyproject.toml` 미파싱**: `_package_name`이 requirements 줄 형식으로 읽어 `"fastapi>=…",`의 따옴표 때문에 이름이 `"fastapi`가 된다. 문서는 `pyproject.toml` 지원을 말하지만 PEP 621 목록 형식(현대적 프로젝트의 일반 형식)에서는 프레임워크·DB를 놓친다.
3. **종류가 unknown이면 나머지를 건너뜀**: `if profile.kind in ("web_app", "function"):` 안에서만 프레임워크·포트·DB를 찾는다(`analyzer_rules.py:88-93`).
4. 규칙이 샘플에 나온 이름을 열거한다(`_NODE_ONLY_DB_MARKERS = {"postgres": ("pg", "pg-promise")}`, `_NOSQL_MARKERS`에 `mongodb` 없음 등).
5. **S0 계약과의 간극**: S0 2절은 `evidence`가 "값마다 근거"라고 정했지만, 웹 앱 판정은 `kind` 근거만 남기고 `runtime`·`entry`의 근거는 따로 기록하지 않는다(`analyzer_rules.py:213-216`; `framework`·`port`·`needs.db`는 근거가 남음). 문서는 "판정에 쓴 근거를 표시"로 낮췄고, 계약을 지키려면 별도 코드 변경과 시험이 필요하다.

## 분석 결과가 설계에 쓰이는 범위
분석 결과 중 설계(`suggest_design`)가 쓰는 것은 **`kind`와 DB(postgres·mysql)뿐**이다. 서버는 항상 `t3.micro`·8GB·SSM 접속 전용, DB는 `db.t3.micro`·20GB다. 언어 버전·시작 명령·compose 서비스 구성·스케줄러·마이그레이션·환경변수 이름·저장소(`needs.storage`는 채우는 코드가 없음)·서버 크기는 추출하지 않는다.

## 한계
- 정답은 작성자(에이전트)가 매니페스트를 읽고 쓴 것이며 팀 확정 전이다(⬜). 표본이 작아 비율은 참고용이다.
- 다른 언어 프로젝트는 최소 구성이라 실제 Spring·Rails의 결과는 측정하지 않았다(⬜). 지원 코드가 없으므로 결과가 같을 것으로 본다.
- 실제 프로젝트 이름과 경로는 공개 저장소에 두지 않는다. 재현은 `analyze_rules`에 폴더 경로를 넣고 위 판정 규칙으로 비교하면 된다.
- 이 점검은 분석기를 고치지 않았다. 고칠지는 D-062의 되돌림·변경 절차와 동결 규칙에 따라 소유자가 정한다.
