import itertools
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.events import create_event
from hapa_language.storage import (
    APPLICATION_ID,
    STORAGE_SCHEMA_VERSION,
    Storage,
    StorageError,
)


def _database_snapshot(root):
    database_root = Path(root) / "database"
    if not database_root.exists():
        return {}
    result = {
        path.name: {
            "bytes": path.read_bytes(),
            "mode": stat.S_IMODE(path.lstat().st_mode),
        }
        for path in sorted(database_root.iterdir())
        if path.is_file() or path.is_symlink()
    }
    result["__database_root__"] = {
        "mode": stat.S_IMODE(database_root.lstat().st_mode)
    }
    return result


def _seed_database(root, *, application_id, user_version):
    database_root = Path(root) / "database"
    database_root.mkdir(parents=True, mode=0o700)
    path = database_root / "private.sqlite3"
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("CREATE TABLE foreign_sentinel(value TEXT NOT NULL)")
        connection.execute("INSERT INTO foreign_sentinel(value) VALUES ('preserve-me')")
        connection.execute("PRAGMA application_id = %d" % application_id)
        connection.execute("PRAGMA user_version = %d" % user_version)
        connection.commit()
    finally:
        connection.close()
    os.chmod(str(path), 0o640)
    return path


def _projection_event(version):
    return create_event(
        event_type="verification.projection.recorded",
        event_id="urn:hapa:language:event:verification-projection-%d" % version,
        aggregate_id="verification:projection",
        aggregate_type="verification",
        aggregate_version=version,
        feed_id="verification:feed:%d" % version,
        feed_sequence=0,
        previous_digest=None,
        actor_id="verification:fixture",
        payload={
            "projection": {
                "object_id": "verification:projection",
                "object_type": "verification",
                "version": version,
                "operation": "upsert",
                "state": {"winner": version},
            }
        },
        privacy_class="local_private",
        export_class="never",
        # Deliberately regress wall-clock time as the logical version rises.
        occurred_at="2026-07-15T00:00:0%d.000Z" % (5 - version),
    )


class VerificationStorageTests(unittest.TestCase):
    def test_foreign_and_future_databases_are_refused_without_any_mutation(self):
        cases = (
            (
                "foreign",
                1234,
                0,
                "database_application_id_mismatch: partition=private",
            ),
            (
                "future",
                APPLICATION_ID,
                STORAGE_SCHEMA_VERSION + 98,
                "database_schema_newer_than_runtime: partition=private",
            ),
        )
        for name, application_id, user_version, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                _seed_database(
                    temporary,
                    application_id=application_id,
                    user_version=user_version,
                )
                os.chmod(str(Path(temporary) / "database"), 0o750)
                before = _database_snapshot(temporary)
                with self.assertRaises(StorageError) as caught:
                    Storage(temporary)
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(_database_snapshot(temporary), before)

    def test_new_and_owned_v0_databases_migrate_once_and_reopen_exactly(self):
        for ownership in ("new", "owned_v0"):
            with self.subTest(ownership=ownership), tempfile.TemporaryDirectory() as temporary:
                sentinel = None
                if ownership == "owned_v0":
                    sentinel = _seed_database(
                        temporary, application_id=APPLICATION_ID, user_version=0
                    )
                store = Storage(temporary)
                rows_before = {}
                for partition in ("private", "public"):
                    connection = store.connect(partition)
                    try:
                        self.assertEqual(
                            connection.execute("PRAGMA application_id").fetchone()[0],
                            APPLICATION_ID,
                        )
                        self.assertEqual(
                            connection.execute("PRAGMA user_version").fetchone()[0],
                            STORAGE_SCHEMA_VERSION,
                        )
                        rows_before[partition] = connection.execute(
                            "SELECT version, applied_at FROM schema_migrations ORDER BY version"
                        ).fetchall()
                        self.assertEqual(
                            [row[0] for row in rows_before[partition]],
                            list(range(1, STORAGE_SCHEMA_VERSION + 1)),
                        )
                    finally:
                        connection.close()
                if sentinel is not None:
                    connection = sqlite3.connect(str(sentinel))
                    try:
                        self.assertEqual(
                            connection.execute(
                                "SELECT value FROM foreign_sentinel"
                            ).fetchone()[0],
                            "preserve-me",
                        )
                    finally:
                        connection.close()

                reopened = Storage(temporary)
                for partition in ("private", "public"):
                    connection = reopened.connect(partition)
                    try:
                        rows_after = connection.execute(
                            "SELECT version, applied_at FROM schema_migrations ORDER BY version"
                        ).fetchall()
                        self.assertEqual(rows_after, rows_before[partition])
                    finally:
                        connection.close()

    def test_inconsistent_migration_history_is_actionable_and_unchanged(self):
        cases = (
            ("missing_history", (), "reason=version_history"),
            ("future_history", (1, 99), "database_schema_newer_than_runtime"),
        )
        for name, versions, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                path = _seed_database(
                    temporary,
                    application_id=APPLICATION_ID,
                    user_version=STORAGE_SCHEMA_VERSION,
                )
                if versions:
                    connection = sqlite3.connect(str(path))
                    try:
                        connection.execute(
                            "CREATE TABLE schema_migrations("
                            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
                        )
                        connection.executemany(
                            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                            [(version, "fixture") for version in versions],
                        )
                        connection.commit()
                    finally:
                        connection.close()
                before = _database_snapshot(temporary)
                with self.assertRaises(StorageError) as caught:
                    Storage(temporary)
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(_database_snapshot(temporary), before)

    def test_mid_migration_failure_rolls_back_schema_and_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            _seed_database(
                temporary, application_id=APPLICATION_ID, user_version=0
            )
            before = _database_snapshot(temporary)
            execute_schema = Storage._execute_schema

            def fail_after_schema(connection, script):
                execute_schema(connection, script)
                raise RuntimeError("verification_failpoint")

            with mock.patch.object(
                Storage, "_execute_schema", new=staticmethod(fail_after_schema)
            ):
                with self.assertRaises(StorageError) as caught:
                    Storage(temporary)
            self.assertEqual(
                str(caught.exception),
                "database_migration_failed: partition=private cause=RuntimeError",
            )
            self.assertEqual(_database_snapshot(temporary), before)

            path = Path(temporary) / "database" / "private.sqlite3"
            connection = sqlite3.connect(str(path))
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(
                    connection.execute("PRAGMA application_id").fetchone()[0],
                    APPLICATION_ID,
                )
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                self.assertEqual(tables, {"foreign_sentinel"})
            finally:
                connection.close()

    def test_projection_replay_converges_across_all_arrival_orders(self):
        events = tuple(_projection_event(version) for version in range(1, 5))
        digests = set()
        for order in itertools.permutations(events):
            with tempfile.TemporaryDirectory() as temporary:
                store = Storage(temporary)
                for event in order:
                    receipt = store.append_event("private", event)
                    self.assertTrue(receipt.accepted, receipt.reason)
                before = store.projection_digest("private")
                rebuilt = store.rebuild_projections("private")
                self.assertEqual(rebuilt.projection_digest, before)
                self.assertEqual(
                    store.projection("private", "verification:projection")["state"],
                    {"winner": 4},
                )
                digests.add(before)
        self.assertEqual(len(digests), 1)


if __name__ == "__main__":
    unittest.main()
