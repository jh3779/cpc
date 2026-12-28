"""서비스 루트가 사례 폴더 안에 있는지의 확인(#417 PoC)."""
import os

import pytest

from server_guard.service_root import service_root_in


@pytest.fixture
def case(tmp_path):
    case = tmp_path / "case"
    (case / "services" / "api..v2").mkdir(parents=True)
    (case / "services" / "web").mkdir()
    (case / "file.txt").write_text("x", encoding="utf-8")
    (tmp_path / "outside").mkdir()
    return case


@pytest.mark.parametrize("wanted", [".", "", "services", "services/api..v2", "./services//web/"])
def test_a_folder_inside_the_case_is_accepted(case, wanted):
    assert service_root_in(case, wanted) == (case / wanted).resolve()
    assert service_root_in(case, case / wanted) == (case / wanted).resolve()


@pytest.mark.parametrize("wanted", ["..", "../outside", "services/../services/web", "services/..", "none", "file.txt", "/", "~", "a\0b", None, 3])
def test_other_paths_are_refused(case, wanted):
    assert service_root_in(case, wanted) is None


def test_an_absolute_path_with_parent_parts_is_refused_even_if_it_comes_back(case):
    assert service_root_in(case, f"{case}/services/../services/web") is None
    assert service_root_in(case, case.parent / "outside") is None
    assert service_root_in(case, f"{case}-other") is None


@pytest.mark.parametrize("link, wanted", [("link", "link"), ("link", "link/web"), ("services/inner", "services/inner")])
def test_a_link_on_the_way_is_refused_even_if_it_stays_inside(case, link, wanted):
    (case / link).symlink_to(case / "services", target_is_directory=True)
    assert service_root_in(case, wanted) is None


def test_a_linked_case_folder_is_refused_but_a_link_above_it_is_not(case, tmp_path):
    (tmp_path / "linked-case").symlink_to(case, target_is_directory=True)
    assert service_root_in(tmp_path / "linked-case", "services") is None
    (tmp_path / "above").symlink_to(tmp_path, target_is_directory=True)      # macOS의 임시 폴더와 같은 모양
    above = tmp_path / "above" / "case"
    for wanted in ("services", above / "services", case / "services"):
        assert service_root_in(above, wanted) == (case / "services").resolve()


def test_a_missing_case_folder_and_relative_paths(case, monkeypatch):
    assert service_root_in(case / "none", ".") is None
    monkeypatch.chdir(case.parent)
    assert service_root_in("case", "services") == (case / "services").resolve()
    assert service_root_in("case", "case/services") is None                  # 현재 폴더가 아니라 사례 폴더 기준이다


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="관리자는 권한에 막히지 않는다")
def test_an_unreadable_folder_is_refused(case):
    (case / "services").chmod(0)
    try:
        assert service_root_in(case, "services/web") is None
    finally:
        (case / "services").chmod(0o755)


def test_the_case_path_is_resolved_the_way_the_system_opens_it(tmp_path):
    """`..`은 앞의 링크를 따라간 뒤에 올라간다. 절대 경로로 준 서비스 루트도 그 폴더를 기준으로 본다."""
    for folder in ("far/inner", "far/case/api", "case/api"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "far" / "inner", target_is_directory=True)
    given, real = tmp_path / "link" / ".." / "case", (tmp_path / "far" / "case").resolve()
    assert service_root_in(given, "api") == real / "api"
    assert service_root_in(given, real / "api") == real / "api"
    assert service_root_in(given, tmp_path / "case" / "api") is None
