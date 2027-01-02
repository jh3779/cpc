"""#417 1차 고도화: 최종 분석 결과를 설계로 넘기는 모양을 만든다(C-08). 팀 합의 전 초안이다. 설계를 부르거나 만들지 않는다.

to_design(result, *, server_only=False) -> {"analysis_id", "revision", "profile", "analysis", "held", "notices"}

약속:
- 고른 서비스가 하나면 지금 설계가 받는 `ProjectProfile` 모양(`profile`)으로 바꾼다. 여럿이면 `profile`은 `None`이고 `analysis`를 그대로 쓴다.
  지금 설계는 서비스를 하나만 받는다. 여러 서비스를 받는 쪽은 아직 없다.
- 확정한 값만 옮기고 나머지는 `unknown`으로 둔다. 후보와 근거는 `analysis`에 그대로 있다.
  - 종류(`kind`)는 `web_app`, `static_site`, `function`만 옮긴다. 앱(`app`)인데 서버 코드가 아직 없거나 다른 곳에 있다고 답했으면
    「앱용 빈 서버」다. `kind`는 `web_app`, `entry`는 `unknown`으로 넘긴다(D-133 3-2절). 결과의 `role`은 `app` 그대로다.
    앱에서 찾은 실행 환경, 프레임워크, 포트도 만들 서버의 것이 아니므로 `unknown`으로 넘긴다. 찾은 값은 `analysis`에 그대로 있다.
  - 진입 파일은 저장소 루트 기준 경로다. `app.main:app` 같은 모듈 이름은 파일로 추측하지 않는다.
  - 포트는 실제로 적용되는 값(`effective`)만 옮긴다. 환경변수의 기본값은 옮기지 않는다. 숫자 하나로만 적힌 포트(PoC의 모양)는 어느 쪽인지 알 수 없어 옮기지 않는다.
  - DB는 설계에 쓸 DB(`design_datastore`)만 옮긴다. SQL이면 `sql`, mongodb면 `nosql`, 사용자가 필요 없다고 답했으면 `none`, 정하지 못했으면 `unknown`이다.
    지금 설계가 만들지 못하는 DB면 `db_engine`은 `unknown`이라 설계에 DB가 들어가지 않는다.
- `held`는 설계를 보류할 서비스와 이유다. 필수 질문에 답이 없거나(`question_unanswered`) 「모르겠음」이거나(`answered_unknown`),
  종류를 모르거나(`kind_unresolved`), 분석이 실패했으면(`analysis_failed`) 보류한다. 검증기가 꼭 풀어야 한다고 했는데(`required`) 물을 수 없는
  문제가 있어도 보류한다(`problem_unresolved`). 하나뿐인 서비스를 보류하면 `profile`도 `None`이다. 서비스 사이 관계의 문제는 여러 서비스를 받는 쪽이 본다.
- CPC가 설계할 것이 없는 서비스도 이유를 `held`에 적는다. `worker`(`worker_not_supported`), 서버가 필요 없는 앱(`no_server_needed`),
  서버 코드가 하위 폴더에 있어 그 폴더를 다시 분석해야 하는 앱(`server_in_subfolder`)이다. 이런 서비스는 빼고 나머지로 설계를 이어 간다.
- DB 질문은 두 가지가 다르다. 「모르겠음」이면 보류하지 않고 DB만 뺀다. 답이 없으면 보류 이유를 남기되, 남은 이유가 그것뿐이면 DB를 비운 `profile`도 함께 준다.
  DB를 묻지 않는 실제 배포 모드(`aws-start`)에서 받는 쪽이 그 이유만 건너뛸 수 있게 하기 위해서다.
- 서버만 만드는 실행 방식(`aws-start`)이면 `server_only=True`로 부른다. DB는 `unknown`으로 넘기고 DB 질문 때문에 보류하지 않는다(D-133).
  찾은 DB는 `analysis`에 그대로 있다. 사용자에게 DB를 만들지 않는다고 알리는 것은 화면이 한다.
- `notices`는 결과의 안내(`analysis_result`) 그대로다. 설계를 승인하기 전에 사용자에게 보인다.
- `profile`의 근거에는 코드의 글을 넣지 않고 줄 번호만 적는다. 사용자의 답이면 출처를 `user`로 적는다(D-133).
  코드에서 확정한 DB라도 「어느 DB를 쓰나요?」의 답으로 골랐으면 그 답을 함께 적는다.
  모델이 찾은 값인지는 지금 결과에서 알 수 없어 `rule`로 적힌다. 모델의 답을 이 형식에 넣을 때 함께 고쳐야 한다.
"""
from __future__ import annotations

from typing import Any

from .analysis_questions import DB_FIELDS, UNKNOWN as _UNKNOWN, open_engine
from .analysis_result import CREATED_ENGINES, Item
from .provision_plan import slug

_KINDS = ("web_app", "static_site", "function")
_RUNTIMES = {"python": "python", "javascript": "node", "typescript": "node", "java": "java", "kotlin": "java"}
_FRAMEWORKS = ("flask", "django", "fastapi", "express", "spring")
_OTHER_SQL = ("oracle", "sqlserver")                                      # SQL이지만 CPC가 만들지 못하는 DB


def to_design(result: Item, *, server_only: bool = False) -> Item:
    selected = [service for service in result["services"] if service["service_id"] in result["selected_service_ids"]]
    held = [reason for service in selected for reason in _held(service, result)
            if not (server_only and _about_db(reason, result))]
    left_out = [service["service_id"] for service in selected if _nothing_to_design(service)]
    targets = [service for service in selected if service["service_id"] not in left_out]
    only_db = all(_about_db(reason, result) for reason in held if reason["service_id"] not in left_out)
    return {"analysis_id": result["analysis_id"], "revision": result["revision"],
            "profile": _profile(targets[0], result, server_only) if len(targets) == 1 and only_db else None,
            "analysis": result, "held": held, "notices": result["notices"]}


def _db_questions(result: Item) -> list[str]:
    return [question["question_id"] for question in result["questions"] if question["field"] in DB_FIELDS]


def _about_db(reason: Item, result: Item) -> bool:
    return reason["reason"] == "db_engine_unresolved" or reason["question_id"] in _db_questions(result)


def _nothing_to_design(service: Item) -> str | None:
    role = _sure(service["role"])
    if role == "worker":
        return "worker_not_supported"
    return {"none": "no_server_needed", "subfolder": "server_in_subfolder"}.get(_sure(service["app_server"])) if role == "app" else None


def _held(service: Item, result: Item) -> list[Item]:
    number = service["service_id"]
    if reason := _nothing_to_design(service) or ("analysis_failed" if service["run_status"] == "failure" else None):
        return [{"service_id": number, "reason": reason, "question_id": None}]
    answers = {answer["question_id"]: answer["value"] for answer in result["answers"]}
    held = []
    for question in result["questions"]:
        if question["question_id"] in answers and question["question_id"] in _db_questions(result):
            continue
        if question["required"] and question["target_id"].split("/")[0] == number and answers.get(question["question_id"], _UNKNOWN) == _UNKNOWN:
            reason = "answered_unknown" if question["question_id"] in answers else "question_unanswered"
            held.append({"service_id": number, "reason": reason, "question_id": question["question_id"]})
    if _kind(service) == "web_app" and open_engine(service) is not None:  # 만들 수 있는 후보가 있는 충돌은 종류가 정해져야 한다
        engine = next((question["question_id"] for question in result["questions"]
                       if question["target_id"] == number and question["field"] == "needs.db"), None)
        if engine not in answers and (engine is None or not any(reason["question_id"] == engine for reason in held)):   # 「모르겠음」이면 DB만 뺀다
            held.append({"service_id": number, "reason": "db_engine_unresolved", "question_id": engine})
    asked = {(question["target_id"], question["field"]) for question in result["questions"]}
    if any(issue["required"] and issue["target_id"].split("/")[0] == number and issue["field"] not in ("role", "app_server", *DB_FIELDS)
           and (issue["target_id"], issue["field"]) not in asked for issue in result["validation"]):
        held.append({"service_id": number, "reason": "problem_unresolved", "question_id": None})
    if _kind(service) == _UNKNOWN:
        held.append({"service_id": number, "reason": "kind_unresolved", "question_id": None})
    return held


def _sure(item: Item | None) -> Any:
    return item["value"] if item is not None and item["status"] == "confirmed" else None


def _kind(service: Item) -> str:
    role = _sure(service["role"])
    if role == "app":
        return "web_app" if _sure(service["app_server"]) == "elsewhere" else _UNKNOWN
    return role if role in _KINDS else _UNKNOWN


def _found(service: Item, name: str) -> Any:
    """만들 서버의 것으로 확정한 값. 앱에서 찾은 값은 앱의 것이라 옮기지 않는다."""
    return None if _sure(service["role"]) == "app" else _sure(service["fields"].get(name))


def _entry(service: Item) -> str:
    entry = _found(service, "entry")
    if entry is None or ":" in entry:
        return _UNKNOWN
    return entry if service["service_path"] == "." else f"{service['service_path']}/{entry}"


def _port(service: Item) -> int | str:
    port = _found(service, "port")
    effective = port.get("effective") if isinstance(port, dict) else None
    return _UNKNOWN if effective is None else effective


def _db(service: Item) -> tuple[str, str, list[Item]]:
    """(`needs.db`, `needs.db_engine`, 엔진을 정한 칸)."""
    chosen = service["design_datastore"]
    if chosen["status"] == "not_applicable":
        return "none", _UNKNOWN, []
    engine = next((store["engine"] for store in service["datastores"] if store["datastore_id"] == _sure(chosen)), None)
    name = _sure(engine)
    if name in CREATED_ENGINES:
        return "sql", name, [engine]
    return "sql" if name in _OTHER_SQL else "nosql" if name == "mongodb" else _UNKNOWN, _UNKNOWN, []


def _profile(service: Item, result: Item, server_only: bool) -> Item:
    fields = service["fields"]
    language, framework = _found(service, "language"), _found(service, "framework")
    db, engine, chosen = (_UNKNOWN, _UNKNOWN, []) if server_only else _db(service)
    profile = {
        "project": slug(service["name"]), "kind": _kind(service), "runtime": _RUNTIMES.get(language, _UNKNOWN),
        "framework": framework if framework in _FRAMEWORKS else _UNKNOWN, "entry": _entry(service), "port": _port(service),
        "needs": {"db": db, "db_engine": engine, "storage": _UNKNOWN},
    }
    came_from = [("kind", profile["kind"], service["role"]), *([("kind", profile["kind"], service["app_server"])] if _sure(service["role"]) == "app" else []),
                 ("runtime", profile["runtime"], fields.get("language")),
                 ("framework", profile["framework"], fields.get("framework")), ("entry", profile["entry"], fields.get("entry")),
                 ("port", profile["port"], fields.get("port")), ("needs.db", db, service["design_datastore"], service["needs"]["db"]),
                 ("needs.db_engine", engine, service["design_datastore"], *chosen)]
    return {**profile, "evidence": [proof for name, value, *items in came_from if value != _UNKNOWN for proof in _proofs(name, items, result)]}


def _proofs(name: str, items: list[Item], result: Item) -> list[Item]:
    known = {proof["evidence_id"]: proof for proof in result["evidence"]}
    proofs = []
    for proof in (known[ref] for ref in dict.fromkeys(ref for item in items for ref in item["evidence_refs"])):
        if proof["type"] == "user_answer":
            proofs.append({"field": name, "path": "(사용자 답)", "value": _chosen(proof["key"], result), "source": "user"})
        else:
            proofs.append({"field": name, "path": proof["path"], "value": f"{proof['line_start']}번째 줄", "source": "rule"})
    return proofs


def _chosen(question_id: str, result: Item) -> str:
    """사용자가 고른 선택지의 이름."""
    value = next(answer["value"] for answer in result["answers"] if answer["question_id"] == question_id)
    options = next(question["options"] for question in result["questions"] if question["question_id"] == question_id)
    return next(option["label"] for option in options if option["value"] == value)
