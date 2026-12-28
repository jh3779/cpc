# #417 PoC 0안(규칙) 기준선 — 2026-12-28(월)

> **한 줄 요약**: 합성 사례 4개·44칸에서 새 ①·④ 도구를 연결한 0안은 **33칸을 맞히고, 틀린 값을 확정한 칸은 0**이다. 놓친 8칸은 모두 환경변수와 DB다. 그 칸을 맡을 ③ 도구(#509)를 측정할 때는 0안 실행기에 연결하지 않았기 때문이다. LLM 호출은 0회다.

## 방법

- 코드와 사례: 커밋 `9bd7fcb9`(PR #586의 브랜치에 `main` `5aa9543f`를 합친 것). 결과의 `commit`은 실행 스크립트가 체크아웃한 커밋을 직접 적은 값이다. 사례는 01·02·04·05(`code/server_guard/tests/data/poc/cases`)다.
- 두 설정으로 돌렸다.
  - **연결**: ① `analyze_stack`과 ④ `detect_build`를 끼운 0안. 이것을 기준선으로 쓴다.
  - **기본**: 아무 도구도 끼우지 않은 0안(`poc_runner`의 기본값). 도구를 연결한 효과를 보려는 비교용이다.
- 사례마다 새 프로세스로 돌리고, 채점과 표는 `poc_collect`로 만들었다.

다시 재는 명령. 저장소 맨 위 폴더에서 그대로 붙여 넣는다. 커밋하지 않은 코드·사례 변경이 있거나 결과 폴더에 같은 결과가 있으면 돌지 않는다.

```bash
git fetch origin refs/pull/586/head && git switch --detach 9bd7fcb9
cd code/server_guard
out="$(mktemp -d)"
python scripts/run_poc_arms.py arm0 --out "$out/connected" --cases 01 02 04 05
python scripts/run_poc_arms.py arm0 --plain --out "$out/plain" --cases 01 02 04 05
for kind in connected plain; do
  PYTHONPATH=src python -m server_guard.poc_collect --runs "$out/$kind" --answers tests/data/poc/answers --cases 01 02 04 05 --out "$out/$kind-score"
done
```

## 결과

`version`을 포함한 11칸 × 4사례다. `report.md`의 사례별 표는 `version`을 따로 센다.

| 설정 | 맞음 | 맞게 보류 | 놓침 | 사람 확인 | 틀린 확정 |
|---|---|---|---|---|---|
| 기본 | 21 | 3 | 20 | 0 | 0 |
| **연결(기준선)** | **33** | **2** | **8** | **1** | **0** |

| 사례 | 연결했을 때 확정하지 못한 칸 |
|---|---|
| 01 FastAPI | 환경변수, DB, 버전(Docker 이미지 태그만 있어 후보로 냄 — 사람 확인) |
| 02 FastAPI + PostgreSQL + Redis | 환경변수, DB |
| 04 Express | 환경변수, DB, 버전·빌드 도구(정답도 미확인이라 맞게 보류) |
| 05 Spring Boot | 환경변수, DB |

판정 시간은 사례마다 10ms 아래였고, 최대 메모리는 약 35MB였다(Python 프로세스 전체, 한 번씩 잰 값).

## 읽을 때 알아 둘 것

- **일반 성능이 아니다.** 직접 만든 작은 사례 4개이고, 정답은 검토 전 초안이다(`tests/data/poc/README.md`). 도구를 만들 때 본 사례와도 겹친다.
- 1안은 같은 규칙 결과에서 확정하지 못한 칸만 LLM에 묻는다. 지금은 대부분 ③의 칸이라, ③을 0안 실행기에 연결하면 물을 칸이 크게 줄 수 있다. #509가 병합된 것만으로는 연결되지 않는다(`run_poc_arms.py`는 ①·④만 넘긴다). 연결한 뒤 다시 잰 값은 [2026-12-29 측정](../poc-arm0-20261229/README.md)에 있다.
- **1~3안과 비교할 표에 이 폴더의 결과를 넣지 않는다.** 2026-12-28(월) 측정의 기준값이다. 비교할 때는 0안도 같은 커밋·도구 구성·사례·정답으로 다시 돌린다([조건](../poc-arm0-20261229/README.md#읽을-때-알아-둘-것)).
- 이 사례들만으로는 1~3안의 차이가 작게 보일 수 있다 🟡.

## 파일

- `connected/`·`plain/`: 결과 원본(사례마다 JSON 하나)
- `connected-score/`·`plain-score/`: 채점(`scores.json`)과 표(`report.md`). 「빠진 결과」는 아직 돌리지 않은 1~3안이다
