"""`poc_field_rules`: 1안이 묻는 필드의 기준."""
import pytest

from server_guard import poc_arm2
from server_guard.poc_field_rules import ENV_DB_DUTY, STACK_DUTY, field_rules
from server_guard.poc_fields import FIELD_NAMES
from server_guard.poc_role_prompts import ROLE_FIELDS, ROLE_INSTRUCTIONS


def _named(text: str) -> list[str]:
    return [line[2:].split(":")[0] for line in text.split("필드 기준\n")[1].splitlines() if line.startswith("- ")]


@pytest.mark.parametrize("name", FIELD_NAMES)
def test_only_the_asked_fields_are_explained(name):
    assert _named(field_rules([name])) == [name]


def test_every_line_of_the_role_prompts_is_kept_word_for_word():
    text = field_rules(FIELD_NAMES)
    assert _named(text) == list(FIELD_NAMES)
    duties = [STACK_DUTY, ENV_DB_DUTY]
    duties += [prompt.split("담당 필드\n")[1].split("\n답은 아래 모양")[0] for prompt in ROLE_INSTRUCTIONS.values()]
    rules = [line for duty in duties for line in duty.splitlines() if line.startswith(("- ", "  "))]
    assert len(rules) > 2 * len(FIELD_NAMES) and all(line in text for line in rules)


def test_the_meaning_of_each_status_comes_from_the_role_prompts():
    text = field_rules(["port"]).split("\n필드 기준")[0]
    assert all(text in prompt for prompt in ROLE_INSTRUCTIONS.values())
    assert all(f"- {status}: " in text for status in ("confirmed", "candidate", "unknown"))
    assert set(sum(ROLE_FIELDS.values(), ())) < set(FIELD_NAMES)


def test_the_language_rule_keeps_every_line_and_allows_other_languages():
    lines = field_rules(["language"]).split("필드 기준\n")[1].splitlines()
    assert len(lines) == 3 and "지원하지 않는 언어여도" in lines[0] and "서로 다른 런타임" in lines[1] and "tsconfig.json" in lines[2]


def test_the_second_arm_uses_the_same_text():
    assert poc_arm2.STACK_DUTY is STACK_DUTY and poc_arm2.ENV_DB_DUTY is ENV_DB_DUTY
    assert all(line in poc_arm2.INSTRUCTIONS for line in (STACK_DUTY + ENV_DB_DUTY).splitlines())


def test_the_database_names_match_the_answers():
    assert "PostgreSQL은 postgres로 적는다" in field_rules(["db_candidates"])
