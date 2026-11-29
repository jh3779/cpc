"""Keyless diagnostic replay only. No API client, no official gold assumptions.
Use only reviewed synthetic projects and owner-recorded responses.
Run with PYTHONPATH pointing at the frozen analyzer or integrated team repo.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import json
from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import ALLOWED_FIELDS, suggest_profile
from server_guard.analyzer import merge_with_report
from profile_replay import ProfileReplay, prompt_hash


def values(profile):
    out = {}
    for name in ALLOWED_FIELDS:
        value = profile
        for part in name.split('.'):
            value = getattr(value, part)
        out[name] = value
    return out


def replay_one(root: Path, record: dict | None, *, sample_id: str, round_no: int):
    """One round. Invalid/missing recordings never count as a successful replay."""
    if type(round_no) is not int or round_no not in (1, 2, 3):
        raise ValueError('invalid_round')
    if record is not None:
        if record.get('sample_id') != sample_id or record.get('round_no') != round_no:
            raise ValueError('record_identity_mismatch')
        for key in ('model','model_version','called_at','prompt_hash'):
            if key == 'model_version' and record.get('status') == 'call_failed' and record.get(key) is None:
                continue
            if not isinstance(record.get(key), str) or not record[key].strip():
                raise ValueError('missing_record_metadata:' + key)
        datetime.fromisoformat(record['called_at'])
    calls = []
    def inject(prompt):
        calls.append(prompt_hash(prompt))
        if record is None:
            raise ValueError('missing_record')
        return ProfileReplay([record])(prompt)
    rule = analyze_rules(root)
    proposal = suggest_profile(root, rule, inject)
    merged = merge_with_report(rule, proposal)
    if calls and (record is None or calls != [record['prompt_hash']]):
        replay_status = 'invalid_record'
    elif not calls and record is not None:
        replay_status = 'unused_record'
    elif calls and proposal.status != 'received':
        replay_status = 'recorded_or_replay_failure'
    elif calls:
        replay_status = 'replayed'
    else:
        replay_status = 'no_call:' + proposal.status
    a,b = values(rule),values(merged.profile)
    return dict(sample_id=sample_id, round_no=round_no, replay_status=replay_status,
                logical_calls=len(calls), prompt_hash=proposal.prompt_hash,
                model=record.get('model') if record else None,
                model_version=record.get('model_version') if record else None,
                called_at=record.get('called_at') if record else None,
                rule=asdict(rule), combined=asdict(merged.profile),
                proposal_status=proposal.status, merge_status=merged.status,
                accepted=[asdict(x) for x in merged.accepted], rejected=merged.rejected,
                # Raw diagnostic observations only; no causal classification or scoring.
                # Keep paths and reason codes, never file contents in these new fields.
                target_fields=list(proposal.target_fields),
                skipped_files=[{'path': path, 'reason': reason}
                               for path, reason in proposal.skipped_files],
                transmitted_files=[f.path for f in proposal.files],
                remaining_unknown_fields=[k for k in proposal.target_fields
                                          if b[k] == 'unknown'],
                known_changed=[k for k in a if a[k]!='unknown' and a[k]!=b[k]],
                unknown_filled=[k for k in a if a[k]=='unknown' and b[k]!='unknown'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('project',type=Path)
    p.add_argument('--sample-id',required=True)
    p.add_argument('--round',type=int,choices=(1,2,3),required=True)
    p.add_argument('--record',type=Path,help='One reviewed JSON record; omit only for no-call cases')
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--reviewed-synthetic',action='store_true',required=True)
    a=p.parse_args()
    record=json.loads(a.record.read_text(encoding='utf-8')) if a.record else None
    result=replay_one(a.project.resolve(strict=True),record,sample_id=a.sample_id,round_no=a.round)
    with a.output.open('x',encoding='utf-8') as f:
        json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)
    return 0 if result['replay_status']=='replayed' or result['replay_status'].startswith('no_call:') else 1

if __name__=='__main__':
    raise SystemExit(main())
