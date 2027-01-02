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
    assert not (was is None and now == second), "lost detection of real same-size edit with restored mtime"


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
            assert denied or (edit == "restored" and not old_rejects)
            if denied:
                assert path.read_bytes() == b"# Modified"


def mutations(folder):
    source = (root / "worklog_followup.py").read_text(encoding="utf-8")
    attrs = ["os.path.samestat(info, opened)", "info.st_size == opened.st_size",
             "info.st_mtime_ns == opened.st_mtime_ns", "info.st_birthtime_ns == opened.st_birthtime_ns"]
    cases = [(field, "True", "open_checks_each_file_attribute") for field in attrs]
    cases += [("file_version(current) != file_version(info)", "False", "write_preserves_concurrent_edit")]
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
    {"compare": compare, "write": write_check, "mutate": mutations}[sys.argv[1]](Path(tmp).resolve())
