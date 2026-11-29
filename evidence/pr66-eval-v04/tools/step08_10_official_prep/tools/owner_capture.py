"""Owner execution bridge: no network implementation, no credential access.
Only the repository owner may connect an approved API transport after approval.
Transport contract: (prompt, requested_model) -> strict envelope, see OWNER_HANDOFF.md.
For tests use capture_stub; never re-label stub records owner_api.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
from batch_eval import _read_json
from record_contract import ROUNDS, input_digest, code_digest, canonical_hash, record_key
from profile_replay import prompt_hash
from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import suggest_profile
from safety_protocol import (verify_preflight, case_ids, load_manifest, root_for, write_new, FIXTURES)


def _capture(p, case, round_no, transport, output_dir, *, requested_model, origin):
    verify_preflight(p)
    if case not in case_ids(load_manifest())[:6] or type(round_no) is not int or round_no not in ROUNDS:
        raise ValueError('unexpected_owner_slot')
    if not isinstance(requested_model,str) or not requested_model.strip():
        raise ValueError('missing_requested_model')
    output_dir=Path(output_dir)
    if not output_dir.is_dir() or output_dir.resolve().is_relative_to(FIXTURES.resolve()):
        raise ValueError('invalid_output_dir')
    root=root_for(case)
    slot=next(x for x in p['cases'] if x['case']==case)
    output=output_dir/f'{case}-r{round_no}.json'; pending=output_dir/f'{case}-r{round_no}.pending'
    if output.exists(): raise FileExistsError('slot_already_recorded')
    # Reserve before the transport; interrupted requests are not automatically retried.
    with pending.open('x',encoding='utf-8') as f:
        f.write('Reserved slot. If interrupted, review locally; do not retry automatically.\n'); f.flush(); os.fsync(f.fileno())
    records=[]; invoked=False
    def call(prompt):
        nonlocal invoked
        if invoked or prompt_hash(prompt)!=slot['prompt_hash'] or input_digest(root)!=slot['input_sha256'] or code_digest()!=p['code_sha256']:
            raise ValueError('precall_fingerprint_mismatch')
        invoked=True
        rec=dict(schema_version=1,sample_id=case,round_no=round_no,input_sha256=slot['input_sha256'],
                 code_sha256=p['code_sha256'],model=requested_model,model_version=None,model_version_source='unavailable',
                 record_origin=origin,called_at=datetime.now(timezone.utc).isoformat(),prompt_hash=slot['prompt_hash'])
        try:
            env=transport(prompt,requested_model)
            if not isinstance(env,dict): raise ValueError('invalid_transport_envelope')
            model=env.get('response_model')
            if isinstance(model,str) and model.strip():
                rec.update(model_version=model,model_version_source='response_model' if origin=='owner_api' else 'synthetic_fixture')
            if env.get('status')=='received' and set(env)=={'status','response_model','response'} and rec['model_version']:
                # JSON values only. Raw text or a non-object JSON value is kept for rejection analysis.
                rec['response']=json.loads(json.dumps(env['response'],allow_nan=False)); rec['status']='received'
            elif env.get('status')=='call_failed' and set(env)=={'status','response_model','error_type'} and (model is None or rec['model_version']):
                if not isinstance(env['error_type'],str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',env['error_type']):
                    raise ValueError('invalid_error_type')
                rec.update(status='call_failed',error_type=env['error_type'])
            else: raise ValueError('invalid_transport_envelope')
        except (Exception,SystemExit) as exc:
            rec.pop('response',None); rec.update(status='call_failed',error_type=type(exc).__name__)
        # Persist immediately, no exception messages, credentials or request headers.
        write_new(output,rec); records.append(rec)
        if rec['status']!='received': raise RuntimeError('recorded_call_failed')
        return rec['response']
    suggest_profile(root,analyze_rules(root),call)
    if len(records)!=1 or input_digest(root)!=slot['input_sha256'] or code_digest()!=p['code_sha256']:
        raise RuntimeError('incomplete_or_changed_capture_review_pending_slot')
    pending.unlink()
    return output


def capture_owner_slot(p, case, round_no, transport, output_dir, *, requested_model, owner_confirmed=False):
    if owner_confirmed is not True:
        raise PermissionError('owner_approval_required')
    if requested_model!='gpt-6-sol':
        raise ValueError('model_not_owner_designated')
    return _capture(p,case,round_no,transport,output_dir,requested_model=requested_model,origin='owner_api')


def capture_stub(p, case, round_no, transport, output_dir):
    return _capture(p,case,round_no,transport,output_dir,requested_model='synthetic-stub',origin='synthetic_stub')


def collect_slots(p, output_dir, output, *, origin):
    verify_preflight(p)
    output_dir=Path(output_dir)
    if list(output_dir.glob('*.pending')): raise ValueError('unresolved_pending_slot')
    expected={(c,n) for c in case_ids(load_manifest())[:6] for n in ROUNDS}
    records=[]; found=set()
    for path in sorted(output_dir.glob('*.json')):
        rec=_read_json(path); key=record_key(rec)
        if key not in expected or key in found or rec.get('record_origin')!=origin or path.name!=f'{key[0]}-r{key[1]}.json':
            raise ValueError('unexpected_duplicate_or_mislabeled_record')
        found.add(key); records.append(rec)
    if found!=expected: raise ValueError('incomplete_slot_collection')
    if Path(output).resolve().is_relative_to(output_dir.resolve()): raise ValueError('collection_output_inside_slot_dir')
    write_new(output,records)
    return records

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Collect already recorded owner slots; no API calls.')
    parser.add_argument('--preflight',required=True,type=Path);parser.add_argument('--slots',required=True,type=Path);parser.add_argument('--output',required=True,type=Path)
    a=parser.parse_args();collect_slots(_read_json(a.preflight),a.slots,a.output,origin='owner_api')
