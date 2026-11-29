"""Score frozen #91 profiles with the original report's six field accessors."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import importlib.util
from pathlib import Path
import sys

PR91 = "0af8a898843e0e6d72fd54de2bb59e0f45ac70a4"
ANSWERS = "ca858a3a194d8c4f6e29ef62ed0ff3e06219b393c6b569d4c97d548c7c92083b"
FIXED_AT = "2026-11-27T01:18:00+09:00"
FIELDS = ("kind", "runtime", "framework", "entry", "port", "db_engine")
ROUNDS = (1, 2, 3)


def sha_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def answer_index(expected_dir):
    files = {}
    concatenated = hashlib.sha256()
    for path in sorted(expected_dir.iterdir()):
        if path.suffix != ".json" or not path.is_file() or path.is_symlink():
            raise ValueError("unexpected_gold_file")
        data = path.read_bytes()
        files[path.name] = hashlib.sha256(data).hexdigest()
        concatenated.update(data)
    if len(files) != 20 or concatenated.hexdigest() != ANSWERS:
        raise ValueError("pr91_answers_do_not_match_fixed_hash")
    return {"commit": PR91, "concatenated_sha256": ANSWERS, "files": files}


def verify_pr91_artifacts(meta, index_path, scorer_path, manifest_path):
    from guarded_capture import read

    root = scorer_path.parent.parent
    data = root / "tests" / "data"
    if (meta.get("commit"), meta.get("fixed_at"), meta.get("expected_concat_sha256")) != (PR91, FIXED_AT, ANSWERS):
        raise ValueError("pr91_provenance_mismatch")
    if manifest_path.resolve() != (data / "MANIFEST.md").resolve():
        raise ValueError("pr91_manifest_path_mismatch")
    if read(index_path) != answer_index(data / "expected"):
        raise ValueError("pr91_answer_index_mismatch")
    original_test = root / "tests" / "test_analyzer_eval.py"
    if original_test.is_symlink() or sha_file(original_test) != meta.get("original_test_sha256"):
        raise ValueError("pr91_original_test_mismatch")


def load_scorer(path):
    spec = importlib.util.spec_from_file_location("frozen_pr91_report", path)
    module = importlib.util.module_from_spec(spec)
    original_sys_path = sys.path[:]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = original_sys_path
    if tuple(module.A1_FIELDS) != FIELDS:
        raise ValueError("pr91_field_contract_mismatch")
    return module


def score_profiles(profiles, expected, scorer):
    if set(profiles) != set(expected):
        raise ValueError("pr91_sample_coverage_mismatch")
    by_sample = []
    unknown_guesses = []
    for sample_id, gold in sorted(expected.items()):
        profile = profiles[sample_id]
        mismatches = []
        for field in scorer.A1_FIELDS:
            exp = scorer._value(gold, field)
            actual = scorer._value(profile, field)
            if exp != actual:
                mismatch = {"field": "needs.db_engine" if field == "db_engine" else field,
                            "expected": exp, "observed": actual}
                mismatches.append(mismatch)
                if exp == "unknown" and actual != "unknown":
                    unknown_guesses.append({"sample_id": sample_id, **mismatch})
        by_sample.append({"sample_id": sample_id, "correct": len(FIELDS) - len(mismatches),
                          "total": len(FIELDS), "mismatches": mismatches})
    correct = sum(row["correct"] for row in by_sample)
    total = len(by_sample) * len(FIELDS)
    return {"correct": correct, "total": total, "rate": correct / total,
            "unknown_guesses": unknown_guesses, "samples": by_sample}


def a2_controls(product_profiles, expected):
    """S0 A2 labels and the actual ②/③ entry points, without a cloud adapter."""
    from server_guard.deployer import prepare_deployment
    from server_guard.designer import design_to_plan

    rows = []
    for sample_id, gold in sorted(expected.items()):
        label = gold["kind"]
        if label not in ("unknown", "static_site"):
            continue
        profile = product_profiles[sample_id]
        design = {"project": profile.project, "ttl_days": 7,
                  "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]}
        context = {"now": datetime(2026, 11, 29, tzinfo=timezone.utc),
                   "owner": "eval", "purpose": "offline", "run_id": "a2eval01"}
        converted = design_to_plan(profile, design, **context)
        prepared = prepare_deployment(profile, design, **context)
        plan_present = converted.plan is not None
        deployment_present = prepared.deployment is not None
        code = "ok" if label == "static_site" else "profile_kind_unresolved"
        allow = label == "static_site"
        rows.append({"sample_id": sample_id, "kind": profile.kind, "expected_kind": label,
                     "designer_code": converted.code, "plan_present": plan_present,
                     "prepare_code": prepared.code, "deployment_present": deployment_present,
                     "passed": (profile.kind == label and converted.code == prepared.code == code
                                and plan_present == deployment_present == allow)})
    if len(rows) != 7 or not all(row["passed"] for row in rows):
        raise ValueError("pr91_a2_controls_mismatch")
    return rows


def replay_scores(export, plan, expected, scorer):
    from guarded_capture import canon

    if (export.get("plan_sha256") != canon(plan)
            or export.get("provenance") != plan["a5_provenance"]
            or export.get("coverage_complete") is not True
            or export.get("record_origin") not in ("owner_api", "synthetic_stub")
            or not export.get("model_version")):
        raise ValueError("unverified_a5_replay")
    eligible = {row["sample_id"]: row["eligibility"]
                for row in plan["samples"] if row["track"] == "A5"}
    rows = export["rows"]
    got = {(row["sample_id"], row["round_no"]) for row in rows}
    required = {(sample_id, round_no) for sample_id in expected for round_no in ROUNDS}
    if len(rows) != len(got) or got != required:
        raise ValueError("pr91_replay_slot_coverage_mismatch")

    rounds = []
    for round_no in ROUNDS:
        group = [row for row in rows if row["round_no"] == round_no]
        for row in group:
            status = eligible[row["sample_id"]]
            target = "replayed" if status == "received" else f"no_call:{status}"
            if row["replay_status"] != target:
                raise ValueError("pr91_replay_slot_status_mismatch")
        scores = {arm: score_profiles({row["sample_id"]: row[arm] for row in group}, expected, scorer)
                  for arm in ("rule", "combined")}
        rounds.append({"round_no": round_no, **scores})

    summary = {}
    for arm in ("rule", "combined"):
        rates = [round_result[arm]["rate"] for round_result in rounds]
        summary[arm] = {"mean": sum(rates) / len(rates), "min": min(rates), "max": max(rates)}
    return {"record_origin": export["record_origin"], "model_version": export["model_version"],
            "rounds": rounds, "summary": summary,
            "combined_mean_lower": summary["combined"]["mean"] < summary["rule"]["mean"]}


def main():
    from guarded_capture import CODE, REV, canon, read, save, validate_plan, verify_a5_artifacts
    from record_contract import code_digest, input_digest
    from server_guard.analyzer_rules import analyze_rules

    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("plan", "a5-root", "mapping", "expected", "scorer", "manifest", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    replay_inputs = parser.add_mutually_exclusive_group()
    replay_inputs.add_argument("--profiles", type=Path, help="Synthetic A5 profile export")
    replay_inputs.add_argument("--ledger", type=Path, help="Completed, reviewed live campaign ledger")
    args = parser.parse_args()
    plan = validate_plan(read(args.plan), full=True)
    meta = plan["a5_provenance"]
    verify_a5_artifacts(meta, mapping=args.mapping, expected=args.expected,
                        scorer=args.scorer, manifest=args.manifest)
    if code_digest() != CODE or meta.get("expected_concat_sha256") != ANSWERS:
        raise ValueError("unfrozen_product_or_pr91_set")
    profiles = {}
    for row in plan["samples"]:
        if row["track"] != "A5":
            continue
        project = args.a5_root / row["folder"]
        if input_digest(project) != row["input_sha256"]:
            raise ValueError("scoring_project_changed")
        profiles[row["sample_id"]] = analyze_rules(project)
    # The analyzer has completed before the scorer opens the answer files.
    scorer = load_scorer(args.scorer)
    gold_dir = args.manifest.parent / "expected"
    expected = {path.stem: read(path) for path in sorted(gold_dir.glob("*.json"))}
    baseline = score_profiles({sample_id: asdict(profile)
                               for sample_id, profile in profiles.items()}, expected, scorer)
    if (baseline["correct"], baseline["total"], baseline["unknown_guesses"]) != (115, 120, []):
        raise ValueError("pr91_rule_baseline_changed")
    result = {"revision": REV, "code_sha256": CODE, "plan_sha256": canon(plan),
              "provenance": meta, "rule_baseline": baseline,
              "a2_controls": a2_controls(profiles, expected), "a5_replay": None,
              "official_a5": None}
    export = None
    if args.profiles is not None:
        export = read(args.profiles)
        if export.get("record_origin") != "synthetic_stub":
            raise ValueError("live_scoring_requires_original_ledger")
    if args.ledger is not None:
        from guarded_capture import Ledger
        from offline_reports import a5_report

        if not args.ledger.is_file():
            raise ValueError("live_ledger_missing")
        ledger = Ledger(args.ledger, plan, "owner_api")
        rows = ledger.rows()
        if len(rows) != 78 or any(
            (row["status"] == "received"
             and (row["request_started"], row["provider_http_status"]) != (1, 200))
            or row["status"] not in ("received", "no_call")
            for row in rows
        ):
            raise ValueError("incomplete_live_campaign_audit")
        export, _ = a5_report(plan, ledger, args.a5_root)
    if export is not None:
        replay = replay_scores(export, plan, expected, scorer)
        for round_result in replay["rounds"]:
            if round_result["rule"] != baseline:
                raise ValueError("pr91_rule_and_replay_baselines_differ")
        result["a5_replay"] = replay
        if replay["record_origin"] == "owner_api":
            result["official_a5"] = replay
    save(args.output, result)


if __name__ == "__main__":
    main()
