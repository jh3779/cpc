"""Offline 3-round diagnostic runner, no official scoring or actual calls.
Use reviewed synthetic project directories only. Owner-record labels are not proof.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import stat
from record_contract import (ROUNDS, SCHEMA, input_digest, code_digest, record_key,
                             validate_record, valid_id, valid_hash, nonempty, _check_path, canonical_hash)
from replay_eval import replay_one


def _read_json(path):
    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError('duplicate_json_key')
            result[k] = v
        return result
    def bad_constant(_):
        raise ValueError('non_json_constant')
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=pairs,
                      parse_constant=bad_constant)


def validate_plan(plan):
    if not isinstance(plan, dict) or type(plan.get('schema_version')) is not int or plan['schema_version'] != SCHEMA:
        raise ValueError('invalid_plan_schema')
    if not valid_hash(plan.get('code_sha256')) or not nonempty(plan.get('code_revision_label')):
        raise ValueError('invalid_code_identity')
    if not nonempty(plan.get('model')) or not nonempty(plan.get('model_version')) or plan.get('record_origin') not in ('synthetic_stub','owner_api'):
        raise ValueError('invalid_model_plan')
    if plan.get('reviewed_synthetic') is not True:
        raise ValueError('synthetic_review_required')
    samples = plan.get('samples')
    if not isinstance(samples, list) or not samples:
        raise ValueError('missing_samples')
    ids, folders = set(), set()
    for s in samples:
        if not isinstance(s, dict) or set(s) != {'sample_id','folder','input_sha256'} or not valid_id(s['sample_id']) or not valid_id(s['folder']) or not valid_hash(s['input_sha256']):
            raise ValueError('invalid_sample')
        if s['sample_id'] in ids or s['folder'] in folders:
            raise ValueError('duplicate_sample_or_folder')
        ids.add(s['sample_id']); folders.add(s['folder'])
    return plan


def run_batch(projects_root, plan, records):
    validate_plan(plan)
    if not isinstance(records, list):
        raise ValueError('records_must_be_list')
    if code_digest() != plan['code_sha256']:
        raise ValueError('code_fingerprint_mismatch')
    projects_root = Path(projects_root)
    if not stat.S_ISDIR(_check_path(projects_root).st_mode):
        raise ValueError('invalid_projects_root')
    expected = {(s['sample_id'], r) for s in plan['samples'] for r in ROUNDS}
    indexed, issues, rows = defaultdict(list), [], []
    for idx, rec in enumerate(records):
        try:
            key = record_key(rec)
        except ValueError:
            issues.append({'index': idx, 'reason': 'invalid_record_identity'})
            continue
        if key not in expected:
            issues.append({'index': idx, 'reason': 'unexpected_record_identity'})
            continue
        indexed[key].append(rec)
    for s in plan['samples']:
        root = projects_root / s['folder']
        for round_no in ROUNDS:
            sample_id = s['sample_id']; key = (sample_id, round_no)
            row = dict(sample_id=sample_id, round_no=round_no)
            matches = indexed[key]
            try:
                if input_digest(root) != s['input_sha256']:
                    raise ValueError('input_fingerprint_mismatch')
                if len(matches) > 1:
                    raise ValueError('duplicate_record')
                rec = matches[0] if matches else None
                if rec is not None:
                    validate_record(rec, sample_id=sample_id, round_no=round_no,
                        input_sha256=s['input_sha256'], code_sha256=plan['code_sha256'],
                        model=plan['model'], model_version=plan['model_version'], origin=plan['record_origin'])
                result = replay_one(root, rec, sample_id=sample_id, round_no=round_no)
                if input_digest(root) != s['input_sha256']:
                    raise ValueError('input_changed_during_replay')
                status = result['replay_status']
                if status == 'invalid_record':
                    reason = 'missing_required_record' if rec is None else 'prompt_hash_mismatch'
                elif status == 'recorded_or_replay_failure':
                    reason = 'recorded_call_failed' if rec and rec['status']=='call_failed' else 'replay_failure'
                elif status == 'unused_record':
                    reason = 'unexpected_record_for_no_call'
                else:
                    reason = None
                row.update(result, reason=reason, input_sha256=s['input_sha256'],
                           record_status=rec['status'] if rec else None,
                           record_error_type=rec.get('error_type') if rec else None,
                           raw_response=rec.get('response') if rec else None)
            except (ValueError, OSError, RuntimeError) as exc:
                # Avoid dumping file content, OS paths, raw exception text.
                reason = str(exc) if isinstance(exc, ValueError) and str(exc).replace('_','').isalnum() else type(exc).__name__
                row.update(replay_status='invalid_record_or_input', reason=reason)
            rows.append(row)
    if code_digest() != plan['code_sha256']:
        raise ValueError('code_changed_during_replay')
    def usable(row):
        return row['replay_status']=='replayed' or row['replay_status'] in ('no_call:no_targets','no_call:no_safe_files')
    rounds=[]
    for n in ROUNDS:
        group=[r for r in rows if r['round_no']==n]
        rounds.append(dict(round_no=n, expected=len(group), usable=sum(usable(r) for r in group),
            status_counts=dict(Counter(r['replay_status'] for r in group)),
            known_changed_count=sum(len(r.get('known_changed',[])) for r in group),
            unknown_filled_count=sum(len(r.get('unknown_filled',[])) for r in group)))
    return dict(schema_version=SCHEMA, mode='offline_diagnostic_not_official',
        code_sha256=plan['code_sha256'], code_revision_label=plan['code_revision_label'],
        plan_sha256=canonical_hash(plan), records_sha256=canonical_hash(records),
        record_origin=plan['record_origin'], expected_slots=len(expected),
        usable_slots=sum(usable(r) for r in rows),
        coverage_complete=not issues and all(usable(r) for r in rows),
        record_issues=issues, status_counts=dict(Counter(r['replay_status'] for r in rows)),
        rounds=rounds, rows=rows, official_score=None)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('projects_root',type=Path);p.add_argument('--plan',type=Path,required=True)
    p.add_argument('--records',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--reviewed-synthetic',action='store_true',required=True)
    a=p.parse_args()
    # Output must be new and outside all input directories.
    root=a.projects_root.resolve(); out=a.output.resolve()
    if out.is_relative_to(root):
        p.error('output must be outside projects_root')
    report=run_batch(a.projects_root,_read_json(a.plan),_read_json(a.records))
    with a.output.open('x',encoding='utf-8') as f:
        json.dump(report,f,ensure_ascii=False,indent=2,allow_nan=False)
    return 0 if report['coverage_complete'] else 1

if __name__=='__main__':
    raise SystemExit(main())
