"""Freeze reviewed synthetic inputs and imported source fingerprints; no API calls.
Mapping must be an explicit JSON list of {sample_id, folder} entries.
Model version is a supplied label; owner must confirm against API response for real evaluation.
"""
import argparse
import json
from pathlib import Path
import stat
from batch_eval import _read_json, validate_plan
from record_contract import code_digest, input_digest, valid_id, _check_path


def freeze(projects_root, mapping, *, code_revision_label, model, model_version, record_origin):
    root=Path(projects_root)
    if not stat.S_ISDIR(_check_path(root).st_mode):
        raise ValueError('invalid_projects_root')
    if not isinstance(mapping,list) or not mapping:
        raise ValueError('missing_mapping')
    samples=[]
    for s in mapping:
        if not isinstance(s,dict) or set(s)!={'sample_id','folder'} or not all(valid_id(s[k]) for k in ('sample_id','folder')):
            raise ValueError('invalid_mapping')
        samples.append(dict(s,input_sha256=input_digest(root/s['folder'])))
    return validate_plan(dict(schema_version=1,reviewed_synthetic=True,code_sha256=code_digest(),
        code_revision_label=code_revision_label,model=model,model_version=model_version,
        record_origin=record_origin,samples=samples))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('projects_root',type=Path);p.add_argument('--mapping',type=Path,required=True)
    p.add_argument('--revision-label',required=True);p.add_argument('--model',required=True)
    p.add_argument('--model-version',required=True);p.add_argument('--origin',choices=('synthetic_stub','owner_api'),required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--reviewed-synthetic',action='store_true',required=True)
    a=p.parse_args()
    if a.output.resolve().is_relative_to(a.projects_root.resolve()):
        p.error('output must be outside projects_root')
    plan=freeze(a.projects_root,_read_json(a.mapping),code_revision_label=a.revision_label,
                model=a.model,model_version=a.model_version,record_origin=a.origin)
    with a.output.open('x',encoding='utf-8') as f:
        json.dump(plan,f,ensure_ascii=False,indent=2,allow_nan=False)

if __name__=='__main__':main()
