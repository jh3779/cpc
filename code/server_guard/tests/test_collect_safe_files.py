from pathlib import Path
import os

import pytest
from server_guard import analyzer_llm as llm
from server_guard import analyzer_rules as rules


def write(root, path, content=b"hello"):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def collect(root, targets=None):
    return llm._collect_safe_files(root, ["needs.db_engine"] if targets is None else targets)


def paths(items):
    return [item["path"] for item in items]


def reasons(items):
    return {item["path"]: item["reason"] for item in items}


def test_priority_and_nested_relative_paths(tmp_path):
    for name in ["README.md", "Dockerfile", "requirements.txt", "src/main.py", "Pipfile"]:
        write(tmp_path, name)
    safe, skipped = collect(tmp_path)
    assert paths(safe) == ["Pipfile", "requirements.txt", "src/main.py", "Dockerfile", "README.md"]
    assert all(item["content"] == "hello" for item in safe)
    assert skipped == []
    assert collect(tmp_path) == (safe, skipped)


def test_entry_port_priority(tmp_path):
    for name in ["requirements.txt", "main.py", "Dockerfile"]:
        write(tmp_path, name)
    assert paths(collect(tmp_path, ["entry", "port"])[0]) == ["main.py", "Dockerfile", "requirements.txt"]


def test_secret_rule_parity_and_no_open(tmp_path, monkeypatch):
    secrets = [".env", ".env.local", "PRIVATE.PEM", "id_rsa", "CREDENTIALS.json", "team-accesskeys.csv"]
    for name in secrets + ["main.py", ".env.backup/config.py", "node_modules/app.js", "venv/a.py", "logo.png"]:
        write(tmp_path, name, b"SYNTHETIC_ONLY")
    profile = rules.ProjectProfile(project="synthetic")
    by_name = {name.lower(): tmp_path / name for name in secrets}
    rules._record_secret_files(tmp_path, by_name, profile)
    assert {e.path for e in profile.evidence} == set(secrets)
    opened = []
    original = os.open
    def spy(path, flags, *args, **kwargs):
        opened.append(Path(path).relative_to(tmp_path).as_posix())
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", spy)
    safe, skipped = collect(tmp_path)
    assert paths(safe) == ["main.py"]
    assert opened == ["main.py"]
    assert all(reasons(skipped)[name] == "secret_file" for name in secrets)
    assert reasons(skipped)[".env.backup"] == "secret_file"
    assert reasons(skipped)["node_modules"] == "ignored_directory"
    assert reasons(skipped)["logo.png"] == "unsupported_file_type"


def test_symlinks_inside_and_outside_never_open(tmp_path, monkeypatch):
    root = tmp_path / "project"
    outside = write(tmp_path, "private/secret.py", b"SYNTHETIC_EXTERNAL")
    inside = write(root, "main.py")
    try:
        (root / "external.py").symlink_to(outside)
        (root / "inside.py").symlink_to(inside)
        (root / "external_dir").symlink_to(outside.parent, target_is_directory=True)
        (root / "loop").symlink_to(root, target_is_directory=True)
        (tmp_path / "linked_root").symlink_to(root, target_is_directory=True)
    except OSError as e:
        pytest.skip(type(e).__name__)
    opened = []
    original = os.open
    def spy(path, flags, *args, **kwargs):
        opened.append(Path(path))
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", spy)
    safe, skipped = collect(root)
    assert paths(safe) == ["main.py"]
    assert opened == [inside]
    assert all(reasons(skipped)[name] == "link_or_reparse_point" for name in ["external.py", "inside.py", "external_dir", "loop"])
    assert collect(tmp_path / "linked_root") == ([], [{"path": ".", "reason": "invalid_root"}])


def test_hardlink_never_open(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    outside = write(tmp_path, "external.py")
    try:
        os.link(outside, root / "alias.py")
    except OSError as e:
        pytest.skip(type(e).__name__)
    def forbidden(*a, **kw):
        pytest.fail("hardlink was opened")
    monkeypatch.setattr(os, "open", forbidden)
    safe, skipped = collect(root)
    assert safe == []
    assert reasons(skipped)["alias.py"] == "hardlink"


def test_only_the_head_of_a_big_file_is_read(tmp_path):
    big, small = write(tmp_path, "a.jar", b"ab" * 20_000), write(tmp_path, "b.jar", b"abc")
    assert llm.read_safe_bytes(big, tmp_path, head=3) == b"aba"
    assert llm.read_safe_bytes(small, tmp_path, head=256) == b"abc"
    with pytest.raises(llm.UnsafeFile, match="file_too_large"):      # 주지 않으면 그대로 20KB까지다
        llm.read_safe_bytes(big, tmp_path)


@pytest.mark.parametrize(("make", "reason"), [
    (lambda path, target: os.link(target, path), "hardlink"),
    (lambda path, target: path.symlink_to(target), "link_or_reparse_point"),
])
def test_the_head_of_a_linked_file_is_not_read(tmp_path, make, reason):
    path, target = tmp_path / "a.jar", write(tmp_path, ".env", b"A=1")
    try:
        make(path, target)
    except OSError as e:
        pytest.skip(type(e).__name__)
    with pytest.raises(llm.UnsafeFile, match=reason):
        llm.read_safe_bytes(path, tmp_path, head=256)
    with pytest.raises(llm.UnsafeFile, match="secret_file"):
        llm.read_safe_bytes(target, tmp_path, head=256)


def test_the_head_of_a_file_changed_before_it_is_opened_is_not_used(tmp_path, monkeypatch):
    file = write(tmp_path, "a.jar", b"a" * 30_000)
    original = os.open

    def changed(path, flags, *args, **kwargs):
        file.write_bytes(b"b" * 30_001)
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", changed)
    with pytest.raises(llm.UnsafeFile, match="file_changed"):
        llm.read_safe_bytes(file, tmp_path, head=256)


def test_file_byte_limit_and_utf8(tmp_path, monkeypatch):
    exact = "한" * 6666 + "ab"  # 20,000 bytes
    assert len(exact.encode()) == rules.MAX_FILE_BYTES
    write(tmp_path, "a.py", exact.encode())
    write(tmp_path, "b.py", b"a" * (rules.MAX_FILE_BYTES + 1))
    write(tmp_path, "c.py", b"\xff")
    write(tmp_path, "d.py", b"a\0b")
    opened = []
    original = os.open
    def spy(path, flags, *args, **kwargs):
        opened.append(Path(path).name)
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", spy)
    safe, skipped = collect(tmp_path)
    assert safe == [{"path": "a.py", "content": exact}]
    assert "b.py" not in opened
    assert reasons(skipped) == {"b.py": "file_too_large", "c.py": "UnicodeDecodeError", "d.py": "binary_content"}


def test_transfer_count_limit(tmp_path):
    for i in range(25):
        write(tmp_path, f"file{i:02}.py")
    safe, skipped = collect(tmp_path)
    assert len(safe) == llm.MAX_LLM_FILES == 20
    assert all(v == "llm_input_limit" for v in reasons(skipped).values())


def test_transfer_byte_limit_and_later_small_file(tmp_path):
    for name, size in [("a.py", 20_000), ("b.py", 20_000), ("c.py", 15_000), ("d.py", 6_000), ("e.py", 5_000), ("f.py", 1)]:
        write(tmp_path, name, b"a" * size)
    safe, skipped = collect(tmp_path)
    assert paths(safe) == ["a.py", "b.py", "c.py", "e.py"]
    assert sum(len(item["content"].encode("utf-8")) for item in safe) == llm.MAX_LLM_TOTAL_BYTES
    assert reasons(skipped) == {"d.py": "llm_byte_limit", "f.py": "llm_input_limit"}


def test_file_scan_cap_counts_excluded_files(tmp_path, monkeypatch):
    for i in range(200):
        write(tmp_path, f"a{i:03}.png")
    write(tmp_path, "z.py")
    safe, skipped = collect(tmp_path)
    assert safe == []
    assert reasons(skipped)["."] == "file_scan_limit"
    assert len([s for s in skipped if s["reason"] == "unsupported_file_type"]) == rules.MAX_FILES


def test_scan_entry_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "MAX_SCAN_ENTRIES", 2)
    for name in ["a.py", "b.py", "c.py"]:
        write(tmp_path, name)
    assert collect(tmp_path) == ([], [{"path": ".", "reason": "entry_scan_limit"}])


def test_scan_directory_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "MAX_SCAN_DIRS", 1)
    write(tmp_path, "src/app.py")
    assert collect(tmp_path) == ([], [{"path": "src", "reason": "directory_scan_limit"}])


def test_permission_error_does_not_leak_or_stop(tmp_path, monkeypatch):
    write(tmp_path, "a.py")
    write(tmp_path, "b.py")
    original = os.open
    def denied(path, flags, *args, **kwargs):
        if Path(path).name == "a.py":
            raise PermissionError("SYNTHETIC_SECRET_OS_MESSAGE")
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", denied)
    safe, skipped = collect(tmp_path)
    assert paths(safe) == ["b.py"]
    assert skipped == [{"path": "a.py", "reason": "PermissionError"}]


def test_file_changed_between_check_and_open(tmp_path, monkeypatch):
    file = write(tmp_path, "a.py")
    original = os.open
    def changed(path, flags, *args, **kwargs):
        file.write_bytes(b"different and longer")
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", changed)
    assert collect(tmp_path) == ([], [{"path": "a.py", "reason": "file_changed"}])


def test_file_grows_during_read(tmp_path, monkeypatch):
    file = write(tmp_path, "a.py", b"x" * rules.MAX_FILE_BYTES)
    original = os.fdopen
    sizes = []
    class Reader:
        def __init__(self, wrapped): self.wrapped = wrapped
        def __enter__(self): return self
        def __exit__(self, *args): self.wrapped.close()
        def read(self, size):
            sizes.append(size)
            with file.open("ab") as out: out.write(b"y")
            return self.wrapped.read(size)
    def modified(*a, **kw): return Reader(original(*a, **kw))
    monkeypatch.setattr(os, "fdopen", modified)
    assert collect(tmp_path) == ([], [{"path": "a.py", "reason": "file_changed"}])
    assert sizes == [rules.MAX_FILE_BYTES]


def test_missing_and_file_root(tmp_path):
    assert collect(tmp_path / "missing") == ([], [{"path": ".", "reason": "invalid_root"}])
    assert collect(write(tmp_path, "main.py")) == ([], [{"path": ".", "reason": "invalid_root"}])


def test_no_targets_and_unknown_targets_do_not_open(tmp_path, monkeypatch):
    write(tmp_path, "main.py")
    def forbidden(*a, **kw): pytest.fail("unexpected read")
    monkeypatch.setattr(os, "open", forbidden)
    assert collect(tmp_path, []) == ([], [])
    assert collect(tmp_path, ["project"]) == ([], [{"path": ".", "reason": "invalid_target_field"}])


def test_rule_limits_reused():
    assert llm.MAX_FILES == rules.MAX_FILES == 200
    assert llm.MAX_FILE_BYTES == rules.MAX_FILE_BYTES == 20_000
    assert llm.is_secret_file is rules.is_secret_file
    assert llm.IGNORED_DIR_NAMES is rules.IGNORED_DIR_NAMES
