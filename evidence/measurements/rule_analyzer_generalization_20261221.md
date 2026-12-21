# ①-A 규칙 분석기 샘플 밖 재측정 — 12-01 코드와 현재 `main` 비교 (2026-12-21(월))

> **한 줄 요약**: 조정에 쓰지 않은 실제 프로젝트 10개(60칸)에서 12-01 코드 `240f164`와 현재 `main` `bea47c18`의 평가 기준선 경로는 **똑같이 44칸 일치(73%)·틀린 값 2칸**이다. 웹 API 경로(`read_pep621` 켬)는 **48칸(80%)**이다. 틀린 값 2칸은 두 코드 모두 **PySide6 데스크톱 앱을 웹 앱으로 판정**한 것으로, [12-01 측정](rule_analyzer_generalization_20261201.md)의 원인 1이 `main`에 그대로 남아 있다. 다른 언어 최소 구성 8개 중 늘어난 것은 Java Spring 1개(D-090·D-095)이고, Java 백엔드 + React 프런트 한 저장소는 여전히 오판한다.
> 이 기록은 분석기 코드를 바꾸지 않았다. 열린 PR #405(D-132, 미병합)의 머리도 같은 묶음에 참고로 돌렸다.

## 12-01 측정과의 관계
- **프로젝트 묶음이 다르다.** 12-01에 쓴 실제 프로젝트 목록은 공개 저장소에 두지 않았고(그 문서 「한계」) 이번에 되살릴 수 없었다. 그래서 같은 **유형**으로 실제 프로젝트 10개를 다시 골랐다. 따라서 12-01의 67%(32/48)와 이번 73%는 **직접 비교하지 않는다.**
- 공정한 비교는 **이번 묶음 안에서 코드끼리**다. 12-01 코드 `240f164`를 그대로 꺼내 같은 묶음에 돌렸다.

## 방법
1. 이 컴퓨터의 실제 프로젝트 10개를 12-01과 같은 유형으로 골랐다(Streamlit 앱, FastAPI+Postgres 둘, FastAPI+Dockerfile, CLI, 디스코드 봇, 데스크톱 앱, Astro, Next.js 둘).
2. **분석기를 돌리기 전에**(2026-12-21 13:20:40 KST) 매니페스트·진입 파일·Dockerfile을 읽어 정답을 적었다(`.env*`·키 파일은 읽지 않음). 정답 규칙은 아래와 같다.
   - **포트**: 코드·Dockerfile·설정에 적힌 값만 정답이다. 프레임워크 기본값(8000·8501 등)은 적힌 것이 아니라 `unknown`이다.
   - **프레임워크·종류**: 분석기 값 목록 밖이면 `unknown`이 정답이다. 프레임워크 목록은 flask·django·fastapi·express·spring이므로 Streamlit·Next·Astro·discord.py·PySide6은 `unknown`이다. 종류 목록은 web_app·function·static_site이므로 CLI·봇·데스크톱·Cloudflare Workers는 `unknown`이다.
3. 같은 10개에 세 가지 코드를 읽기 전용으로 돌렸다.
   - 12-01 코드 `240f164`
   - 현재 `main` `bea47c18` — 평가 기준선 경로(`analyze_rules(path)`)와 웹 API 경로(`analyze_rules(path, read_pep621=True)`, `api.py:178`) 두 가지
   - #405 머리 `c76a45ac` — 두 경로 모두
4. 필드 6개(`kind`·`runtime`·`framework`·`entry`·`port`·`db_engine`)를 비교했다. 판정은 12-01과 같다.
   - **일치(✓)**
   - **정직한 unknown(○)**: 정답이 있는데 모른다고 답함
   - **틀린 값(✗)**: 다른 값을 채움
5. 12-01과 같은 구성으로 다른 언어 최소 구성 8개를 새로 만들어 같은 코드로 돌렸다.

## 결과 1 — 실제 프로젝트 10개 × 6칸 = 60칸
| 코드 | ✓ | ○ | ✗ | 일치율 |
|---|---|---|---|---|
| 12-01 코드 `240f164` | 44 | 14 | 2 | 73% |
| 현재 `main` `bea47c18`, 평가 기준선 경로 | 44 | 14 | 2 | 73% |
| 현재 `main` `bea47c18`, 웹 API 경로 | 48 | 10 | 2 | 80% |
| (참고) #405 머리 `c76a45ac`, 평가 기준선 경로 | 45 | 15 | 0 | 75% |
| (참고) #405 머리 `c76a45ac`, 웹 API 경로 | 49 | 11 | 0 | 82% |

**유형별 결과** (프로젝트 이름은 공개하지 않아 유형으로 적음. 값은 현재 `main` 웹 API 경로 기준이고, 다른 코드와 다른 곳은 비고에 적음)
| 유형 | ✓ | ○ | ✗ | 비고 |
|---|---|---|---|---|
| A 파이썬 Streamlit 앱 | 3 | 3 | 0 | 종류·런타임·진입 파일(`Home.py`) unknown. 모든 코드에서 같음 |
| B 파이썬 웹(FastAPI + Postgres + Docker + 스케줄러) | 6 | 0 | 0 | 평가 기준선 경로는 프레임워크·DB unknown(4/6). `pyproject.toml` PEP 621 목록이라서 |
| C 파이썬 웹(FastAPI + Postgres) | 6 | 0 | 0 | B와 같음 |
| D 파이썬 CLI 도구 | 5 | 1 | 0 | 런타임 unknown |
| E 파이썬 디스코드 봇 | 5 | 1 | 0 | 런타임 unknown |
| F Astro + Cloudflare Workers | 5 | 1 | 0 | 런타임 unknown |
| G Next.js 서버 앱 | 4 | 2 | 0 | 종류·런타임 unknown |
| H Next.js 정적 내보내기 | 4 | 2 | 0 | 종류·런타임 unknown |
| I 파이썬 데스크톱 앱(PySide6) | 4 | 0 | **2** | **웹 앱으로 오판**하고 진입 `app/main.py`를 채움. 12-01 코드도 같음. #405 머리에서는 5/1/0(런타임만 unknown) |
| J 파이썬 웹(FastAPI + Dockerfile + 외부 관리형 DB) | 6 | 0 | 0 | 모든 코드에서 같음 |
| **합계(60칸)** | **48** | **10** | **2** | 80% |

## 결과 2 — 다른 언어 최소 구성 8개
| # | 구성 | 12-01 코드 | 현재 `main` | (참고) #405 머리 |
|---|---|---|---|---|
| 1 | Java Spring(`spring-boot-starter-web` + Postgres 드라이버) | 전 필드 unknown | **`web_app / java / spring / postgres`**, 진입 `@SpringBootApplication` 클래스 | 현재와 같음 |
| 2~6 | Go(net/http)·Ruby(Rails)·PHP(Laravel)·.NET·Rust(actix) | 전 필드 unknown | 전 필드 unknown | 전 필드 unknown |
| 7 | Java 백엔드 + React 프런트(`frontend/package.json`·`frontend/src/index.js`) 한 저장소 | **`web_app / node / frontend/src/index.js`로 오판** | **오판 그대로** | 전 필드 unknown(오판 사라짐) |
| 8 | Go + Dockerfile(`EXPOSE 9090`) | 전 필드 unknown | 전 필드 unknown(**포트도 읽지 않음**) | 현재와 같음 |

## 원인 (현재 `main` `bea47c18` 코드로 확인)
1. **데스크톱 앱·Java+React 오판 — 12-01 원인 1이 그대로다.** `analyzer_rules.py:265-270`의 `web_entry`는 의존성 파일과 진입 파일 이름(`main.py`·`index.js` 등)이 함께 있으면 웹 앱으로 확정한다. 웹 프레임워크가 있는지는 보지 않는다. #405(D-132)가 이 조건에 「서버를 띄우는 코드 근거」를 더하는 변경이며, 이번 측정에서 틀린 값 2칸과 다른 언어 7번의 오판이 사라졌다. 다만 #405는 미병합이고 `main`과 충돌이 있다.
2. **`pyproject.toml` PEP 621 목록은 웹 API 경로에서만 읽는다.** `analyze_rules`의 `read_pep621`은 기본이 꺼짐이고(`analyzer_rules.py:111-115`, ①-A 평가 기준선 보존), 웹 API만 켠다(`api.py:178`). 그래서 B·C는 경로에 따라 4/6과 6/6으로 갈린다.
3. **종류가 unknown이면 나머지를 건너뛴다.** `analyzer_rules.py:126-131`에서 프레임워크·포트·DB는 종류가 `web_app`·`function`일 때만 찾는다. 다른 언어 8번의 Dockerfile 포트를 읽지 않는 원인이 이것이다. D~F·I(#405)의 런타임 unknown은 런타임을 종류 판정과 함께 정하기 때문이다(`analyzer_rules.py:296-298`). 매니페스트로 언어가 분명해도 비운다.
4. **값 목록 밖의 프레임워크는 인식하지 않는다.** Next.js(G·H)와 Streamlit(A)은 종류까지 unknown이 된다. 정답 규칙상 프레임워크 칸은 unknown이 정답이지만, 종류·런타임·진입 파일 칸을 놓친다.

## 남은 「모름」 11칸의 분포 (#405 머리, 웹 API 경로 기준)
| 원인 | 칸 수 | 유형 |
|---|---|---|
| 종류를 모르면 런타임도 비움 | 4 | D·E·I(Python), F(Node) |
| Next.js를 인식하지 못함 | 4 | G·H의 종류·런타임 |
| Streamlit을 인식하지 못함 | 3 | A의 종류·런타임·진입 파일 |

## 한계
- 정답은 작성자(에이전트)가 매니페스트를 읽고 쓴 것이며 팀 확정 전이다(⬜). 판단이 들어간 칸은 다음 세 가지다.
  - F: Cloudflare Workers 배포라 서버도 순수 정적도 아니므로 종류를 unknown으로 두었다.
  - G: `next.config`에 `output` 설정이 없어 `next start` 서버로 보고 종류를 web_app으로 두었다.
  - J: 외부 관리형 DB를 HTTP 클라이언트로 쓰므로 우리가 만들 DB가 없다고 보고 DB를 unknown으로 두었다.
- 표본이 10개라 비율은 참고용이다. 묶음이 12-01과 달라 두 측정의 비율을 이어서 읽지 않는다.
- 다른 언어는 최소 구성이라 실제 대형 프로젝트의 결과는 측정하지 않았다(⬜).
- #405 머리 값은 미병합 브랜치의 참고 값이다. 병합 뒤 `main`에서 다시 확인해야 한다(⬜).
- 실제 프로젝트 이름·경로와 정답 원본은 공개 저장소에 두지 않는다. 재현하려면 `analyze_rules`에 폴더 경로를 넣고(웹 API 경로는 `read_pep621=True`) 위 정답 규칙과 판정으로 비교하면 된다.
- 이 측정은 분석기를 고치지 않았다. 고칠지와 순서는 D-062의 변경 절차에 따라 정한다.
