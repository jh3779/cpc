"""Offline evaluation and deterministic synthetic responses for D5 #65."""
import argparse
import json
from collections import Counter
from datetime import date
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


def write_new(path, value):
    with path.open("x", encoding="utf-8") as f:
        f.write(canonical(value) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "mock", "replay", "review"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    bundle = build_plan()
    if args.command == "plan":
        write_new(args.path, dict(plan=bundle.plan, identity=bundle.identity))
    elif args.command == "replay":
        print(canonical(replay(bundle, json.loads(args.path.read_bytes()))))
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
        write_new(args.path / "audit.json", ledger.export())
        write_new(args.path / "results.json", dict(mock=True, plan=bundle.identity, rows=rows,
                                                   review_map_sha256=digest(mapping),
                                                   summary=summarize(rows), fake_posts=mock.count))
        write_new(args.path / "plan.json", dict(plan=bundle.plan, identity=bundle.identity))
        write_new(args.path / "prompts.json", dict(original=bundle.originals, sent=bundle.sent))
        write_new(args.path / "review-private-map.json", mapping)
        write_new(args.path / "review-packets.json", blinded)
        write_new(args.path / "review-requirements.json", units)


if __name__ == "__main__":
    main()
