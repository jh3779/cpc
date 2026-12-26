"""조정 실험과 제품 자연어 요청이 공유하는 출력 스키마."""

INTENT_SCHEMA = {
    "type": "object",
    "properties": {
        "wants": {"type": "array", "items": {"type": "string", "enum": ["deploy", "cleanup", "operate"]}},
        "cleanup_target": {"type": ["string", "null"], "enum": ["unused", "specific", None]},
    },
    "required": ["wants", "cleanup_target"],
    "additionalProperties": False,
}
