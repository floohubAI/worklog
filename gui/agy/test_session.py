"""Exercise the Agy workspace lookup across WAL file transitions."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from session import workspace_directories


class AgyWorkspaceLookupTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="worklog-agy-session-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.database = self.home / ".gemini/antigravity/conversation_summaries.db"
        self.database.parent.mkdir(parents=True)
        self.sidecars = [self.database.with_suffix(".db" + suffix) for suffix in ("-wal", "-shm")]
        self.conversation = str(uuid4())
        self.alpha, self.beta = self.home / "Alpha", self.home / "Beta"
        self.alpha.mkdir()
        self.beta.mkdir()
        self.connect = sqlite3.connect
        with closing(self.connect(self.database)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, workspace_uris TEXT)")
            db.execute("INSERT INTO conversation_summaries VALUES (?, ?)",
                       (self.conversation, json.dumps([self.alpha.as_uri()])))
            db.commit()
            self.assertEqual(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
        for path in self.sidecars:
            path.unlink(missing_ok=True)

    def lookup(self, during_fallback=None):
        attempts = []

        def connect(database_uri, **kwargs):
            immutable = database_uri.endswith("&immutable=1")
            attempts.append(immutable)
            if not immutable and not any(path.exists() for path in self.sidecars):
                # Some SQLite builds create the missing sidecars even for mode=ro.
                raise sqlite3.OperationalError("unable to open database file")
            db = self.connect(database_uri, **kwargs)
            if immutable and during_fallback and attempts.count(True) == 1:
                def execute(*args):
                    cursor = db.execute(*args)
                    during_fallback()
                    return cursor

                return Mock(wraps=db, execute=execute)
            return db

        with patch.object(Path, "home", return_value=self.home), patch.object(sqlite3, "connect", connect):
            return workspace_directories(self.conversation), attempts

    def test_reads_checkpointed_main_file_when_sidecars_are_missing(self):
        self.assertEqual(self.lookup(), ([self.alpha], [False, True]))
        self.assertFalse(any(path.exists() for path in self.sidecars))

    def commit_project_change(self, *, checkpoint=False):
        db = self.connect(self.database)
        self.addCleanup(db.close)
        db.execute("UPDATE conversation_summaries SET workspace_uris=? WHERE conversation_id=?",
                   (json.dumps([self.beta.as_uri()]), self.conversation))
        db.commit()
        if checkpoint:
            self.assertEqual(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
            db.close()
            for path in self.sidecars:
                path.unlink(missing_ok=True)

    def test_reads_new_project_when_wal_appears_during_fallback(self):
        self.assertEqual(self.lookup(self.commit_project_change), ([self.beta], [False, True, False]))

    def test_reads_new_project_when_wal_is_checkpointed_during_fallback(self):
        result = self.lookup(lambda: self.commit_project_change(checkpoint=True))
        self.assertEqual(result, ([self.beta], [False, True, False, True]))

    def test_does_not_bypass_sqlite_for_rollback_journal_database(self):
        with closing(self.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(), ("delete",))
        for path in self.sidecars:
            path.unlink(missing_ok=True)
        self.assertEqual(self.lookup(), ([], [False, False]))


if __name__ == "__main__":
    unittest.main()
