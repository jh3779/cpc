"""RuleInterpreter가 사건명·보존 대상에서 조사를 떼는 규칙 (이슈 #61).

배경: 정규식이 `발표가 끝나면`에서 `발표가 종료`를, `로그는 지우지 말고`에서 `로그는`을 뽑았다(DEF-01·DEF-02, Moreumi 님 발견).
조사를 무조건 떼면 `작가 끝나면`이 `작`이 되므로, 받침 규칙(이·은·을은 받침 뒤, 가·는·를은 받침 없는 글자 뒤)과 줄기 길이로 가린다.
해석기 출력은 본 흐름에 연결돼 있지 않아 서버 동작에는 영향이 없고 평가 점수에만 영향을 준다."""
from __future__ import annotations

from datetime import date

import pytest

from server_guard.interpreters import MON, RuleInterpreter


def _ev(text: str) -> str | None:
    return RuleInterpreter().interpret(text, MON).condition


def _keep(text: str) -> tuple[str, ...]:
    """보존 대상은 의도가 잡힌 문장에서만 돌려준다(기존 동작: 의도를 못 잡으면 unclear와 빈 보존). 그래서 날짜 표현을 덧붙인다."""
    r = RuleInterpreter().interpret(text + ", 내일까지 쓸게", MON)
    assert r.intent == "keep_until"
    return r.preserve


@pytest.mark.parametrize("text,want", [
    ("발표가 끝나면 꺼 주세요", "발표 종료"),        # DEF-02
    ("시연이 끝나면 꺼줘", "시연 종료"),             # DEF-02
    ("발표 끝나면 꺼 주세요", "발표 종료"),          # 조사 없음: 그대로
    ("회의 끝나면 꺼 주세요", "회의 종료"),          # 회의: 끝 글자가 조사가 아니다
    ("데모가 끝나면 꺼도 돼요", "데모 종료"),
    ("수업이 끝나면 꺼 줘", "수업 종료"),
    ("배포가 끝나면 꺼 줘", "배포 종료"),
    ("금요일 데모 끝나면 꺼도 돼요", "데모 종료"),    # 기존 정답 초안 문장
])
def test_event_name_drops_a_trailing_subject_particle(text, want):
    assert _ev(text) == want


@pytest.mark.parametrize("text,want", [
    ("작가 끝나면 꺼 줘", "작가 종료"),              # '작'+'가'가 아니다: 줄기가 한 글자이고 받침이 있는 '작' 뒤에 '가'는 올 수 없다
    ("음악가 끝나면 꺼 줘", "음악가 종료"),          # 줄기 '음악'은 받침이 있어 '가'가 붙을 수 없다
    ("놀이 끝나면 꺼 줘", "놀이 종료"),              # 줄기가 한 글자
    ("아이 끝나면 꺼 줘", "아이 종료"),
])
def test_event_name_that_only_looks_like_it_ends_in_a_particle_is_kept(text, want):
    assert _ev(text) == want


def test_a_detached_particle_is_not_part_of_the_event_name():
    assert _ev("발표 가 끝나면 꺼 줘") == "발표 종료"


@pytest.mark.parametrize("text,want", [
    ("로그는 지우지 말고 서버만 꺼 줘", ("로그",)),       # DEF-01
    ("데이터는 지우지 말고 꺼도 돼", ("데이터",)),        # DEF-01 (기존 정답 초안)
    ("업로드는 남겨 줘", ("업로드",)),                     # DEF-01
    ("설정은 남겨 줘", ("설정",)),                         # 받침 뒤 '은'
    ("앱은 지우지 말아 줘", ("앱",)),                      # 한 글자 명사 + '은'
    ("서버를 지우지 말아 줘", ("서버",)),
    ("파일을 남겨 줘", ("파일",)),
    ("로그 지우지 말아 줘", ("로그",)),                     # 조사 없음: 그대로
])
def test_preserve_target_drops_a_topic_or_object_particle(text, want):
    assert _keep(text) == want


def test_the_file_and_data_suffix_words_are_still_dropped_as_before():
    assert _keep("업로드 파일은 남겨 줘") == ("업로드",)
    assert _keep("설정 파일은 남겨 줘") == ("설정",)


def test_only_the_last_noun_before_the_keep_phrase_is_taken_as_before_and_it_is_not_damaged():
    assert _keep("구글 문서는 남겨 줘") == ("문서",)
    assert _keep("은행 데이터를 지우지 말아 줘") == ("은행",)   # 기존 규칙: '<명사> 데이터'에서 앞 명사를 잡는다(이 시험은 조사만 확인)


def test_the_particle_rule_does_not_change_the_intent_or_date_fields():
    r = RuleInterpreter().interpret("금요일 데모가 끝나면 꺼도 돼요. 업로드 파일은 남겨 주세요.", MON)
    assert (r.intent, r.keep_until, r.condition, r.preserve) == ("stop_after_event", date(2026, 11, 27), "데모 종료", ("업로드",))


def test_known_limit_a_noun_that_really_ends_in_a_valid_particle_is_still_cut():
    """알려진 한계(⬜): '고양이'처럼 줄기가 두 글자 이상이고 받침 규칙이 맞는 명사는 조사로 본다. 사건명으로 쓰일 일이 드물어 규칙을 더 복잡하게 하지 않았다."""
    assert _ev("고양이 끝나면 꺼 줘") == "고양 종료"
