"""#417 1차 고도화: 서비스 후보와 최종 분석 결과의 형식(C-05·C-06). 저장소를 읽거나 분석하지 않는다. 팀 합의 전 초안이다.

evidence_id(item) -> 근거의 번호
evidence_at(...) · user_evidence(question_id) -> 번호를 붙인 근거
values_of(item) -> 필드가 말하는 값의 목록(확정이면 그 값, 아니면 후보들)
number_services(found, before=()) -> 번호를 붙인 서비스 목록
combine(candidates, modules, ...) -> 최종 분석 결과(`AnalysisResult`)
settle_static_port(service) -> 정적 사이트의 포트를 「해당 없음」으로 정한다
design_databases(service) -> 설계 대상 DB(설계에 쓸 DB를 정할 때 세는 것)
check_candidates(result) · check_dependency(result) · check_analysis(result) -> 어긋난 곳의 목록. 비어 있으면 맞다
checked(result, check) -> 그 검사를 통과한 결과. 어긋나면 멈춘다

약속:
- 필드 하나는 `status`, `value`, `candidates`, `evidence_refs`, `reason`이다. PoC의 모양(`poc_fields.field`)에서 근거를 번호로 바꾸고 상태에 `conflict`를 더했다.
- 근거는 결과마다 `evidence`에 한 번만 적고 번호로 가리킨다. 같은 번호가 다른 내용을 가리키면 합치지 않고 멈춘다. 틀린 근거로 이어지는 것을 막기 위해서다.
- 만드는 쪽이 돌려주기 전에 검사 함수를 부른다(`checked`). 검사 결과에는 자리만 적고 값은 적지 않는다.
- 서비스 번호는 소스 번호, 서비스 폴더, 실행 대상의 순서로 붙인다. 실행 대상은 `kind`, `name`의 순서로 견주고, 후보이면 첫 번째 후보의 것으로 견준다. 같은 분석 안에서 다시 탐색하면 이미 붙인 번호를 유지하고, 빠진 서비스의 번호는 다시 쓰지 않는다. 양쪽에 실행 대상의 값이 있는데 겹치는 것이 없으면 번호를 잇지 않는다.
- 서비스나 모듈 하나가 실패해도 나머지 결과는 남기고 전체를 `partial_failure`로 적는다. 고른 서비스가 모두 실패하면 `failure`다. 모듈이 성공하지 못했는데 그 서비스의 오류를 주지 않았으면 `analysis_failed`를 적는다.
- 고르지 않은 서비스도 목록에 남긴다. 분석하지 않았으므로 `run_status`는 `None`이다.
- 근거 번호는 순서가 아니라 근거의 내용으로 만든다. 모듈마다 따로 붙여도 겹치지 않는다. `evidence_id`는 공용 함수(`jh3779`)가 나올 때까지만 쓴다.
- **설계 대상 DB**(D-133 보탬 ㉡)는 redis·sqlite·h2와 개발·시험에서만 쓰는 DB를 뺀 것이다. 확정된 것과 후보·충돌로 남은 것을 모두 센다.
  종류를 모르는 DB(`engine`이 `unknown`)는 세지 않는다. 질문을 만들 때와 답을 확인할 때도 이 함수 하나를 쓴다.
- `design_datastore`는 설계에 쓸 DB의 `datastore_id`다. 설계 대상 DB가 하나이고 확정됐으면 그 번호, 둘 이상이면 `unknown`(`multiple_datastores`),
  나머지는 `needs.db`와 같은 이유의 `unknown`이다. 사용자가 DB가 필요 없다고 답했으면 `not_applicable`이다. 분석 모듈이 아니라 여기서 적는다.
- `app_server`는 모바일·데스크톱 앱(`app`)이 통신할 서버가 어디 있는지다. 코드로 정하지 않고 사용자의 답으로만 채운다. 답해도 `role`은 `app` 그대로다.
- 정적 사이트로 확정됐고 실행 명령이 없어 포트를 모르면(`no_start_command`) 포트는 `not_applicable`이다. 다른 이유나 후보는 그대로 둔다.
  실행 명령이 든 파일을 읽지 못했을 때도 포트의 이유는 같으므로, `start_command`가 있으면 그 이유가 `no_run_command`일 때만 바꾼다.
- `notices`는 사용자에게 보일 안내의 코드와 DB 번호, 근거다. 문구는 화면이 정한다. 개발·시험에서만 쓰는 DB에는 붙이지 않는다.
  `embedded_database_also_used`: 설계 대상 DB와 sqlite·h2를 함께 찾았다. `datastore_provisioning_unsupported`: CPC가 만들지 못하는 DB다.
  `datastore_not_selected`: 이번 설계에 넣지 않은 DB다. DB 질문에 답한 뒤에만 붙인다(`analysis_questions`).
- 관계와 검증은 모듈의 결과를 통째로 받아 목록, 근거, 오류를 함께 합친다. 안쪽 모양은 여기서 정하지 않고, 가리키는 근거가 `evidence`에 있는지만 검사한다.
- `sources`와 질문의 모양은 여기서 정하거나 검사하지 않는다.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any

from .poc_fields import STATUSES as POC_STATUSES

SCHEMA_VERSION = "phase1-draft-1"
STATUSES = (*POC_STATUSES, "conflict")
RUN_STATUSES = ("success", "partial_failure", "failure")
TARGET_KINDS = ("module", "file", "script")
DB_ROLES = ("sql", "document", "cache", "queue")
CREATED_ENGINES = ("postgres", "mysql")                                   # CPC가 만들 수 있는 DB(`provision.DB_ENGINES`)
EMBEDDED_ENGINES = ("sqlite", "h2")
SIDE_ENGINES = ("redis", *EMBEDDED_ENGINES)                               # 이것만 찾아서는 「DB가 필요하다」고 정하지 않는 것
ENVIRONMENTS = ("production", "development", "test")
APP_SERVERS = ("subfolder", "elsewhere", "none")                          # 앱의 서버: 이 저장소의 하위 폴더, 다른 곳이거나 아직 없음, 필요 없음
PROVISIONING = ("undecided", "existing", "create_new")
NOTICES = ("embedded_database_also_used", "datastore_not_selected", "datastore_provisioning_unsupported")
SUPPORT_STAGES = ("detection", "design", "deployment", "lifecycle")
SUPPORT = ("supported", "unsupported", "unknown")
_FIELD_KEYS = {"status", "value", "candidates", "evidence_refs", "reason"}
_ERROR_KEYS = {"code", "target_type", "target_id", "module", "path", "retryable"}
_EVIDENCE_KEYS = {"evidence_id", "source_id", "path", "line_start", "line_end", "type", "key"}
_SERVICE_KEYS = {"service_id", "source_id", "service_path", "name", "target", "role", "shared_paths", "alias_refs"}
_CANDIDATES_KEYS = {"run_status", "errors", "coverage", "evidence", "services", "excluded"}
_DEPENDENCY_KEYS = {"schema_version", "analysis_id", "revision", "service_id", "run_status", "errors", "evidence", "fields", "needs", "datastores", "datastore_scan"}
_ANALYSIS_KEYS = {"schema_version", "analysis_id", "revision", "run_status", "errors", "sources", "coverage", "selected_service_ids",
                  "evidence", "services", "relations", "validation", "questions", "answers", "notices"}
_FROM_MODULE = ("role", "needs", "datastores", "support")                 # 필드가 아니지만 분석 모듈이 채우는 칸

Item = dict[str, Any]


def field(status: str, value: Any = None, refs: Iterable[str] = (), candidates: Iterable[Item] = (), reason: str | None = None) -> Item:
    if status not in STATUSES:
        raise ValueError(status)
    return {"status": status, "value": value, "candidates": list(candidates), "evidence_refs": list(refs), "reason": reason}


def evidence_id(item: Mapping[str, Any]) -> str:
    """같은 근거는 어느 모듈이 만들어도 번호가 같다. `path`는 저장소 루트 기준으로 맞춘 뒤에 넣는다."""
    parts = (item.get(key) for key in ("source_id", "path", "line_start", "line_end", "type", "key"))
    return "ev-" + hashlib.sha256("\n".join("" if part is None else str(part) for part in parts).encode()).hexdigest()[:12]


def user_evidence(question_id: str) -> Item:
    """사용자의 답을 근거로 적는 모양."""
    return _numbered({"type": "user_answer", "key": question_id})


def evidence_at(source_id: str, path: str, start: int, end: int, kind: str, key: str | None) -> Item:
    """저장소의 줄을 근거로 적는 모양. `path`는 저장소 루트 기준이다."""
    return _numbered({"source_id": source_id, "path": path, "line_start": start, "line_end": end, "type": kind, "key": key})


def _numbered(item: Item) -> Item:
    return {"evidence_id": evidence_id(item), **item}


def values_of(item: Item) -> list[Any]:
    return [item["value"]] if item["value"] is not None else [option["value"] for option in item["candidates"]]


def refs_of(item: Item) -> list[str]:
    """필드의 근거와 후보들의 근거."""
    return _once([*item["evidence_refs"], *(ref for option in item["candidates"] for ref in option["evidence_refs"])])


# --- 서비스 후보(C-05) ---

def number_services(found: Iterable[Item], before: Iterable[Item] = ()) -> list[Item]:
    """`service_id`가 없는 서비스에 번호를 붙인다. 폴더, 실행 대상, 유형이 모두 같은 후보는 하나로 합친다.

    `before`는 이 분석에서 지금까지 번호를 붙인 서비스 전부다. 빠진 서비스도 넣어야 그 번호를 다시 쓰지 않는다.
    """
    services: list[Item] = []
    for service in sorted(found, key=_rank):
        same = next((kept for kept in services if _order(kept) == _order(service)), None)
        if same is None:
            services.append(dict(service))
        else:
            _join(same, service)
    before = list(before)
    old = {service["service_id"]: service for service in before}
    last = max((int(number.removeprefix("svc-")) for number in old), default=0)
    given: dict[int, str] = {}
    for alike in (_same_role, _same_target, _only_one_left):              # 똑같은 것부터 짝을 짓는다
        for index, service in enumerate(services):
            if index in given:
                continue
            left = [kept for number, kept in old.items() if number not in given.values()]
            waiting = [other for place, other in enumerate(services) if place not in given]
            if match := alike(service, left, waiting):
                given[index] = match["service_id"]
    for index in range(len(services)):
        if index not in given:
            last += 1
            given[index] = f"svc-{last:02d}"
    numbered = [{"service_id": given[index], **service} for index, service in enumerate(services)]
    return sorted(numbered, key=lambda service: int(service["service_id"].removeprefix("svc-")))


def _place(service: Item) -> tuple[str, str]:
    return service["source_id"], service["service_path"]


def _said(item: Item) -> str:
    """필드가 말하는 값. 후보의 순서가 달라도 같은 글이 된다."""
    return json.dumps(sorted(json.dumps(value, ensure_ascii=False, sort_keys=True) for value in values_of(item)), ensure_ascii=False)


def _order(service: Item) -> tuple[str, str, str, str]:
    return *_place(service), _said(service["target"]), _said(service["role"])


def _rank(service: Item) -> tuple[str, ...]:
    """번호를 붙이는 순서. 실행 대상이 후보이면 값이 없으므로 첫 번째 후보의 `kind`와 `name`으로 견준다. 모르면 맨 뒤다."""
    first = next(iter(values_of(service["target"])), None)
    named = ("0", str(first.get("kind", "")), str(first.get("name", ""))) if isinstance(first, dict) else ("1", "", "")
    return *_place(service), *named, *_order(service)[2:]


def _join(kept: Item, other: Item) -> None:
    """같은 서비스의 근거를 모은다. 실행 대상과 유형은 확정한 쪽의 것을 쓴다."""
    for name in ("target", "role"):
        first, second = kept[name], other[name]
        if second["status"] == "confirmed" and first["status"] != "confirmed":
            first, second = second, first
        options = [dict(option) for option in first["candidates"]]
        for option in options:
            more = [ref for same in second["candidates"] if same["value"] == option["value"] for ref in same["evidence_refs"]]
            option["evidence_refs"] = _once([*option["evidence_refs"], *more])
        agreed = [ref for same in second["candidates"] if first["status"] == "confirmed" and same["value"] == first["value"] for ref in same["evidence_refs"]]
        kept[name] = {**first, "candidates": options, "evidence_refs": _once([*first["evidence_refs"], *second["evidence_refs"], *agreed])}
    kept["alias_refs"] = _once([*kept["alias_refs"], *other["alias_refs"]])
    shared = {item["path"]: list(item["evidence_refs"]) for item in kept["shared_paths"]}
    for item in other["shared_paths"]:
        shared[item["path"]] = _once([*shared.get(item["path"], []), *item["evidence_refs"]])
    kept["shared_paths"] = [{"path": path, "evidence_refs": refs} for path, refs in shared.items()]


def _once(refs: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(refs))


def _same_role(service: Item, left: list[Item], waiting: list[Item]) -> Item | None:
    return next((kept for kept in left if _order(kept) == _order(service)), None)


def _same_target(service: Item, left: list[Item], waiting: list[Item]) -> Item | None:
    return next((kept for kept in left if _order(kept)[:3] == _order(service)[:3]), None)


def _only_one_left(service: Item, left: list[Item], waiting: list[Item]) -> Item | None:
    """실행 대상을 몰랐다가 알게 된(또는 그 반대인) 서비스. 그 폴더에 남은 것이 서로 하나뿐일 때만 같다고 본다."""
    here = [kept for kept in left if _place(kept) == _place(service)]
    if len(here) != 1 or sum(_place(other) == _place(service) for other in waiting) != 1:
        return None
    before, now = values_of(here[0]["target"]), values_of(service["target"])
    different = before and now and not any(value in before for value in now)      # 서로 다른 파일을 실행하면 다른 서비스다
    return None if different else here[0]


# --- 최종 결과(C-06) ---

def merge_evidence(*groups: Iterable[Item]) -> list[Item]:
    merged: dict[str, Item] = {}
    for item in (item for group in groups for item in group):
        if merged.setdefault(item["evidence_id"], item) != item:
            raise ValueError(f"근거 번호 하나가 다른 내용을 가리킨다: {item['evidence_id']}")
    return list(merged.values())


def combine(candidates: Item, modules: Mapping[str, Item | Iterable[Item] | None], *, analysis_id: str, sources: Iterable[Item],
            selected: Iterable[str], revision: int = 1, relations: Item | None = None, validation: Item | None = None,
            questions: Iterable[Item] = (), answers: Iterable[Item] = ()) -> Item:
    """서비스 후보와 분석 모듈들의 결과를 최종 결과 하나로 모은다.

    `modules`는 모듈 이름마다의 결과다. 결과 하나에 서비스가 여럿이거나(`services`), 서비스마다 결과가 하나씩이거나 모두 받는다.
    결과가 없으면 `None`을 준다. 고른 서비스의 결과가 없으면 그 모듈의 오류로 적고 나머지는 그대로 남긴다.
    `relations`와 `validation`도 모듈의 결과다. 아직 돌리지 않았으면 주지 않는다. 실패했어도 다른 결과는 남기고 전체를 `partial_failure`로 적는다.
    이 둘의 오류는 서비스를 가리켜도 전체 결과에만 적는다. 서비스의 `run_status`는 서비스마다 돌린 분석의 상태다.
    모듈의 결과에 `analysis_id`나 `revision`이 있는데 이번 것과 다르면 합치지 않는다. `services`로 묶은 안쪽 결과도 같다.
    """
    selected = list(selected)
    unknown = set(selected) - {service["service_id"] for service in candidates["services"]}
    if unknown:
        raise ValueError(f"후보에 없는 서비스를 골랐다: {sorted(unknown)}")
    given = {name: [] if result is None else [result] if isinstance(result, Mapping) else list(result) for name, result in modules.items()}
    across = [result for result in (relations, validation) if result is not None]      # 서비스마다가 아니라 전체를 보는 모듈
    results = [*(result for group in given.values() for result in group), *across]
    _check_before_merge(given, {"relations": relations, "validation": validation}, {"candidates": candidates},
                        {"analysis_id": analysis_id, "revision": revision})
    errors = [*candidates["errors"], *(error for group in given.values() for result in group for error in result["errors"])]
    services = [_service(service, given, errors) if service["service_id"] in selected else {**_blank(service), "run_status": None}
                for service in candidates["services"]]
    rest = [error for error in errors if error["target_type"] != "service" or error["target_id"] not in selected]
    rest += [error for result in across for error in result["errors"]]    # 관계·검증의 오류는 서비스의 상태를 바꾸지 않는다
    states = [service["run_status"] for service in services if service["service_id"] in selected]
    if candidates["run_status"] == "failure" or states and set(states) == {"failure"}:
        run_status = "failure"
    else:
        states += [result["run_status"] for result in across]
        run_status = "success" if not rest and {candidates["run_status"], *states} == {"success"} else "partial_failure"
    result = checked({
        "schema_version": SCHEMA_VERSION, "analysis_id": analysis_id, "revision": revision, "run_status": run_status, "errors": rest,
        "sources": list(sources), "coverage": candidates["coverage"], "selected_service_ids": selected,
        "evidence": merge_evidence(candidates["evidence"], *(result["evidence"] for result in results)),
        "services": services, "relations": list(relations["relations"]) if relations else [],
        "validation": list(validation["validation"]) if validation else [], "questions": list(questions), "answers": list(answers),
        "notices": [],
    }, check_analysis)
    for service in services:                                              # 모듈의 결과가 형식에 맞는 것을 본 뒤에 그 값으로 채운다
        if service["service_id"] in selected:
            service["design_datastore"] = _design_datastore(service)
            settle_static_port(service)
            result["notices"] += _first_notices(service)
    return checked(result, check_analysis)


def _check_before_merge(given: Mapping[str, list[Item]], across: Mapping[str, Item | None], others: Mapping[str, Item],
                        same: Mapping[str, Any]) -> None:
    """합치면 안 보이게 되는 것을 합치기 전에 본다.

    서비스마다의 상태는 하나로 합쳐지고, 관계·검증의 오류는 다른 오류와 섞이고, 분석 번호는 남지 않는다.
    """
    check = _Check([])
    named = [*others.items(), *((module, result) for module, results in given.items() for result in results),
             *((name, result) for name, result in across.items() if result is not None)]
    for name, result in named:
        for key, value in same.items():
            check.need(result.get(key, value) == value, f"{name}.{key}", "다른 분석의 결과다")
    for module, results in given.items():
        for result in results:
            for part in result.get("services", [result]):
                check.one_of(part["run_status"], RUN_STATUSES, f"{module}.run_status")
                for key, value in same.items():
                    check.need(part is result or part.get(key, value) == value, f"{module}.services.{key}", "다른 분석의 결과다")
    for name, result in across.items():
        if result is not None:
            check.run(result["run_status"], result["errors"], f"{name}.")
    if check.problems:
        raise ValueError(f"결과의 모양이 형식과 다르다: {check.problems[:5]}")


def settle_static_port(service: Item) -> None:
    port, command, role = service["fields"].get("port"), service["fields"].get("start_command"), service["role"]
    if command and (command["status"], command["reason"]) != ("unknown", "no_run_command"):
        return
    if port and (role["status"], role["value"]) == ("confirmed", "static_site") and (port["status"], port["reason"]) == ("unknown", "no_start_command"):
        service["fields"]["port"] = field("not_applicable", refs=port["evidence_refs"])


_COUNTED = ("confirmed", "candidate", "conflict")                        # 종류를 모르는 DB는 설계 대상으로 세지 않는다 (D-133 보탬)


def design_databases(service: Item) -> list[Item]:
    return [store for store in service["datastores"] if store["engine"]["status"] in _COUNTED
            and not set(values_of(store["engine"])) <= set(SIDE_ENGINES) and not _only_for_development(store)]


def _only_for_development(store: Item) -> bool:
    return bool(store["environments"]) and "production" not in store["environments"]


def _design_datastore(service: Item) -> Item:
    needed, found = service["needs"]["db"], design_databases(service)
    if needed["value"] == "none":
        return field("not_applicable", refs=needed["evidence_refs"])
    if len(found) > 1:
        return field("unknown", reason="multiple_datastores")
    if found and found[0]["engine"]["status"] == "confirmed":
        return field("confirmed", found[0]["datastore_id"], found[0]["engine"]["evidence_refs"])
    return field("unknown", reason=needed["reason"] or "not_found")


def notice(code: str, store: Item) -> Item:
    return {"code": code, "target_id": store["datastore_id"], "evidence_refs": refs_of(store["engine"])}


def can_be_created(store: Item) -> bool:
    return bool(set(values_of(store["engine"])) & set(CREATED_ENGINES))


def _first_notices(service: Item) -> list[Item]:
    """답을 받기 전부터 보일 안내."""
    notices = []
    for store in service["datastores"]:
        names = set(values_of(store["engine"]))
        if not names or _only_for_development(store):
            continue
        if names <= set(EMBEDDED_ENGINES):
            if design_databases(service):
                notices.append(notice("embedded_database_also_used", store))
        elif not can_be_created(store):
            notices.append(notice("datastore_provisioning_unsupported", store))
    return notices


def _blank(service: Item) -> Item:
    return {**service, "errors": [], "fields": {}, "needs": {"db": field("unknown", reason="not_analyzed")}, "datastores": [],
            "design_datastore": field("unknown", reason="not_analyzed"), "app_server": field("unknown", reason="not_asked"), "support": dict.fromkeys(SUPPORT_STAGES, "unknown")}


def _service(service: Item, given: Mapping[str, list[Item]], errors: list[Item]) -> Item:
    number, whole = service["service_id"], _blank(service)
    own = [error for error in errors if error["target_type"] == "service" and error["target_id"] == number]
    states = []
    filled: set[str] = set()                                              # 모듈이 이미 적은 칸
    for module, results in given.items():
        parts = [part for result in results for part in result.get("services", [result]) if part["service_id"] == number]
        if not parts:
            states.append("failure")
            if not any(error["module"] == module for error in own):
                own.append({"code": "no_result", "target_type": "service", "target_id": number, "module": module, "path": None, "retryable": True})
        for part in parts:
            states.append(part["run_status"])
            own_parts = {name: part[name] for name in _FROM_MODULE if name in part}
            if twice := (whole["fields"].keys() & part["fields"].keys()) | (filled & own_parts.keys()):
                raise ValueError(f"두 모듈이 같은 필드를 적었다: {number} {sorted(twice)}")
            whole["fields"].update(part["fields"])
            whole.update(own_parts)
            filled |= own_parts.keys()
        if any(part["run_status"] != "success" for part in parts) and not any(error["module"] == module for error in own):      # 소스 오류만 준 실패
            own.append({"code": "analysis_failed", "target_type": "service", "target_id": number, "module": module, "path": None, "retryable": True})
    run_status = states[0] if len(set(states)) == 1 else "partial_failure"
    if run_status == "success" and own:
        run_status = "partial_failure"
    return {**whole, "run_status": run_status, "errors": own}


# --- 검사 ---

def checked(result: Item, check: Callable[[Any], list[str]]) -> Item:
    if problems := check(result):
        raise ValueError(f"결과의 모양이 형식과 다르다: {problems[:5]}")
    return result


class _Check:
    """어긋난 곳을 모은다. 값에는 저장소의 글이 섞일 수 있어 자리만 적는다."""

    def __init__(self, evidence: Any) -> None:
        self.problems: list[str] = []
        self.known: set[str] = set()
        for index, item in enumerate(self.items(evidence, "evidence")):
            self._evidence(item, f"evidence[{index}]")

    def need(self, ok: bool, where: str, what: str) -> bool:
        if not ok:
            self.problems.append(f"{where}: {what}")
        return ok

    def keys(self, item: Any, wanted: set[str], where: str) -> bool:
        if not self.need(isinstance(item, dict), where, "객체가 아니다"):
            return False
        missing, extra = sorted(wanted - item.keys()), len(item.keys() - wanted)
        self.need(not extra, where, f"정하지 않은 칸이 {extra}개 있다")
        return self.need(not missing, where, f"빠진 칸 {missing}")

    def items(self, value: Any, where: str) -> list[Any]:
        return value if self.need(isinstance(value, list), where, "목록이 아니다") else []

    def one_of(self, value: Any, allowed: Collection[str], where: str) -> bool:
        return self.need(isinstance(value, str) and value in allowed, where, "정해진 값이 아니다")

    def text(self, value: Any, where: str) -> bool:
        return self.need(isinstance(value, str) and bool(value), where, "빈 값이거나 글이 아니다")

    def path(self, value: Any, where: str) -> None:
        ok = isinstance(value, str) and bool(value) and "\\" not in value and str(PurePosixPath(value)) == value
        self.need(ok and value[0] not in "/~" and value[1:2] != ":" and ".." not in value.split("/"), where, "저장소 루트 기준 경로가 아니다")

    def refs(self, value: Any, where: str) -> None:
        for index, ref in enumerate(self.items(value, where)):
            self.need(isinstance(ref, str) and ref in self.known, f"{where}[{index}]", "`evidence`에 없는 근거다")

    def refs_inside(self, value: Any, where: str) -> None:
        """안쪽 모양을 모르는 것에서 근거를 가리키는 곳만 찾아 본다."""
        if isinstance(value, dict):
            for name, item in value.items():
                (self.refs if name == "evidence_refs" else self.refs_inside)(item, f"{where}.{name}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                self.refs_inside(item, f"{where}[{index}]")

    def _evidence(self, item: Any, where: str) -> None:
        if isinstance(item, dict) and item.get("type") == "user_answer":
            if self.keys(item, {"evidence_id", "type", "key"}, where):
                self.text(item["key"], f"{where}.key")
        elif self.keys(item, _EVIDENCE_KEYS, where):
            self.text(item["source_id"], f"{where}.source_id")
            self.path(item["path"], f"{where}.path")
            self.text(item["type"], f"{where}.type")
            start, end = item["line_start"], item["line_end"]
            self.need(type(start) is int and type(end) is int and 1 <= start <= end, where, "줄 번호가 어긋난다")
            self.need(item["key"] is None or isinstance(item["key"], str), f"{where}.key", "글이나 `null`이 아니다")
        number = item.get("evidence_id") if isinstance(item, dict) else None
        if self.text(number, f"{where}.evidence_id") and self.need(number not in self.known, f"{where}.evidence_id", "같은 번호가 두 번 있다"):
            self.known.add(number)

    def field(self, item: Any, where: str) -> bool:
        if not self.keys(item, _FIELD_KEYS, where) or not self.one_of(item["status"], STATUSES, f"{where}.status"):
            return False
        status, options = item["status"], self.items(item["candidates"], f"{where}.candidates")
        self.refs(item["evidence_refs"], f"{where}.evidence_refs")
        for index, option in enumerate(options):
            if self.keys(option, {"value", "evidence_refs"}, f"{where}.candidates[{index}]"):
                self.need(option["value"] is not None, f"{where}.candidates[{index}].value", "후보에 값이 없다")
                self.refs(option["evidence_refs"], f"{where}.candidates[{index}].evidence_refs")
        if status == "confirmed":
            self.need(item["value"] is not None, f"{where}.value", "확정인데 값이 없다")
            self.need(bool(item["evidence_refs"]), f"{where}.evidence_refs", "확정인데 근거가 없다")
        else:
            self.need(item["value"] is None, f"{where}.value", "확정이 아닌데 값이 있다")
            self.need(len(options) >= {"candidate": 1, "conflict": 2}.get(status, 0), f"{where}.candidates", "후보가 모자란다")
            self.need(bool(item["reason"]) or status == "not_applicable", f"{where}.reason", "이유가 없다")
        return True

    def values(self, item: Any, where: str) -> list[tuple[Any, str]]:
        """필드의 값과 후보의 값. 모양이 어긋났으면 비어 있다."""
        if not self.field(item, where):
            return []
        options = [(option["value"], f"{where}.candidates[{index}].value") for index, option in enumerate(item["candidates"])
                   if isinstance(option, dict) and option.get("value") is not None] if isinstance(item["candidates"], list) else []
        return options if item["value"] is None else [(item["value"], f"{where}.value"), *options]

    def fields(self, value: Any, where: str) -> None:
        if self.need(isinstance(value, dict), where, "객체가 아니다"):
            for name, item in value.items():
                self.field(item, f"{where}.{name}")

    def run(self, status: Any, errors: Any, where: str, *, elsewhere: bool = False) -> None:
        """실행 상태와 오류. `elsewhere`는 오류를 서비스에 나눠 적었는지다."""
        listed = self.items(errors, f"{where}errors")
        for index, error in enumerate(listed):
            if self.keys(error, _ERROR_KEYS, f"{where}errors[{index}]"):
                self.one_of(error["target_type"], ("source", "service"), f"{where}errors[{index}].target_type")
                for name in ("code", "target_id", "module"):
                    self.text(error[name], f"{where}errors[{index}].{name}")
                self.need(isinstance(error["retryable"], bool), f"{where}errors[{index}].retryable", "참·거짓이 아니다")
                if error["path"] is not None:
                    self.path(error["path"], f"{where}errors[{index}].path")
        if self.one_of(status, RUN_STATUSES, f"{where}run_status"):
            self.need((status == "success") != bool(listed or elsewhere), f"{where}run_status", "실행 상태와 오류가 맞지 않는다")

    def coverage(self, value: Any) -> None:
        if self.keys(value, {"truncated", "skipped"}, "coverage"):
            self.need(isinstance(value["truncated"], bool), "coverage.truncated", "참·거짓이 아니다")
            self.reasons(value["skipped"], "coverage.skipped")

    def reasons(self, value: Any, where: str) -> None:
        for index, item in enumerate(self.items(value, where)):
            if self.keys(item, {"source_id", "path", "reason"}, f"{where}[{index}]"):
                self.text(item["source_id"], f"{where}[{index}].source_id")
                self.path(item["path"], f"{where}[{index}].path")
                self.text(item["reason"], f"{where}[{index}].reason")

    def service(self, item: Any, where: str) -> None:
        """후보 단계의 칸."""
        if not self.need(isinstance(item, dict) and item.keys() >= _SERVICE_KEYS, where, "서비스 후보의 칸이 빠졌다"):
            return
        for name in ("service_id", "source_id", "name"):
            self.text(item[name], f"{where}.{name}")
        self.path(item["service_path"], f"{where}.service_path")
        for value, place in self.values(item["target"], f"{where}.target"):
            if self.keys(value, {"kind", "name"}, place):
                self.one_of(value["kind"], TARGET_KINDS, f"{place}.kind")
                self.text(value["name"], f"{place}.name")
        self.field(item["role"], f"{where}.role")
        for index, shared in enumerate(self.items(item["shared_paths"], f"{where}.shared_paths")):
            if self.keys(shared, {"path", "evidence_refs"}, f"{where}.shared_paths[{index}]"):
                self.path(shared["path"], f"{where}.shared_paths[{index}].path")
                self.refs(shared["evidence_refs"], f"{where}.shared_paths[{index}].evidence_refs")
        self.refs(item["alias_refs"], f"{where}.alias_refs")

    def dependency(self, item: Item, where: str) -> None:
        self.fields(item["fields"], f"{where}fields")
        if self.keys(item["needs"], {"db"}, f"{where}needs"):
            for value, place in self.values(item["needs"]["db"], f"{where}needs.db"):
                self.one_of(value, ("required", "none"), place)
        numbers = []
        for index, store in enumerate(self.items(item["datastores"], f"{where}datastores")):
            place = f"{where}datastores[{index}]"
            if not self.keys(store, {"datastore_id", "engine", "roles", "environments", "provisioning_intent"}, place):
                continue
            numbers.append(store["datastore_id"])
            self.need(str(store["datastore_id"]).startswith(f"{item['service_id']}/db-"), f"{place}.datastore_id", "서비스 번호로 시작하지 않는다")
            for value, spot in self.values(store["engine"], f"{place}.engine"):
                self.text(value, spot)
            for value, spot in self.values(store["roles"], f"{place}.roles"):
                self.need(isinstance(value, list) and bool(value) and all(role in DB_ROLES for role in value), spot, "정해진 값이 아니다")
            for environment in self.items(store["environments"], f"{place}.environments"):
                self.one_of(environment, ENVIRONMENTS, f"{place}.environments")
            self.one_of(store["provisioning_intent"], PROVISIONING, f"{place}.provisioning_intent")
        self.need(len(set(map(str, numbers))) == len(numbers), f"{where}datastores", "같은 번호가 두 번 있다")


def check_candidates(result: Any) -> list[str]:
    check = _Check(result.get("evidence") if isinstance(result, dict) else None)
    if not check.keys(result, _CANDIDATES_KEYS, "result"):
        return check.problems
    check.run(result["run_status"], result["errors"], "")
    check.coverage(result["coverage"])
    check.reasons(result["excluded"], "excluded")
    services = check.items(result["services"], "services")
    before = len(check.problems)
    for index, service in enumerate(services):
        check.service(service, f"services[{index}]")
        if isinstance(service, dict):
            check.keys(service, _SERVICE_KEYS, f"services[{index}]")
    check.need(result["run_status"] != "failure" or not services, "services", "전체 실패인데 후보가 있다")
    if len(check.problems) == before:
        numbers = [service["service_id"] for service in services]
        check.need(len(set(numbers)) == len(numbers), "services", "같은 번호가 두 번 있다")
        check.need(len(set(map(_order, services))) == len(services), "services", "같은 후보가 두 번 있다")
    return check.problems


def check_dependency(result: Any) -> list[str]:
    check = _Check(result.get("evidence") if isinstance(result, dict) else None)
    if check.keys(result, _DEPENDENCY_KEYS, "result"):
        check.one_of(result["schema_version"], (SCHEMA_VERSION,), "schema_version")
        check.text(result["analysis_id"], "analysis_id")
        check.need(type(result["revision"]) is int and result["revision"] >= 1, "revision", "1 이상의 정수가 아니다")
        check.text(result["service_id"], "service_id")
        check.run(result["run_status"], result["errors"], "")
        check.dependency(result, "")
        check.one_of(result["datastore_scan"], ("complete", "incomplete"), "datastore_scan")
    return check.problems


def check_analysis(result: Any) -> list[str]:
    check = _Check(result.get("evidence") if isinstance(result, dict) else None)
    if not check.keys(result, _ANALYSIS_KEYS, "result"):
        return check.problems
    check.text(result["analysis_id"], "analysis_id")
    check.need(result["schema_version"] == SCHEMA_VERSION, "schema_version", "정해진 값이 아니다")
    check.need(type(result["revision"]) is int and result["revision"] >= 1, "revision", "1 이상의 정수가 아니다")
    check.coverage(result["coverage"])
    selected = check.items(result["selected_service_ids"], "selected_service_ids")
    numbers, stores, failed, states = [], [], False, []
    for index, service in enumerate(check.items(result["services"], "services")):
        where = f"services[{index}]"
        check.service(service, where)
        if not isinstance(service, dict) or not check.keys(
                service, _SERVICE_KEYS | {"run_status", "errors", "fields", "needs", "datastores", "design_datastore", "app_server", "support"}, where):
            continue
        numbers.append(service["service_id"])
        own = [store.get("datastore_id") for store in service["datastores"] if isinstance(store, dict)] if isinstance(service["datastores"], list) else []
        for value, place in check.values(service["design_datastore"], f"{where}.design_datastore"):
            check.need(value in own, place, "이 서비스의 DB가 아니다")
        for value, place in check.values(service["app_server"], f"{where}.app_server"):
            check.one_of(value, APP_SERVERS, place)
        stores += own
        if service["service_id"] in selected:
            check.run(service["run_status"], service["errors"], f"{where}.")
            failed = failed or service["run_status"] != "success"
            states.append(service["run_status"])
        else:
            check.need(service["run_status"] is None, f"{where}.run_status", "고르지 않은 서비스인데 실행 상태가 있다")
        check.dependency(service, f"{where}.")
        if check.keys(service["support"], set(SUPPORT_STAGES), f"{where}.support"):
            for stage in SUPPORT_STAGES:
                check.one_of(service["support"][stage], SUPPORT, f"{where}.support.{stage}")
    check.run(result["run_status"], result["errors"], "", elsewhere=failed)
    if states:
        check.need((result["run_status"] == "failure") == all(state == "failure" for state in states), "run_status", "서비스의 실행 상태와 맞지 않는다")
    check.need(len(set(map(str, numbers))) == len(numbers), "services", "같은 번호가 두 번 있다")
    check.need(all(number in numbers for number in selected), "selected_service_ids", "`services`에 없는 서비스다")
    for index, item in enumerate(check.items(result["notices"], "notices")):
        if check.keys(item, {"code", "target_id", "evidence_refs"}, f"notices[{index}]"):
            check.one_of(item["code"], NOTICES, f"notices[{index}].code")
            check.need(item["target_id"] in stores, f"notices[{index}].target_id", "`datastores`에 없는 DB다")
            check.refs(item["evidence_refs"], f"notices[{index}].evidence_refs")
    for name in ("sources", "relations", "validation", "questions", "answers"):
        check.items(result[name], name)
    for name in ("relations", "validation"):
        check.refs_inside(result[name], name)
    return check.problems
