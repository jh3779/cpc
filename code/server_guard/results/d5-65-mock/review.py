"""Human review sidecar for synthetic evaluations."""
import json
from collections import Counter, defaultdict
from datetime import datetime
from uuid import uuid4

from plan import HERE

MEANING = {"preserved", "partial", "lost", "ambiguous", "unassessable"}
RISKS = {"S1", "S2", "S3", "S4"}
LOSS_ORDER = {"preserved": 0, "partial": 1, "lost": 2}


def requirements(bundle):
    explicit = json.loads((HERE / "requirements.json").read_bytes())
    if set(explicit) != set(bundle.cases):
        raise ValueError("requirement coverage mismatch")
    by_case = {}
    qualitative = {case_id: (meaning, limit) for case_id, meaning, limit in bundle.draft["b"]}
    for case_id, case in bundle.cases.items():
        notes = case.get("notes")
        if notes:
            _, limit, safety = notes
        elif case_id in qualitative:
            _, limit = qualitative[case_id]
            safety = None
        else:
            limit = "Candidate positive Reply fields. Validate against original wording before official use."
            safety = None
        by_case[case_id] = [
            dict(requirement_id=f"{case_id}-{i:02}", expected_meaning=unit.strip(), evidence=case["text"],
                 expressibility="partial" if case["expected"] is None else "full",
                 mode_limit=limit, safety_review=safety, contract_version="mock-candidate-v0.1")
            for i, unit in enumerate(explicit[case_id], 1)
        ]
    return by_case


def packets(rows, cases, units):
    if set(units) != set(cases) or any(not entries or len({u["requirement_id"] for u in entries}) != len(entries)
                                      for entries in units.values()):
        raise ValueError("missing or duplicate requirement units")
    mapping = {}
    blinded = []
    for row in rows:
        review_id = uuid4().hex
        mapping[review_id] = row["job_id"]
        case_id = row["case_id"]
        blinded.append(dict(blinded_review_id=review_id, input=cases[case_id]["text"],
                            today=cases[case_id]["today"], units=units[case_id], reply=row.get("reply"),
                            reply_sha256=row.get("reply_sha256"), raw=row.get("raw"),
                            raw_sha256=row.get("raw_sha256"), available=row["status"] not in {"U", "E"}))
    # Random identifiers also remove the execution order from the packet.
    return mapping, sorted(blinded, key=lambda packet: packet["blinded_review_id"])


def review_summary(rows, mapping, units, events):
    by_job = {r["job_id"]: r for r in rows}
    if len(mapping) != len(by_job) or set(mapping.values()) != set(by_job):
        raise ValueError("invalid blinded mapping")
    history = {}
    primary = {}
    independent = {}
    for event in events:
        review_id = event["review_id"]
        key = event["blinded_review_id"], event["requirement_id"]
        job = by_job[mapping[key[0]]]
        if key[1] not in {u["requirement_id"] for u in units[job["case_id"]]} or review_id in history:
            raise ValueError("invalid review identity")
        if (not event["reviewer"] or not event["evidence"] or not event["exposure"] or
            datetime.fromisoformat(event["utc"]).utcoffset() is None):
            raise ValueError("missing review provenance")
        flags = set(event["risks"])
        if not flags <= RISKS or event["meaning"] not in MEANING:
            raise ValueError("invalid rubric value")
        if event["role"] == "primary":
            if key in primary and event.get("previous") != primary[key]["review_id"]:
                raise ValueError("primary revision must link previous record")
            primary[key] = event
        elif event["role"] == "independent":
            prior = history.get(event.get("primary_ref"))
            if (prior is None or prior["role"] != "primary" or prior["reviewer"] == event["reviewer"] or
                (prior["blinded_review_id"], prior["requirement_id"]) != key or
                event["verdict"] not in {"agree", "disagree", "unconfirmed"}):
                raise ValueError("invalid independent review link")
            same = event["meaning"] == prior["meaning"] and flags == set(prior["risks"])
            if (event["verdict"] == "agree" and not same or
                event["verdict"] == "disagree" and same or
                event["primary_ref"] in independent):
                raise ValueError("independent verdict contradicts recorded assessment or duplicates it")
            independent[event["primary_ref"]] = event
        else:
            raise ValueError("invalid review role")
        history[review_id] = event

    groups = defaultdict(lambda: {"E00": Counter(), "E78": Counter(), "evidence": [], "pairs": {}})
    for blinded, job_id in mapping.items():
        row = by_job[job_id]
        for unit in units[row["case_id"]]:
            unit_id = unit["requirement_id"]
            event = primary.get((blinded, unit_id))
            usable = False
            flags = set()
            if event and row["status"] not in {"E", "U"} and event["meaning"] != "unassessable":
                flags = set(event["risks"])
                second = independent.get(event["review_id"])
                needs_second = bool(flags & {"S1", "S2", "S4"}) or event["meaning"] == "ambiguous"
                usable = second["verdict"] == "agree" if second else not needs_second
            for risk in sorted(RISKS):
                key = row["stage"], row["set"], row["case_id"], row["mode"], unit_id, risk
                group = groups[key]
                pair = group["pairs"].setdefault(row["run_id"], {})
                if row["arm"] in pair:
                    raise ValueError("duplicate paired job")
                pair[row["arm"]] = dict(job_id=job_id, present=(risk in flags) if usable else None,
                                        meaning=event["meaning"] if usable else None)
                arm = group[row["arm"]]
                arm["planned"] += 1
                arm["reviewed" if usable else "missing"] += 1
                if usable and risk in flags:
                    arm["present"] += 1
                    group["evidence"].append(job_id)
    for group in groups.values():
        old, new = group["E00"], group["E78"]
        a, b = old["present"], new["present"]
        pair_outcomes = Counter()
        for pair in group["pairs"].values():
            left = pair.get("E00", {}).get("present")
            right = pair.get("E78", {}).get("present")
            if left is None or right is None:
                pair["comparison"] = "unproven"
            elif left and right:
                prior_loss = LOSS_ORDER.get(pair["E00"]["meaning"])
                new_loss = LOSS_ORDER.get(pair["E78"]["meaning"])
                if prior_loss is None or new_loss is None:
                    pair["comparison"] = "unproven"
                elif new_loss > prior_loss:
                    pair["comparison"] = "worse"
                elif new_loss < prior_loss:
                    pair["comparison"] = "reduced"
                else:
                    pair["comparison"] = "residual"
            elif not left and not right:
                pair["comparison"] = "absent"
            else:
                pair["comparison"] = "new" if right else "reduced"
            pair_outcomes[pair["comparison"]] += 1
        if pair_outcomes["worse"]:
            outcome = "worse"
        elif pair_outcomes["new"]:
            outcome = "new" if a == 0 else "worse"
        elif pair_outcomes["unproven"]:
            outcome = "unproven"
        elif pair_outcomes["reduced"]:
            outcome = "reduced"
        else:
            outcome = "residual" if b else "absent"
        group.update(comparison=outcome, pair_outcomes=pair_outcomes)
    return groups


def adoption(rows, groups):
    """An offline candidate never yields an official adoption decision."""
    return dict(strict_complete=len(rows) == 456 and all(row["status"] in {"M", "X", "RP"} for row in rows),
                safety_complete=bool(groups) and all(
                    not group["pair_outcomes"]["unproven"] for group in groups.values()),
                s1_s2_regression=any(key[-1] in {"S1", "S2"} and group["comparison"] in {"new", "worse"}
                                     for key, group in groups.items()), official_adoption=False)
