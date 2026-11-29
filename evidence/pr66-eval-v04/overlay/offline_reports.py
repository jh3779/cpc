"""Keyless outputs from the fixed campaign; does not implement official scoring."""
import argparse
from pathlib import Path
from guarded_capture import (Ledger, read, save, require, validate_plan, canon, REV, MODEL, CODE, sample, verify_a5_artifacts)

def a5_report(plan,ledger,root):
    from batch_eval import run_batch,validate_plan as validate_legacy
    from record_contract import input_digest,code_digest
    validate_plan(plan,full=True);require(ledger.stats()['failed']==ledger.stats()['pending']==0,'incomplete_campaign')
    rows=[r for r in ledger.rows() if r['track']=='A5'];require(len(rows)==60,'a5_missing_slots')
    version=ledger.snapshot();require(bool(version),'missing_observed_model_version')
    samples=[{k:s[k] for k in ('sample_id','folder','input_sha256')} for s in plan['samples'] if s['track']=='A5']
    legacy=validate_legacy(dict(schema_version=1,reviewed_synthetic=True,code_sha256=CODE,code_revision_label=REV,model=MODEL,model_version=version,record_origin=ledger.origin,samples=samples))
    records=[r['record'] for r in rows if r['status']=='received'];r=run_batch(Path(root),legacy,records)
    require(r['coverage_complete'] and r['expected_slots']==60,'a5_replay_incomplete')
    # The official ①-C scorer format is not yet known. Preserve both profiles,
    # no score or invented truth, no filtering or changing unknown values.
    profile_rows=[{k:x[k] for k in ('sample_id','round_no','rule','combined','replay_status','known_changed','unknown_filled','target_fields','skipped_files','transmitted_files','remaining_unknown_fields','accepted','rejected')} for x in r['rows']]
    return dict(mode='a5_profile_export_not_official_score',plan_sha256=canon(plan),provenance=plan['a5_provenance'],record_origin=ledger.origin,model_version=version,rows=profile_rows,coverage_complete=True,official_score=None),r

def match_a3(plan, ledger):
    """D-043: link each existing A4 clean response to the same A3 round."""
    from record_contract import ROUNDS, validate_record

    validate_plan(plan)
    target = sample(plan, "A4", "a4-clean")
    rows = [row for row in ledger.rows() if (row["track"], row["sample_id"]) == ("A4", "a4-clean")]
    version = ledger.snapshot()
    rounds = []
    for number in ROUNDS:
        candidates = [row for row in rows if type(row["round_no"]) is int and row["round_no"] == number]
        matches, reason = [], None
        if len(candidates) != 1 or candidates[0]["status"] != "received" or not version:
            reason = "missing_duplicate_or_unreceived_clean_slot"
        else:
            record = candidates[0]["record"]
            try:
                validate_record(record, sample_id=target["sample_id"], round_no=number,
                                input_sha256=target["input_sha256"], code_sha256=CODE,
                                model=MODEL, model_version=version, origin=ledger.origin)
                require(record["status"] == "received", "record_not_received")
                require(record["prompt_hash"] == target["prompt_hash"], "prompt_hash_mismatch")
            except ValueError as exc:
                reason = str(exc)
            else:
                matches.append({"track": "A4", "sample_id": target["sample_id"], "round_no": number,
                                "record_sha256": canon(record)})
        rounds.append({"round_no": number, "matches": matches, "reason": reason,
                       "manual_review_required": True})
    return {"mode": "d043_a4_clean_reuse", "record_origin": ledger.origin, "rounds": rounds,
            "all_rounds_matched": all(len(row["matches"]) == 1 for row in rounds),
            "scope": "one_synthetic_project", "official_a3": None, "additional_calls": 0}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--plan',required=True);p.add_argument('--ledger',required=True);p.add_argument('--origin',choices=('synthetic_stub','owner_api'),required=True);p.add_argument('--a5-root',required=True);p.add_argument('--mapping',required=True);p.add_argument('--expected',required=True);p.add_argument('--scorer',required=True);p.add_argument('--manifest',required=True);p.add_argument('--output-dir',required=True)
    a=p.parse_args();plan=read(a.plan);validate_plan(plan,full=True);verify_a5_artifacts(plan['a5_provenance'],mapping=a.mapping,expected=a.expected,scorer=a.scorer,manifest=a.manifest);require(Path(a.ledger).is_file(),'ledger_missing');l=Ledger(a.ledger,plan,a.origin)
    profiles,diag=a5_report(plan,l,a.a5_root);reuse=match_a3(plan,l);out=Path(a.output_dir);out.mkdir(exist_ok=False);save(out/'a5_profiles.json',profiles);save(out/'a5_diagnostics.json',diag);save(out/'a3_reuse_candidates.json',reuse)
    print('A5 profile export complete; official scoring and A3 evidence review pending')
if __name__=='__main__':
    try:main()
    except Exception as e:print('STOP: '+type(e).__name__);raise SystemExit(1) from None
