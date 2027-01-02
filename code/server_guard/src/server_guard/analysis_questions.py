"""#417 1차 고도화: 확인 질문을 만들고, 사용자의 답을 넣어 결과를 다시 계산한다(C-07). 팀 합의 전 초안이다.

make_questions(result) -> 질문 목록
apply_answers(original, answers, *, revision, validate) -> 답을 반영한 새 결과. `validate(result)`는 검증기이고 모듈의 결과(`run_status`, `errors`, `evidence`, `validation`)를 돌려준다

약속(D-133과 그 보탬, `docs/02_technical-design/분석-모르면-묻기-설계-20261220.md`):
- 무엇이 문제인지와 고를 수 있는 답(값과 이름의 쌍)은 검증기가 정한다(`validation`). 여기서는 그 가운데 물어도 되는 것만 질문으로 바꾼다.
  웹 서비스일 때만 DB를 묻는 조건도 검증기가 본다.
- 묻는 것은 세 가지다. 앞의 답에 따라 다음 질문이 생기므로, 답을 넣을 때마다 검증기를 다시 불러 새 질문을 찾는다.
  - 종류(`role`). 확정되지 않았을 때 묻는다. 1차에서 설계하지 않는 `worker`는 선택지에 없다.
  - 앱의 서버(`app_server`). 종류가 앱(`app`)으로 정해졌을 때 묻는다. 코드만 보고 앱으로 확정했을 때도 묻는다. 답은 따로 적고 종류는 `app` 그대로 둔다.
  - DB. 설계 대상 DB(`design_databases`)를 세어 서비스마다 아래 둘 가운데 하나만 묻는다.
    - 없거나, 하나뿐인데 확정되지 않았으면 「DB가 필요한지」(`needs.db`)를 묻는다. 하나뿐인 후보가 CPC가 만들지 못하는 DB면 어느 답이든 설계가 같아 묻지 않는다.
    - 둘 이상이면 「어느 DB로 설계할지」(`design_datastore`)를 묻는다. 답은 그 DB들의 번호다. 확정된 DB가 하나도 없을 때만 「필요 없음」을 더한다.
- 검증기가 여기에 없는 값을 선택지로 주면 뺀다. 「모르겠음」은 늘 넣는다.
- 이미 정해진 칸은 묻지 않고, 답으로 덮어쓰지도 않는다. 같은 칸의 질문은 하나로 합친다.
- 질문 번호는 묻는 대상과 칸으로 만든다(`svc-01:needs.db`). 순서로 붙이면 다시 계산했을 때 앞의 답이 다른 질문에 붙을 수 있다.
- 답은 매번 처음 결과(`original`)에 처음부터 다시 넣는다. 답을 빼고 다시 부르면 처음 값으로 돌아간다. LLM은 부르지 않는다.
- 검증기가 실패하면(`failure`) 답을 반영하지 않고 `validation_failed`를 낸다. 일부만 실패하면(`partial_failure`) 돌려준 문제와 근거를 쓰고 오류를 결과에 적는다.
  처음 결과에 있던 오류는 남긴다. 검증기가 새로 찾은 근거는 `evidence`에 합친다.
- 결과의 번호(`revision`)와 답마다의 번호는 저장하는 쪽이 정한다. 받은 대로 적는다.
- 물은 질문의 답만 받는다. 종류를 바꿔 DB를 더 묻지 않게 됐는데 DB 답이 남아 있으면 `unknown_question`이다. 화면이 그 답을 지우고 다시 보낸다. 모르는 질문, 선택지에 없는 값, 처음 결과에 이미 정해진 칸이면 `AnswerRejected`를 내고 아무것도 바꾸지 않는다.
- 출처(`source`)는 여기서 적는다. 보낸 쪽이 적은 출처는 쓰지 않는다. 답을 근거로 삼은 칸은 `user_answer` 근거를 가리킨다.
- **어느 답이든 찾은 DB는 `datastores`에 남긴다.** 설계에 쓸 DB만 `design_datastore`에 적고, 넣지 않은 DB는 안내(`datastore_not_selected`)한다.
- 「모르겠음」이면 칸을 그대로 두고 답만 남기고, 다시 묻지 않는다. DB 질문이면 설계를 막지 않고, 종류와 앱의 서버면 설계를 보류한다.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .analysis_result import (APP_SERVERS, CREATED_ENGINES, Item, can_be_created, check_analysis, checked, design_databases, field, merge_evidence, notice,
                              only_for_development, refs_of, settle_static_port, user_evidence, values_of)

UNKNOWN = "unknown"                                                       # 「모르겠음」이라는 답
KINDS = ("web_app", "static_site", "function", "app")                     # 사용자가 고를 수 있는 종류
DB_FIELDS = ("needs.db", "design_datastore")                              # 하나에 답하면 같은 서비스의 나머지도 풀린다


class AnswerRejected(ValueError):
    """받을 수 없는 답. `code`는 `unknown_question`, `duplicate_answer`, `invalid_answer`, `already_settled`, `validation_failed` 가운데 하나다."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def make_questions(result: Item) -> list[Item]:
    services = {service["service_id"]: service for service in result["services"] if service["service_id"] in result["selected_service_ids"]}
    asked: dict[tuple[str, str], Item] = {}
    for issue in result["validation"]:
        target, name = issue["target_id"], issue["field"]
        if name not in ASKED or target not in services or not issue["requires_confirmation"]:
            continue
        ask, service = ASKED[name], services[target]
        allowed = () if _settled(service, name) else ask.values(service)
        if not allowed:
            continue
        if (target, name) in asked:
            refs = asked[target, name]["evidence_refs"]
            refs += [ref for ref in issue["evidence_refs"] if ref not in refs]
            continue
        labels = {option["value"]: option["label"] for option in issue["options"]}
        text, text_of = ask.text, ask.text_of
        if name == "needs.db" and _picked_open(service):
            text, text_of = _ENGINE_TEXT
        elif name == "needs.db" and service["needs"]["db"]["status"] == "confirmed":    # 필요한 것은 알고 종류만 묻는다
            text, text_of = _NEEDED_TEXT
        asked[target, name] = {
            "question_id": f"{target}:{name}", "target_id": target, "field": name, "issue_type": issue["issue_type"], "required": True,
            "text": text if len(services) == 1 else text_of.format(service["name"]),
            "options": [*({"value": value, "label": label} for value, label in labels.items() if value in allowed),
                        {"value": UNKNOWN, "label": labels.get(UNKNOWN, "모르겠음")}],
            "evidence_refs": list(issue["evidence_refs"]),
        }
    return list(asked.values())


def apply_answers(original: Item, answers: Iterable[Mapping[str, Any]], *, revision: int, validate: Callable[[Item], Item]) -> Item:
    """`answers`는 지금까지의 답 전체이고, 답마다 받은 때의 번호(`revision`)가 있다. 받은 결과는 바꾸지 않는다."""
    given: dict[str, Item] = {}
    for answer in answers:
        number = answer.get("question_id")
        if not isinstance(number, str):
            raise AnswerRejected("unknown_question")
        if number in given:
            raise AnswerRejected("duplicate_answer")
        if "revision" not in answer:
            raise AnswerRejected("invalid_answer")
        given[number] = {"question_id": number, "value": answer.get("value"), "source": "user", "revision": answer["revision"]}

    result = copy.deepcopy(original)
    result.update(revision=revision, answers=[])
    waiting, errors = list(given), []
    while waiting:
        asked = {question["question_id"]: question for question in result["questions"]}
        now = [number for number in waiting if number in asked]
        if not now:
            raise AnswerRejected("unknown_question")
        for number in now:
            _put(result, asked[number], given[number]["value"])
        waiting = [number for number in waiting if number not in now]
        done = [answer for number, answer in given.items() if number not in waiting]
        result["answers"] = done
        checked_again = validate(result)
        if checked_again["run_status"] == "failure":
            raise AnswerRejected("validation_failed")
        errors = checked_again["errors"]                                  # 마지막에 돌린 검증의 오류만 적는다
        result["evidence"] = merge_evidence(result["evidence"], checked_again["evidence"])
        result["validation"] = _left([asked[answer["question_id"]] for answer in done], done, checked_again["validation"], result["services"])
        result["questions"] += [question for question in make_questions(result) if question["question_id"] not in asked]
    _add_errors(result, errors)
    return checked(result, check_analysis)


def _add_errors(result: Item, errors: Iterable[Item]) -> None:
    """검증의 오류는 서비스를 가리켜도 결과에만 적는다. 서비스의 `run_status`는 서비스마다 돌린 분석의 상태다."""
    for error in errors:
        if error not in result["errors"]:
            result["errors"].append(error)
        if result["run_status"] == "success":
            result["run_status"] = "partial_failure"


def _put(result: Item, question: Item, value: Any) -> None:
    """답 하나를 결과에 넣는다."""
    name = question["field"]
    service = next(service for service in result["services"] if service["service_id"] == question["target_id"])
    if not isinstance(value, str) or value not in [option["value"] for option in question["options"]]:
        raise AnswerRejected("invalid_answer")
    if _settled(service, name) or (name == "needs.db" and value == "none" and service["needs"]["db"]["status"] == "confirmed"):
        raise AnswerRejected("already_settled")
    found = design_databases(service)                                     # 답으로 적는 DB는 코드에서 찾은 것이 아니다
    if value != UNKNOWN:
        proof = user_evidence(question["question_id"])
        result["evidence"] = merge_evidence(result["evidence"], [proof])
        ASKED[name].put(service, value, proof["evidence_id"])
    if name in DB_FIELDS:
        unused = [notice("datastore_not_selected", store) for store in found
                  if store["datastore_id"] != service["design_datastore"]["value"] and can_be_created(store)]      # 만들지 못하는 DB의 안내는 처음 결과에 이미 있다
        result["notices"] += [item for item in unused if item not in result["notices"]]


def _left(questions: Iterable[Item], answers: Iterable[Item], validation: Iterable[Item], services: Iterable[Item]) -> list[Item]:
    """답한 뒤에 남은 문제. 답한 칸의 문제는 빼고, 「모르겠음」이면 다시 묻지 않게 적는다."""
    left = list(validation)
    opened = {service["service_id"] for service in services if _picked_open(service)}   # 고른 DB의 종류를 이어서 묻는다
    for question, answer in zip(questions, answers):
        target, name = question["target_id"], question["field"]
        if answer["value"] != UNKNOWN:
            names = DB_FIELDS if name in DB_FIELDS and target not in opened else (name,)
            left = [issue for issue in left if not _about(issue, target, *names)]
        else:
            quiet = {"required": name not in DB_FIELDS, "requires_confirmation": False, "options": []}
            left = [{**issue, **quiet} if _about(issue, target, name) else issue for issue in left]
    return left


def _about(issue: Item, target: str, *names: str) -> bool:
    return issue["target_id"] == target and issue["field"] in names


def open_engine(service: Item) -> Item | None:
    """종류가 아직 정해지지 않은 설계 DB(후보·충돌). 고른 것이거나 하나뿐인 것이고, 만들 수 있는 후보가 있을 때만."""
    chosen, found = service["design_datastore"], design_databases(service)
    if chosen["status"] == "confirmed":
        store = next(store for store in service["datastores"] if store["datastore_id"] == chosen["value"])
    elif chosen["status"] == "unknown" and len(found) == 1:
        store = found[0]
    else:
        return None
    return store if store["engine"]["status"] != "confirmed" and can_be_created(store) else None


def _picked_open(service: Item) -> bool:
    return service["design_datastore"]["status"] == "confirmed" and open_engine(service) is not None


def _settled(service: Item, name: str) -> bool:
    if name == "needs.db" and open_engine(service) is not None:           # DB가 필요해도 종류가 남았으면 묻는다
        return False
    return ASKED[name].now(service)["status"] in ("confirmed", "not_applicable")


def _kind_values(service: Item) -> tuple[str, ...]:
    return KINDS


def _server_values(service: Item) -> tuple[str, ...]:
    return APP_SERVERS if service["role"]["value"] == "app" else ()


def _need_values(service: Item) -> tuple[str, ...]:
    if open_engine(service) is not None and service["needs"]["db"]["status"] == "confirmed":
        return CREATED_ENGINES
    found = design_databases(service)
    return () if len(found) > 1 or any(not can_be_created(store) for store in found) else ("none", *CREATED_ENGINES)


def _design_values(service: Item) -> tuple[str, ...]:
    found = design_databases(service)
    if len(found) < 2:
        return ()
    sure = any(store["engine"]["status"] == "confirmed" for store in found)
    return tuple(store["datastore_id"] for store in found) + (() if sure else ("none",))


def _answer_kind(service: Item, value: str, ref: str) -> None:
    same = [found for option in service["role"]["candidates"] if option["value"] == value for found in option["evidence_refs"]]
    service["role"] = field("confirmed", value, [ref, *same])             # 다른 종류를 가리키던 근거는 이 종류의 근거가 아니다
    settle_static_port(service)


def _answer_server(service: Item, value: str, ref: str) -> None:
    service["app_server"] = field("confirmed", value, [ref])


def _no_database(service: Item, ref: str) -> None:
    service["needs"]["db"] = field("confirmed", "none", [ref])
    service["design_datastore"] = field("not_applicable", refs=[ref])


def _use(service: Item, store: Item, ref: str) -> None:
    """이 DB로 설계한다."""
    if service["needs"]["db"]["status"] != "confirmed":
        service["needs"]["db"] = field("confirmed", "required", [ref])
    service["design_datastore"] = field("confirmed", store["datastore_id"], [ref])


def _confirm(store: Item, engine: str, ref: str) -> None:
    """후보이던 DB의 종류를 답으로 확정한다. 코드의 근거는 고른 종류의 것만 남긴다."""
    found = store["engine"]
    same = [proof for option in found["candidates"] if option["value"] == engine for proof in option["evidence_refs"]]
    other = {proof for option in found["candidates"] if option["value"] != engine for proof in option["evidence_refs"]} - set(same)
    refs = list(dict.fromkeys([ref, *(proof for proof in found["evidence_refs"] if proof not in other), *same]))   # 다른 DB를 가리키던 근거는 뺀다
    roles = next(iter(values_of(store["roles"])), None) or (["sql"] if engine in CREATED_ENGINES else None)
    store.update(engine=field("confirmed", engine, refs), roles=field("confirmed", roles, refs) if roles else store["roles"])


def _answer_need(service: Item, value: str, ref: str) -> None:
    if value == "none":
        _no_database(service, ref)
        return
    stores = service["datastores"]
    found = design_databases(service)
    unsure = open_engine(service)
    store = (unsure if unsure is not None and unsure["engine"]["status"] == "conflict" else None) \
        or next((store for store in found if value in values_of(store["engine"])), None) \
        or next((store for store in stores if not found and not values_of(store["engine"]) and not only_for_development(store)), None)   # 후보가 없고 종류를 모르던 DB가 있으면 답이 그 종류다
    if store is None:
        last = max((int(store["datastore_id"].rpartition("-")[2]) for store in stores), default=0)
        store = {"datastore_id": f"{service['service_id']}/db-{last + 1:02d}", "engine": field("unknown", reason="not_found"),
                 "roles": field("unknown", reason="not_found"), "environments": [], "provisioning_intent": "undecided"}
        stores.append(store)
    _confirm(store, value, ref)
    _use(service, store, ref)


def _answer_design(service: Item, value: str, ref: str) -> None:
    if value == "none":
        _no_database(service, ref)
        return
    store = next(store for store in service["datastores"] if store["datastore_id"] == value)
    names = values_of(store["engine"])
    if store["engine"]["status"] != "confirmed" and len(names) == 1:      # 종류가 충돌하면 고른 DB만 적고 종류는 그대로 둔다
        _confirm(store, names[0], ref)
    _use(service, store, ref)


@dataclass(frozen=True)
class _Ask:
    """물어도 되는 칸 하나."""
    values: Callable[[Item], tuple[str, ...]]                             # 고를 수 있는 값(「모르겠음」은 빼고). 비어 있으면 묻지 않는다
    now: Callable[[Item], Item]                                           # 서비스에서 그 칸을 꺼낸다
    text: str                                                             # 고른 서비스가 하나뿐일 때의 질문 글
    text_of: str                                                          # 여럿일 때의 질문 글. `{}`는 서비스의 이름이다
    put: Callable[[Item, str, str], None]                                 # 답과 그 근거의 번호를 서비스에 넣는다


_ENGINE_TEXT = ("고른 DB의 종류는 무엇인가요?", "{} 서비스에서 고른 DB의 종류는 무엇인가요?")
_NEEDED_TEXT = ("이 웹 서비스의 DB 종류는 무엇인가요?", "{} 서비스의 DB 종류는 무엇인가요?")
ASKED = {
    "role": _Ask(_kind_values, lambda service: service["role"], "이 프로젝트는 무엇인가요?", "{} 서비스는 무엇인가요?", _answer_kind),
    "app_server": _Ask(_server_values, lambda service: service["app_server"], "이 앱이 통신할 서버가 필요한가요?", "{} 앱이 통신할 서버가 필요한가요?", _answer_server),
    "needs.db": _Ask(_need_values, lambda service: service["needs"]["db"], "이 웹 서비스에 DB가 필요한가요?", "{} 서비스에 DB가 필요한가요?", _answer_need),
    "design_datastore": _Ask(_design_values, lambda service: service["design_datastore"], "이 서비스를 배포할 때 어느 DB를 쓰나요?",
                             "{} 서비스를 배포할 때 어느 DB를 쓰나요?", _answer_design),
}
