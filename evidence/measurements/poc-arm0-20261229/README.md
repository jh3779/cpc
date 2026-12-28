# #417 PoC 0안(규칙) 기준선, ③ 도구 연결 — 2026-12-29(화)

> **한 줄 요약**: 0안 실행 스크립트에 ③ 환경변수·DB 도구를 연결하니 같은 합성 사례 4개·44칸에서 **맞힌 칸이 33칸에서 37칸으로 늘었고, 틀린 값을 확정한 칸은 그대로 0**이다. 놓친 4칸은 모두 DB다. LLM 호출은 0회다. 1~3안과 비교할 때는 이 값을 0안 기준선으로 쓴다.

## 방법

- 코드와 사례: 커밋 `3295989f`. 결과의 `commit`은 실행 스크립트가 체크아웃한 커밋을 직접 적은 값이다. 사례는 01·02·04·05(`code/server_guard/tests/data/poc/cases`)다.
- ① `analyze_stack`, ③ `analyze_env_db`, ④ `detect_build`를 연결했다. ②와 시작 명령은 0안 실행기에 들어 있다.
- 비교 대상은 ①·④만 연결한 [2026-12-28 측정](../poc-arm0-20261228/README.md)이다. 사례·정답·채점 방법이 같다.

다시 재는 명령. 저장소 맨 위 폴더에서 그대로 붙여 넣는다.

```bash
git fetch origin 3295989f517e43e83b43577a7e24d5f95d2f66a1 && git switch --detach 3295989f517e43e83b43577a7e24d5f95d2f66a1
cd code/server_guard
out="$(mktemp -d)"
python scripts/run_poc_arms.py arm0 --out "$out/connected" --cases 01 02 04 05
PYTHONPATH=src python -m server_guard.poc_collect --runs "$out/connected" --answers tests/data/poc/answers --cases 01 02 04 05 --out "$out/connected-score"
```

## 결과

`version`을 포함한 11칸 × 4사례다. `report.md`의 사례별 표는 `version`을 따로 센다.

| 연결한 도구 | 맞음 | 맞게 보류 | 놓침 | 사람 확인 | 틀린 확정 |
|---|---|---|---|---|---|
| ①·④ (12-28) | 33 | 2 | 8 | 1 | 0 |
| **①·③·④ (기준선)** | **37** | **2** | **4** | **1** | **0** |

늘어난 4칸은 네 사례의 환경변수 이름이다. **환경변수와 DB 말고는 달라진 칸이 없다**(두 측정의 결과 파일을 칸마다 대조했다).

| 사례 | DB 결과 | 정답 | 1안이 LLM에 물을 칸(12-28 → 지금) |
|---|---|---|---|
| 01 FastAPI | 신호 없음(`unknown`) | DB를 쓰지 않음 | 3 → 2 (버전, DB) |
| 02 FastAPI + PostgreSQL + Redis | `postgres`·`redis` 후보 | 둘 다 확정 | 2 → 1 (DB) |
| 04 Express | 신호 없음(`unknown`) | DB를 쓰지 않음 | 4 → 3 (버전, DB, 빌드 도구) |
| 05 Spring Boot | `postgres` 후보 | 확정 | 2 → 1 (DB) |

## 읽을 때 알아 둘 것

- **DB 4칸은 이름을 못 찾아서 놓친 것이 아니다.** 02·05는 이름을 모두 찾았지만, ③ 도구는 의존성 선언만으로 확정하지 않고 후보로 낸다. 01·04는 「못 찾았다」까지만 말하고 「쓰지 않는다」고 확정하지 않는다. 둘 다 채점에서는 놓침이다.
- **1안이 물을 칸이 사례마다 1~3개로 줄었다.** 이 사례들에서 1~3안이 0안보다 더 맞힐 수 있는 칸도 그만큼 적다.
- **일반 성능이 아니다.** 직접 만든 작은 사례 4개이고, 정답은 검토 전 초안이다(`tests/data/poc/README.md`). 도구를 만들 때 본 사례와도 겹친다.
- 도구를 하나도 연결하지 않은 결과는 바뀌지 않으므로 다시 싣지 않았다.

## 파일

- `connected/`: 결과 원본(사례마다 JSON 하나)
- `connected-score/`: 채점(`scores.json`)과 표(`report.md`). 「빠진 결과」는 아직 돌리지 않은 1~3안이다
