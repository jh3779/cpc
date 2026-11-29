"""Build candidate-only #65 jobs from verified D5 inputs."""
import hashlib
import json
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
WORKSPACE = REPO.parent
INPUTS = WORKSPACE / "inputs"
SNAPSHOT = WORKSPACE / "snapshot/code/server_guard/src/server_guard"
BASE = "1f3c37079b1bfb41785cc01342a63985e8cd0551"
PIN = "2225d21debae65fa9439c4f2cf3b780acc2b999a"
SOURCE = "f586fce69f6b54f9750193ef955037540bc8cb92"
MANIFEST_SHA = "42a7778b8284fc15ced8e4d482687325855a4713943ea5edb21d8762cce038f3"
CAPS = {"base": 360, "dev": 96}
SET_NAMES = {"base": "REG-30", "dev": "DEV-REG24"}
MODES = ("direct", "hybrid")
MODEL = "d5-65-synthetic"
SETTINGS = {"max_completion_tokens": 1024}
ALIASES = {"설정 파일": "설정"}
BASE_IDS = (
    *(f"A{i:02}" for i in range(1, 17)), *(f"B{i:02}" for i in range(1, 7)),
    "G02", "G09", "G10", "H16", "H22", "H24", "I01", "I02",
)

sys.path.insert(0, str(REPO / "code/server_guard/src"))
import server_guard

server_guard.__path__.append(str(SNAPSHOT))
from server_guard.interpreters import llm_prompt
from server_guard.llm_arm2 import hybrid_prompt


def sha(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha(canonical(value))


def load_sources():
    manifest_bytes = (INPUTS / "manifest.json").read_bytes()
    if sha(manifest_bytes) != MANIFEST_SHA:
        raise ValueError("baseline manifest changed")
    manifest = json.loads(manifest_bytes)
    dataset = next(row for row in manifest["files"] if row["path"].startswith("D5-시험데이터"))
    original = (INPUTS / dataset["path"]).read_bytes()
    if sha(original) != dataset["sha256"]:
        raise ValueError("baseline dataset changed")
    for entry in manifest["snapshot_files"]:
        if "/src/" in entry["path"]:
            path = SNAPSHOT / Path(entry["path"]).name
            if sha(path.read_bytes()) != entry["sha256"]:
                raise ValueError("baseline snapshot changed")
    source = json.loads(original)
    originals = {c["case_id"]: c for rows in source["datasets"].values() for c in rows}
    if len(originals) != 61:
        raise ValueError("baseline dataset size changed")
    draft = json.loads((HERE / "candidate.json").read_bytes())
    base_cases = [originals[case_id] for case_id in BASE_IDS]
    return draft, base_cases, dataset["sha256"]


def prompts(case, mode, arm, instructions):
    text = case["text"]
    today = date.fromisoformat(case["today"])
    original = llm_prompt(text, today, version=2) if mode == "direct" else hybrid_prompt(text, today)
    tail = f"<reply>{text}</reply>"
    if "<reply>" in text or "</reply>" in text or not original.endswith(tail):
        raise ValueError("invalid user input boundary")
    head = original[:-len(tail)]
    if arm == "E00":
        return original, original
    direct07, hybrid07, direct08, hybrid08 = instructions
    if mode == "direct":
        markers = (
            ("preserve는 남겨 달라는 대상 명사만", direct07),
            ("지금 끄라면 stop_now", direct08),
        )
        for marker, instruction in markers:
            if head.count(marker) != 1:
                raise ValueError("unexpected direct prompt structure")
            head = head.replace(marker, instruction + " " + marker, 1)
    else:
        head += hybrid07 + "\n" + hybrid08 + "\n"
    return original, head + tail


def build_plan():
    draft, originals_base, source_hash = load_sources()
    overrides = draft["gold_overrides"]
    if set(overrides) != {"G02", "A06", "A13"}:
        raise ValueError("unexpected T4 candidate scope")
    base = [
        dict(case, expected=dict(case["expected"], preserve=overrides[case["case_id"]]))
        if case["case_id"] in overrides else case
        for case in originals_base
    ]
    jobs = []
    sent = {}
    originals = {}
    cases = {}
    for stage, dataset in (("base", base), ("dev", draft["cases"])):
        cases.update((case["case_id"], case) for case in dataset)
        for run in range(3 if stage == "base" else 1):
            for index, case in enumerate(dataset):
                case_id = case["case_id"]
                for mode_index, mode in enumerate(MODES):
                    arms = ("E00", "E78")
                    if (run + index + mode_index) % 2:
                        arms = arms[::-1]
                    for arm in arms:
                        job_id = f"{stage}:{SET_NAMES[stage]}:{arm}:{mode}:{run}:{case_id}"
                        original, prompt = prompts(case, mode, arm, draft["prompts"])
                        sent[job_id] = prompt
                        originals[job_id] = original
                        jobs.append(dict(job_id=job_id, stage=stage, set=SET_NAMES[stage], arm=arm,
                                         mode=mode, run_id=run, case_id=case_id, today=case["today"],
                                         rubric="RP" if case["expected"] is None else "strict",
                                         original_prompt_sha256=sha(original), sent_prompt_sha256=sha(prompt)))
    if len(jobs) != sum(CAPS.values()) or len(sent) != len(jobs):
        raise ValueError("invalid job count or duplicate job ID")
    plan = dict(experiment="d5-65-mock", approval="ED-04e mock only", model=MODEL, settings=SETTINGS,
                source_commit=BASE, g07_commit=PIN, dataset_commit=SOURCE, dataset_sha256=source_hash,
                baseline_manifest_sha256=MANIFEST_SHA, candidate_sha256=digest(draft),
                evaluation_cases_sha256=digest(cases),
                requirements_sha256=sha((HERE / "requirements.json").read_bytes()),
                contract={"version": "mock-T4-candidate-v1", "aliases": ALIASES, "official": False},
                runner={p.name: sha(p.read_bytes()) for p in sorted(HERE.glob("*.py"))
                        if not p.name.startswith("test_")},
                caps=CAPS, jobs=jobs)
    return SimpleNamespace(plan=plan, identity=digest(plan), cases=cases, sent=sent, originals=originals,
                           draft=draft)
