"""scripts/check_doc_cites.py — 문서의 `파일:줄` 인용을 현재 코드와 다시 대조하는 도구의 정직함을 고정한다(#396 자동 리뷰 필수 보완 ③).

불변 조건
① 범위 인용(`a.py:10-20`)은 **시작 줄과 끝 줄을 모두** 출력한다(끝 줄이 옮겨져도 사람이 알아본다).
② 경로 없는 줄 인용(`:67`)은 **같은 문장·같은 표 칸 안에서 바로 앞에 나온 경로**만 물려받는다. 문장이 끝났거나 표 칸이 바뀌었는데 경로가 없으면 **다른 파일로 잘못 연결하지 않고 오류**로 멈춘다.
③ 없는 파일·범위 밖 줄·거꾸로 된 범위는 예외로 죽지 않고 **오류 줄과 종료 코드 1**로 알린다(통과처럼 보이는 출력 금지).
④ 코드 블록(```) 안의 글은 인용으로 세지 않는다.
실제 저장소·네트워크는 쓰지 않는다(임시 폴더에 만든 가짜 문서와 파일만)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "check_doc_cites.py"


def make_root(tmp_path):
    """가짜 저장소 뿌리: 약칭 SG/·T/가 가리키는 폴더와 일반 경로 파일."""
    src = tmp_path / "code" / "server_guard" / "src" / "server_guard"
    tests = tmp_path / "code" / "server_guard" / "tests"
    scripts = tmp_path / "scripts"
    for d in (src, tests, scripts):
        d.mkdir(parents=True)
    (src / "a.py").write_text("\n".join(f"a_line_{i}" for i in range(1, 11)) + "\n", encoding="utf-8")
    (tests / "test_a.py").write_text("\n".join(f"t_line_{i}" for i in range(1, 11)) + "\n", encoding="utf-8")
    (scripts / "chk.sh").write_text("\n".join(f"s_line_{i}" for i in range(1, 11)) + "\n", encoding="utf-8")
    return tmp_path


def run(root, doc_text):
    doc = root / "doc.md"
    doc.write_text(doc_text, encoding="utf-8")
    return subprocess.run([sys.executable, str(SCRIPT), str(doc), "--root", str(root)], capture_output=True, text=True, timeout=60)


def test_range_prints_both_start_and_end_lines(tmp_path):
    r = run(make_root(tmp_path), "본문 `SG/a.py:3-6` 끝\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "a_line_3" in r.stdout and "a_line_6" in r.stdout          # 옛 도구는 범위의 끝(6)을 출력하지 않았다
    assert "a_line_4" not in r.stdout


def test_short_cite_inherits_path_only_within_same_sentence(tmp_path):
    r = run(make_root(tmp_path), "근거 `SG/a.py:2`·`:5`(설명), `:7`.\n")
    assert r.returncode == 0, r.stdout + r.stderr
    for n in (2, 5, 7):
        assert f"a_line_{n}" in r.stdout


def test_short_cite_after_sentence_end_is_an_error_not_the_previous_file(tmp_path):
    # 반례: 앞 문장의 시험 파일 경로를 다음 문장의 `:6`이 물려받으면 스크립트 줄(s_line_6)이 아니라 시험 파일 줄이 확인된다
    r = run(make_root(tmp_path), "시험 `T/test_a.py:2`로 본다. 규칙은 검사 스크립트(`:6`)에 있다.\n")
    assert r.returncode == 1
    assert "경로 없음" in r.stdout + r.stderr
    assert "t_line_6" not in r.stdout


def test_short_cite_in_next_table_cell_is_an_error(tmp_path):
    r = run(make_root(tmp_path), "| 이전 | 지금 |\n|---|---|\n| `SG/a.py:2` | `:4` |\n")
    assert r.returncode == 1
    assert "경로 없음" in r.stdout + r.stderr


def test_new_path_replaces_inherited_path(tmp_path):
    r = run(make_root(tmp_path), "`SG/a.py:2`·`T/test_a.py:3`·`:4`, `scripts/chk.sh:5`·`:6`\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "t_line_4" in r.stdout and "s_line_6" in r.stdout and "a_line_4" not in r.stdout


def test_line_beyond_file_end_is_reported_without_a_traceback(tmp_path):
    r = run(make_root(tmp_path), "`SG/a.py:9-30`\n")                  # 옛 도구는 IndexError로 죽거나(단일 줄) 끝 줄을 아예 보지 않았다(범위)
    assert r.returncode == 1
    assert "Traceback" not in r.stderr
    assert "범위 밖" in r.stdout + r.stderr


def test_reversed_range_and_zero_line_are_errors(tmp_path):
    root = make_root(tmp_path)
    assert run(root, "`SG/a.py:6-3`\n").returncode == 1
    assert run(root, "`SG/a.py:0`\n").returncode == 1


def test_missing_file_is_an_error(tmp_path):
    r = run(make_root(tmp_path), "`SG/nope.py:3`\n")
    assert r.returncode == 1
    assert "파일 없음" in r.stdout + r.stderr


def test_fenced_code_block_is_not_a_cite(tmp_path):
    r = run(make_root(tmp_path), "```bash\necho `SG/nope.py:3`\n```\n본문 `SG/a.py:1`\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nope" not in r.stdout


def test_names_without_line_numbers_are_ignored(tmp_path):
    r = run(make_root(tmp_path), "`SG/a.py`와 `함수이름`, `SG/a.py:1`\n")
    assert r.returncode == 0, r.stdout + r.stderr


def test_summary_line_counts_cites(tmp_path):
    r = run(make_root(tmp_path), "`SG/a.py:1`·`:2-3`\n")
    assert r.returncode == 0
    assert "인용 2곳" in r.stdout and "오류 0곳" in r.stdout


# ⑤ 경로 경계(#396 자동 리뷰 2차): 도구는 저장소 뿌리 안의 파일만 읽는다. 밖을 가리키는 인용(`../`·절대 경로·약칭 뒤 `../`·
#    밖으로 나가는 심볼릭 링크)은 **읽기 전에** 오류로 멈추고, 밖 파일의 내용은 한 글자도 출력하지 않는다.
#    git 저장소이면 무시 목록에 든 파일(.env 등)도 읽지 않는다 — 인용 검사가 비밀값을 화면에 옮기는 길이 되지 않게 한다.
SECRET = "OUTSIDE_SECRET_LINE"


def _outside(tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    f = out / "secret.txt"
    f.write_text(f"{SECRET}\n", encoding="utf-8")
    return f


def _assert_refused(r):
    assert r.returncode == 1, r.stdout + r.stderr
    assert SECRET not in r.stdout + r.stderr
    assert "저장소 밖" in r.stdout or "읽지 않음" in r.stdout, r.stdout


def test_a_relative_path_that_climbs_out_of_the_root_is_refused_without_reading(tmp_path):
    _outside(tmp_path)
    root = make_root(tmp_path / "repo")
    _assert_refused(run(root, "본문 `../outside/secret.txt:1` 끝\n"))


def test_an_absolute_path_is_refused_without_reading(tmp_path):
    f = _outside(tmp_path)
    root = make_root(tmp_path / "repo")
    _assert_refused(run(root, f"본문 `{f}:1` 끝\n"))


def test_an_alias_followed_by_climbing_out_is_refused(tmp_path):
    _outside(tmp_path)
    root = make_root(tmp_path / "repo")
    _assert_refused(run(root, "본문 `SG/../../../../../outside/secret.txt:1` 끝\n"))


def test_a_symlink_inside_the_root_that_points_outside_is_refused(tmp_path):
    f = _outside(tmp_path)
    root = make_root(tmp_path / "repo")
    (root / "scripts" / "link.txt").symlink_to(f)
    _assert_refused(run(root, "본문 `scripts/link.txt:1` 끝\n"))


def test_a_git_ignored_file_inside_the_root_is_not_read(tmp_path):
    import os
    root = make_root(tmp_path / "repo")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}   # 훅 안에서 돌 때 진짜 저장소를 건드리지 않게
    subprocess.run(["git", "init", "-q", str(root)], check=True, env=env, timeout=60)
    (root / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
    (root / "secret.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    (root / "doc.md").write_text("본문 `secret.txt:1` 끝\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), str(root / "doc.md"), "--root", str(root)],
                       capture_output=True, text=True, timeout=60, env=env)
    _assert_refused(r)


def test_a_normal_path_inside_the_root_still_works_after_the_boundary_check(tmp_path):
    root = make_root(tmp_path / "repo")
    r = run(root, "본문 `scripts/chk.sh:2` 끝\n")
    assert r.returncode == 0 and "s_line_2" in r.stdout, r.stdout + r.stderr
