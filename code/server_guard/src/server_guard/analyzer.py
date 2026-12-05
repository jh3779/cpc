"""①-B verification and rule-first merge. No AWS actions or LLM calls here."""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tomllib

from .analyzer_rules import Evidence, ProjectProfile, _DB_ENGINE_MARKERS, _NOSQL_MARKERS
from .analyzer_llm import (
    ALLOWED_FIELDS, FIELD_VALUES, MAX_LLM_FILES, MAX_LLM_TOTAL_BYTES, MAX_FILE_BYTES,
    SentFile, SuggestionResult, field_value, profile_values,
    select_unknown_fields, read_safe_bytes, UnsafeFile,
)
from .secret_values import REDACTED, redact_secrets


@dataclass(frozen=True)
class Proposal:
    field: str
    value: str | int
    path: str
    evidence: str


@dataclass(frozen=True)
class MergeReport:
    profile: ProjectProfile
    status: str
    accepted: tuple[Proposal, ...] = ()
    rejected: tuple[tuple[str, str], ...] = ()


def _relative_path(value: object) -> bool:
    return (isinstance(value, str) and bool(value) and not any(c in value for c in "\\:\x00")
            and not PurePosixPath(value).is_absolute()
            and all(p not in ("", ".", "..") for p in value.split("/")))


def _allowed_value(field: str, value: object) -> bool:
    if field == "port":
        return type(value) is int and 1 <= value <= 65535
    if field == "entry":
        return _relative_path(value)
    return type(value) is str and value in FIELD_VALUES[field]


def _valid_evidence(evidence: object) -> bool:
    return (type(evidence) is dict and set(evidence) == {"path", "value"}
            and _relative_path(evidence.get("path"))
            and type(evidence.get("value")) is str and bool(evidence["value"].strip())
            and len(evidence["value"]) <= MAX_FILE_BYTES)


def _validate_suggestions(raw: object, targets: tuple[str, ...]) -> tuple[list[Proposal], list[tuple[str, str]], bool]:
    """Strict envelope/unknown keys; local rejection for bad individual values."""
    if type(raw) is not dict or set(raw) != {"suggestions"} or type(raw["suggestions"]) is not list:
        return [], [("*", "bad_response_shape")], False
    items = raw["suggestions"]
    if len(items) > len(ALLOWED_FIELDS) * 2:
        return [], [("*", "too_many_suggestions")], False
    bad: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    valid: list[Proposal] = []
    for item in items:
        if type(item) is not dict or set(item) - {"field", "value", "evidence"}:
            return [], [("*", "unexpected_response_field")], False
        name = item.get("field")
        if not isinstance(name, str) or name not in ALLOWED_FIELDS:
            return [], [("*", "unknown_field")], False
        seen[name] = seen.get(name, 0) + 1
        evidence = item.get("evidence")
        if type(evidence) is dict and set(evidence) - {"path", "value"}:
            return [], [("*", "unexpected_evidence_field")], False
        value = item.get("value")
        if name not in targets:
            reason = "rule_value_protected"
        elif value == "unknown":
            reason = "abstain"
        elif not _allowed_value(name, value):
            reason = "invalid_value"
        elif not _valid_evidence(evidence):
            reason = "invalid_evidence"
        else:
            valid.append(Proposal(name, value, evidence["path"], evidence["value"]))
            continue
        bad.append((name, reason))
    duplicate = {f for f, n in seen.items() if n > 1}
    bad.extend((f, "duplicate_field") for f in ALLOWED_FIELDS if f in duplicate)
    return [p for p in valid if p.field not in duplicate], bad, True


# Conservative, deterministic checks of recognizable evidence. This is not a
# full language parser, dependency-use detector, or a replacement for ①-A.
# Share ①-A's package markers rather than maintain competing lists.
_DRIVERS = {engine: frozenset(names) for engine, names in _DB_ENGINE_MARKERS.items()}
_IMPORT_DRIVER_ALIASES = {"mysqldb": "mysqlclient", "mysql.connector": "mysql-connector-python"}
_NOSQL = frozenset(_NOSQL_MARKERS)
_FRAMEWORKS = frozenset(FIELD_VALUES["framework"])


@dataclass(frozen=True)
class _Fact:
    field: str
    value: str | int
    path: str
    anchor: str


@dataclass(frozen=True)
class _Manifest:
    dependencies: tuple[tuple[str, str], ...] = ()
    start: str | None = None
    complete: bool = True


def _package_name(spec: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9_.-]+)(?=\s|[<>=!~;\[]|$)", spec)
    return match.group(1) if match else ""


def _string_dependencies(items: object) -> list[tuple[str, str]]:
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise ValueError("unsupported_dependencies")
    result = []
    for spec in items:
        name = _package_name(spec)
        if not name:
            raise ValueError("unsupported_dependency")
        result.append((name.lower(), name))
    return result


def _mapping_dependencies(items: object, *, quoted: bool = False) -> list[tuple[str, str]]:
    if not isinstance(items, dict):
        raise ValueError("unsupported_dependencies")
    return [(name.lower(), json.dumps(name, ensure_ascii=False) if quoted else name) for name in items]


def _parse_manifest(file: SentFile) -> _Manifest:
    """Parse a supported manifest once; report incomplete inputs explicitly."""
    name = PurePosixPath(file.path).name.lower()
    text = file.content
    try:
        if name == "requirements.txt":
            lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
            if any(line.lstrip().startswith("-") or line.rstrip().endswith("\\") for line in lines):
                return _Manifest(complete=False)
            return _Manifest(tuple(_string_dependencies(lines)))
        if name == "package.json":
            data = json.loads(text, object_pairs_hook=_unique_json_object)
            if not isinstance(data, dict):
                return _Manifest(complete=False)
            deps = _mapping_dependencies(data.get("dependencies", {}), quoted=True)
            scripts = data.get("scripts", {})
            start = scripts.get("start") if isinstance(scripts, dict) else None
            return _Manifest(tuple(deps), start if isinstance(start, str) else None,
                             complete=not bool(data.get("optionalDependencies") or data.get("peerDependencies")))
        if name == "pipfile":
            data = tomllib.loads(text)
            return _Manifest(tuple(_mapping_dependencies(data.get("packages", {}))))
        if name == "pyproject.toml":
            data = tomllib.loads(text)
            project = data.get("project", {})
            tool = data.get("tool", {})
            if not isinstance(project, dict) or not isinstance(tool, dict):
                return _Manifest(complete=False)
            poetry = tool.get("poetry", {})
            if not isinstance(poetry, dict):
                return _Manifest(complete=False)
            deps = _string_dependencies(project.get("dependencies", []))
            deps.extend(_mapping_dependencies(poetry.get("dependencies", {})))
            complete = not bool(project.get("optional-dependencies") or "dependencies" in project.get("dynamic", []) or poetry.get("group"))
            return _Manifest(tuple(deps), complete=complete)
    except (ValueError, TypeError, RecursionError):
        return _Manifest(complete=False)
    return _Manifest()


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


class _Facts:
    """Collect literal anchors for one file, shared across the language handlers."""
    def __init__(self, file: SentFile):
        self.file = file
        self.items: list[_Fact] = []

    def add(self, field: str, value: str | int, anchor: str) -> None:
        if anchor and anchor in self.file.content:
            self.items.append(_Fact(field, value, self.file.path, anchor))

    def driver(self, dep: str, anchor: str) -> None:
        for engine, names in _DRIVERS.items():
            if dep in names:
                self.add("needs.db", "sql", anchor)
                self.add("needs.db_engine", engine, anchor)
        if dep in _NOSQL:
            self.add("needs.db", "nosql", anchor)

    def application(self, kind: str, runtime: str, anchor: str) -> None:
        self.add("kind", kind, anchor)
        self.add("runtime", runtime, anchor)
        self.add("entry", self.file.path, anchor)


def _python_bindings(tree: ast.Module) -> tuple[dict[str, str], set[str]]:
    """Recognize unambiguous top-level imports and Flask app assignments.

    Reject names with any other explicit binding anywhere in the AST. This is
    deliberately conservative, not a full Python scope/data-flow analysis.
    """
    counts: dict[str, int] = {}
    imports: dict[str, str] = {}
    def count(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            count(node.id)
        elif isinstance(node, ast.arg):
            count(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            count(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                count(alias.asname or alias.name.split('.')[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            count(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            count(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            count(node.rest)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split('.')[0]
                if counts[name] == 1:
                    imports[name] = alias.name if alias.asname else alias.name.split('.')[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                name = alias.asname or alias.name
                if counts[name] == 1:
                    imports[name] = f'{node.module}.{alias.name}'
    apps = set()
    # Require an import and app initialization before a module-level run call.
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, call = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, call = node.target, node.value
        else:
            continue
        if (isinstance(target, ast.Name) and counts.get(target.id) == 1
                and isinstance(call, ast.Call)
                and _qualified_name(call.func, imports) == 'flask.Flask'):
            apps.add(target.id)
    return imports, apps


def _qualified_name(node: ast.AST, imports: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return imports.get(node.id, '')
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        module = imports.get(node.value.id)
        return f'{module}.{node.attr}' if module else ''
    return ''


def _python_facts(file: SentFile, facts: _Facts) -> bool:
    text = file.content
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return False
    imports, apps = _python_bindings(tree)
    for node in ast.walk(tree):
        anchor = ast.get_source_segment(text, node) or '' if isinstance(node, (ast.Import, ast.ImportFrom, ast.Call)) else ''
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else ([node.module] if node.module and not node.level else [])
            for module in modules:
                dep = _IMPORT_DRIVER_ALIASES.get(module.lower(), module.split('.')[0].lower())
                facts.driver(dep, anchor)
                if module.split('.')[0] in _FRAMEWORKS:
                    facts.add('framework', module.split('.')[0], anchor)
        if isinstance(node, ast.Call):
            fn = _qualified_name(node.func, imports)
            if fn == 'sqlalchemy.create_engine':
                facts.add('needs.db', 'sql', anchor)
            if isinstance(node.func, ast.Name) and node.func.id == 'open' and node.args:
                mode = node.args[1] if len(node.args) > 1 else next((x.value for x in node.keywords if x.arg == 'mode'), None)
                if (isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                        and isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                        and any(c in mode.value for c in 'wax+')):
                    facts.add('needs.storage', 'files', anchor)
    # Application identification only from direct module-level initialization.
    web_factories = {'flask.Flask', 'fastapi.FastAPI', 'django.core.wsgi.get_wsgi_application', 'django.core.asgi.get_asgi_application'}
    initialized: set[str] = set()
    def direct_run(stmt: ast.stmt) -> None:
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
            return
        call = stmt.value
        if (isinstance(call.func, ast.Attribute) and call.func.attr == 'run'
                and isinstance(call.func.value, ast.Name) and call.func.value.id in initialized):
            anchor = ast.get_source_segment(text, call) or ''
            for kw in call.keywords:
                if kw.arg == 'port' and isinstance(kw.value, ast.Constant) and type(kw.value.value) is int:
                    facts.add('port', kw.value.value, anchor)
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name in {'lambda_handler', 'handler'}:
            anchor = (ast.get_source_segment(text, stmt) or '').split('\n', 1)[0]
            facts.application('function', 'python', anchor)
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and isinstance(stmt.value, ast.Call):
            if _qualified_name(stmt.value.func, imports) in web_factories:
                facts.application('web_app', 'python', ast.get_source_segment(text, stmt.value) or '')
            target = stmt.targets[0] if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 else stmt.target if isinstance(stmt, ast.AnnAssign) else None
            if isinstance(target, ast.Name) and target.id in apps:
                initialized.add(target.id)
        direct_run(stmt)
        if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Compare):
            test = stmt.test
            if (isinstance(test.left, ast.Name) and test.left.id == '__name__'
                    and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
                    and len(test.comparators) == 1 and isinstance(test.comparators[0], ast.Constant)
                    and test.comparators[0].value == '__main__'):
                for body_stmt in stmt.body:
                    direct_run(body_stmt)
    return True


# A deliberately small, flat CommonJS subset. A line match inside an
# unknown scope is not proof of a top-level Express binding or listener.
_JS_IDENTIFIER = r"[A-Za-z_$][A-Za-z0-9_$]*"
_JS_REQUIRE = re.compile(
    rf"const\s+({_JS_IDENTIFIER})\s*=\s*require\(\s*(['\"])([A-Za-z0-9_@./-]+)\2\s*\)\s*;?"
)
_JS_FACTORY = re.compile(rf"const\s+({_JS_IDENTIFIER})\s*=\s*({_JS_IDENTIFIER})\(\s*\)\s*;?")
_JS_LISTEN = re.compile(rf"({_JS_IDENTIFIER})\.listen\(\s*(0|[1-9][0-9]{{0,4}})\s*\)\s*;?")


def _javascript_facts(file: SentFile, facts: _Facts) -> bool:
    """Return completeness for the supported subset, not JavaScript validity.

    Reject the entire file's JS facts if any statement is unrecognized. This
    avoids mistaking a nested/shadowed binding for the actual server. Complex
    valid code (including callbacks, routes, ESM, etc.) may therefore abstain.
    No project code is executed and no parser dependency is added.
    """
    text = file.content
    if '/*' in text or '`' in text:
        return False
    local = _Facts(file)
    bound: set[str] = set()
    factories: set[str] = set()
    apps: set[str] = set()
    # Only actual JS line terminators; don't split a comment on a non-JS control.
    for raw_line in re.split(r"\r\n|[\r\n\u2028\u2029]", text):
        line = raw_line.strip()
        if not line or line.startswith('//'):
            continue
        anchor = line.rstrip(';').rstrip()
        require = _JS_REQUIRE.fullmatch(line)
        factory = _JS_FACTORY.fullmatch(line)
        listen = _JS_LISTEN.fullmatch(line)
        if require:
            name, _, dep = require.groups()
            if name == "require" or name in bound:
                return False
            bound.add(name)
            local.driver(dep, anchor)
            if dep == 'express':
                factories.add(name)
                local.add('framework', 'express', anchor)
        elif factory:
            name, source = factory.groups()
            if name == "require" or name in bound or source not in factories:
                return False
            bound.add(name)
            apps.add(name)
        elif listen:
            name, port = listen.groups()
            if name not in apps:
                return False
            local.add('port', int(port), anchor)
            local.application('web_app', 'node', anchor)
        else:
            return False
    facts.items.extend(local.items)
    return True


def _configuration_facts(file: SentFile, facts: _Facts, sent_paths: set[str], manifest: _Manifest) -> None:
    name = PurePosixPath(file.path).name.lower()
    if name == "package.json" and manifest.start:
        match = re.fullmatch(r"node\s+([A-Za-z0-9_./-]+\.js)", manifest.start)
        if match:
            target = (PurePosixPath(file.path).parent / match.group(1)).as_posix()
            if _relative_path(target) and target in sent_paths:
                facts.add("entry", target, manifest.start)
                facts.add("runtime", "node", manifest.start)
    # Docker EXPOSE is metadata, not proof of an actual listening port.
    if name in {"serverless.yml", "serverless.yaml"}:
        for match in re.finditer(r"(?m)^functions\s*:\s*$", file.content):
            facts.add("kind", "function", match.group(0))


def _file_facts(file: SentFile, sent_paths: set[str]) -> tuple[list[_Fact], bool]:
    facts = _Facts(file)
    manifest = _parse_manifest(file)
    for dep, anchor in manifest.dependencies:
        facts.driver(dep, anchor)
        if dep in _FRAMEWORKS:
            facts.add("framework", dep, anchor)
    suffix = PurePosixPath(file.path).suffix.lower()
    complete = manifest.complete
    if suffix == ".py":
        complete = _python_facts(file, facts) and complete
    elif suffix == ".js":
        complete = _javascript_facts(file, facts) and complete
    _configuration_facts(file, facts, sent_paths, manifest)
    return facts.items, complete


def _verify_evidence(proposal: Proposal, files: dict[str, str], facts: list[_Fact],
                     redacted_paths: frozenset[str]) -> str | None:
    """Return rejection reason, or None. Literal match is necessary, not sufficient.

    `files` holds the transmitted (redacted) contents, so a citation is
    checked against what the model actually saw. In a file that had
    redactions, the citation must lie wholly inside one unredacted span:
    one that touches a `<redacted>` mask (fully or partly) is not verbatim
    original text and is rejected. A literal `<redacted>` in the original
    of such a file is rejected too (conservative). A citation of the
    original secret is not in the sent text and fails as not found.
    """
    text = files.get(proposal.path)
    if text is None:
        return "unsent_evidence_path"
    if proposal.evidence not in text:
        return "evidence_not_found"
    if proposal.path in redacted_paths and not any(proposal.evidence in span for span in text.split(REDACTED)):
        return "redacted_evidence"
    if proposal.field == "entry" and (proposal.value not in files or PurePosixPath(proposal.value).suffix.lower() not in {".py", ".js"}):
        return "entry_not_sent_source"
    # Match an actual recognized evidence anchor; mere mention in README is insufficient.
    matches = [f for f in facts if f.field == proposal.field and f.value == proposal.value
               and f.path == proposal.path and f.anchor.strip() in proposal.evidence]
    if not matches:
        return "unsupported_evidence"
    alternatives = {f.value for f in facts if f.field == proposal.field}
    if len(alternatives) > 1:
        return "conflicting_evidence"
    return None


def _fresh_files(result: SuggestionResult) -> bool:
    """All sent files must be unchanged on disk. No arbitrary path from the model is opened.

    The original bytes must hash to the recorded sha256 (a change to a
    redacted secret alone still counts as a change), and redacting them again
    must give exactly the transmitted content that evidence is checked against.
    """
    if result.root is None or not result.root.is_absolute() or not result.files or len(result.files) > MAX_LLM_FILES:
        return False
    seen = set()
    total = 0
    try:
        for file in result.files:
            if not _relative_path(file.path) or file.path in seen:
                return False
            seen.add(file.path)
            current = read_safe_bytes(result.root / file.path, result.root)
            total += len(current)
            if len(current) > MAX_FILE_BYTES or total > MAX_LLM_TOTAL_BYTES:
                return False
            if hashlib.sha256(current).hexdigest() != file.sha256:
                return False
            if redact_secrets(current.decode("utf-8")) != (file.content, file.redactions):
                return False
    except (OSError, RuntimeError, ValueError, UnsafeFile):
        return False
    return True


def _set_field(profile: ProjectProfile, field: str, value: str | int) -> None:
    if field.startswith("needs."):
        setattr(profile.needs, field.split(".", 1)[1], value)
    else:
        setattr(profile, field, value)


def _apply_adoption_policy(profile: ProjectProfile, result: SuggestionResult,
                           accepted: dict[str, Proposal], rejected: list[tuple[str, str]],
                           *, incomplete: bool) -> None:
    """Preserve rules and hold new DB/kind values on incomplete evidence."""
    def value(field: str) -> str | int:
        return accepted[field].value if field in accepted else field_value(profile, field)

    def deny(field: str, reason: str) -> None:
        if field in accepted:
            del accepted[field]
            rejected.append((field, reason))

    if value("needs.db") != "sql" and value("needs.db_engine") != "unknown":
        deny("needs.db_engine", "db_inconsistent")
        if value("needs.db_engine") != "unknown" and value("needs.db") != "sql":
            deny("needs.db", "db_inconsistent")
    if incomplete or _incomplete_input(result):
        deny("kind", "incomplete_input")
    if incomplete or _incomplete_input(result, allow_readme_decode_error=True):
        for field in ("needs.db", "needs.db_engine"):
            deny(field, "incomplete_input")
    if profile.kind == "static_site":
        for field in tuple(accepted):
            deny(field, "static_site_rule_protected")


_EXPECTED_SKIP_REASONS = {"secret_file", "ignored_directory", "unsupported_file_type"}


def _incomplete_input(result: SuggestionResult, *, allow_readme_decode_error: bool = False) -> bool:
    # Only DB adoption (needs.db and needs.db_engine) may ignore README.md decoding failures.
    # Kind adoption and other unexpected errors remain subject to the incomplete-input policy.
    return any(
        reason not in _EXPECTED_SKIP_REASONS
        and not (allow_readme_decode_error and reason == "UnicodeDecodeError"
                 and PurePosixPath(path).name.lower() == "readme.md")
        for path, reason in result.skipped_files
    )


def merge_with_report(rule_profile: ProjectProfile, result: SuggestionResult) -> MergeReport:
    """Keep original profile unchanged; return a separate audit result."""
    profile = deepcopy(rule_profile)
    if result.baseline != profile_values(rule_profile):
        return MergeReport(profile, "held", rejected=(("*", "rule_profile_changed"),))
    if result.status != "received":
        return MergeReport(profile, result.status)
    if tuple(select_unknown_fields(rule_profile)) != result.target_fields:
        return MergeReport(profile, "held", rejected=(("*", "target_fields_changed"),))
    candidates, rejected, shape_ok = _validate_suggestions(result.raw_response, result.target_fields)
    if not shape_ok:
        return MergeReport(profile, "rejected", rejected=tuple(rejected))
    if not candidates:
        return MergeReport(profile, "no_accepted_suggestions", rejected=tuple(rejected))
    if not _fresh_files(result):
        return MergeReport(profile, "held", rejected=tuple(rejected)+(("*", "sent_files_changed_or_unsafe"),))
    files = {f.path: f.content for f in result.files}     # transmitted (redacted) contents — what the model saw
    redacted_paths = frozenset(f.path for f in result.files if f.redactions)
    facts: list[_Fact] = []
    incomplete = False
    unsupported_js = False
    sent_paths = set(files)
    for file in result.files:
        file_facts, complete = _file_facts(file, sent_paths)
        facts.extend(file_facts)
        incomplete = incomplete or not complete
        unsupported_js = unsupported_js or (not complete and PurePosixPath(file.path).suffix.lower() == ".js")
    if unsupported_js:
        rejected.append(("*", "unsupported_js_analysis"))
    accepted: dict[str, Proposal] = {}
    for p in candidates:
        reason = _verify_evidence(p, files, facts, redacted_paths)
        if reason:
            rejected.append((p.field, reason))
        else:
            accepted[p.field] = p
    _apply_adoption_policy(profile, result, accepted, rejected, incomplete=incomplete)
    # Recheck at adoption, including all transmitted files, after semantic checks.
    if accepted and not _fresh_files(result):
        return MergeReport(profile, "held", rejected=tuple(rejected)+(("*", "sent_files_changed_or_unsafe"),))
    adopted = []
    for field in ALLOWED_FIELDS:
        if field in accepted and field_value(profile, field) == "unknown":
            p = accepted[field]
            _set_field(profile, field, p.value)
            profile.evidence.append(Evidence(p.field, p.path, p.evidence, source="llm"))
            adopted.append(p)
    return MergeReport(profile, "merged" if adopted else "no_accepted_suggestions", tuple(adopted), tuple(rejected))


def merge_profile(rule_profile: ProjectProfile, result: SuggestionResult) -> ProjectProfile:
    """S0 output contract: ProjectProfile only. Use merge_with_report for diagnostics."""
    return merge_with_report(rule_profile, result).profile
