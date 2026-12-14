"""자연어 시작에서 LLM 응답을 검증하고 고정 안내를 고른다."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, NoReturn, TypedDict

from .secret_values import redact_secrets

if TYPE_CHECKING:
    from .llm_arm import Chat

Choice = Literal["start_deploy", "start_cleanup", "pick_deploy_cleanup", "pick_deploy_ops"]
Hint = Literal["two_requests", "pick_deploy_cleanup", "pick_deploy_ops"]


class Interpretation(TypedDict):
    intent: Literal["start_deploy", "start_cleanup", "unclear"]
    message: str
    hint: Hint | None
    choices: list[Choice]


_ALLOWED_WANTS = {"deploy", "cleanup", "operate"}
_INPUT_ESCAPE = str.maketrans("<>", "＜＞")
_DEFAULT_MESSAGE = "원하는 작업을 확인하지 못했어요. 하고 싶은 일을 다시 적거나 아래 버튼에서 선택해 주세요."
_INVALID_REPLY_MESSAGE = "요청을 해석하는 중 문제가 생겼어요. 아래 버튼으로 작업을 시작해 주세요."
_UNKNOWN_CLEANUP_MESSAGE = "정리할 대상을 확인하지 못했어요. 어떤 대상을 정리할지 다시 적거나 아래 버튼에서 작업을 선택해 주세요."
_MIXED_UNKNOWN_CLEANUP_MESSAGE = (
    "정리할 대상을 확인하지 못했어요. 안 쓰거나 남은 자원을 찾아 정리하려는 건가요, "
    "직접 고른 배포를 지우려는 건가요? 정리 대상을 포함해 전체 요청을 다시 적어 주세요."
)
_PICKER_UNAVAILABLE_MESSAGE = "배포를 고르는 기능이 아직 준비되지 않아, 정리하거나 운영할 배포를 선택해 해당 화면으로 이동할 수 없어요."
_AWS_START_MESSAGE = "배포 화면에서 되돌려 주세요."
_DEPLOY_MESSAGE = "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요."
_CLEANUP_MESSAGE = "안 쓰는 자원 정리로 이해했어요. 맞으면 [확인]을 눌러 주세요."
_PICK_CLEANUP_MESSAGE = "지울 배포를 골라 주세요. 고르면 지우기 화면으로 가고, 지우기는 그 화면에서 다시 확인해요."
_PICK_OPS_MESSAGE = "끄거나 켜거나 상태를 볼 배포를 골라 주세요. 고르면 운영 화면으로 가요."
_MULTIPLE_MESSAGES = {
    2: "두 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요.",
    3: "세 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요.",
}


def prepare_user_input(text: str) -> str:
    """사용자 원문을 가리고 이스케이프한 뒤 입력 경계를 한 번 붙인다."""
    cleaned, _ = redact_secrets(text)
    return f"<input>{cleaned.translate(_INPUT_ESCAPE)}</input>"


def unclear_interpretation(message: str = _DEFAULT_MESSAGE) -> Interpretation:
    return {"intent": "unclear", "message": message, "hint": None, "choices": []}


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"Invalid JSON constant: {value}")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def load_strict_json(raw: str | bytes) -> Any:
    """중복 키와 JSON 표준 밖의 수 표기를 거부한다."""
    return json.loads(raw, object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant)


@dataclass(frozen=True)
class ModelClassification:
    wants: tuple[str, ...]
    cleanup_target: Literal["unused", "specific"] | None = None


def normalize_model_classification(response: object) -> ModelClassification | None:
    """모델의 답을 화면 규칙 적용 전 분류값으로 정리한다."""
    if not isinstance(response, dict):
        return None
    wants = response.get("wants")
    if not isinstance(wants, list) or any(
        not isinstance(want, str) or want not in _ALLOWED_WANTS for want in wants
    ):
        return None

    target = response.get("cleanup_target")
    return ModelClassification(
        tuple(dict.fromkeys(wants)),
        target if "cleanup" in wants and target in ("unused", "specific") else None,
    )


def validate_llm_response(raw_response: object, *, aws_start: bool = False) -> Interpretation:
    """모델의 JSON 텍스트에서 화면 안내에 필요한 값만 돌려준다."""
    if not isinstance(raw_response, str):
        return unclear_interpretation(_INVALID_REPLY_MESSAGE)
    try:
        response = load_strict_json(raw_response)
    except (ValueError, RecursionError):
        return unclear_interpretation(_INVALID_REPLY_MESSAGE)

    # 화면 계약의 필수 필드와 값은 관대한 실험 분류 정규화와 별개로 확인한다.
    if not isinstance(response, dict) or "cleanup_target" not in response:
        return unclear_interpretation(_INVALID_REPLY_MESSAGE)
    if response["cleanup_target"] not in (None, "unused", "specific"):
        return unclear_interpretation(_INVALID_REPLY_MESSAGE)
    classification = normalize_model_classification(response)
    if classification is None:
        return unclear_interpretation(_INVALID_REPLY_MESSAGE)
    wants = classification.wants
    if not wants:
        return unclear_interpretation()
    if "cleanup" in wants and classification.cleanup_target is None:
        message = _UNKNOWN_CLEANUP_MESSAGE if len(wants) == 1 else _MIXED_UNKNOWN_CLEANUP_MESSAGE
        return unclear_interpretation(message)
    if aws_start and ("cleanup" in wants or "operate" in wants):
        return unclear_interpretation(_AWS_START_MESSAGE)

    cleanup_choice = "pick_deploy_cleanup" if classification.cleanup_target == "specific" else "start_cleanup"
    choice_by_want: dict[str, Choice] = {
        "deploy": "start_deploy",
        "cleanup": cleanup_choice,
        "operate": "pick_deploy_ops",
    }
    if len(wants) > 1:
        return {
            "intent": "unclear",
            "message": _MULTIPLE_MESSAGES[len(wants)],
            "hint": "two_requests",
            "choices": [choice_by_want[want] for want in wants],
        }

    choice = choice_by_want[wants[0]]
    if choice == "start_deploy":
        return {"intent": choice, "message": _DEPLOY_MESSAGE, "hint": None, "choices": []}
    if choice == "start_cleanup":
        return {"intent": choice, "message": _CLEANUP_MESSAGE, "hint": None, "choices": []}

    message = _PICK_CLEANUP_MESSAGE if choice == "pick_deploy_cleanup" else _PICK_OPS_MESSAGE
    return {"intent": "unclear", "message": message, "hint": choice, "choices": []}


def apply_initial_screen_contract(result: Interpretation) -> Interpretation:
    """배포를 고른 뒤 들어갈 화면이 준비되기 전의 API 응답을 만든다."""
    if result["hint"] in ("pick_deploy_cleanup", "pick_deploy_ops"):
        return unclear_interpretation(_PICKER_UNAVAILABLE_MESSAGE)
    return result


def interpret_llm_response(chat: Chat, prompt: str, *, aws_start: bool = False) -> Interpretation:
    """기존 호출기가 모델의 원문을 파싱하기 전에 자연어 응답을 검증한다."""
    return chat.json_call(prompt, decode_response=partial(validate_llm_response, aws_start=aws_start))
