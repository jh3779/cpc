"""Optional owner-only synthetic recording / keyless replay adapter.

This module has no network client. The caller injects the approved callable.
Do not record actual user projects or credentials. Keep raw replies local
until reviewed. The explicit synthetic flag does not establish authorization.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


class ProfileRecorder:
    def __init__(self, call, *, model: str, model_version: str, sample_id: str,
                 round_no: int, synthetic_approved: bool = False):
        if synthetic_approved is not True:
            raise ValueError("owner_approved_synthetic_input_required")
        if not all(isinstance(s, str) and s.strip() for s in (model, model_version, sample_id)):
            raise ValueError("missing_record_metadata")
        if type(round_no) is not int or round_no not in (1, 2, 3):
            raise ValueError("invalid_round")
        self.call = call
        self.metadata = dict(model=model, model_version=model_version,
                             sample_id=sample_id, round_no=round_no)
        self.records = []

    def __call__(self, prompt: str):
        record = dict(self.metadata, prompt_hash=prompt_hash(prompt),
                      called_at=datetime.now(timezone.utc).isoformat())
        try:
            response = self.call(prompt)
            # Ensure only JSON data is recorded; no exception message or key.
            record["response"] = json.loads(json.dumps(response, allow_nan=False))
            record["status"] = "received"
        except (Exception, SystemExit) as exc:
            record.update(status="call_failed", error_type=type(exc).__name__)
            self.records.append(record)
            raise
        self.records.append(record)
        return response


class ProfileReplay:
    """One record per logical call, exact prompt hash, no network fallback."""
    def __init__(self, records):
        self._records = iter(deepcopy(list(records)))

    def __call__(self, prompt: str):
        record = next(self._records)
        if record.get("prompt_hash") != prompt_hash(prompt):
            raise ValueError("replay_prompt_mismatch")
        if record.get("status") != "received" or "response" not in record:
            raise RuntimeError("recorded_call_failed")
        return deepcopy(record["response"])
