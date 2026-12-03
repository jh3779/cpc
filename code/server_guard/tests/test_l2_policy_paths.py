"""정책 검사 도구의 기본 정책 파일 경로는 **실행 위치와 무관하게** 저장소의 파일을 가리킨다.

12-03(목) 개인 계정 v04 검사에서 안내대로 `code/server_guard`에서 실행했더니 저장소 루트 기준 상대 경로라 파일을 못 찾았다(FileNotFoundError).
안내 문서·가이드는 `code/server_guard`에서 실행하라고 적으므로, 도구가 자기 위치에서 저장소 루트를 찾아야 한다."""
from __future__ import annotations

import os

import pytest

from server_guard import l2_start_policy_check as m


@pytest.mark.parametrize("name", ["DEFAULT_POLICY", "V03_POLICY", "V04_POLICY"])
def test_default_policy_paths_do_not_depend_on_the_current_directory(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                                    # 저장소 밖에서 실행해도
    p = getattr(m, name)
    assert p.is_absolute() and p.is_file(), p
    assert p.parts[-3:-1] == ("02_technical-design", "policies")


def test_the_repo_root_holds_the_docs_folder():
    assert (m.REPO_ROOT / "docs" / "02_technical-design" / "policies").is_dir()
    assert os.path.samefile(m.REPO_ROOT / "code" / "server_guard" / "src" / "server_guard" / "l2_start_policy_check.py", m.__file__)
