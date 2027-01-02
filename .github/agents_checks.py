"""Isolated Issue 6 comparison. Run from the checkout root."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

root = Path.cwd()
sys.path.insert(0, str(root))
import worklog_followup as new
from worklog_store import WorklogError


def read(module, path):
    try:
        return module.instruction_state(path)[0]
    except WorklogError as error:
        assert error.code == "invalid_followup_instructions"
        return None


def compare(folder):
    spec = importlib.util.spec_from_file_location("old", root.parent / "locked/worklog_followup.py")
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    first, second = b"# Original", b"# Modified"
    for i in range(64):
        path = folder / f"file-{i}.md"
        path.write_bytes(first)
        if read(old, path) == first:
            break
    ok = read(old, path) == first
    assert read(new, path) == first
    before = path.lstat()
    with path.open("rb") as stream:
        print("unchanged", i+1, "old valid", ok, "new valid", True,
              "path", old.file_version(before), "handle", old.file_version(os.fstat(stream.fileno())))
    actual_open = os.open
    nested = []

    def intercept(*args):
        if not nested:
            nested.append(True)
            nested.append(read(new, path))
        else:
            time.sleep(0.04)
            path.write_bytes(second)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return actual_open(*args)

    # Both modules lstat the same unchanged file. One real edit precedes both opens.
    with patch.object(os, "open", side_effect=intercept):
        was = read(old, path)
    now = nested[1]
    after = path.lstat()
    with path.open("rb") as stream:
        handle = os.fstat(stream.fileno())
        print("after edit path", old.file_version(after), "handle", old.file_version(handle))
    assert old.file_version(before)[:4] == old.file_version(after)[:4]
    assert path.read_bytes() == second
    print("restored mtime before open", "old", was, "new", now, "valid control", ok, flush=True)
    assert ok, "no valid unchanged baseline control"
    assert was == (second if sys.version_info < (3, 12) else None)
    assert now == second
    work, expected = new.work_root(folder)
    with new.locked_work_dir(work, expected) as fd:
        new.write_instruction_file(path, now, before, fd, expected)
    assert path.read_bytes() == second + b"\n\n" + new.INSTRUCTIONS
    print("pre-read completed edit retained byte-for-byte after append")


def prior(folder):
    spec = importlib.util.spec_from_file_location("prior", root.parent / "prior/worklog_followup.py")
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    path = folder / "AGENTS.md"
    path.write_bytes(b"# Original")
    work, expected = old.work_root(folder)
    with old.locked_work_dir(work, expected) as fd:
        content, before, _ = old.instruction_state(path)
        time.sleep(0.04)
        path.write_bytes(b"# Modified")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert old.file_version(before) == old.file_version(path.lstat())
        old.write_instruction_file(path, content, before, fd, expected)
    assert path.read_bytes() == b"# Original\n\n" + old.INSTRUCTIONS
    print("previous candidate reproduced lost edit, same path version")


def handle(folder):
    path = folder / "AGENTS.md"
    path.write_bytes(b"# Original")
    before = path.lstat()
    actual = os.fstat
    values = []

    def change_during_read(fd):
        snapshot = actual(fd)
        values.append(new.file_version(snapshot))
        if len(values) == 1:
            time.sleep(0.04)
            path.write_bytes(b"# Modified")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return snapshot

    with patch.object(os, "fstat", side_effect=change_during_read):
        result = read(new, path)
    print("during read", values, "rejected", result is None)
    assert len(values) == 2 and values[0][:4] == values[1][:4] and values[0][4] != values[1][4]
    assert new.file_version(before) == new.file_version(path.lstat())
    assert result is None and path.read_bytes() == b"# Modified"


def stage(folder):
    path = folder / "AGENTS.md"
    path.write_bytes(b"# Original\n\n" + new.INSTRUCTIONS)
    work, expected = new.work_root(folder)
    with new.locked_work_dir(work, expected) as fd:
        content, before, _ = new.memory_instruction_state(path)
        with patch.object(os, "fsync", side_effect=OSError("stage failed")):
            try:
                new.write_instruction_file(path, content, before, fd, expected, instructions=new.MEMORY_INSTRUCTIONS)
            except OSError as exc:
                assert str(exc) == "stage failed"
            else:
                raise AssertionError("expected stage error")
        assert path.read_bytes() == content and not list(folder.glob(".worklog-agents-*"))
        print("failed staging left original unchanged, no temporary files")
        saved = content.replace(b"Original", b"Modified")
        time.sleep(0.04)
        path.write_bytes(saved)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        try:
            new.write_instruction_file(path, content, before, fd, expected, instructions=new.MEMORY_INSTRUCTIONS)
        except WorklogError as exc:
            assert exc.code == "followup_instructions_changed"
        else:
            raise AssertionError("expected conflict")
        assert path.read_bytes() == saved
        current, info, _ = new.memory_instruction_state(path)
        new.write_instruction_file(path, current, info, fd, expected, instructions=new.MEMORY_INSTRUCTIONS)
        assert path.read_bytes().startswith(saved) and new.memory_instruction_state(path)[2]
        print("memory instructions conflict rejected; retry preserved user bytes")


def write_check(folder):
    path = folder / "fields.md"
    path.write_bytes(b"# Original")
    work, expected = new.work_root(folder)
    with new.locked_work_dir(work, expected) as fd:
        content, before, _ = new.instruction_state(path)
        fields = {k: getattr(before, k) for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")}
        real = Path.lstat
        for key in fields:
            def final_stat(self, *args, **kwargs):
                if self == path:
                    return SimpleNamespace(**{**fields, key: fields[key] + 1})
                return real(self, *args, **kwargs)
            with patch.object(Path, "lstat", final_stat):
                try:
                    new.write_instruction_file(path, content, before, fd, expected)
                except WorklogError as exc:
                    assert exc.code == "followup_instructions_changed"
                else:
                    raise AssertionError(key)
            assert path.read_bytes() == content
            print("write field rejected", key)
    for edit in ("replace", "edit", "restored"):
        path = folder / (edit + ".md")
        path.write_bytes(b"# Original")
        work, expected = new.work_root(folder)
        with new.locked_work_dir(work, expected) as fd:
            content, before, _ = new.instruction_state(path)
            time.sleep(0.03)
            other = folder / "other" if edit == "replace" else path
            other.write_bytes(b"# Modified")
            delta = 2_000_000_000 if edit == "edit" else 0
            os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns + delta))
            if edit == "replace":
                os.replace(other, path)
            old_rejects = new.file_version(before) != new.file_version(path.lstat())
            try:
                new.write_instruction_file(path, content, before, fd, expected)
                denied = False
            except WorklogError as exc:
                assert exc.code == "followup_instructions_changed"
                denied = True
            print("before write", edit, "unchanged baseline predicate rejects", old_rejects,
                  "rejected", denied, "edit preserved", path.read_bytes() == b"# Modified", flush=True)
            assert denied
            assert path.read_bytes() == b"# Modified"


def mutations(folder):
    source = (root / "worklog_followup.py").read_text(encoding="utf-8")
    attrs = ["os.path.samestat(info, opened)", "info.st_size == opened.st_size",
             "info.st_mtime_ns == opened.st_mtime_ns", "info.st_birthtime_ns == opened.st_birthtime_ns"]
    cases = [(field, "True", "open_checks_each_file_attribute") for field in attrs]
    cases += [
        ("file_version(current) == file_version(info)", "True", "write_rejects_restored_mtime_and_identical_replacement"),
        ("read_instruction_bytes(path, current) == content", "True", "write_rejects_restored_mtime_and_identical_replacement"),
        ("file_version(os.fstat(source.fileno())) != file_version(opened)", "False", "read_rejects_handle_change_during_read"),
        ("file_version(path.lstat()) != file_version(info)", "False", "read_rejects_replacement_when_handle_closes"),
    ]
    for old, replacement, test in cases:
        assert source.count(old) == 1
        (folder / "worklog_followup.py").write_text(source.replace(old, replacement), encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / "tests"), str(root)]),
                   HOME=str(folder), USERPROFILE=str(folder))
        result = subprocess.run([sys.executable, "-B", "-m", "unittest",
                                 "test_followup.FollowupTest.test_instruction_" + test],
                                cwd=folder, env=env, capture_output=True, text=True)
        print("removed", old, "exit", result.returncode, result.stderr[-160:], flush=True)
        assert result.returncode == 1 and "FAILED (failures=" in result.stderr and "errors=" not in result.stderr


with tempfile.TemporaryDirectory() as tmp:
    {"compare": compare, "write": write_check, "mutate": mutations, "prior": prior, "handle": handle, "stage": stage}[sys.argv[1]](Path(tmp).resolve())
