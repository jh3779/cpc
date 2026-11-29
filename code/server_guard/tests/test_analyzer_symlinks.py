"""①-A 규칙 분석기는 프로젝트 **안의 심볼릭 링크**를 따라가지 않는다 — 순환 링크로 끝나지 않거나, 분석 루트 밖을 읽지 않게(S0 2절 규칙 ⑤, DEC-011).
웹 화면(자동 리뷰 #72)이 임의 폴더를 분석하게 되면서 드러났다. 멈춤을 시험하려고 **별도 프로세스 + 시간 제한**으로 돌린다(수정 전 코드가 멈춰도 시험이 안전하게 실패한다)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from server_guard.analyzer_rules import analyze_rules

SRC = Path(__file__).resolve().parents[1] / "src"


def analyze_in_subprocess(folder: Path, timeout: float = 10.0) -> subprocess.CompletedProcess:
    code = "import sys; from server_guard.analyzer_rules import analyze_rules; p = analyze_rules(sys.argv[1]); print(p.kind, p.framework)"
    return subprocess.run([sys.executable, "-c", code, str(folder)], env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True, timeout=timeout)


def flask_project(root: Path) -> Path:
    root.mkdir()
    (root / "requirements.txt").write_text("flask\n", encoding="utf-8")
    (root / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n", encoding="utf-8")
    return root


def test_cycles_made_of_internal_links_terminate_quickly_even_without_any_file(tmp_path):
    """파일이 하나도 없으면 파일 상한(200)이 작동하지 않는다 — 링크만으로 방문 경로가 기하급수로 늘어나도 끝나야 한다(자동 리뷰 #72의 시나리오)."""
    p = tmp_path / "empty-loop-app"
    p.mkdir()
    (p / "self").symlink_to(".")                       # 자기 자신을 가리킨다
    (p / "again").symlink_to(".")                      # 링크가 둘 이상이면 방문 경로가 기하급수로 늘어난다
    sub = p / "sub"
    sub.mkdir()
    (sub / "up").symlink_to("..")                      # 부모를 가리킨다
    res = analyze_in_subprocess(p, timeout=6.0)        # 멈추면 TimeoutExpired로 실패한다
    assert res.returncode == 0 and res.stdout.split()[0] == "unknown", (res.returncode, res.stdout, res.stderr[-300:])


def test_cycles_do_not_hide_the_real_files_of_a_project(tmp_path):
    p = flask_project(tmp_path / "loop-app")
    (p / "self").symlink_to(".")
    (p / "again").symlink_to(".")
    res = analyze_in_subprocess(p)
    assert res.returncode == 0 and res.stdout.split() == ["web_app", "flask"], (res.stdout, res.stderr[-200:])


def test_a_link_to_a_folder_outside_the_project_is_not_followed(tmp_path):
    outside = flask_project(tmp_path / "outside-secret-app")
    p = tmp_path / "inner-app"
    p.mkdir()
    (p / "readme.md").write_text("empty project\n", encoding="utf-8")
    (p / "ext").symlink_to(outside)                    # 분석 루트 밖을 가리킨다
    prof = analyze_rules(p)
    assert prof.framework == "unknown" and prof.kind == "unknown", (prof.kind, prof.framework)
    assert all("ext" not in e.path for e in prof.evidence)


def test_real_nested_folders_are_still_analyzed(tmp_path):
    p = tmp_path / "nested-app"
    deep = p / "src" / "service"
    deep.mkdir(parents=True)
    (deep / "requirements.txt").write_text("flask\n", encoding="utf-8")
    (deep / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n", encoding="utf-8")
    prof = analyze_rules(p)
    assert prof.kind == "web_app" and prof.framework == "flask"


def test_a_huge_number_of_empty_folders_ends_at_the_folder_limit(tmp_path):
    """파일이 0개면 파일 상한(200)이 작동하지 않는다 — 방문하는 폴더 수에도 상한이 있어야 한다."""
    p = tmp_path / "many-dirs"
    p.mkdir()
    for i in range(1500):
        (p / f"d{i:04d}").mkdir()
    res = analyze_in_subprocess(p, timeout=20.0)
    assert res.returncode == 0
