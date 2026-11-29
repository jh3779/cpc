"""Freeze slot receipts and exercise the full official-corpus plan with no HTTP."""
from argparse import ArgumentParser
import json
from pathlib import Path
import os

from guarded_capture import (
    A4, CAP, MAX, ROUNDS, Ledger, authorize, canon, capture, inspect_root, read,
    root_for_sample, save, validate_plan,
)
from offline_reports import a5_report, match_a3

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--approval-template", type=Path, required=True)
    parser.add_argument("--a5-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    assert all(key not in os.environ for key in ("OPENAI_API_KEY", "AWS_ACCESS_KEY_ID",
                                                 "GCP_CREDENTIALS", "GOOGLE_APPLICATION_CREDENTIALS"))
    plan = validate_plan(read(args.plan), full=True)
    approval = read(args.approval_template)
    approval["plan_sha256"] = canon(plan)
    try:
        authorize(plan, approval)
    except ValueError as exc:
        assert str(exc) == "execution_gate_not_confirmed"
    else:
        raise AssertionError("unapproved_template_accepted")

    output = args.output_dir
    output.mkdir(exist_ok=False)
    ledger_path = output / "mock-only.sqlite"
    ledger = Ledger(ledger_path, plan, "synthetic_stub")
    slots = []
    for track_sample in plan["samples"]:
        track = track_sample["track"]
        sample_id = track_sample["sample_id"]
        root = root_for_sample(track_sample, args.a5_root)
        inp, prompt_hash, eligibility, prompt = inspect_root(root)
        assert (inp, prompt_hash, eligibility) == (
            track_sample["input_sha256"], track_sample["prompt_hash"], track_sample["eligibility"]
        )
        if track == "A5" and prompt is not None:
            payload = json.loads(prompt.split("DATA_JSON:\n", 1)[1])
            for source in payload["files"]:
                path = (root / source["path"]).resolve(strict=True)
                assert path.is_relative_to(root.resolve())
                assert source["content"] == path.read_text(encoding="utf-8")
        for round_no in ROUNDS:
            ledger = Ledger(ledger_path, plan, "synthetic_stub")
            capture(ledger, track, sample_id, round_no, prompt, lambda *_: {
                "status": "received", "response_model": "fixture-v1", "response": {"suggestions": []},
            })
            slots.append({"track": track, "sample_id": sample_id, "round_no": round_no,
                          "input_sha256": inp, "prompt_sha256": prompt_hash, "eligibility": eligibility})

    stats = ledger.stats()
    assert stats["logical_slots_reserved"] == len(slots) == MAX
    assert all(stats["tracks"][track] <= limit for track, limit in CAP.items())
    assert stats["tracks"]["A4"] == len(A4) * len(ROUNDS)
    assert stats["http_attempts_reserved"] + stats["no_call"] == MAX
    assert stats["request_boundary_entries"] == stats["provider_responses"] == 0
    profiles, diagnostics = a5_report(plan, ledger, args.a5_root)
    reuse = match_a3(plan, ledger)
    save(output / "a5_profiles.json", profiles)
    save(output / "a5_diagnostics.json", diagnostics)
    save(output / "a3_reuse_candidates.json", reuse)
    save(output / "counts.json", stats)
    save(output / "slot_plan.json", {"plan_sha256": canon(plan), "slots": slots})
    print(json.dumps(stats))

if __name__ == "__main__":
    main()
