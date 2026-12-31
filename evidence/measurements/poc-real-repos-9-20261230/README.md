# #417 PoC 0안~3안, 실제 저장소 9개를 세 번 실행한 결과 — 2026-12-30(수)

> **한 줄 요약**: 공개 저장소 9개를 네 방식으로 세 번씩 돌려 고정한 정답과 비교했다. 76칸의 평균 일치 수는 **2안이 68.0칸으로 가장 많다**(0안 50.0, 1안 55.7, 3안 63.3). 틀리게 확정한 칸은 0안이 평균 1.0칸으로 가장 적고 2안은 2.33칸이다. 우선 개발할 방식을 고르기 위한 비교이며 일반 성능이 아니다.

[#595](https://github.com/jh3779/cpc/issues/595)에 올린 점수를 누구나 다시 채점할 수 있도록 결과 파일과 채점표를 남긴다([부탁한 댓글](https://github.com/jh3779/cpc/issues/595#issuecomment-8225192066)).

## 방법

| 항목 | 값 |
|---|---|
| 실행 코드 | 커밋 `fd61870c` |
| 채점 코드 | 커밋 `3444e88c`([#630](https://github.com/jh3779/cpc/pull/630) 병합) |
| 정답 S01·S02·S03 | 커밋 `6ea1d88d`([#623](https://github.com/jh3779/cpc/pull/623)) |
| 정답 R01·R02·R03 | 커밋 `22fe9e64`([#620](https://github.com/jh3779/cpc/pull/620) 병합) |
| 정답 T07·T14·T16 | 커밋 `54a48038`([#628](https://github.com/jh3779/cpc/pull/628)) |
| 모델 | `gpt-6-luna`, Responses API, 추론 `medium` |
| 한도 | 요청 수·토큰·파일 도구 한도 없음. 요청마다 출력 8,000토큰, 전체 비용 5달러 |
| 실행 | 회차마다 결과 36개(저장소 9개 × 네 방식). 108개 모두 `success` |

- 저장소 이름, 고정한 커밋, 서비스 폴더는 회차마다 `실행정보.txt`에 있다.
- S02는 `backend/tests` 폴더를 뺀 사본을 네 방식이 함께 썼다. 비밀값을 찾는 도구라 시험 폴더에 비밀값 모양의 글자가 많았기 때문이다.
- 0안은 LLM을 부르지 않는다.

## 결과

76칸, 1회차 / 2회차 / 3회차 순서다. 일치 수는 맞은 칸과 옳게 보류한 칸을 더한 값이다.

| 방식 | 일치 수 | 평균 | 틀린 확정 | 평균 | 참고 83칸의 일치 수 |
|---|---|---|---|---|---|
| 0안 | 50 / 50 / 50 | 50.0 | 1 / 1 / 1 | 1.0 | 50 / 50 / 50 |
| 1안 | 56 / 56 / 55 | 55.7 | 2 / 2 / 2 | 2.0 | 59 / 59 / 57 |
| **2안** | 66 / 70 / 68 | **68.0** | 3 / 1 / 3 | 2.33 | 72 / 74 / 74 |
| 3안 | 62 / 65 / 63 | 63.3 | 3 / 2 / 3 | 2.67 | 66 / 67 / 66 |

1회차에는 사람이 확인할 칸이 2안과 3안에 하나씩 있고, 위 숫자에 넣지 않았다. 방식을 고른 순서와 비용은 [#595의 결과 댓글](https://github.com/jh3779/cpc/issues/595#issuecomment-8224838053)에 있다.

## 76칸과 83칸

저장소 9개 × 11칸은 99칸이다. 여기서 `version` 9칸과 아래 14칸을 뺀 것이 76칸이다. 첫 실행의 칸별 답을 보기 전에 [세 사람이 동의했고](https://github.com/jh3779/cpc/issues/595#issuecomment-8211870832), 이번에도 같은 칸을 썼다.

| 뺀 칸 | 저장소 | 83칸에 넣음 |
|---|---|---|
| `env_names` | R01, T16 | 예 |
| `entry` | T14 | 예 |
| `build_command` | S01, R03, T07, T16 | 예 |
| `env_names` | S02, R03, T07 | 아니요 |
| `db_candidates` | S01, S02, S03, R01 | 아니요 |

「예」인 7칸은 0안의 규칙으로는 찾지 못하지만 1안~3안은 맞힐 수도 있는 칸이다. 이 칸을 빼면 0안에 유리하므로 83칸을 참고로 함께 적는다.

## 다시 채점하기

LLM을 부르지 않고 저장소 코드도 받지 않는다. 이 폴더가 있는 브랜치에서, 저장소 맨 위 폴더에서 그대로 붙여 넣는다. 위 표와 같은 수가 24줄로 나온다.

```bash
runs="$PWD/evidence/measurements/poc-real-repos-9-20261230"
work="$(mktemp -d)" && mkdir "$work/gold"
git fetch origin 3444e88cee5f479efc2e35e5a83c67bf4ce549c7 22fe9e645263202f0530e1c487685fe6d3ab5b93 6ea1d88db4fdcbd5aaccc01f78ac326ea6fb1660 54a4803889744ea408ed479f9675fb5192931635
git archive 3444e88cee5f479efc2e35e5a83c67bf4ce549c7 code/server_guard/src | tar -x -C "$work"
gold() { git show "$1:evidence/measurements/$2/answers/$3.json" > "$work/gold/$3.json"; }
for id in S01 S02 S03; do gold 6ea1d88db4fdcbd5aaccc01f78ac326ea6fb1660 poc-real-repos-cpc-20261229 $id; done
for id in R01 R02 R03; do gold 22fe9e645263202f0530e1c487685fe6d3ab5b93 poc-real-repos-20261229 $id; done
for id in T07 T14 T16; do gold 54a4803889744ea408ed479f9675fb5192931635 poc-real-repos-jeonggyoung-20261230 $id; done
for r in 1 2 3; do
  PYTHONPATH="$work/code/server_guard/src" python3 -m server_guard.poc_collect --runs "$runs/r$r" --answers "$work/gold" --cases S01 S02 S03 R01 R02 R03 T07 T14 T16 --out "$work/score$r"
done
cat > "$work/count.py" <<'PY'
import json, sys
from collections import Counter
MORE = {("R01", "env_names"), ("T16", "env_names"), ("T14", "entry"), ("S01", "build_command"),
        ("R03", "build_command"), ("T07", "build_command"), ("T16", "build_command")}
OUT = MORE | {("S02", "env_names"), ("R03", "env_names"), ("T07", "env_names"), ("S01", "db_candidates"),
              ("S02", "db_candidates"), ("S03", "db_candidates"), ("R01", "db_candidates")}
for r in (1, 2, 3):
    rows = json.load(open(f"{sys.argv[1]}/score{r}/scores.json", encoding="utf-8"))["rows"]
    for arm in range(4):
        cells = [(row["case"], name, cell["outcome"]) for row in rows if row["arm"] == arm
                 for name, cell in row["fields"].items() if name != "version"]
        for skip in (OUT, OUT - MORE):
            n = Counter(o for case, name, o in cells if (case, name) not in skip)
            print(f"{r}회차 {arm}안 {sum(n.values())}칸: 일치 {n['correct'] + n['correct_abstain']}, 틀린 확정 {n['wrong_confirmed']}, 놓침 {n['missed']}, 사람 확인 {n['needs_review']}")
PY
python3 "$work/count.py" "$work"
```

## 읽을 때 알아 둘 것

- **일반 성능이 아니다.** 저장소 9개로 우선 개발할 방식만 골랐다.
- **같은 방식도 회차마다 답이 다르다.** 76칸의 일치 수는 2안이 4칸, 3안이 3칸, 1안이 1칸까지 벌어졌다. 0안은 세 번 모두 같다.
- **R02 `is_server`는 네 방식이 세 번 모두 틀렸다.** 규칙이 확정한 값을 1안~3안이 그대로 받기 때문이다.
- **비용은 결과 파일의 토큰 수로 계산한 값이다.** 실제 청구액은 확인하지 않았다(⬜).
- `score-r*/scores.json`에는 정답(`gold`)이 함께 들어 있다.
- LLM이 돌려준 답의 원문과 감사 기록은 넣지 않았다. 결과 파일의 근거는 파일 경로와 줄 번호뿐이고, 분석한 저장소의 코드는 들어 있지 않다.

## 파일

- `r1/`, `r2/`, `r3/`: 회차별 결과 원본. `<저장소>_arm<방식>.json` 36개와 `실행정보.txt`, `실행시각.txt`
- `score-r1/`, `score-r2/`, `score-r3/`: 회차별 채점(`scores.json`, 칸마다 판정·정답·답)과 표(`report.md`)
