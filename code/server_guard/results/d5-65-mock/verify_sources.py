"""Verify and prepare the immutable #75 inputs from the local Git object."""
import ast
import importlib
import io
import json
import subprocess
import sys
import tarfile
import types
import zipfile
from datetime import date
from pathlib import Path, PurePosixPath

from plan import INPUTS, MANIFEST_SHA, PIN, REPO, SNAPSHOT, SOURCE, build_plan, sha

BASELINE = "code/server_guard/results/d5-baseline-v1.1"
SRC = "code/server_guard/src/server_guard"
DEFINITIONS = {
    "interpreters": {"Reply", "llm_prompt", "_preserve_ok", "score"},
    "llm_arm": {"_reply"},
    "llm_arm2": {"resolve_date", "hybrid_prompt", "DirectInterpreter", "HybridInterpreter"},
}


def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args])


def verify_entry(entry, data):
    if len(data) != entry["bytes"] or sha(data) != entry["sha256"]:
        raise ValueError(f"baseline hash mismatch: {entry['path']}")


def write_or_verify(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError(f"existing input differs: {path}") from None


def prepare():
    archive = git("archive", SOURCE, BASELINE)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        originals = {member.name.removeprefix(BASELINE + "/"): bundle.extractfile(member).read()
                     for member in bundle.getmembers() if member.isfile()}
    manifest_raw = originals["manifest.json"]
    if sha(manifest_raw) != MANIFEST_SHA:
        raise ValueError("pinned manifest mismatch")
    manifest = json.loads(manifest_raw)
    source_files = {entry["path"]: entry for entry in manifest["files"]}
    if set(originals) != {"manifest.json", *source_files}:
        raise ValueError("unexpected baseline file set")
    for name, entry in source_files.items():
        verify_entry(entry, originals[name])
    runner_name = next(name for name in originals if name.endswith(".zip"))
    with zipfile.ZipFile(io.BytesIO(originals[runner_name])) as snapshot:
        entries = {entry["path"]: entry for entry in manifest["snapshot_files"]}
        if sorted(snapshot.namelist()) != sorted(entries) or snapshot.testzip() is not None:
            raise ValueError("invalid runner ZIP")
        snapshot_root = SNAPSHOT.parents[3]
        for name, entry in entries.items():
            path = PurePosixPath(name)
            if path.parts[:2] != ("code", "server_guard") or ".." in path.parts:
                raise ValueError("invalid ZIP path")
            data = snapshot.read(name)
            verify_entry(entry, data)
            write_or_verify(snapshot_root / path, data)
    for name, data in originals.items():
        write_or_verify(INPUTS / name, data)
    return dict(manifest=MANIFEST_SHA, files={name: sha(data) for name, data in sorted(originals.items())},
                snapshot={name: entry["sha256"] for name, entry in entries.items()})


def definitions(data, names):
    text = data.decode()
    result = {node.name: ast.get_source_segment(text, node).replace("\r\n", "\n")
              for node in ast.parse(text).body
              if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names}
    if set(result) != names:
        raise ValueError("missing expected interpretation definitions")
    return result


def verify_program():
    for module, names in DEFINITIONS.items():
        file = f"{SRC}/{module}.py"
        pinned = git("show", f"{PIN}:{file}")
        snapshot = (SNAPSHOT / f"{module}.py").read_bytes()
        if definitions(pinned, names) != definitions(snapshot, names):
            raise ValueError(f"G07 snapshot differs: {module}")
        if definitions(pinned, names) != definitions((REPO / file).read_bytes(), names):
            raise ValueError(f"working definitions differ: {module}")

    # Load the pinned modules under a distinct package with local dependency fallback.
    package = types.ModuleType("d5_g07_pinned")
    package.__path__ = [str(SNAPSHOT), str(REPO / SRC)]
    sys.modules[package.__name__] = package
    old_direct = importlib.import_module("d5_g07_pinned.interpreters")
    old_modes = importlib.import_module("d5_g07_pinned.llm_arm2")
    from server_guard.d5_cases import ALL_CASES
    from server_guard.d5_eval import FixedChat, digest, evaluate, reply_dict, validate_frozen_datasets
    from server_guard.llm_arm2 import DirectInterpreter, HybridInterpreter

    validate_frozen_datasets()
    cases = {c.case_id: c for c in ALL_CASES}
    bundle = build_plan()
    for job in bundle.plan["jobs"]:
        case = bundle.cases[job["case_id"]]
        today = date.fromisoformat(case["today"])
        prompt = old_direct.llm_prompt(case["text"], today, version=2) if job["mode"] == "direct" \
            else old_modes.hybrid_prompt(case["text"], today)
        if prompt != bundle.originals[job["job_id"]]:
            raise ValueError(f"pinned prompt mismatch: {job['job_id']}")
    report = json.loads(next((INPUTS / "g07").glob("*성공*")).read_bytes())
    checked = 0
    fields = ("status", "actual_reply", "per_field_result", "comparison_values",
              "intentMatchResult", "slotMatchResult", "endToEndResult", "raw_diagnostics")
    for group in report["reports"].values():
        for row in group["rows"]:
            meta = row["metadata"]
            raw = row["raw_output"]
            if not meta["raw_replayable"] or digest(raw) != meta["raw_sha256"]:
                raise ValueError(f"missing exact G07 response: {meta['job_id']}")
            case = cases[row["case_id"]]
            mode = meta["mode"]
            old = old_modes.DirectInterpreter if mode == "direct" else old_modes.HybridInterpreter
            new = DirectInterpreter if mode == "direct" else HybridInterpreter
            old_reply = old(FixedChat(raw)).interpret(case.text, case.today)
            new_reply = new(FixedChat(raw)).interpret(case.text, case.today)
            if reply_dict(old_reply) != reply_dict(new_reply):
                raise ValueError(f"G07 conversion mismatch: {meta['job_id']}")

            class Recorded:
                def get(self, _):
                    return new_reply, raw, {"mode": mode, "raw_available": True}

            actual = evaluate((case,), Recorded())["rows"][0]
            if any(row[k] != actual[k] for k in fields):
                raise ValueError(f"G07 score mismatch: {meta['job_id']}")
            checked += 1
    if checked != 132:
        raise ValueError("incomplete G07 replay")
    return dict(definitions=sum(map(len, DEFINITIONS.values())), prompt_comparisons=len(bundle.sent),
                historical_reply_and_score=checked, score_differences=0)


if __name__ == "__main__":
    print(json.dumps({"originals": prepare(), "verification": verify_program()},
                     ensure_ascii=False, indent=2))
