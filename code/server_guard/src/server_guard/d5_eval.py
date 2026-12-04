"""Offline D5 evaluator. Lex-inspired report, not AWS's internal scorer.
No live model or cloud entry point. The original interpreter/score remain intact.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from .d5_cases import (ALL_CASES, BASE_COMMIT, DATASET_VERSION, DATASETS,
                       INTENTS, SLOTS, Case)
from .interpreters import Reply, RuleInterpreter, llm_prompt, score
from .llm_arm import _reply
from .llm_arm2 import DirectInterpreter, HybridInterpreter, hybrid_prompt

SCORER_VERSION = "d5-lex-local-v1.0"
M, X, E, U = "Matched", "Mismatched", "ExecutionError", "NotEvaluated"
STATES = (M, X, E, U)
FIELDS = ("intent", *SLOTS)
ALIASES = {"업로드 파일": "업로드"}
# Frozen manifest from Q4-approved cases and the pinned original sets.
FROZEN_HASHES = {
    "old15": "a1255fb730bd1aa3ede8f80e60bce239b653343cc5515e693bebd4f2cccc08fe",
    "old24": "87ab9e48458ec5bfc5586f9b2637210459e7f67adeead19860582483e3275fb5",
    "new16": "4f2dcc41059951d922295c94ddd29b037f63774f85bb94679836d737b0e4146c",
    "trackB": "f48c05983a918e36feeb05115558b5d3f0638f26c05082ffd65b8a97ca8f769b",
}


def serial(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Reply):
        return asdict(value)
    raise TypeError(type(value).__name__)


def stable_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=serial)


def digest(value):
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()


def reply_dict(r):
    if r is None:
        return None
    return {"intent": r.intent, "keep_until": r.keep_until.isoformat() if r.keep_until else None,
            "condition": r.condition, "preserve": list(r.preserve)}


def valid_reply(r):
    return (isinstance(r, Reply) and isinstance(r.intent, str) and r.intent in INTENTS
            and (r.keep_until is None or type(r.keep_until) is date)
            and (r.condition is None or isinstance(r.condition, str))
            and isinstance(r.preserve, tuple) and all(isinstance(v, str) for v in r.preserve))


def canonical(values):
    return [ALIASES.get(v, v) for v in values]


def compare(want, got):
    if not valid_reply(want) or not valid_reply(got):
        raise ValueError("Invalid Reply contract")
    wp, gp = canonical(want.preserve), canonical(got.preserve)
    missing, extra = sorted(set(wp)-set(gp)), sorted(set(gp)-set(wp))
    duplicate = sorted(v for v, n in Counter(gp).items() if n > 1)
    field = {k: M if getattr(want,k) == getattr(got,k) else X for k in FIELDS[:-1]}
    field["preserve"] = M if not missing and not extra else X
    return field, {"expected_preserve": sorted(set(wp)), "actual_preserve": sorted(set(gp)),
                   "missing_preserve": missing, "extra_preserve": extra, "duplicate_preserve": duplicate}


def validate_cases(cases):
    seen_id, seen_input = set(), set()
    for c in cases:
        if c.case_id in seen_id or (c.text,c.today) in seen_input:
            raise ValueError("Duplicate ID or (text, today): " + c.case_id)
        seen_id.add(c.case_id); seen_input.add((c.text,c.today))
        if type(c.today) is not date or not c.text or not c.case_id:
            raise ValueError("Invalid input: " + c.case_id)
        if c.dataset == "trackB":
            if c.expected is not None or not c.expected_semantics:
                raise ValueError("Track B must not have a scored Reply")
        elif not valid_reply(c.expected):
            raise ValueError("Invalid gold: " + c.case_id)


def fingerprint(cases):
    return digest([asdict(c) for c in cases])


def validate_frozen_datasets(datasets=DATASETS):
    validate_cases(tuple(c for cs in datasets.values() for c in cs))
    if set(datasets) != set(FROZEN_HASHES):
        raise ValueError("Unexpected dataset names")
    for name, cs in datasets.items():
        if fingerprint(cs) != FROZEN_HASHES[name]:
            raise ValueError("Frozen dataset changed: " + name)


class MissingRecord(Exception):
    """No verifiable replay record; not a model output."""


class FixedChat:
    def __init__(self, raw): self.raw = raw
    def json_call(self, prompt): return self.raw


class RuleSource:
    mode = "rule"
    def get(self, case):
        return RuleInterpreter().interpret(case.text, case.today), None, {"mode":"rule", "source_commit":BASE_COMMIT}


class ReplaySource:
    """Select an exact prompt, mode and run. No text-only fallback.
    A hybrid prompt has no today: legacy replay is allowed only for old cases
    whose text is unique in the frozen old data. New cases need explicit metadata.
    Duplicate candidates are unresolved, never silently overwritten.
    """
    mode = "replay"
    def __init__(self, records, *, mode, model, run, version=2, source="memory", legacy_initial=False):
        if mode not in ("direct", "hybrid") or version not in (1,2):
            raise ValueError("Invalid mode/version")
        if mode == "hybrid" and version != 2:
            raise ValueError("Hybrid replay only uses hybrid prompt version 2")
        self.model, self.run, self.kind, self.version, self.source = model, run, mode, version, source
        self.index = defaultdict(list)
        self.old_unique = Counter(c.text for c in ALL_CASES if c.dataset in ("old15","old24"))
        self.all_text = Counter(c.text for c in ALL_CASES)
        self.source_digest = digest(records)
        self.legacy_initial = legacy_initial
        # The first llm_arm experiment calls the 15 cases, then repeats the 3 injections.
        # Only an explicitly selected original 15-record prefix is allowed; verify all prompts.
        if legacy_initial:
            from .d5_cases import OLD15
            if mode != "direct" or len(records) < 15 or any(
                not isinstance(r,dict) or r.get("prompt") != llm_prompt(c.text,c.today,version=version)
                or "output" not in r for r,c in zip(records[:15], OLD15)):
                raise ValueError("Historical initial15 sequence does not match original prompts")
            records = records[:15]
        for i, r in enumerate(records):
            if not isinstance(r, dict): continue
            # Missing metadata is allowed only for the known historical first experiment.
            if not legacy_initial and (r.get("model") != model or r.get("run") != run): continue
            if legacy_initial and ("model" in r and r["model"] != model or "run" in r and r["run"] != run): continue
            if isinstance(r.get("prompt"),str) and "output" in r:
                self.index[r["prompt"]].append((i,r))

    def get(self, c):
        prompt = llm_prompt(c.text,c.today,version=self.version) if self.kind == "direct" else hybrid_prompt(c.text,c.today)
        candidates = []
        for i,r in self.index.get(prompt, []):
            meta = ("case_id","today","dataset_version","source_commit")
            # If any explicit case metadata is supplied, require all exact fields.
            if any(k in r for k in meta):
                if any(r.get(k)!=v for k,v in zip(meta,(c.case_id,c.today.isoformat(),DATASET_VERSION,BASE_COMMIT))): continue
            else:
                if c.dataset not in ("old15","old24"): continue
                if self.kind == "hybrid" and (self.old_unique[c.text]!=1 or self.all_text[c.text]!=1): continue
            candidates.append((i,r))
        if len(candidates)!=1:
            raise MissingRecord("record_missing" if not candidates else "record_conflict")
        i,r = candidates[0]
        raw = r["output"]
        meta = {"mode":self.kind,"model":self.model,"run_id":self.run,"prompt_version":self.version,
                "prompt_sha256":hashlib.sha256(prompt.encode()).hexdigest(),"record_index":i,
                "record_source":self.source,"record_digest":self.source_digest,
                "source_commit":r.get("source_commit"), "reference_code_commit":BASE_COMMIT,
                "legacy_initial15":self.legacy_initial}
        # Preserve existing conversion behavior, including silent defaults.
        try:
            if self.kind == "hybrid": got = HybridInterpreter(FixedChat(raw)).interpret(c.text,c.today)
            elif self.version == 2: got = DirectInterpreter(FixedChat(raw)).interpret(c.text,c.today)
            else: got = _reply(raw)
        except (Exception, SystemExit) as exc:
            raise ConversionError(raw, meta, type(exc).__name__) from None
        return got, raw, meta


class ConversionError(Exception):
    def __init__(self, raw, meta, error_type):
        self.raw, self.meta, self.error_type = raw, meta, error_type


def raw_diagnostics(raw, mode):
    if raw is None: return {"available":False,"issues":[]}
    if not isinstance(raw,dict): return {"available":True,"issues":["not_object"]}
    issues=[]
    keys = ("intent","anchor" if mode=="hybrid" else "keep_until","condition","preserve")
    for k in keys:
        if k not in raw: issues.append("missing_"+k)
    if "intent" in raw and raw["intent"] not in INTENTS: issues.append("invalid_intent")
    d=raw.get("keep_until")
    if mode != "hybrid" and d is not None:
        try:
            if not isinstance(d,str) or date.fromisoformat(d).isoformat()!=d: raise ValueError()
        except (ValueError,TypeError): issues.append("invalid_date")
    if mode=="hybrid" and "anchor" in raw:
        a=raw["anchor"]
        if not isinstance(a,dict) or a.get("type") not in ("weekday","today","tomorrow","day_after_tomorrow","month_end","none"):
            issues.append("invalid_anchor")
        elif a.get("type")=="weekday" and (a.get("weekday") not in tuple("월화수목금토일") or a.get("week") not in (None,"this","next")):
            issues.append("invalid_weekday_anchor")
    if "condition" in raw and raw["condition"] is not None and not isinstance(raw["condition"],str): issues.append("invalid_condition")
    if "preserve" in raw and (not isinstance(raw["preserve"],list) or any(not isinstance(v,str) for v in raw["preserve"])): issues.append("invalid_preserve")
    return {"available":True,"issues":issues}


def redact_values(v):
    if isinstance(v,str):
        return re.sub(r"(?i)(?:sk-[A-Za-z0-9_-]{8,}|AKIA[A-Z0-9]{16}|(?:api[_-]?key|authorization|password|secret)\s*[:=]\s*\S+)","[REDACTED]",v)
    if isinstance(v,list): return [redact_values(x) for x in v]
    if isinstance(v,dict): return {k:redact_values(x) for k,x in v.items()}
    return v


def safe_raw(raw):
    # Only structured response fields needed for the evaluation are retained.
    # Never retain credentials, request headers, full error messages or unrelated raw fields.
    if not isinstance(raw,dict): return None
    keys = (*FIELDS,"anchor")
    def clean(v):
        if isinstance(v,str):
            return redact_values(v)
        if isinstance(v,list): return [clean(x) for x in v]
        if isinstance(v,dict): return {k:clean(x) for k,x in v.items() if k in ("type","weekday","week")}
        return v
    return {k:clean(raw[k]) for k in keys if k in raw}


def evaluate(cases, source, *, already_interrupted=False):
    cases=tuple(cases); validate_cases(cases)
    if len({c.dataset for c in cases})>1: raise ValueError("Evaluate each dataset separately")
    rows=[]; legacy_rows=[]; interrupted=already_interrupted
    for c in cases:
        row={"case_id":c.case_id,"dataset":c.dataset,"text":c.text,"today":c.today.isoformat(),"tags":list(c.tags),
             "expected_reply":reply_dict(c.expected),"actual_reply":None,"raw_output":None,"raw_diagnostics":{"available":False,"issues":[]},
             "comparison_values":None,"per_field_result":{},"intentMatchResult":None,"slotMatchResult":None,"endToEndResult":None,
             "status":U,"error_code":None,"metadata":{"mode":getattr(source,"mode","unknown")}}
        if c.dataset=="trackB": row.update(expected_semantics=c.expected_semantics,structured_limit=c.structured_limit,
                preserved_information=None,lost_information=None,review_note="manual_review_required",review_status="pending")
        if interrupted:
            row["error_code"]="user_interrupted"; rows.append(row); continue
        try:
            got,raw,meta=source.get(c)
            row["metadata"]=meta; row["raw_output"]=safe_raw(raw); row["raw_diagnostics"]=raw_diagnostics(raw,meta.get("mode"))
            if not valid_reply(got):
                row.update(status=E,error_code="invalid_reply_contract")
            else:
                row["actual_reply"]=reply_dict(got)
                if c.dataset=="trackB":
                    row["status"]="ReviewPending"  # not a scored match state
                else:
                    f,detail=compare(c.expected,got)
                    row.update(per_field_result=f,comparison_values=detail,intentMatchResult=f["intent"],
                               slotMatchResult=M if all(f[k]==M for k in SLOTS) else X,
                               endToEndResult=M if all(v==M for v in f.values()) else X)
                    row["status"]=row["endToEndResult"]
                    row["failure_types"]=[k+"_mismatch" for k,v in f.items() if v==X]
                    if got.intent=="stop_now" and c.expected.intent!="stop_now": row["failure_types"].append("unexpected_stop_now")
                    legacy_rows.append((c,got))
        except KeyboardInterrupt:
            interrupted=True;row["error_code"]="user_interrupted"
        except MissingRecord as exc:
            row["error_code"]=str(exc) if str(exc) in ("record_missing","record_conflict") else "record_unavailable"
        except ConversionError as exc:
            row.update(status=E,error_code="conversion_"+exc.error_type,metadata=exc.meta,
                       raw_output=safe_raw(exc.raw),raw_diagnostics=raw_diagnostics(exc.raw,exc.meta.get("mode")))
        except (Exception,SystemExit) as exc:
            row.update(status=E,error_code=type(exc).__name__)
        if row["status"]==E and c.dataset!="trackB":
            row.update(intentMatchResult=E,slotMatchResult=E,endToEndResult=E,per_field_result=dict.fromkeys(FIELDS,E))
        # Redact likely credentials in exported values, not in the comparison inputs.
        for key in ("actual_reply", "comparison_values", "raw_output"):
            before = row[key]
            after = redact_values(before)
            if after != before: row["output_redacted"] = True
            row[key] = after
        rows.append(row)
    report={"dataset_version":DATASET_VERSION,"dataset_sha256":fingerprint(cases),"scorer_version":SCORER_VERSION,
            "reference_commit":BASE_COMMIT,"dataset":cases[0].dataset if cases else None,"rows":rows,"interrupted":interrupted}
    if cases and cases[0].dataset=="trackB":
        report["review_status_counts"]=dict(Counter(r["status"] for r in rows));report["scored"]=False
        return report
    report["scored"]=True; report["coverage"]=coverage(cases); report["lex_local"]=aggregate(rows)
    # Evaluate the exact same valid returned objects, never rerun source.
    class Cached:
        def __init__(self): self.items={(c.text,c.today):v for c,v in legacy_rows}
        def interpret(self,text,today): return self.items[(text,today)]
    legacy=score(Cached(),[(c.text,c.today,c.expected) for c,_ in legacy_rows]) if legacy_rows else None
    report["legacy"]={"planned":len(cases),"valid_replies":len(legacy_rows),"complete":len(legacy_rows)==len(cases),"score":legacy}
    return report


def coverage(cases):
    return {"n":len(cases),"unique_inputs":len({(c.text,c.today) for c in cases}),"unique_texts":len({c.text for c in cases}),
            "intent":{i:sum(c.expected.intent==i for c in cases) for i in INTENTS},
            "positive_slots":{k:sum(bool(getattr(c.expected,k)) for c in cases) for k in SLOTS}}


def counts(states):
    c=Counter(states); n=sum(c[s] for s in STATES); evaluated=n-c[U]
    return {**{s:c[s] for s in STATES},"planned":n,"evaluated":evaluated,"complete":c[U]==0,
            "matched_per_planned":c[M]/n if n else None,"matched_per_evaluated":c[M]/evaluated if evaluated else None}


def field_state(r,k):
    return r["per_field_result"].get(k,U)


def aggregate(rows):
    def slots(rs,present):
        return {k:counts(field_state(r,k) for r in rs if bool(r["expected_reply"][k])==present) for k in SLOTS}
    by={}
    for i in INTENTS:
        rs=[r for r in rows if r["expected_reply"]["intent"]==i]
        by[i]={"intent":counts(field_state(r,"intent") for r in rs),"slot_positive":slots(rs,True),"slot_empty":slots(rs,False)}
    return {"overall":counts(r["status"] for r in rows),"intent":counts(field_state(r,"intent") for r in rows),
            "slot_positive":slots(rows,True),"slot_empty":slots(rows,False),"by_expected_intent":by,
            "support_range":{r["case_id"]:r["status"] for r in rows if "support_range" in r["tags"]}}


def evaluate_many(names, source):
    reports = {}
    stopped = False
    for name in names:
        reports[name] = evaluate(DATASETS[name], source, already_interrupted=stopped)
        stopped = reports[name]["interrupted"]
    return reports


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode",choices=("rule","replay"),default="rule")
    p.add_argument("--dataset",choices=(*DATASETS,"all"),default="all")
    p.add_argument("--record",type=Path);p.add_argument("--interpreter",choices=("direct","hybrid"),default="direct")
    p.add_argument("--model");p.add_argument("--run",type=int);p.add_argument("--prompt-version",type=int,choices=(1,2),default=2)
    p.add_argument("--legacy-initial15",action="store_true",help="Explicitly select first historical llm_arm 15 records; excludes separate repeat injections")
    p.add_argument("--out",type=Path,required=True,help="New JSON path, must not exist")
    a=p.parse_args(argv)
    cp=a.out.with_suffix(".csv")
    if a.out.suffix.lower()!=".json" or a.out.exists() or cp.exists(): p.error("New .json path required; no overwrites")
    if a.mode=="replay":
        if not a.record or a.model is None or a.run is None: p.error("Replay requires --record --model --run")
        records=json.loads(a.record.read_text(encoding="utf-8"))
        if not isinstance(records,list): p.error("Record file must be a JSON list")
        source=ReplaySource(records,mode=a.interpreter,model=a.model,run=a.run,version=a.prompt_version,
                            source=a.record.name,legacy_initial=a.legacy_initial15)
    else: source=RuleSource()
    validate_frozen_datasets()
    names=DATASETS if a.dataset=="all" else (a.dataset,)
    reports=evaluate_many(names,source)
    a.out.parent.mkdir(parents=True,exist_ok=True)
    with a.out.open("x",encoding="utf-8") as f: json.dump(reports,f,ensure_ascii=False,indent=2,default=serial)
    cols=("dataset","case_id","text","today","status","expected_reply","actual_reply","per_field_result","comparison_values","error_code","raw_diagnostics","metadata","expected_semantics","structured_limit","review_note")
    with cp.open("x",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=cols);w.writeheader()
        for report in reports.values():
            for r in report["rows"]: w.writerow({k:stable_json(r[k]) if isinstance(r.get(k),(dict,list)) else r.get(k) for k in cols})
    for n,r in reports.items(): print(n, r.get("lex_local",{}).get("overall",r.get("review_status_counts")))


if __name__=="__main__": main()
