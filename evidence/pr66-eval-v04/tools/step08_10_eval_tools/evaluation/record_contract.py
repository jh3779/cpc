"""Strict local evaluation record contract. No API or credential access.
For reviewed synthetic fixtures in a quiescent, trusted local directory only.
Hashes detect accidental mismatch, not forged provenance or hostile races.
"""
from __future__ import annotations
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import stat

from server_guard.analyzer_rules import _is_secret_file

SCHEMA = 1
ROUNDS = (1, 2, 3)
MAX_ENTRIES = 4096
MAX_BYTES = 16 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _check_path(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
        raise ValueError('linked_path')
    return info


def _safe_hash(path, info, remaining):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('non_regular_or_hardlinked_file')
    if info.st_size > remaining:
        raise ValueError('input_byte_limit')
    with path.open('rb') as f:
        data = f.read(remaining + 1)
    after = _check_path(path)
    if len(data) != info.st_size or (after.st_dev, after.st_ino, after.st_mode, after.st_nlink, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns) or len(data) > remaining:
        raise ValueError('input_changed_or_too_large')
    return hashlib.sha256(data).hexdigest(), len(data)


def input_digest(root: Path):
    root = Path(root)
    if not stat.S_ISDIR(_check_path(root).st_mode) or _is_secret_file(root.name.lower()):
        raise ValueError('invalid_project_root')
    entries, total, pending = [], 0, [root]
    while pending:
        folder = pending.pop()
        for path in sorted(folder.iterdir(), key=lambda p: p.name):
            if len(entries) >= MAX_ENTRIES:
                raise ValueError('input_entry_limit')
            if _is_secret_file(path.name.lower()) or path.name.lower() == '.git':
                raise ValueError('forbidden_input_path')
            info = _check_path(path)
            rel = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                entries.append([rel, 'directory'])
                pending.append(path)
            else:
                digest, size = _safe_hash(path, info, MAX_BYTES-total)
                total += size
                entries.append([rel, 'file', digest])
    return canonical_hash({'root_name': root.name, 'entries': sorted(entries)})


def code_digest():
    """Fingerprint actual imported package's Python sources, not a git attestation."""
    import server_guard.analyzer_rules as rules
    import server_guard.analyzer_llm as llm
    import server_guard.analyzer as analyzer
    root = Path(rules.__file__).resolve().parent
    if any(Path(m.__file__).resolve().parent != root for m in (llm, analyzer)):
        raise ValueError('mixed_code_roots')
    entries, total = [], 0
    for p in sorted(root.rglob('*.py')):
        if len(entries) >= MAX_ENTRIES:
            raise ValueError('code_entry_limit')
        digest, size = _safe_hash(p, _check_path(p), MAX_BYTES-total)
        entries.append([p.relative_to(root).as_posix(), digest])
        total += size
    return canonical_hash(entries)


def valid_hash(v):
    return isinstance(v, str) and HEX.fullmatch(v) is not None


def valid_id(v):
    return isinstance(v, str) and ID.fullmatch(v) is not None and v not in ('.', '..')


def nonempty(v):
    return isinstance(v, str) and bool(v.strip())


def record_key(record):
    if not isinstance(record, dict) or not valid_id(record.get('sample_id')) or type(record.get('round_no')) is not int or record['round_no'] not in ROUNDS:
        raise ValueError('invalid_record_identity')
    return record['sample_id'], record['round_no']


def validate_record(record, *, sample_id, round_no, input_sha256, code_sha256, model, model_version, origin):
    if record_key(record) != (sample_id, round_no):
        raise ValueError('record_identity_mismatch')
    if type(record.get('schema_version')) is not int or record['schema_version'] != SCHEMA:
        raise ValueError('invalid_record_schema')
    for key, expected in [('input_sha256', input_sha256), ('code_sha256', code_sha256)]:
        if not valid_hash(record.get(key)) or record[key] != expected:
            raise ValueError(key + '_mismatch')
    if not valid_hash(record.get('prompt_hash')):
        raise ValueError('invalid_prompt_hash')
    if record.get('model') != model or record.get('record_origin') != origin:
        raise ValueError('model_or_origin_mismatch')
    try:
        timestamp = datetime.fromisoformat(record['called_at'])
        if timestamp.utcoffset() is None:
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise ValueError('invalid_called_at') from None
    status = record.get('status')
    if status not in ('received', 'call_failed'):
        raise ValueError('invalid_record_status')
    # A failed request may have no actual response model; never invent one.
    source = 'synthetic_fixture' if origin == 'synthetic_stub' else 'response_model'
    if status == 'call_failed' and record.get('model_version') is None:
        if record.get('model_version_source') != 'unavailable':
            raise ValueError('invalid_model_version_source')
    elif record.get('model_version') != model_version or record.get('model_version_source') != source:
        raise ValueError('model_version_mismatch')
    if status == 'received':
        if 'response' not in record or 'error_type' in record:
            raise ValueError('invalid_received_record')
        try:
            canonical_hash(record['response'])
        except (TypeError, ValueError):
            raise ValueError('non_json_response') from None
    elif 'response' in record or not nonempty(record.get('error_type')):
        raise ValueError('invalid_failed_record')
    allowed = {'schema_version','sample_id','round_no','input_sha256','code_sha256','model','model_version','model_version_source','record_origin','called_at','prompt_hash','status','response','error_type'}
    if set(record) - allowed:
        raise ValueError('unexpected_record_fields')
    return record
