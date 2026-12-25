from pathlib import Path
import runpy
from xml.etree import ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def test_frontend_alone_runs_and_docs_do_not():
    scope = runpy.run_path(str(SCRIPTS / "ci_scope.py"))["scopes"]
    assert scope([b"frontend/src/Page.tsx"]) == (False, True)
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
    ET.SubElement(case, "skipped")
    assert check["missing"](root) == {(cls, name)}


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
