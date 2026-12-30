"""#417 PoC 결과 취합(C-10): 결과 파일을 모아 검사·채점하고 비교표와 변화표를 만든다.

collect(run_dirs, answers_dir, cases=CASES) -> {"rows", "excluded", "notes", "modules", "changes", "missing", "problems"}
write_report(out_dir, result) -> (scores.json 경로, report.md 경로)

- 결과 파일 이름은 `<사례>_arm<0~3>.json`이다(`poc_runner.write_record`). 다른 이름의 JSON은 읽지 않고 문제로 알린다.
- 같은 사례·방식이 두 번 나오면 어느 것도 고르지 않고 표에서 뺀다. 어느 실행을 쓸지는 사람이 정한다.
- 「빠진 결과」는 파일이 아예 없는 것이다. 겹치거나 형식이 어긋난 것은 문제 목록에만 적는다.
- 비교 조건(사례 안의 `commit`·`service_root`, 전체의 `rule_version`, 1~3안의 `model_config`)이 다르면 알리되 표에는 남긴다.
  실제로 채점한 결과끼리만 본다. 채점에서 뺀 파일은 이 비교에 넣지 않는다.
- 값은 결과 형식 문서의 자료형·모양만 본다. 길이 제한 같은 모델 답 검사는 하지 않는다(규칙이 낸 긴 값도 받는다).
  어긋난 파일은 채점하지 않고 `invalid_record`에 칸 이름을 적는다. 확정한 `db_candidates`는 `value`를 비워야 한다.
- 비밀값 모양이 있는 값도 어긋난 것으로 본다. 원문이 보고서로 옮겨지지 않게 칸 이름과 경로만 알린다. 이름 없는 값(`-p <값>`)은 알아보지 못한다.
  빌드 명령은 `npm run build:auth`처럼 정상 이름과 헷갈릴 수 있어, 의심스러우면 채점은 하고 보고서에서 값만 가린다(`value_hidden`).
- 실행기를 불러오지 않는다(`fcntl`이 없는 Windows에서도 취합할 수 있게).
- 전체 호출 상한(`llm_call_cap`)으로 멈췄거나 감사 기록이 빠지거나 깨진(`audit_failed`·`audit_bad_line`) 결과는 채점·변화표에서 빼고,
  시간·자원·비용에는 남긴다(`excluded`). 값의 모양이 어긋나도 이 표시와 사용량은 남긴다. 사례별 예산을 다 쓴 결과는 비교에 넣는다.
- 원본 결과 파일은 읽기만 한다. 채점 결과는 결과 폴더가 아닌 곳에 새로 쓰고, 있는 파일은 덮어쓰지 않는다.
- 모델이 부르지 않아 코드가 대신 실행한 분석 도구, 그 결과로 바뀐 필드, 상한으로 멈춘 결과를 따로 센다(`notes`, #595).
  채점하지 않은 결과도 읽을 수 있으면 센다. 사례별 예산과 전체 호출 상한은 칸을 나눈다.
  도구·필드 이름이 정해진 것이 아니면 세지 않고 `invalid_error_name`으로 알린다. 비밀값일 수 있어 그 글자는 옮기지 않는다.
- 「모듈별 시간」은 분석 도구, 파일 도구, 모델 호출(`llm`)에 걸린 시간을 방식별로 더한 것이다. 채점하지 않은 결과도 센다.
  이 칸이 없는 예전 기록은 빼고, 정해진 모듈이 아니거나 숫자가 어긋난 줄은 원문 없이 `invalid_module`로 알린다.
- `version`은 따로 진단하므로 방식별 합계에 넣지 않고 칸을 나눈다. 필드별 표와 변화표에는 다른 필드와 같이 들어간다.
- 「DB 이름 대조」는 확정이든 후보든 찾은 이름을 센다(`poc_db_scoring`). 판정이 누락이어도 이름을 다 찾은 것과 못 찾은 것이 구분된다.
  방식별 정밀도·재현율·F1은 사례의 건수를 더해 계산하고, 나눌 수가 0이면 `-`로 적는다. DB 칸이 없는 기록은 세지 않는다.
  합계에 넣은 사례 번호를 함께 적는다. 사례 수가 같아도 목록이 다르면 다른 문제를 푼 점수다.
- 모르는 값(`null`)은 `-`로, 0은 0으로 적는다. 방식 사이의 비용·시간은 더하지 않는다(0안의 규칙 단계를 1안이 다시 쓴다).
- 결과 형식에는 모의 응답을 표시하는 칸이 없다. 모의로 만든 결과는 부르는 쪽이 넘기지 않아야 한다.
"""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from .poc_budget import ROLES
from .poc_fields import FIELD_NAMES, SET_FIELDS, STATUSES
from .poc_scoring import score_record
from .secret_values import SECRET_VALUE
from .start_command import has_secret_sign
from .utf8_json import json_text, writable

CASES = ("01", "02", "03", "04", "05", "06")
ARMS = (0, 1, 2, 3)
PAIRS = ((0, 1), (1, 2), (2, 3))
OUTCOMES = ("correct", "wrong_confirmed", "missed", "correct_abstain", "needs_review", "execution_error")
NOT_COMPARED = ("llm_call_cap", "audit_failed", "audit_bad_line")
BUDGET_STOPS = ("calls", "tokens", "cost")
ANALYSIS_TOOLS = ("analyze_stack", "analyze_entry_port", "analyze_env_db", "analyze_build_run")
MODULES = (*ANALYSIS_TOOLS, "analyze_start_command", "list_files", "search_files", "read_file", "llm")
HIDDEN = "(가림: 비밀값일 수 있음)"
_NAME = re.compile(r"^(?P<case>[A-Za-z0-9][A-Za-z0-9_-]*?)_arm(?P<arm>[0-3])\.json$")
_USAGE = ("calls", "input_tokens", "output_tokens", "cost_usd", "unmeasured_calls")
_MEASURES = ("elapsed_ms", "cpu_ms", "max_memory_mb")
_SPENT = ("calls", "elapsed_ms", "cpu_ms")
_MOST = 10 ** 12                                          # 모듈 하나의 횟수나 시간(ms)으로 볼 수 없는 수(약 31년). 더하다가 넘치는 값도 거른다


def _problem(code: str, **where: Any) -> dict[str, Any]:
    return {"code": code, **where}


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None


def _field_ok(item: Any) -> bool:
    return (isinstance(item, dict) and item.get("status") in STATUSES and "value" in item
            and isinstance(item.get("candidates"), list) and all(isinstance(c, dict) for c in item["candidates"]))


def _option_value(name: str, option: dict[str, Any]) -> Any:
    """후보 하나의 값. 시작 명령 후보는 `argv`·`condition`을 바로 적는다."""
    if name == "start_command" and "value" not in option:
        return {key: option[key] for key in ("argv", "condition") if key in option}
    return option.get("value")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not SECRET_VALUE.search(value)


def _shape_ok(name: str, value: Any) -> bool:
    """값 하나의 자료형·모양과 비밀값 흔적. `env_names`·`db_candidates`는 이름 하나를 받는다."""
    if name == "is_server":
        return isinstance(value, bool)
    if name == "port":
        return type(value) is int and 0 < value <= 65535
    if name == "start_command":
        return (isinstance(value, dict) and set(value) == {"argv", "condition"}
                and value["condition"] in ("docker", "package_script") and isinstance(value["argv"], list)
                and bool(value["argv"]) and all(isinstance(part, str) for part in value["argv"])
                and not has_secret_sign(value["argv"]))
    return _text(value)


def _values_ok(name: str, item: dict[str, Any]) -> bool:
    """확정 값과 후보 값을 본다. `db_candidates`의 이름은 `candidates`에만 적는다."""
    value = item["value"]
    if name == "db_candidates":
        if value is not None:
            return False
    elif value is None:
        if item["status"] == "confirmed":
            return False
    elif name == "env_names":
        if not (isinstance(value, list) and all(map(_text, value))):
            return False
    elif not _shape_ok(name, value):
        return False
    return all(_shape_ok(name, _option_value(name, option)) for option in item["candidates"])


def _bad_fields(fields: dict[str, Any]) -> list[str]:
    return [name for name, item in fields.items()
            if not _field_ok(item) or (name in FIELD_NAMES and not _values_ok(name, item))]


def _not_compared(record: dict[str, Any]) -> list[str]:
    """비교에 쓰지 않는 이유. 없으면 빈 목록이다."""
    codes = [error.get("code") for error in record.get("errors") or []]
    return [code for code in NOT_COMPARED if code in codes]


def _head_ok(record: Any, case: str, arm: int) -> bool:
    """칸 값과 상관없이 어느 실행인지와 사용량을 읽을 수 있는지."""
    if not isinstance(record, dict) or record.get("case_id") != case or record.get("arm") != arm:
        return False
    errors = record.get("errors") or []
    if not isinstance(errors, list) or not all(isinstance(error, dict) for error in errors):
        return False
    return all(isinstance(record.get(key) or {}, dict) for key in ("usage", "measurements"))


def _load(run_dirs: Iterable[str | Path], problems: list[dict[str, Any]]
          ) -> tuple[dict[tuple[str, int], dict[str, Any]], set[tuple[str, int]], set[tuple[str, int]]]:
    """(읽을 수 있는 기록, 그중 칸이 어긋나 채점하지 않을 것, 파일이 있던 모든 (사례, 안))."""
    found: dict[tuple[str, int], list[tuple[str, Any]]] = {}
    for run_dir in run_dirs:
        directory = Path(run_dir)
        if not directory.is_dir():
            problems.append(_problem("run_dir_not_found", path=str(run_dir)))
            continue
        for path in sorted(directory.glob("*.json")):
            match = _NAME.match(path.name)
            if match is None:
                problems.append(_problem("unexpected_file", path=str(path)))
                continue
            found.setdefault((match["case"], int(match["arm"])), []).append((str(path), _read(path)))
    records: dict[tuple[str, int], dict[str, Any]] = {}
    broken: set[tuple[str, int]] = set()
    for (case, arm), files in found.items():
        if len(files) > 1:
            problems.append(_problem("duplicate_record", case=case, arm=arm, paths=[path for path, _ in files]))
            continue
        path, record = files[0]
        if not _head_ok(record, case, arm):
            problems.append(_problem("invalid_record", case=case, arm=arm, path=path))
            continue
        records[case, arm] = record
        fields = record.get("fields")
        bad = _bad_fields(fields) if isinstance(fields, dict) else None
        if bad is None or bad:
            broken.add((case, arm))
            problems.append(_problem("invalid_record", case=case, arm=arm, path=path,
                                     **({"fields": bad} if bad else {})))
    return records, broken, set(found)


def _check_conditions(records: dict[tuple[str, int], dict[str, Any]], problems: list[dict[str, Any]]) -> None:
    def differ(rows: Iterable[dict[str, Any]], key: str) -> bool:
        return len({json.dumps(row.get(key), sort_keys=True) for row in rows}) > 1

    for case in sorted({case for case, _ in records}):
        rows = [record for (name, _), record in records.items() if name == case]
        for key in ("commit", "service_root"):
            if differ(rows, key):
                problems.append(_problem("condition_mismatch", field=key, case=case))
    if differ(records.values(), "rule_version"):
        problems.append(_problem("condition_mismatch", field="rule_version"))
    if differ((record for (_, arm), record in records.items() if arm), "model_config"):
        problems.append(_problem("condition_mismatch", field="model_config"))


def _hidden(name: str, item: dict[str, Any] | None) -> bool:
    """보고서에 원문을 적지 않을 빌드 명령인지. 작업 이름과 옵션 값을 구분하지 않아 정상 명령도 걸릴 수 있다."""
    if name != "build_command" or item is None:
        return False
    values = (item["value"], *(option.get("value") for option in item["candidates"]))
    return any(isinstance(value, str) and has_secret_sign(value.split()) for value in values)


def _shown(name: str, item: dict[str, Any] | None, *, hide: bool = True) -> str:
    """변화표에 적는 `상태: 값`. 값이 없으면 후보를 적는다. `hide=False`는 비교에만 쓰고 보고서에 적지 않는다."""
    if item is None:
        return "결과 없음"
    if hide and _hidden(name, item):
        return f"{item['status']}: {HIDDEN}"
    value = item["value"]
    if value is None and item["candidates"]:
        value = [_option_value(name, c) for c in item["candidates"]]
    return item["status"] if value is None else f"{item['status']}: {json.dumps(value, ensure_ascii=False)}"


def _resources(record: dict[str, Any]) -> dict[str, Any]:
    usage, measured = record.get("usage") or {}, record.get("measurements") or {}
    return {**{key: usage.get(key) for key in _USAGE}, **{key: measured.get(key) for key in _MEASURES}}


def _note(case: str, arm: int, record: dict[str, Any], problems: list[dict[str, Any]]) -> dict[str, Any]:
    """코드가 채운 것과 상한으로 멈춘 것. 채점 여부와 상관없이 읽을 수 있는 결과마다 하나다."""
    errors = record.get("errors") or []

    def names(code: str, key: str, allowed: Sequence[str]) -> list[str]:
        given = [error.get(key) for error in errors if error.get("code") == code]
        if any(name not in allowed for name in given):
            problems.append(_problem("invalid_error_name", case=case, arm=arm, error=code, key=key))
        return [name for name in given if name in allowed]

    return {"case": case, "arm": arm, "tools_not_called": names("tool_not_called", "tool", ANALYSIS_TOOLS),
            "fields_replaced": names("llm_field_replaced", "field", FIELD_NAMES),
            "budget_stop": _budget_stop(record, errors), "call_cap": any(error.get("code") == "llm_call_cap" for error in errors)}


def _budget_stop(record: dict[str, Any], errors: list[dict[str, Any]]) -> str | None:
    """사례별 예산 상한으로 멈춘 이유. 3안은 뒤 역할이 실행을 끝내면 사례의 `stop_reason`이 바뀌므로 역할에서 읽는다.
    실행을 끝낸 역할부터는 보지 않는다. 그 역할의 `calls`는 전체 호출 상한이고, 시작하지 않은 역할에는 같은 이유가 복사돼 있다.
    역할은 실행 순서(`ROLES`)로 읽는다. 결과 파일에 적힌 순서는 다를 수 있다."""
    halts = [error.get("role") for error in errors if error.get("code") in ("llm_call_cap", "audit_failed")]
    roles = record.get("roles")
    if not isinstance(roles, dict):
        stops = [] if any(error.get("code") == "llm_call_cap" for error in errors) else [record.get("stop_reason")]
    else:
        ended = next((i for i, name in enumerate(ROLES) if name in halts), len(ROLES))
        stops = [roles[name].get("stop_reason") for name in ROLES[:ended] if isinstance(roles.get(name), dict)]
    return next((stop for stop in stops if stop in BUDGET_STOPS), None)


def _modules(case: str, arm: int, record: dict[str, Any], problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """모듈별 시간. 3안은 역할마다 적혀 있어 같은 모듈을 사례 안에서 더한다."""
    given = (record.get("measurements") or {}).get("modules")
    if given is None:
        return []

    def number(value: Any) -> bool:
        return type(value) in (int, float) and 0 <= value < _MOST        # NaN과 무한대도 거짓이다

    rows = [row for row in given if isinstance(row, dict) and row.get("module") in MODULES and type(row.get("calls")) is int
            and all(number(row.get(key)) for key in _SPENT)] if isinstance(given, list) else []
    if not isinstance(given, list) or len(rows) < len(given):
        problems.append(_problem("invalid_module", case=case, arm=arm))
    spent: dict[str, dict[str, Any]] = {}
    for row in rows:
        total = spent.setdefault(row["module"], {"case": case, "arm": arm, "module": row["module"], **dict.fromkeys(_SPENT, 0)})
        for key in _SPENT:
            total[key] = round(total[key] + row[key], 1)
    return list(spent.values())


def _row(case: str, arm: int, record: dict[str, Any], scored: dict[str, Any]) -> dict[str, Any]:
    totals = dict.fromkeys(OUTCOMES, 0)
    for name, result in scored["fields"].items():
        if name != "version":
            totals[result["outcome"]] += 1
    return {"case": case, "arm": arm, "run_status": record.get("run_status"), "stop_reason": record.get("stop_reason"),
            "totals": totals, "version": scored["fields"].get("version", {}).get("outcome"),
            "fields": scored["fields"],
            "shown": {name: _shown(name, record["fields"].get(name)) for name in scored["fields"]},
            **_resources(record)}


def _changes(rows: list[dict[str, Any]], records: dict[tuple[str, int], dict[str, Any]]) -> list[dict[str, Any]]:
    by_key = {(row["case"], row["arm"]): row for row in rows}
    tables = []
    for before, after in PAIRS:
        changed, same, compared = [], 0, []
        for case in sorted({case for case, _ in by_key}):
            old, new = by_key.get((case, before)), by_key.get((case, after))
            if old is None or new is None:
                continue
            compared.append(case)
            for name in FIELD_NAMES:
                if name not in old["fields"]:
                    continue
                pair = (old["fields"][name]["outcome"], new["fields"][name]["outcome"])
                raw = [_shown(name, records[case, arm]["fields"].get(name), hide=False) for arm in (before, after)]
                if pair[0] == pair[1] and raw[0] == raw[1]:                 # 가린 값끼리도 다르면 달라진 칸이다
                    same += 1
                else:
                    changed.append({"case": case, "field": name, "before": pair[0], "after": pair[1],
                                    "before_value": old["shown"][name], "after_value": new["shown"][name]})
        tables.append({"before": before, "after": after, "cases": compared, "same": same, "changed": changed})
    return tables


def collect(run_dirs: Iterable[str | Path], answers_dir: str | Path,
            cases: Sequence[str] = CASES) -> dict[str, Any]:
    problems: list[dict[str, Any]] = []
    records, broken, seen = _load(run_dirs, problems)
    answers: dict[str, dict[str, Any] | None] = {}
    rows, excluded, notes, modules = [], [], [], []
    for (case, arm), record in sorted(records.items()):
        if case not in cases:
            problems.append(_problem("unexpected_case", case=case, arm=arm))
            continue
        notes.append(_note(case, arm, record, problems))
        modules.extend(_modules(case, arm, record, problems))
        if reasons := _not_compared(record):
            problems.extend(_problem(code, case=case, arm=arm) for code in reasons)
            excluded.append({"case": case, "arm": arm, "reasons": reasons, **_resources(record)})
            continue
        if (case, arm) in broken:
            continue
        if case not in answers:
            answer = _read(Path(answers_dir) / f"{case}.json")
            fields = answer.get("fields") if isinstance(answer, dict) else None
            answers[case] = fields if isinstance(fields, dict) and all(map(_field_ok, fields.values())) else None
            if answers[case] is None:
                problems.append(_problem("answer_missing_or_invalid", case=case))
        if answers[case] is None:
            continue
        try:
            scored = score_record(answers[case], record["fields"])
            rows.append(_row(case, arm, record, scored))
            if _hidden("build_command", record["fields"].get("build_command")):
                problems.append(_problem("value_hidden", case=case, arm=arm, field="build_command"))
        except (KeyError, TypeError, AttributeError):       # 칸 모양은 맞아도 값·후보 안쪽이 형식과 다른 경우
            problems.append(_problem("invalid_record", case=case, arm=arm))
    _check_conditions({(row["case"], row["arm"]): records[row["case"], row["arm"]] for row in rows}, problems)
    missing = [{"case": case, "arm": arm} for case in cases for arm in ARMS if (case, arm) not in seen]
    return {"rows": rows, "excluded": excluded, "notes": notes, "modules": modules, "changes": _changes(rows, records),
            "missing": missing, "problems": problems}


def _cell(value: Any) -> str:
    return "-" if value is None else str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _table(head: Sequence[str], body: Iterable[Sequence[Any]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
            *("| " + " | ".join(map(_cell, line)) + " |" for line in body), ""]


def _ratio(part: float, whole: float) -> str | None:
    return f"{part / whole:.2f}" if whole else None


def _database_names(rows: list[dict[str, Any]]) -> list[str]:
    """사례별 DB 이름 건수와 방식별 정밀도·재현율·F1. DB 칸이 없던 기록은 `-`로 적고 합계에서 뺀다."""
    each, sums = [], []
    counts: dict[int, dict[str, tuple[int, int, int]]] = {}
    for row in rows:
        scored = row["fields"].get("db_candidates")
        if scored is None:
            continue
        missing = scored["outcome"] == "execution_error"
        count = (scored["tp"], scored["fp"], scored["fn"])
        each.append([row["case"], row["arm"], *((None,) * 3 if missing else count), scored["outcome"]])
        if not missing:
            counts.setdefault(row["arm"], {})[row["case"]] = count
    for arm, found in sorted(counts.items()):
        tp, fp, fn = map(sum, zip(*found.values()))
        sums.append([arm, ", ".join(sorted(found)), len(found), tp, fp, fn, _ratio(tp, tp + fp), _ratio(tp, tp + fn), _ratio(2 * tp, 2 * tp + fp + fn)])
    return ["## DB 이름 대조", "",
            "확정이든 후보든 찾은 이름을 정답과 대조한 수다. 판정은 DB를 쓴다고 확정했는지까지 본다.", "",
            *_table(("사례", "안", "맞음", "더 냄", "빠짐", "판정"), each),
            "방식별 합계. 사례 목록이 다른 방식끼리는 점수를 바로 비교하지 않는다(사례 수가 같아도 마찬가지다).", "",
            *_table(("안", "사례", "사례 수", "맞음", "더 냄", "빠짐", "정밀도", "재현율", "F1"), sums)]


def _filled_and_stopped(notes: list[dict[str, Any]], scored: set[tuple[str, int]]) -> list[str]:
    """코드가 채운 것과 상한으로 멈춘 것. 점수만 보면 모델이 맞힌 것과 구분되지 않는다."""
    each = [[note["case"], note["arm"], "함" if (note["case"], note["arm"]) in scored else "안 함",
             ", ".join(note["tools_not_called"]) or "없음", ", ".join(note["fields_replaced"]) or "없음",
             note["budget_stop"] or "아님", "닿음" if note["call_cap"] else "아님"] for note in notes
            if note["tools_not_called"] or note["fields_replaced"] or note["budget_stop"] or note["call_cap"]]
    sums = []
    for arm in sorted({note["arm"] for note in notes}):
        own = [note for note in notes if note["arm"] == arm]
        sums.append([arm, len(own), sum((note["case"], arm) in scored for note in own),
                     sum(len(note["tools_not_called"]) for note in own), sum(len(note["fields_replaced"]) for note in own),
                     sum(note["budget_stop"] is not None for note in own), sum(note["call_cap"] for note in own)])
    return ["## 코드가 채운 값과 예산 상한", "",
            "채점하지 않은 결과도 읽을 수 있으면 센다. 「전체 호출 상한」은 승인받은 호출을 다 써서 실험이 멈춘 것이고, 사례별 예산과 다르다.",
            "모델이 답을 마쳤지만 부르지 않은 분석 도구는 코드가 대신 실행해 채운다. 「바꾼 필드」는 모델의 답이 도구의 확정값과 달라 바꾼 것이다.",
            "예산 상한으로 멈춘 2안·3안은 채우지 않으므로, 부르지 않은 도구의 필드가 비어 있을 수 있다.", "",
            *_table(("안", "읽은 결과", "채점한 결과", "부르지 않은 도구", "바꾼 필드", "사례별 예산 상한", "전체 호출 상한"), sums),
            *(_table(("사례", "안", "채점", "부르지 않은 도구", "바꾼 필드", "사례별 예산 상한", "전체 호출 상한"), each) if each
              else ["해당하는 사례 없음", ""])]


def _module_times(modules: list[dict[str, Any]]) -> list[str]:
    """방식마다 오래 걸린 모듈부터 적는다."""
    grouped: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in modules:
        grouped.setdefault((row["arm"], row["module"]), []).append(row)
    whole: dict[int, float] = {}
    for row in modules:
        whole[row["arm"]] = whole.get(row["arm"], 0) + row["elapsed_ms"]
    body = []
    for (arm, module), own in sorted(grouped.items(), key=lambda item: (item[0][0], -sum(row["elapsed_ms"] for row in item[1]))):
        elapsed, slowest = sum(row["elapsed_ms"] for row in own), max(own, key=lambda row: row["elapsed_ms"])
        body.append([arm, module, len(own), sum(row["calls"] for row in own), round(elapsed, 1), _ratio(elapsed, whole[arm]),
                     round(elapsed / len(own), 1), f"{slowest['elapsed_ms']} ({slowest['case']})", round(sum(row["cpu_ms"] for row in own), 1)])
    return ["## 모듈별 시간", "",
            "방식마다 오래 걸린 모듈부터 적는다. 「비율」은 잰 모듈의 시간을 모두 더한 것에서 차지하는 몫이다. 모델의 응답을 기다린 시간은 CPU 시간에 들어가지 않는다.",
            "`llm`에는 재시도를 기다린 시간도 들어간다. 요청 하나하나의 응답 시간은 원본의 `llm_calls`에 있다.",
            "「부른 횟수」는 함수를 부른 횟수다. `llm`은 재시도를 따로 세지 않고, 예산에 막혀 요청을 보내지 못한 것도 1회다.",
            "재시도까지 센 요청 수는 「시간·자원·비용」의 `calls`를 본다. 감사 기록으로 센 수라, 깨진 줄이 있으면 실제보다 클 수 있고 기록을 확인할 수 없으면 `-`로 나온다.", "",
            *(_table(("안", "모듈", "사례 수", "부른 횟수", "시간 합계(ms)", "비율", "사례당 평균(ms)", "가장 오래 걸린 사례(ms)", "CPU 합계(ms)"), body)
              if body else ["모듈별 시간이 적힌 결과 없음", ""])]


def _markdown(result: dict[str, Any]) -> str:
    rows = result["rows"]
    lines = ["# #417 PoC 결과 취합", "", "## 문제와 빠진 결과", ""]
    lines += [f"- {json.dumps(problem, ensure_ascii=False)}" for problem in result["problems"]] or ["- 문제 없음"]
    lines.append("- 빠진 결과: " + (", ".join(f"{m['case']}_arm{m['arm']}" for m in result["missing"]) or "없음"))
    lines += ["", "## 사례·방식별", "", "정답 칸은 `version`을 뺀 수다.", ""]
    lines += _table(("사례", "안", "run_status", "stop_reason", *OUTCOMES, "version"),
                    ([r["case"], r["arm"], r["run_status"], r["stop_reason"],
                      *(r["totals"][name] for name in OUTCOMES), r["version"]] for r in rows))
    lines += _filled_and_stopped(result["notes"], {(r["case"], r["arm"]) for r in rows})
    lines += ["## 시간·자원·비용", ""]
    lines += _table(("사례", "안", *_MEASURES, *_USAGE),
                    ([r["case"], r["arm"], *(r[key] for key in (*_MEASURES, *_USAGE))]
                     for r in sorted([*rows, *result["excluded"]], key=lambda r: (r["case"], r["arm"]))))
    lines += _module_times(result["modules"])
    lines += ["## 필드별", ""]
    by_field = []
    for name in FIELD_NAMES:
        for arm in ARMS:
            outcomes = [r["fields"][name]["outcome"] for r in rows if r["arm"] == arm and name in r["fields"]]
            if outcomes:
                by_field.append([name, arm, len(outcomes), *(outcomes.count(o) for o in OUTCOMES)])
    lines += _table(("필드", "안", "사례 수", *OUTCOMES), by_field)
    lines += _database_names(rows)
    for table in result["changes"]:
        lines += [f"## 변화표 {table['before']}안 → {table['after']}안", "",
                  f"비교한 사례: {', '.join(table['cases']) or '없음'} · 같은 칸 {table['same']} · 달라진 칸 {len(table['changed'])}", ""]
        if table["changed"]:
            lines += _table(("사례", "필드", "앞 판정", "뒤 판정", "앞 결과", "뒤 결과"),
                            ([c["case"], c["field"], c["before"], c["after"], c["before_value"], c["after_value"]]
                             for c in table["changed"]))
    return "\n".join(lines) + "\n"


def write_report(out_dir: str | Path, result: dict[str, Any]) -> tuple[Path, Path]:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    scores, report = directory / "scores.json", directory / "report.md"
    if scores.exists() or report.exists():
        raise FileExistsError(str(directory))
    with scores.open("x", encoding="utf-8") as handle:
        handle.write(json_text(result, indent=2) + "\n")
    with report.open("x", encoding="utf-8") as handle:
        handle.write(writable(_markdown(result)))
    return scores, report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="#417 PoC 결과를 모아 채점하고 비교표·변화표를 만든다.")
    parser.add_argument("--runs", required=True, nargs="+", help="결과 JSON이 있는 폴더(여럿 가능)")
    parser.add_argument("--answers", required=True, help="정답 `<사례>.json`이 있는 폴더")
    parser.add_argument("--out", required=True, help="scores.json·report.md를 새로 쓸 폴더")
    parser.add_argument("--cases", nargs="+", default=list(CASES))
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    if any(out == Path(run).resolve() for run in args.runs):
        parser.error("--out은 결과 폴더와 달라야 한다")
    for path in write_report(out, collect(args.runs, args.answers, args.cases)):
        print(path)


if __name__ == "__main__":
    main()
