"""Offline evaluation and deterministic synthetic responses for D5 #65."""
import argparse
import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from ledger import Blocked, Ledger
from plan import ALIASES, MODEL, SETTINGS, build_plan, canonical, digest, sha
from server_guard.d5_eval import FIELDS, INTENTS, FixedChat, reply_dict, valid_reply
from server_guard.d5_live import TransportError, parse_response, payload_for
from server_guard.llm_arm2 import DirectInterpreter, HybridInterpreter


def strict(want, got):
    canonical_names = lambda names: [ALIASES.get(name, name) for name in names]
    expected = canonical_names(want["preserve"])
    actual = canonical_names(got["preserve"])
    fields = {k: want[k] == got[k] for k in FIELDS[:-1]}
    fields["preserve"] = set(expected) == set(actual) and len(actual) == len(set(actual))
    return fields


def validate_raw(mode, raw):
    date_key = "keep_until" if mode == "direct" else "anchor"
    if (not isinstance(raw, dict) or set(raw) != {"intent", date_key, "condition", "preserve"} or
        raw["intent"] not in INTENTS or
        (raw["condition"] is not None and not isinstance(raw["condition"], str)) or
        not isinstance(raw["preserve"], list) or
        not all(isinstance(value, str) for value in raw["preserve"])):
        raise ValueError("schema")
    value = raw[date_key]
    if mode == "direct":
        if value is not None and (not isinstance(value, str) or date.fromisoformat(value).isoformat() != value):
            raise ValueError("schema")
    elif (not isinstance(value, dict) or set(value) != {"type", "weekday", "week"} or
          value["type"] not in ("weekday", "today", "tomorrow", "day_after_tomorrow", "month_end", "none") or
          value["week"] not in (None, "this", "next") or value["weekday"] not in (None, *"월화수목금토일") or
          (value["type"] == "weekday" and value["weekday"] is None)):
        raise ValueError("schema")


def evaluate(job, case, response):
    result = dict(status="E", returned_model=None, usage=None, raw=None, raw_sha256=None,
                  raw_replayable=False, reply=None, reply_sha256=None, fields=None, error_code=None)
    if type(response) is str:
        result["error_code"] = response
        return result
    try:
        raw, meta = parse_response(response)
    except TransportError as exc:
        meta = getattr(exc, "meta", {})
        result.update(returned_model=MODEL if meta.get("model_returned") == MODEL else None,
                      usage=meta.get("usage") or None, error_code=exc.code)
        return result
    original = response["choices"][0]["message"]["content"]
    result.update(raw=original, raw_sha256=sha(original), raw_replayable=True,
                  returned_model=MODEL if meta["model_returned"] == MODEL else None,
                  usage=meta["usage"] or None)
    if meta["model_returned"] != MODEL:
        result.update(returned_model="synthetic-model-mismatch", raw=None, raw_replayable=False,
                      error_code="model_mismatch")
        return result
    def unique(pairs):
        mapping = dict(pairs)
        if len(mapping) != len(pairs):
            raise ValueError("duplicate JSON key")
        return mapping

    try:
        raw = json.loads(original, object_pairs_hook=unique)
        mode = job["mode"]
        validate_raw(mode, raw)
        cls = DirectInterpreter if mode == "direct" else HybridInterpreter
        interpreted = cls(FixedChat(raw)).interpret(case["text"], date.fromisoformat(case["today"]))
        if not valid_reply(interpreted):
            raise ValueError("reply")
    except (TypeError, ValueError, OverflowError):
        result["error_code"] = "response_schema"
        return result
    got = reply_dict(interpreted)
    fields = None if case["expected"] is None else strict(case["expected"], got)
    status = "RP" if fields is None else "M" if all(fields.values()) else "X"
    result.update(status=status, fields=fields, reply=got, reply_sha256=sha(canonical(got)))
    return result


def envelope(raw, *, finish="stop", refusal=None, model=MODEL, usage=None):
    return dict(model=model, usage=usage, choices=[
        dict(finish_reason=finish, message=dict(content=raw, refusal=refusal))])


class MockPost:
    """In-memory fake POST with a closed set of synthetic scenarios."""
    def __init__(self, scenario="success"):
        if scenario not in {"success", "401", "429", "500", "timeout", "parse", "interrupt"}:
            raise ValueError("unsupported mock scenario")
        self.scenario = scenario
        self.count = 0

    def send(self, payload, mode):
        self.count += 1
        if self.scenario == "interrupt":
            raise KeyboardInterrupt
        if self.scenario == "parse":
            return envelope("{")
        if self.scenario != "success":
            return "synthetic_" + self.scenario
        raw = dict(intent="unclear", condition=None, preserve=[])
        if mode == "hybrid":
            raw["anchor"] = dict(type="none", weekday=None, week=None)
        else:
            raw["keep_until"] = None
        return envelope(canonical(raw))


def execute(ledger, job_id, transport, **gate):
    if type(transport) is not MockPost:
        raise Blocked("only built-in mock POST is available")
    try:
        job = ledger.jobs[job_id]
        prompt = ledger.bundle.sent[job_id]
    except KeyError:
        raise Blocked("unplanned job") from None
    payload = payload_for(prompt, MODEL, argparse.Namespace(**SETTINGS))
    seq = ledger.reserve(job_id, payload, **gate)
    try:
        response = transport.send(payload, job["mode"])
    except KeyboardInterrupt:
        response = "synthetic_interrupt"
    result = evaluate(job, ledger.bundle.cases[job["case_id"]], response)
    ledger.complete(seq, result)
    return result


def summarize(rows):
    summary = {}
    for row in rows:
        key = ":".join(row[k] for k in ("stage", "arm", "mode"))
        group = summary.setdefault(key, dict(strict=Counter(), qualitative=Counter()))
        group["strict" if row["rubric"] == "strict" else "qualitative"][row["status"]] += 1
    for group in summary.values():
        counts = group["strict"]
        planned = sum(counts.values())
        scored = counts["M"] + counts["X"]
        group.update(strict_planned=planned, strict_scored=scored, qualitative_planned=sum(group["qualitative"].values()),
                     accuracy=counts["M"] / scored if scored else None,
                     planned_match_rate=counts["M"] / planned, completion=scored / planned)
    return summary


def replay(bundle, saved):
    if saved["mock"] is not True or saved["plan"] != bundle.identity:
        raise ValueError("replay plan identity mismatch")
    rows = saved["rows"]
    if len(rows) != len(bundle.plan["jobs"]):
        raise ValueError("replay coverage mismatch")
    checked = 0
    for job, row in zip(bundle.plan["jobs"], rows, strict=True):
        if (any(row.get(k) != v for k, v in job.items()) or
            row.get("expected_reply") != bundle.cases[job["case_id"]]["expected"]):
            raise ValueError("replay job identity mismatch")
        if not row.get("raw_replayable"):
            if row["status"] not in {"U", "E"}:
                raise ValueError("evaluated row is missing exact raw")
            continue
        if sha(row["raw"]) != row["raw_sha256"]:
            raise ValueError("raw response changed")
        actual = evaluate(job, bundle.cases[job["case_id"]],
                          envelope(row["raw"], model=row["returned_model"], usage=row["usage"]))
        if any(row.get(k) != v for k, v in actual.items()):
            raise ValueError("replayed result differs")
        checked += 1
    return dict(checked=checked, unavailable=len(rows) - checked)


def utc_time(value):
    if not isinstance(value, str):
        raise ValueError("invalid audit UTC timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != timedelta(0):
        raise ValueError("invalid audit UTC timestamp")
    return stamp


def verify_export(bundle, plan, audit, saved):
    """Check consistency of independent export views, then replay exact raw responses."""
    if plan != dict(plan=bundle.plan, identity=bundle.identity):
        raise ValueError("export plan identity mismatch")
    if (audit.get("mock") is not True or audit.get("plan") != bundle.identity or
        not audit.get("ledger_id") or audit["ledger_id"] != saved.get("ledger_id") or
        digest(audit) != saved.get("audit_sha256")):
        raise ValueError("audit identity mismatch")
    replay_counts = replay(bundle, saved)
    rows = saved["rows"]
    for row in rows:
        if not row.get("raw_replayable") and any(row.get(k) is not None for k in
                                                 ("raw", "reply", "reply_sha256", "fields")):
            raise ValueError("unavailable result contains replay output")
    if "summary" in saved and canonical(saved["summary"]) != canonical(summarize(rows)):
        raise ValueError("result summary mismatch")
    by_job = {row["job_id"]: row for row in rows}
    calls = audit["calls"]
    created = utc_time(audit["created"])
    visited = set()
    states = Counter()
    reserved = Counter()
    stops = []
    previous = created
    for seq, call in enumerate(calls, 1):
        jid = call["job"]
        if jid not in by_job or jid in visited or type(call["seq"]) is not int or call["seq"] != seq:
            raise ValueError("invalid or duplicate audit job")
        visited.add(jid)
        row = by_job[jid]
        for key in ("stage", "original_prompt_sha256", "sent_prompt_sha256", "requested_model",
                    "reserved", "completed", "returned_model", "usage", "raw_sha256"):
            if canonical(call[key]) != canonical(row.get(key)):
                raise ValueError(f"audit/result field mismatch: {key}")
        if call["requested_model"] != bundle.plan["model"]:
            raise ValueError("audit requested model mismatch")
        stamp = utc_time(call["reserved"])
        if stamp < previous:
            raise ValueError("audit reservation time out of sequence")
        previous = stamp
        reserved[call["stage"]] += 1
        if call["state"] == "unknown":
            if (row["status"] != "U" or row["error_code"] != "reserved_unknown" or
                any(call[key] is not None for key in
                    ("completed", "returned_model", "usage", "raw_sha256", "error_code"))):
                raise ValueError("invalid unresolved reservation")
            states["reserved_unknown"] += 1
            continue
        if (call["state"] not in {"M", "X", "RP", "E"} or call["state"] != row["status"] or
            call["error_code"] != row.get("error_code") or utc_time(call["completed"]) < stamp):
            raise ValueError("invalid completed reservation")
        if call["state"] == "E":
            if not call["error_code"]:
                raise ValueError("completed error missing its code")
            stops.append(call["error_code"])
            states["completed_E"] += 1
        else:
            if call["error_code"] is not None or call["returned_model"] != bundle.plan["model"]:
                raise ValueError("invalid successful completion")
            states["completed_normal"] += 1
    for row in rows:
        if row["job_id"] in visited:
            continue
        if (row["status"] != "U" or row.get("error_code") != "not_reserved" or
            any(row.get(key) is not None for key in ("requested_model", "reserved", "completed",
                                                   "returned_model", "usage", "raw_sha256"))):
            raise ValueError("result missing its audit reservation")
        states["not_reserved"] += 1

    limits = bundle.plan["caps"]
    expected_reserved = {stage: reserved[stage] for stage in limits}
    posts = saved.get("fake_posts")
    completed = states["completed_normal"] + states["completed_E"]
    if (canonical(audit["total"]) != canonical(len(calls)) or
        canonical(audit["reserved"]) != canonical(expected_reserved) or
        canonical(audit["unknown_usage"]) != canonical(sum(c["usage"] is None for c in calls)) or
        any(reserved[stage] > limit for stage, limit in limits.items()) or
        (audit["stop"] is None and stops or audit["stop"] is not None and stops != [audit["stop"]]) or
        (posts is not None and (type(posts) is not int or not completed <= posts <= len(calls)))):
        raise ValueError("audit aggregate mismatch")
    return dict(planned=len(rows), reserved=len(calls), completed=completed,
                states={k: states[k] for k in ("completed_normal", "completed_E",
                                               "reserved_unknown", "not_reserved")},
                **replay_counts)


def write_new(path, value):
    with path.open("x", encoding="utf-8") as f:
        f.write(canonical(value) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "mock", "replay", "verify", "review"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    bundle = build_plan()
    if args.command == "plan":
        write_new(args.path, dict(plan=bundle.plan, identity=bundle.identity))
    elif args.command == "replay":
        print(canonical(replay(bundle, json.loads(args.path.read_bytes()))))
    elif args.command == "verify":
        records = [json.loads((args.path / name).read_bytes()) for name in
                   ("plan.json", "audit.json", "results.json")]
        print(canonical(verify_export(bundle, *records)))
    elif args.command == "review":
        from review import adoption, requirements, review_summary
        saved = json.loads((args.path / "results.json").read_bytes())
        replay(bundle, saved)
        mapping = json.loads((args.path / "review-private-map.json").read_bytes())
        if digest(mapping) != saved["review_map_sha256"]:
            raise ValueError("private review map changed")
        with (args.path / "review-events.jsonl").open(encoding="utf-8") as stream:
            events = [json.loads(line) for line in stream if line.strip()]
        rows = saved["rows"]
        groups = review_summary(rows, mapping, requirements(bundle), events)
        write_new(args.path / "review-summary.json", dict(
            mock=True, adoption=adoption(rows, groups), groups=[
                dict(scope=key, **value) for key, value in sorted(groups.items())]))
    else:
        ledger = Ledger.initialize(args.path, bundle)
        mock = MockPost()
        gate = dict(dev_approval="synthetic-dev-fixture", official_mock_complete=True)
        for job_id in ledger.jobs:
            execute(ledger, job_id, mock, **gate)
        rows = ledger.results()
        from review import packets, requirements
        units = requirements(bundle)
        mapping, blinded = packets(rows, bundle.cases, units)
        audit = ledger.export()
        write_new(args.path / "audit.json", audit)
        write_new(args.path / "results.json", dict(mock=True, plan=bundle.identity, rows=rows,
                                                   ledger_id=ledger.ledger_id, audit_sha256=digest(audit),
                                                   review_map_sha256=digest(mapping),
                                                   summary=summarize(rows), fake_posts=mock.count))
        write_new(args.path / "plan.json", dict(plan=bundle.plan, identity=bundle.identity))
        write_new(args.path / "prompts.json", dict(original=bundle.originals, sent=bundle.sent))
        write_new(args.path / "review-private-map.json", mapping)
        write_new(args.path / "review-packets.json", blinded)
        write_new(args.path / "review-requirements.json", units)


if __name__ == "__main__":
    main()
