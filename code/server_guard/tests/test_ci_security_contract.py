from pathlib import Path
import runpy
from xml.etree import ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def test_a_frontend_change_also_runs_the_python_tests_that_read_it():
    scope = runpy.run_path(str(SCRIPTS / "ci_scope.py"))["scopes"]
    readers = [p.name for p in Path(__file__).parent.glob("test_*.py") if '"frontend' in p.read_text(encoding="utf-8") and p != Path(__file__)]
    assert readers and scope([b"frontend/src/Page.tsx"]) == (True, True)       # 화면 시험이 대신 빠져도 안 된다


def test_code_and_docs_changes_do_not_run_the_frontend_suite():
    scope = runpy.run_path(str(SCRIPTS / "ci_scope.py"))["scopes"]
    assert scope([b"docs/readme.md"]) == (False, False)
    assert scope([b"code/server_guard/a.py"]) == (True, False)
    assert scope([b".github/workflows/ci.yml"]) == (True, True)


def test_missing_or_skipped_sdk_case_is_never_green():
    check = runpy.run_path(str(SCRIPTS / "check_sdk_results.py"))
    root = ET.Element("testsuite")
    assert check["missing"](root)
    for cls, name in check["REQUIRED"]:
        case = ET.SubElement(root, "testcase", classname=cls, name=name)
    assert not check["missing"](root)
    for status in ("skipped", "failure", "error"):          # 이 시험만으로 세 상태가 각각 걸려야 한다
        mark = ET.SubElement(case, status)
        assert check["missing"](root) == {(cls, name)}, status
        case.remove(mark)
    assert not check["missing"](root)


def test_duplicate_success_does_not_mask_a_failed_required_case():
    check = runpy.run_path(str(SCRIPTS / "check_sdk_results.py"))
    root = ET.Element("testsuite")
    required = check["REQUIRED"]
    for cls, name in required:
        ET.SubElement(root, "testcase", classname=cls, name=name)
    for status in ("failure", "error", "skipped"):
        ET.SubElement(ET.SubElement(root, "testcase", classname=cls, name=name), status)
        assert check["missing"](root) == {(cls, name)}


def test_shared_script_and_rename_paths_cannot_drop_a_suite():
    scope = runpy.run_path(str(SCRIPTS / "ci_scope.py"))["scopes"]
    assert scope([b"code/a.py", b"frontend/a.ts"]) == (True, True)
    assert scope([b"scripts/check_sdk_results.py"]) == (True, True)


def test_a_change_only_in_deploy_files_runs_the_code_tests():
    scope = runpy.run_path(str(SCRIPTS / "ci_scope.py"))["scopes"]
    assert scope([b"deploy/oci/install.sh"]) == (True, False)
    assert scope([b"docs/deploy/a.md"]) == (False, False)
