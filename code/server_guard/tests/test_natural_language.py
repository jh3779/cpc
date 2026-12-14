"""가짜 LLM 응답만 사용해 자연어 시작 응답 검증을 시험한다."""
import json
from io import BytesIO

import pytest

from server_guard import llm_arm
from server_guard.natural_language import (
    apply_initial_screen_contract,
    interpret_llm_response,
    validate_llm_response,
)

def unclear(message):
    return {"intent": "unclear", "message": message, "hint": None, "choices": []}


NO_INTENT = unclear("원하는 작업을 확인하지 못했어요. 하고 싶은 일을 다시 적거나 아래 버튼에서 선택해 주세요.")
INVALID_REPLY = unclear("요청을 해석하는 중 문제가 생겼어요. 아래 버튼으로 작업을 시작해 주세요.")
UNKNOWN_TARGET = unclear(
    "정리할 대상을 확인하지 못했어요. 어떤 대상을 정리할지 다시 적거나 아래 버튼에서 작업을 선택해 주세요."
)
MIXED_UNKNOWN_TARGET = unclear(
    "정리할 대상을 확인하지 못했어요. 안 쓰거나 남은 자원을 찾아 정리하려는 건가요, "
    "직접 고른 배포를 지우려는 건가요? 정리 대상을 포함해 전체 요청을 다시 적어 주세요."
)
PICKER_UNAVAILABLE = unclear(
    "배포를 고르는 기능이 아직 준비되지 않아, 정리하거나 운영할 배포를 선택해 해당 화면으로 이동할 수 없어요."
)


@pytest.mark.parametrize("reply", [
    None,
    "",
    "   ",
    "JSON 아님",
    '```json\n{"wants": ["deploy"]}\n```',
    '{"wants": ["deploy"]} 추가 안내',
    '{"wants": ["deploy"], "cleanup_target": NaN}',
    "null",
    '["deploy"]',
    "{}",
    '{"intent": "start_cleanup"}',
    '{"wants": null}',
    '{"wants": "cleanup"}',
    '{"wants": {"deploy": true}}',
    '{"wants": []}',
    '{"wants": ["delete_all"]}',
    '{"wants": ["deploy", "delete_all"]}',
    '{"wants": ["Deploy"]}',
    '{"wants": ["deploy", {}]}',
    '{"wants": ["deploy", []]}',
    '{"wants": ["deploy", true]}',
    '{"wants": ["deploy", null]}',
    '{"wants":["delete_all"],"wants":["deploy"]}',
    '{"wants": ["deploy"], "wants": ["deploy"]}',
    '{"wants": ["cleanup"], "cleanup_target": "specific", "cleanup_target": null}',
    '{"wants": ["deploy"], "extra": {"flag": true, "flag": false}}',
])
def test_unusable_model_response_returns_interpretation_error(reply):
    assert validate_llm_response(reply) == INVALID_REPLY


@pytest.mark.parametrize(("response", "intent", "hint", "message"), [
    ({"wants": ["deploy"], "cleanup_target": "specific"}, "start_deploy", None,
     "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요."),
    ({"wants": ["deploy", "deploy"], "cleanup_target": None}, "start_deploy", None,
     "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요."),
    ({"wants": ["cleanup"], "cleanup_target": "unused", "approve": True}, "start_cleanup", None,
     "안 쓰는 자원 정리로 이해했어요. 맞으면 [확인]을 눌러 주세요."),
    ({"wants": ["cleanup"], "cleanup_target": "specific"}, "unclear", "pick_deploy_cleanup",
     "지울 배포를 골라 주세요. 고르면 지우기 화면으로 가고, 지우기는 그 화면에서 다시 확인해요."),
    ({"wants": ["operate"], "cleanup_target": "specific"}, "unclear", "pick_deploy_ops",
     "끄거나 켜거나 상태를 볼 배포를 골라 주세요. 고르면 운영 화면으로 가요."),
])
def test_single_request_returns_only_fixed_response_fields(response, intent, hint, message):
    assert validate_llm_response(json.dumps(response)) == {
        "intent": intent, "message": message, "hint": hint, "choices": [],
    }


def test_valid_empty_wants_returns_no_intent_guidance():
    assert validate_llm_response('{"wants":[],"cleanup_target":null}') == NO_INTENT


def test_single_cleanup_without_target_asks_for_target():
    assert validate_llm_response('{"wants":["cleanup"],"cleanup_target":null}') == UNKNOWN_TARGET


@pytest.mark.parametrize("cleanup_target", ["all", True, {}, ["specific"]])
def test_invalid_cleanup_target_returns_interpretation_error(cleanup_target):
    reply = json.dumps({"wants": ["cleanup"], "cleanup_target": cleanup_target})
    assert validate_llm_response(reply) == INVALID_REPLY


@pytest.mark.parametrize(("wants", "target", "choices", "message"), [
    (["deploy", "cleanup", "deploy"], "unused", ["start_deploy", "start_cleanup"],
     "두 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요."),
    (["cleanup", "operate"], "specific", ["pick_deploy_cleanup", "pick_deploy_ops"],
     "두 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요."),
    (["deploy", "cleanup", "operate"], "unused", ["start_deploy", "start_cleanup", "pick_deploy_ops"],
     "세 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요."),
])
def test_multiple_requests_offer_one_choice_per_distinct_want(wants, target, choices, message):
    reply = json.dumps({"wants": wants, "cleanup_target": target})
    assert validate_llm_response(reply) == {
        "intent": "unclear", "message": message, "hint": "two_requests", "choices": choices,
    }


@pytest.mark.parametrize("response", [
    {"wants": ["cleanup"], "cleanup_target": "specific"},
    {"wants": ["operate"], "cleanup_target": None},
])
def test_initial_screen_contract_reports_unavailable_deploy_picker(response):
    result = validate_llm_response(json.dumps(response))
    assert apply_initial_screen_contract(result) == PICKER_UNAVAILABLE


@pytest.mark.parametrize(("wants", "choices"), [
    (["cleanup", "operate"], ["pick_deploy_cleanup", "pick_deploy_ops"]),
    (["deploy", "cleanup", "operate"], ["start_deploy", "pick_deploy_cleanup", "pick_deploy_ops"]),
])
def test_initial_screen_contract_keeps_choices_for_multiple_requests(wants, choices):
    reply = json.dumps({"wants": wants, "cleanup_target": "specific"})
    result = validate_llm_response(reply)
    api_response = apply_initial_screen_contract(result)
    assert api_response == result
    assert api_response["intent"] == "unclear"
    assert api_response["hint"] == "two_requests"
    assert api_response["choices"] == choices


@pytest.mark.parametrize(("response", "aws_start", "intent", "message"), [
    ({"wants": ["deploy"], "cleanup_target": None}, False, "start_deploy",
     "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요."),
    ({"wants": ["cleanup"], "cleanup_target": "unused"}, False, "start_cleanup",
     "안 쓰는 자원 정리로 이해했어요. 맞으면 [확인]을 눌러 주세요."),
    ({"wants": ["operate"], "cleanup_target": None}, True, "unclear", "배포 화면에서 되돌려 주세요."),
])
def test_initial_screen_contract_preserves_other_single_request_responses(response, aws_start, intent, message):
    result = validate_llm_response(json.dumps(response), aws_start=aws_start)
    assert apply_initial_screen_contract(result) == {
        "intent": intent, "message": message, "hint": None, "choices": [],
    }


def test_model_text_and_extra_fields_do_not_reach_the_response():
    fake_key = "AKIA" + "ABCDEFGHIJKLMNOP"
    reply = json.dumps({
        "wants": ["cleanup"],
        "cleanup_target": "unused",
        "message": fake_key,
        "intent": "start_deploy",
        "hint": "pick_deploy_cleanup",
        "choices": [fake_key],
        "plan_id": "plan-from-model",
        "approve": True,
    })
    assert validate_llm_response(reply) == {
        "intent": "start_cleanup",
        "message": "안 쓰는 자원 정리로 이해했어요. 맞으면 [확인]을 눌러 주세요.",
        "hint": None,
        "choices": [],
    }


@pytest.mark.parametrize("wants", [["cleanup"], ["operate"], ["deploy", "cleanup"], ["deploy", "operate"]])
def test_aws_start_mode_suppresses_cleanup_and_ops(wants):
    reply = json.dumps({"wants": wants, "cleanup_target": "specific"})
    assert validate_llm_response(reply, aws_start=True) == {
        "intent": "unclear", "message": "배포 화면에서 되돌려 주세요.", "hint": None, "choices": [],
    }


def test_aws_start_mode_allows_deploy():
    reply = '{"wants": ["deploy"], "cleanup_target": null}'
    assert validate_llm_response(reply, aws_start=True)["intent"] == "start_deploy"


@pytest.mark.parametrize(("raw_response", "expected"), [
    ('{"wants": ["deploy"], "cleanup_target": null, "message": "raw model text"}', {
        "intent": "start_deploy",
        "message": "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요.",
        "hint": None,
        "choices": [],
    }),
    ('{"wants":["delete_all"],"wants":["deploy"]}', INVALID_REPLY),
])
def test_chat_validates_natural_language_before_default_json_parsing(monkeypatch, raw_response, expected):
    response_body = json.dumps({"choices": [{"message": {"content": raw_response}}]}).encode()

    def fake_open(request, timeout):
        return BytesIO(response_body)

    monkeypatch.setattr(llm_arm, "_open", fake_open)
    monkeypatch.setattr(llm_arm, "_PROCESS_CALLS", 0)
    monkeypatch.delenv(llm_arm.MAX_CALLS_ENV, raising=False)
    monkeypatch.delenv(llm_arm.AUDIT_LOG_ENV, raising=False)
    chat = llm_arm.Chat("test-key", "gpt-4o-mini")

    assert interpret_llm_response(chat, "합성 문장") == expected
    assert chat.record[0]["output"] == expected

    legacy_response = json.loads(raw_response)
    assert chat.json_call("기존 호출") == legacy_response
    assert chat.record[1]["output"] == legacy_response


@pytest.mark.parametrize(("target", "expected"), [(None, MIXED_UNKNOWN_TARGET), ("invalid", INVALID_REPLY), ([], INVALID_REPLY)])
def test_mixed_cleanup_without_target_holds_all_choices(target, expected):
    reply = json.dumps({"wants": ["deploy", "cleanup"], "cleanup_target": target})
    assert validate_llm_response(reply) == expected
