"""Deterministic bounded queries over sealed WikiDict snapshots.

The legacy corpus remains lossless source custody.  This module builds a
rebuildable, content-addressed query index bound to one verified slice seal and
offers the same bounded envelope shape for legacy and staged-current
snapshots.  It never promotes title alignments to lexical equivalence.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .corpus import CorpusStore
from .events import canonical_json, utc_now
from .wikidict_slices import (
    COVERAGE_TRUTH,
    SLICE_CONTENT_SCHEMA,
    SLICE_RECEIPT_SCHEMA,
    TRUTH_BOUNDARY,
)
from .wikidict_current_refresh import capacity_receipt_is_live


QUERY_INDEX_SCHEMA = "hapa.language.wikidict-query-index.v1"
QUERY_RECEIPT_SCHEMA = "hapa.language.wikidict-query-receipt.v1"
QUERY_RESULT_SCHEMA = "hapa.language.wikidict-query-result.v1"
CURRENT_DEBT_SCHEMA = "hapa.language.wikidict-current-debt.v1"
QUERY_APPLICATION_ID = 0x484C5149  # HLQI
QUERY_USER_VERSION = 1
MAX_QUERY_LIMIT = 100
MAX_CYCLE_LANGUAGES = 8
CHUNK_BYTES = 1024 * 1024
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")


class CorpusQueryError(RuntimeError):
    """A query index, cursor, snapshot, or bounded request failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt_digest(value: Mapping[str, Any]) -> str:
    return _digest_json({key: item for key, item in value.items() if key != "receipt_sha256"})


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CorpusQueryError("invalid_request", "%s must be non-empty text" % field)
    return value


def _language(value: Any, field: str = "language") -> str:
    value = _text(value, field)
    if _LANGUAGE_RE.fullmatch(value) is None:
        raise CorpusQueryError("language_invalid", "%s is not a language tag" % field)
    return value


def _limit(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_QUERY_LIMIT:
        raise CorpusQueryError(
            "query_limit_invalid", "query limit must be between 1 and %d" % MAX_QUERY_LIMIT
        )
    return value


def _bytes(value: Union[str, bytes], field: str) -> bytes:
    if isinstance(value, bytes):
        result = value
    elif isinstance(value, str):
        result = value.encode("utf-8")
    else:
        raise CorpusQueryError("invalid_request", "%s must be text or bytes" % field)
    if not result or len(result) > 4096:
        raise CorpusQueryError("invalid_request", "%s is outside its byte bound" % field)
    return result


def _file_hash(path: Path) -> Tuple[int, str]:
    if path.is_symlink():
        raise CorpusQueryError("unsafe_file", "query member cannot be a symbolic link")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise CorpusQueryError("unsafe_file", "query member is unavailable") from exc
    digest = hashlib.sha256()
    length = 0
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise CorpusQueryError("unsafe_file", "query members must be single-link regular files")
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            length += len(chunk)
    finally:
        os.close(descriptor)
    return length, digest.hexdigest()


def _read_json(path: Path) -> Dict[str, Any]:
    length, _ = _file_hash(path)
    if length > 32 * 1024 * 1024:
        raise CorpusQueryError("receipt_too_large", "query receipt exceeds its byte bound")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CorpusQueryError("receipt_invalid", "query receipt is invalid JSON") from exc
    if not isinstance(value, dict):
        raise CorpusQueryError("receipt_invalid", "query receipt must be an object")
    return value


def _write_json(path: Path, value: Mapping[str, Any], *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = (canonical_json(value) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_EXCL if exclusive else os.O_TRUNC
    descriptor = os.open(str(path), flags, 0o600)
    try:
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise CorpusQueryError("write_stalled", "query receipt write stalled")
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def validate_slice_receipt(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CorpusQueryError("slice_receipt_invalid", "slice receipt must be an object")
    receipt = json.loads(canonical_json(value))
    required = {
        "schema_version",
        "projection_id",
        "status",
        "stable_content_sha256",
        "custody_receipt_sha256",
        "stable_content",
        "custody",
        "receipt_sha256",
    }
    if set(receipt) != required or receipt.get("schema_version") != SLICE_RECEIPT_SCHEMA:
        raise CorpusQueryError("slice_receipt_invalid", "slice receipt fields are not closed")
    stable = receipt.get("stable_content")
    custody = receipt.get("custody")
    if (
        receipt.get("status") != "sealed"
        or not isinstance(stable, Mapping)
        or stable.get("schema_version") != SLICE_CONTENT_SCHEMA
        or receipt.get("stable_content_sha256") != _digest_json(stable)
        or not isinstance(custody, Mapping)
        or receipt.get("custody_receipt_sha256") != _digest_json(custody)
        or receipt.get("receipt_sha256") != _receipt_digest(receipt)
        or custody.get("stable_content_sha256") != receipt.get("stable_content_sha256")
    ):
        raise CorpusQueryError("slice_receipt_invalid", "slice receipt digests do not verify")
    boundary = stable.get("truth_and_inference_boundary")
    source = stable.get("source_identity")
    if (
        not isinstance(boundary, Mapping)
        or boundary.get("title_alignment_is_lexical_equivalence") is not False
        or boundary.get("accepted_for_teaching") is not False
        or boundary.get("discovery_eligible_rows") != 0
        or not isinstance(source, Mapping)
        or source.get("truth_boundary") != TRUTH_BOUNDARY
    ):
        raise CorpusQueryError("slice_truth_invalid", "slice truth boundary was weakened")
    return receipt


def _schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA application_id=1212961097;
        PRAGMA user_version=1;
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE entries(
          snapshot_id TEXT NOT NULL,
          row_id TEXT PRIMARY KEY,
          file_import_id TEXT NOT NULL,
          file_id TEXT NOT NULL,
          source_path TEXT NOT NULL,
          source_revision TEXT NOT NULL,
          line_number INTEGER NOT NULL,
          row_kind TEXT NOT NULL CHECK(row_kind IN ('pair','wordlist')),
          source_language TEXT NOT NULL,
          target_language TEXT,
          source_bytes BLOB NOT NULL,
          target_bytes BLOB,
          source_sha256 TEXT NOT NULL,
          target_sha256 TEXT,
          classification TEXT NOT NULL,
          semantic_eligibility TEXT NOT NULL,
          namespace_status TEXT NOT NULL,
          semantic_status TEXT NOT NULL,
          evidence_source TEXT NOT NULL,
          discovery_eligible INTEGER NOT NULL CHECK(discovery_eligible=0),
          uncertainty TEXT NOT NULL
        );
        CREATE INDEX entries_exact_idx ON entries(
          snapshot_id,source_language,target_language,source_sha256,source_bytes,row_id
        );
        CREATE INDEX entries_exact_all_idx ON entries(
          snapshot_id,source_language,source_sha256,source_bytes,row_id
        );
        CREATE INDEX entries_prefix_idx ON entries(
          snapshot_id,source_language,target_language,source_bytes,row_id
        );
        CREATE INDEX entries_prefix_all_idx ON entries(
          snapshot_id,source_language,source_bytes,row_id
        );
        CREATE INDEX entries_target_idx ON entries(
          snapshot_id,source_language,target_language,target_bytes,source_bytes,row_id
        ) WHERE row_kind='pair';
        CREATE INDEX entries_direction_idx ON entries(
          snapshot_id,source_language,target_language,row_id
        );
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
        """
    )


def _schema_fingerprint(connection: sqlite3.Connection) -> str:
    rows = [
        list(row)
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name,tbl_name,sql"
        )
    ]
    return _digest_json(rows)


def _entry_basis(row: Sequence[Any]) -> List[Any]:
    return [
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        int(row[5]),
        row[6],
        row[7],
        row[8],
        bytes(row[9]).hex(),
        None if row[10] is None else bytes(row[10]).hex(),
        row[11],
        row[12],
        row[13],
        row[14],
        row[15],
        row[16],
    ]


def _index_content_digest(connection: sqlite3.Connection) -> Tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    for row in connection.execute(
        """
        SELECT row_id,file_import_id,file_id,source_path,source_revision,line_number,row_kind,
               source_language,target_language,source_bytes,target_bytes,
               source_sha256,target_sha256,classification,
               semantic_eligibility,namespace_status,semantic_status
        FROM entries ORDER BY row_id
        """
    ):
        digest.update((canonical_json(_entry_basis(row)) + "\n").encode("utf-8"))
        count += 1
    return digest.hexdigest(), count


class LegacyQueryIndexBuilder:
    """Build one immutable query sidecar from a sealed legacy corpus cut."""

    def __init__(
        self,
        state_root: Union[str, Path],
        corpus: CorpusStore,
        slice_receipt: Mapping[str, Any],
    ) -> None:
        requested_root = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
        if requested_root.is_symlink() or not requested_root.is_dir():
            raise CorpusQueryError("state_unsafe", "query state root must be a real directory")
        self.state_root = Path(os.path.realpath(str(requested_root)))
        if corpus.state_root != self.state_root:
            raise CorpusQueryError("state_mismatch", "corpus and query state roots differ")
        self.corpus = corpus
        self.slice = validate_slice_receipt(slice_receipt)
        self.root = self.state_root / "wikidict-query-core" / "indexes" / "sha256"

    def build(self) -> Dict[str, Any]:
        stable_digest = str(self.slice["stable_content_sha256"])
        snapshot_id = "urn:hapa:language:wikidict-snapshot:legacy:sha256:" + stable_digest
        final = self.root / stable_digest[:2] / stable_digest
        receipt_path = self.state_root / "receipts" / "query" / (stable_digest + ".json")
        prior_receipt = _read_json(receipt_path) if receipt_path.exists() else None
        if final.exists() or final.is_symlink():
            receipt = _read_json(final / "receipt.json")
            LegacySnapshotIndex(final).close()
            if prior_receipt is not None and prior_receipt != receipt:
                raise CorpusQueryError("query_receipt_conflict", "persisted query receipt conflicts")
            return receipt
        source_identity = self.slice["stable_content"]["source_identity"]
        import_run_id = _text(source_identity.get("import_run_id"), "import_run_id")
        expected_rows = int(
            self.slice["stable_content"]["inventory_summary"]["physical_row_count"]
        )
        staging_parent = self.state_root / "wikidict-query-core" / "staging"
        staging_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        stage = Path(tempfile.mkdtemp(prefix=".query-stage-", dir=str(staging_parent)))
        database = stage / "index.sqlite3"
        target = sqlite3.connect(str(database), isolation_level=None)
        source = self.corpus.connect()
        try:
            _schema(target)
            target.execute("BEGIN IMMEDIATE")
            cursor = source.execute(
                """
                SELECT r.source_row_id,r.file_import_id,r.file_id,
                       d.source_path,d.source_revision,r.line_number,
                       r.row_kind,r.source_language,r.target_language,
                       r.source_text_utf8,r.target_text_utf8,
                       r.source_text_sha256,r.target_text_sha256,
                       r.classification,r.semantic_eligibility,
                       r.namespace_status,r.semantic_status
                FROM source_rows r
                JOIN file_imports f ON f.file_import_id=r.file_import_id
                JOIN dataset_files d ON d.file_id=r.file_id
                WHERE f.import_run_id=?
                ORDER BY r.source_row_id
                """,
                (import_run_id,),
            )
            inserted = 0
            digest = hashlib.sha256()
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                values = []
                for row in rows:
                    basis = _entry_basis(row)
                    digest.update((canonical_json(basis) + "\n").encode("utf-8"))
                    values.append(
                        (
                            snapshot_id,
                            row[0],
                            row[1],
                            row[2],
                            row[3],
                            row[4],
                            int(row[5]),
                            row[6],
                            row[7],
                            row[8],
                            bytes(row[9]),
                            None if row[10] is None else bytes(row[10]),
                            row[11],
                            row[12],
                            row[13],
                            row[14],
                            row[15],
                            row[16],
                            "wikidict_legacy_exact_source_row",
                            0,
                            "numeric_namespace_unknown_and_title_alignment_not_lexical_equivalence",
                        )
                    )
                target.executemany(
                    "INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
                inserted += len(values)
            if inserted != expected_rows:
                raise CorpusQueryError(
                    "slice_row_count_mismatch", "query index row count differs from slice seal"
                )
            content_digest = digest.hexdigest()
            metadata = {
                "schema": QUERY_INDEX_SCHEMA,
                "snapshot_id": snapshot_id,
                "stable_content_sha256": stable_digest,
                "index_content_sha256": content_digest,
            }
            target.executemany(
                "INSERT INTO metadata(key,value) VALUES (?,?)", sorted(metadata.items())
            )
            target.commit()
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise CorpusQueryError("index_integrity_failed", "query index integrity failed")
            schema_digest = _schema_fingerprint(target)
            target.execute("VACUUM")
        except Exception:
            try:
                target.rollback()
            except sqlite3.Error:
                pass
            target.close()
            source.close()
            shutil.rmtree(str(stage), ignore_errors=True)
            raise
        target.close()
        source.close()
        os.chmod(str(database), 0o600)
        database_bytes, database_sha256 = _file_hash(database)
        stable = self.slice["stable_content"]
        receipt_basis = {
            "schema": QUERY_RECEIPT_SCHEMA,
            "snapshot_id": snapshot_id,
            "snapshot_kind": "legacy_slice",
            "stable_content_sha256": stable_digest,
            "custody_receipt_sha256": self.slice["custody_receipt_sha256"],
            "slice_receipt_sha256": self.slice["receipt_sha256"],
            "corpus_digest": self.corpus.corpus_digest(),
            "index_content_sha256": content_digest,
            "row_count": inserted,
            "database_bytes": database_bytes,
            "database_sha256": database_sha256,
            "sqlite_application_id": QUERY_APPLICATION_ID,
            "sqlite_user_version": QUERY_USER_VERSION,
            "schema_fingerprint": schema_digest,
            "languages": list(stable["registry"]["languages"]),
            "coverage_sha256": stable["topology"]["coverage_sha256"],
            "fixtures_sha256": stable["offline_fixtures"]["fixtures_sha256"],
            "topology_summary": stable["topology"]["summary"],
            "truth_boundary": TRUTH_BOUNDARY,
            "coverage_truth": COVERAGE_TRUTH,
            "accepted_for_teaching": False,
            "discovery_eligible_rows": 0,
            "built_at": prior_receipt.get("built_at") if prior_receipt is not None else utc_now(),
        }
        receipt = {**receipt_basis, "receipt_sha256": _digest_json(receipt_basis)}
        if prior_receipt is not None and prior_receipt != receipt:
            shutil.rmtree(str(stage), ignore_errors=True)
            raise CorpusQueryError("query_receipt_conflict", "rebuilt query receipt conflicts")
        _write_json(stage / "receipt.json", receipt, exclusive=True)
        final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.replace(str(stage), str(final))
        parent_fd = os.open(str(final.parent), os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
        if receipt_path.exists():
            if _read_json(receipt_path) != receipt:
                raise CorpusQueryError("query_receipt_conflict", "persisted query receipt conflicts")
        else:
            _write_json(receipt_path, receipt, exclusive=True)
        return receipt


class LegacySnapshotIndex:
    """Read-only verified legacy query index."""

    def __init__(self, directory: Union[str, Path]) -> None:
        self.root = Path(directory).expanduser().absolute()
        if self.root.is_symlink() or not self.root.is_dir():
            raise CorpusQueryError("index_unsafe", "query index root is unsafe")
        self.receipt = _read_json(self.root / "receipt.json")
        if (
            self.receipt.get("schema") != QUERY_RECEIPT_SCHEMA
            or self.receipt.get("receipt_sha256") != _receipt_digest(self.receipt)
            or self.receipt.get("snapshot_kind") != "legacy_slice"
            or self.receipt.get("truth_boundary") != TRUTH_BOUNDARY
            or self.receipt.get("accepted_for_teaching") is not False
            or self.receipt.get("discovery_eligible_rows") != 0
        ):
            raise CorpusQueryError("query_receipt_invalid", "query receipt does not verify")
        database = self.root / "index.sqlite3"
        observed_bytes, observed_digest = _file_hash(database)
        if (
            observed_bytes != self.receipt.get("database_bytes")
            or observed_digest != self.receipt.get("database_sha256")
        ):
            raise CorpusQueryError("query_database_invalid", "query database digest does not verify")
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA query_only=ON")
        if (
            int(self.connection.execute("PRAGMA application_id").fetchone()[0])
            != QUERY_APPLICATION_ID
            or int(self.connection.execute("PRAGMA user_version").fetchone()[0])
            != QUERY_USER_VERSION
            or _schema_fingerprint(self.connection) != self.receipt.get("schema_fingerprint")
        ):
            self.close()
            raise CorpusQueryError("query_schema_invalid", "query index schema does not verify")
        digest, count = _index_content_digest(self.connection)
        if digest != self.receipt.get("index_content_sha256") or count != self.receipt.get("row_count"):
            self.close()
            raise CorpusQueryError("query_content_invalid", "query index content does not verify")
        self.snapshot_id = str(self.receipt["snapshot_id"])
        self.kind = "legacy_slice"

    def close(self) -> None:
        self.connection.close()

    def identity_rows(self) -> Iterator[Tuple[str, str, Dict[str, Any]]]:
        for row in self.connection.execute(
            """
            SELECT row_id,source_path,source_revision,line_number,
                   source_language,target_language,source_bytes,target_bytes,
                   classification,semantic_eligibility,namespace_status,semantic_status
            FROM entries
            ORDER BY hex(CAST(source_path AS BLOB)),line_number,
                     source_language,COALESCE(target_language,''),row_id
            """
        ):
            content = {
                "evidence_row_id": row[0],
                "source_path": row[1],
                "source_revision": row[2],
                "line_number": int(row[3]),
                "source_language": row[4],
                "target_language": row[5],
                "source_hex": bytes(row[6]).hex(),
                "target_hex": None if row[7] is None else bytes(row[7]).hex(),
                "classification": row[8],
                "semantic_eligibility": row[9],
                "namespace_status": row[10],
                "semantic_status": row[11],
            }
            identity = "legacy-line:%s:%020d:%s:%s" % (
                str(row[1]).encode("utf-8").hex(),
                int(row[3]),
                row[4],
                row[5] or "-",
            )
            comparison_content = {
                key: content[key]
                for key in (
                    "source_path",
                    "line_number",
                    "source_language",
                    "target_language",
                    "source_hex",
                    "target_hex",
                    "classification",
                    "semantic_eligibility",
                    "namespace_status",
                    "semantic_status",
                )
            }
            yield identity, _digest_json(comparison_content), content

    def coverage(self) -> Dict[str, Any]:
        pairs = {
            "%s>%s" % (row[0], row[1]): int(row[2])
            for row in self.connection.execute(
                """
                SELECT source_language,target_language,COUNT(*) FROM entries
                WHERE row_kind='pair' GROUP BY source_language,target_language
                ORDER BY source_language,target_language
                """
            )
        }
        languages = {
            str(row[0]): int(row[1])
            for row in self.connection.execute(
                "SELECT source_language,COUNT(*) FROM entries GROUP BY source_language ORDER BY source_language"
            )
        }
        return {
            "snapshot_id": self.snapshot_id,
            "snapshot_kind": self.kind,
            "languages": languages,
            "directions": pairs,
            "coverage_sha256": self.receipt["coverage_sha256"],
            "coverage_truth": COVERAGE_TRUTH,
        }


def _current_semantic_header(receipt: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "decision_id": receipt.get("decision_id"),
        "snapshot_date": receipt.get("snapshot_date"),
        "synthetic_fixture": receipt.get("synthetic_fixture"),
        "artifact_manifest_digest": receipt.get("artifact_manifest_digest"),
        "dumpstatus_manifest_digest": receipt.get("dumpstatus_manifest_digest"),
        "relation": receipt.get("relation"),
        "qid_role": receipt.get("qid_role"),
        "missing_relation": receipt.get("missing_relation"),
        "forbidden_inferences": receipt.get("forbidden_inferences"),
    }


class CurrentSnapshotIndex:
    """Deep read-only adapter for one staged current-refresh snapshot."""

    def __init__(self, directory: Union[str, Path]) -> None:
        try:
            from .wikidict_current_refresh import (
                SNAPSHOT_RECEIPT_SCHEMA,
                SQLITE_APPLICATION_ID,
                SQLITE_USER_VERSION,
                _file_sha256,
                _receipt_digest as current_receipt_digest,
                _schema_fingerprint as current_schema_fingerprint,
                _semantic_digest,
            )
        except ImportError as exc:
            raise CorpusQueryError("current_provider_unavailable", "current provider is unavailable") from exc
        self.root = Path(directory).expanduser().absolute()
        if self.root.is_symlink() or not self.root.is_dir():
            raise CorpusQueryError("current_snapshot_unsafe", "current snapshot root is unsafe")
        self.receipt = _read_json(self.root / "receipt.json")
        if (
            self.receipt.get("schema") != SNAPSHOT_RECEIPT_SCHEMA
            or self.receipt.get("receipt_digest") != current_receipt_digest(self.receipt)
            or self.receipt.get("queryable") is not True
            or self.receipt.get("truth_state") != "current_staged"
            or self.receipt.get("activation_performed") is not False
            or self.receipt.get("production_current_coverage_claimed") is not False
        ):
            raise CorpusQueryError("current_receipt_invalid", "current snapshot receipt does not verify")
        semantic = self.receipt.get("semantic_digest")
        if not isinstance(semantic, str) or _DIGEST_RE.fullmatch(semantic) is None or self.root.name != semantic:
            raise CorpusQueryError("current_identity_invalid", "current snapshot path is not its content address")
        database = self.root / "graph.sqlite3"
        observed_bytes, observed_digest = _file_sha256(database)
        if observed_bytes != self.receipt.get("database_bytes") or observed_digest != self.receipt.get("database_sha256"):
            raise CorpusQueryError("current_database_invalid", "current database digest does not verify")
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA query_only=ON")
        if (
            int(self.connection.execute("PRAGMA application_id").fetchone()[0])
            != SQLITE_APPLICATION_ID
            or int(self.connection.execute("PRAGMA user_version").fetchone()[0])
            != SQLITE_USER_VERSION
            or current_schema_fingerprint(self.connection) != self.receipt.get("schema_fingerprint")
        ):
            self.close()
            raise CorpusQueryError("current_schema_invalid", "current schema does not verify")
        computed = _semantic_digest(self.connection, _current_semantic_header(self.receipt))
        if computed != semantic:
            self.close()
            raise CorpusQueryError("current_semantic_invalid", "current semantic content address does not verify")
        counts = {
            "canonical_pages": int(self.connection.execute("SELECT COUNT(*) FROM canonical_pages").fetchone()[0]),
            "wikipedia_redirect_aliases": int(self.connection.execute("SELECT COUNT(*) FROM redirect_aliases").fetchone()[0]),
            "directed_topic_edges": int(self.connection.execute("SELECT COUNT(*) FROM topic_edges").fetchone()[0]),
            "quarantine_rows": int(self.connection.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]),
        }
        pairs = {
            "%s>%s" % (row[0], row[1]): int(row[2])
            for row in self.connection.execute(
                "SELECT source_language,target_language,COUNT(*) FROM topic_edges "
                "GROUP BY source_language,target_language ORDER BY source_language,target_language"
            )
        }
        if counts != self.receipt.get("counts") or pairs != self.receipt.get("directed_pair_counts"):
            self.close()
            raise CorpusQueryError("current_counts_invalid", "current count claims do not verify")
        self.snapshot_id = str(self.receipt["snapshot_id"])
        self.kind = "current_staged"

    def close(self) -> None:
        self.connection.close()

    def identity_rows(self) -> Iterator[Tuple[str, str, Dict[str, Any]]]:
        for row in self.connection.execute(
            "SELECT qid,source_language,target_language,source_title,target_title,relation "
            "FROM topic_edges ORDER BY qid,source_language,target_language"
        ):
            identity = "%s|%s|%s" % (row[0], row[1], row[2])
            content = {
                "qid": row[0],
                "source_language": row[1],
                "target_language": row[2],
                "source_hex": bytes(row[3]).hex(),
                "target_hex": bytes(row[4]).hex(),
                "relation": row[5],
            }
            yield identity, _digest_json(content), content

    def coverage(self) -> Dict[str, Any]:
        languages = {
            str(row[0]): {
                key: int(row[index])
                for index, key in enumerate(
                    (
                        "raw_page_rows",
                        "unique_page_count",
                        "namespace_zero_pages",
                        "pages_without_qid",
                        "excluded_non_main_pages",
                        "canonical_pages",
                        "redirect_aliases",
                        "quarantined_rows",
                    ),
                    start=1,
                )
            }
            for row in self.connection.execute("SELECT * FROM coverage ORDER BY language")
        }
        return {
            "snapshot_id": self.snapshot_id,
            "snapshot_kind": self.kind,
            "languages": languages,
            "directions": dict(self.receipt["directed_pair_counts"]),
            "coverage_truth": "missing_qid_or_edge_is_coverage_unknown",
        }


def current_snapshot_debt(
    capacity_receipt: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    capacity = dict(capacity_receipt or {})
    capacity_live = bool(capacity) and capacity_receipt_is_live(capacity)
    capacity_blocked = capacity_live and capacity.get("ok") is not True
    capacity_observation_expired = bool(capacity) and not capacity_live
    basis = {
        "schema": CURRENT_DEBT_SCHEMA,
        "status": "capacity_blocked" if capacity_blocked else "missing_current_snapshot",
        "code": (
            "current_capacity_gate_failed"
            if capacity_blocked
            else (
                "current_capacity_observation_expired"
                if capacity_observation_expired
                else "current_snapshot_not_built"
            )
        ),
        "queryable": False,
        "production_current_fabricated": False,
        "capacity_receipt": capacity if capacity else None,
        "capacity_receipt_live": capacity_live,
        "capacity_observation_expired": capacity_observation_expired,
        "next_action": (
            "free capacity and rerun the locked preflight"
            if capacity_blocked
            else (
                "rerun the live capacity preflight before production work"
                if capacity_observation_expired
                else "supply one verified staged-current snapshot receipt"
            )
        ),
    }
    return {**basis, "debt_sha256": _digest_json(basis)}


def persist_current_snapshot_debt(
    state_root: Union[str, Path],
    capacity_receipt: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist typed missing/capacity debt without creating a current claim."""

    requested = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
    if requested.is_symlink() or not requested.is_dir():
        raise CorpusQueryError("state_unsafe", "current-debt state root must be a real directory")
    root = Path(os.path.realpath(str(requested)))
    receipt = current_snapshot_debt(capacity_receipt)
    path = root / "receipts" / "current" / (
        "current-snapshot-debt-" + receipt["debt_sha256"] + ".json"
    )
    if path.exists():
        if _read_json(path) != receipt:
            raise CorpusQueryError("current_debt_conflict", "persisted current debt conflicts")
    else:
        _write_json(path, receipt, exclusive=True)
    return {**receipt, "receipt_path": str(path)}


def _encode_cursor(value: Mapping[str, Any]) -> str:
    basis = dict(value)
    envelope = {"basis": basis, "sha256": _digest_json(basis)}
    raw = canonical_json(envelope).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(value: Optional[str], query_sha256: str) -> Optional[List[Any]]:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 8192:
        raise CorpusQueryError("cursor_invalid", "query cursor is invalid")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        envelope = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise CorpusQueryError("cursor_invalid", "query cursor is malformed") from exc
    if (
        not isinstance(envelope, Mapping)
        or not isinstance(envelope.get("basis"), Mapping)
        or envelope.get("sha256") != _digest_json(envelope["basis"])
        or envelope["basis"].get("query_sha256") != query_sha256
        or not isinstance(envelope["basis"].get("after"), list)
    ):
        raise CorpusQueryError("cursor_invalid", "query cursor does not bind this query")
    return list(envelope["basis"]["after"])


def _prefix_upper(prefix: bytes) -> Optional[bytes]:
    value = bytearray(prefix)
    for index in range(len(value) - 1, -1, -1):
        if value[index] != 0xFF:
            value[index] += 1
            return bytes(value[: index + 1])
    return None


def _result_envelope(
    provider: Any,
    query: Mapping[str, Any],
    items: List[Dict[str, Any]],
    next_cursor: Optional[str],
) -> Dict[str, Any]:
    basis = {
        "schema": QUERY_RESULT_SCHEMA,
        "snapshot_id": provider.snapshot_id,
        "snapshot_kind": provider.kind,
        "query": dict(query),
        "items": items,
        "next_cursor": next_cursor,
        "count": len(items),
        "bounded": True,
        "network_required": False,
        "truth_boundary": (
            TRUTH_BOUNDARY
            if provider.kind == "legacy_slice"
            else "external_topic_identity_not_lexical_sense"
        ),
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
    }
    return {**basis, "result_sha256": _digest_json(basis)}


def _legacy_item(row: sqlite3.Row) -> Dict[str, Any]:
    source = bytes(row["source_bytes"])
    target = None if row["target_bytes"] is None else bytes(row["target_bytes"])
    return {
        "identity": row["row_id"],
        "language": row["source_language"],
        "script": "not_inferred",
        "original_string": source.decode("utf-8", "strict"),
        "original_utf8_hex": source.hex(),
        "snapshot_id": row["snapshot_id"],
        "direction": {
            "source_language": row["source_language"],
            "target_language": row["target_language"],
        },
        "target_original_string": None if target is None else target.decode("utf-8", "strict"),
        "target_utf8_hex": None if target is None else target.hex(),
        "evidence_source": {
            "kind": row["evidence_source"],
            "file_id": row["file_id"],
            "line_number": int(row["line_number"]),
        },
        "eligibility": {
            "semantic_eligibility": row["semantic_eligibility"],
            "namespace_status": row["namespace_status"],
            "discovery_eligible": False,
        },
        "uncertainty": [row["uncertainty"]],
        "classification": row["classification"],
        "semantic_status": row["semantic_status"],
    }


def _current_item(row: sqlite3.Row, snapshot_id: str) -> Dict[str, Any]:
    source = bytes(row["source_title"])
    target = bytes(row["target_title"])
    return {
        "identity": "%s|%s|%s" % (row["qid"], row["source_language"], row["target_language"]),
        "qid": row["qid"],
        "language": row["source_language"],
        "script": "not_inferred",
        "original_string": source.decode("utf-8", "strict"),
        "original_utf8_hex": source.hex(),
        "snapshot_id": snapshot_id,
        "direction": {
            "source_language": row["source_language"],
            "target_language": row["target_language"],
        },
        "target_original_string": target.decode("utf-8", "strict"),
        "target_utf8_hex": target.hex(),
        "evidence_source": {"kind": row["relation"], "qid": row["qid"]},
        "eligibility": {
            "semantic_eligibility": "topic_alignment_only",
            "namespace_status": "numeric_namespace_zero_verified",
            "discovery_eligible": False,
        },
        "uncertainty": ["external_topic_identity_is_not_lexical_sense"],
        "classification": "source_observation",
        "semantic_status": row["relation"],
    }


class CorpusQueryCore:
    """Bounded exact/prefix/pair/neighborhood/reciprocal/cycle facade."""

    def __init__(
        self,
        legacy_index: Union[str, Path, LegacySnapshotIndex],
        *,
        current_snapshot: Optional[Union[str, Path, CurrentSnapshotIndex]] = None,
        current_capacity_receipt: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.legacy = (
            legacy_index
            if isinstance(legacy_index, LegacySnapshotIndex)
            else LegacySnapshotIndex(legacy_index)
        )
        self.current = (
            current_snapshot
            if isinstance(current_snapshot, CurrentSnapshotIndex)
            else CurrentSnapshotIndex(current_snapshot)
            if current_snapshot is not None
            else None
        )
        self.current_debt = None if self.current is not None else current_snapshot_debt(
            current_capacity_receipt
        )
        self.providers = {self.legacy.snapshot_id: self.legacy}
        if self.current is not None:
            self.providers[self.current.snapshot_id] = self.current

    def close(self) -> None:
        closed = set()
        for provider in self.providers.values():
            if id(provider) not in closed:
                provider.close()
                closed.add(id(provider))

    def provider(self, snapshot_id: str) -> Any:
        if snapshot_id not in self.providers:
            raise CorpusQueryError("snapshot_unavailable", "requested snapshot is not registered")
        return self.providers[snapshot_id]

    def status(self) -> Dict[str, Any]:
        basis = {
            "schema": "hapa.language.wikidict-query-status.v1",
            "snapshots": [
                {"snapshot_id": item.snapshot_id, "snapshot_kind": item.kind, "queryable": True}
                for item in sorted(self.providers.values(), key=lambda row: row.snapshot_id)
            ],
            "current": (
                {"snapshot_id": self.current.snapshot_id, "status": "current_staged", "queryable": True}
                if self.current is not None
                else self.current_debt
            ),
            "max_query_limit": MAX_QUERY_LIMIT,
            "network_required": False,
        }
        return {**basis, "status_sha256": _digest_json(basis)}

    def exact_title(
        self,
        snapshot_id: str,
        language: str,
        title: Union[str, bytes],
        *,
        target_language: Optional[str] = None,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        language = _language(language)
        target = None if target_language is None else _language(target_language, "target_language")
        raw = _bytes(title, "title")
        limit = _limit(limit)
        query = {
            "kind": "exact_title",
            "language": language,
            "target_language": target,
            "title_utf8_hex": raw.hex(),
            "limit": limit,
        }
        query_sha = _digest_json({key: value for key, value in query.items() if key != "limit"})
        after = _decode_cursor(cursor, query_sha)
        after_id = "" if after is None else _text(after[0], "cursor.after")
        if provider.kind == "legacy_slice":
            parameters: List[Any] = [snapshot_id, language]
            statement = (
                "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
            )
            if target is not None:
                statement += "AND target_language=? "
                parameters.append(target)
            statement += "AND source_sha256=? AND source_bytes=? AND row_id>? ORDER BY row_id LIMIT ?"
            parameters.extend((hashlib.sha256(raw).hexdigest(), raw, after_id, limit + 1))
            rows = list(provider.connection.execute(statement, tuple(parameters)))
            items = [_legacy_item(row) for row in rows[:limit]]
            last = rows[limit - 1]["row_id"] if len(rows) > limit else None
        else:
            parameters = [language, raw]
            statement = (
                "SELECT * FROM topic_edges WHERE source_language=? AND source_title=? "
            )
            if target is not None:
                statement += "AND target_language=? "
                parameters.append(target)
            statement += "AND (qid || '|' || source_language || '|' || target_language)>? "
            statement += "ORDER BY qid,source_language,target_language LIMIT ?"
            parameters.extend((after_id, limit + 1))
            rows = list(provider.connection.execute(statement, tuple(parameters)))
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                "%s|%s|%s" % (rows[limit - 1]["qid"], rows[limit - 1]["source_language"], rows[limit - 1]["target_language"])
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": [last]}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def prefix_title(
        self,
        snapshot_id: str,
        language: str,
        prefix: Union[str, bytes],
        *,
        target_language: Optional[str] = None,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        language = _language(language)
        target = None if target_language is None else _language(target_language, "target_language")
        raw = _bytes(prefix, "prefix")
        upper = _prefix_upper(raw)
        if upper is None:
            raise CorpusQueryError("prefix_unbounded", "all-FF prefix has no bounded upper range")
        limit = _limit(limit)
        query = {
            "kind": "prefix_title",
            "language": language,
            "target_language": target,
            "prefix_utf8_hex": raw.hex(),
            "limit": limit,
        }
        query_sha = _digest_json({key: value for key, value in query.items() if key != "limit"})
        after = _decode_cursor(cursor, query_sha)
        after_source = b"" if after is None else bytes.fromhex(_text(after[0], "cursor.source"))
        after_id = "" if after is None else _text(after[1], "cursor.id")
        if provider.kind == "legacy_slice":
            parameters: List[Any] = [snapshot_id, language]
            statement = "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
            if target is not None:
                statement += "AND target_language=? "
                parameters.append(target)
            statement += (
                "AND source_bytes>=? AND source_bytes<? "
                "AND (source_bytes>? OR (source_bytes=? AND row_id>?)) "
                "ORDER BY source_bytes,row_id LIMIT ?"
            )
            parameters.extend((raw, upper, after_source, after_source, after_id, limit + 1))
            rows = list(provider.connection.execute(statement, tuple(parameters)))
            items = [_legacy_item(row) for row in rows[:limit]]
            last = (
                [bytes(rows[limit - 1]["source_bytes"]).hex(), rows[limit - 1]["row_id"]]
                if len(rows) > limit
                else None
            )
        else:
            parameters = [language]
            target_clause = ""
            if target is not None:
                target_clause = "AND target_language=? "
                parameters.append(target)
            parameters.extend((raw, upper, after_source, after_source, after_id, limit + 1))
            rows = list(
                provider.connection.execute(
                    """
                    SELECT * FROM topic_edges
                    WHERE source_language=? %s AND source_title>=? AND source_title<?
                      AND (source_title>? OR (
                        source_title=? AND (qid || '|' || source_language || '|' || target_language)>?
                      ))
                    ORDER BY source_title,qid,source_language,target_language LIMIT ?
                    """ % target_clause,
                    tuple(parameters),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                [
                    bytes(rows[limit - 1]["source_title"]).hex(),
                    "%s|%s|%s" % (rows[limit - 1]["qid"], rows[limit - 1]["source_language"], rows[limit - 1]["target_language"]),
                ]
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": last}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def pair(
        self,
        snapshot_id: str,
        source_language: str,
        target_language: str,
        *,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        source = _language(source_language, "source_language")
        target = _language(target_language, "target_language")
        if source == target:
            raise CorpusQueryError("direction_invalid", "pair query requires different languages")
        limit = _limit(limit)
        query = {"kind": "pair", "source_language": source, "target_language": target, "limit": limit}
        query_sha = _digest_json({key: value for key, value in query.items() if key != "limit"})
        after = _decode_cursor(cursor, query_sha)
        after_id = "" if after is None else _text(after[0], "cursor.after")
        if provider.kind == "legacy_slice":
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
                    "AND target_language=? AND row_id>? ORDER BY row_id LIMIT ?",
                    (snapshot_id, source, target, after_id, limit + 1),
                )
            )
            items = [_legacy_item(row) for row in rows[:limit]]
            last = rows[limit - 1]["row_id"] if len(rows) > limit else None
        else:
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM topic_edges WHERE source_language=? AND target_language=? "
                    "AND (qid || '|' || source_language || '|' || target_language)>? "
                    "ORDER BY qid,source_language,target_language LIMIT ?",
                    (source, target, after_id, limit + 1),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                "%s|%s|%s" % (rows[limit - 1]["qid"], source, target)
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": [last]}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def neighborhood(
        self,
        snapshot_id: str,
        language: str,
        title: Union[str, bytes],
        *,
        limit: int = 25,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        language = _language(language)
        raw = _bytes(title, "title")
        limit = _limit(limit)
        query = {"kind": "neighborhood", "language": language, "title_utf8_hex": raw.hex(), "limit": limit}
        if provider.kind == "legacy_slice":
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
                    "AND source_sha256=? AND source_bytes=? AND target_language IS NOT NULL "
                    "ORDER BY target_language,row_id LIMIT ?",
                    (snapshot_id, language, hashlib.sha256(raw).hexdigest(), raw, limit),
                )
            )
            items = [_legacy_item(row) for row in rows]
        else:
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM topic_edges WHERE source_language=? AND source_title=? "
                    "ORDER BY target_language,qid LIMIT ?",
                    (language, raw, limit),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows]
        return _result_envelope(provider, query, items, None)

    def reciprocal(
        self,
        snapshot_id: str,
        source_language: str,
        target_language: str,
        source_title: Union[str, bytes],
        *,
        limit: int = 25,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        source = _language(source_language, "source_language")
        target = _language(target_language, "target_language")
        raw = _bytes(source_title, "source_title")
        limit = _limit(limit)
        query = {
            "kind": "reciprocal",
            "source_language": source,
            "target_language": target,
            "source_utf8_hex": raw.hex(),
            "limit": limit,
        }
        if provider.kind == "legacy_slice":
            rows = list(
                provider.connection.execute(
                    """
                    SELECT f.row_id AS forward_id,r.row_id AS reverse_id,
                           f.source_bytes AS source_bytes,f.target_bytes AS target_bytes,
                           f.classification AS forward_classification,
                           r.classification AS reverse_classification
                    FROM entries f JOIN entries r
                      ON r.snapshot_id=f.snapshot_id
                     AND r.source_language=f.target_language
                     AND r.target_language=f.source_language
                     AND r.source_bytes=f.target_bytes
                     AND r.target_bytes=f.source_bytes
                    WHERE f.snapshot_id=? AND f.source_language=? AND f.target_language=?
                      AND f.source_sha256=? AND f.source_bytes=?
                    ORDER BY f.row_id,r.row_id LIMIT ?
                    """,
                    (snapshot_id, source, target, hashlib.sha256(raw).hexdigest(), raw, limit),
                )
            )
            items = [
                {
                    "forward_identity": row[0],
                    "reverse_identity": row[1],
                    "source_utf8_hex": bytes(row[2]).hex(),
                    "target_utf8_hex": bytes(row[3]).hex(),
                    "forward_classification": row[4],
                    "reverse_classification": row[5],
                    "reciprocal_evidence_only": True,
                }
                for row in rows
            ]
        else:
            rows = list(
                provider.connection.execute(
                    """
                    SELECT f.* FROM topic_edges f JOIN topic_edges r
                      ON r.qid=f.qid AND r.source_language=f.target_language
                     AND r.target_language=f.source_language
                    WHERE f.source_language=? AND f.target_language=? AND f.source_title=?
                    ORDER BY f.qid LIMIT ?
                    """,
                    (source, target, raw, limit),
                )
            )
            items = [
                {**_current_item(row, provider.snapshot_id), "reciprocal_evidence_only": True}
                for row in rows
            ]
        return _result_envelope(provider, query, items, None)

    def cycle(
        self,
        snapshot_id: str,
        languages: Sequence[str],
        seed: Union[str, bytes],
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        selected = [_language(value, "languages") for value in languages]
        if (
            not 2 <= len(selected) <= MAX_CYCLE_LANGUAGES
            or len(set(selected)) != len(selected)
        ):
            raise CorpusQueryError("cycle_invalid", "cycle languages must be unique and bounded")
        raw = _bytes(seed, "seed")
        query = {"kind": "cycle", "languages": selected, "seed_utf8_hex": raw.hex()}
        if provider.kind == "current_staged":
            qids = [
                str(row[0])
                for row in provider.connection.execute(
                    "SELECT qid FROM canonical_pages WHERE language=? AND title=? ORDER BY qid LIMIT 100",
                    (selected[0], raw),
                )
            ]
            items = []
            for qid in qids:
                pages = {
                    str(row[0]): bytes(row[1])
                    for row in provider.connection.execute(
                        "SELECT language,title FROM canonical_pages WHERE qid=? ORDER BY language",
                        (qid,),
                    )
                }
                if all(language in pages for language in selected):
                    items.append(
                        {
                            "qid": qid,
                            "languages": selected,
                            "titles_utf8_hex": [pages[language].hex() for language in selected],
                            "cycle_evidence_only": True,
                        }
                    )
        else:
            current = raw
            edges = []
            closed = True
            route = selected + [selected[0]]
            for source, target in zip(route, route[1:]):
                row = provider.connection.execute(
                    "SELECT row_id,source_bytes,target_bytes FROM entries WHERE snapshot_id=? "
                    "AND source_language=? AND target_language=? AND source_bytes=? "
                    "ORDER BY row_id LIMIT 1",
                    (snapshot_id, source, target, current),
                ).fetchone()
                if row is None:
                    closed = False
                    break
                current = bytes(row[2])
                edges.append({"identity": row[0], "source_utf8_hex": bytes(row[1]).hex(), "target_utf8_hex": current.hex()})
            items = (
                [{"languages": selected, "edges": edges, "cycle_evidence_only": True}]
                if closed and current == raw
                else []
            )
        return _result_envelope(provider, query, items[:MAX_QUERY_LIMIT], None)

    def coverage(self, snapshot_id: str) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        coverage = provider.coverage()
        basis = {
            "schema": QUERY_RESULT_SCHEMA,
            "snapshot_id": snapshot_id,
            "snapshot_kind": provider.kind,
            "query": {"kind": "coverage"},
            "coverage": coverage,
            "bounded": True,
            "network_required": False,
            "lexical_absence_claimed": False,
        }
        return {**basis, "result_sha256": _digest_json(basis)}

    def health(self, snapshot_id: str) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        integrity = provider.connection.execute("PRAGMA integrity_check").fetchone()[0]
        basis = {
            "schema": QUERY_RESULT_SCHEMA,
            "snapshot_id": snapshot_id,
            "snapshot_kind": provider.kind,
            "query": {"kind": "health"},
            "ok": integrity == "ok",
            "sqlite_integrity": integrity,
            "row_count": (
                provider.receipt["row_count"]
                if provider.kind == "legacy_slice"
                else provider.receipt["counts"]["directed_topic_edges"]
            ),
            "bounded": True,
            "network_required": False,
        }
        return {**basis, "result_sha256": _digest_json(basis)}

    def query_plan_audit(self) -> Dict[str, Any]:
        plans = {}
        for name, statement, parameters, expected in (
            (
                "legacy_exact",
                "SELECT row_id FROM entries WHERE snapshot_id=? AND source_language=? "
                "AND target_language=? AND source_sha256=? AND source_bytes=? ORDER BY row_id LIMIT 10",
                (self.legacy.snapshot_id, "en", "it", "0" * 64, b"x"),
                "entries_exact_idx",
            ),
            (
                "legacy_prefix",
                "SELECT row_id FROM entries WHERE snapshot_id=? AND source_language=? "
                "AND target_language=? AND source_bytes>=? AND source_bytes<? ORDER BY source_bytes,row_id LIMIT 10",
                (self.legacy.snapshot_id, "en", "it", b"a", b"b"),
                "entries_prefix_idx",
            ),
            (
                "legacy_pair",
                "SELECT row_id FROM entries WHERE snapshot_id=? AND source_language=? "
                "AND target_language=? ORDER BY row_id LIMIT 10",
                (self.legacy.snapshot_id, "en", "it"),
                "entries_direction_idx",
            ),
        ):
            details = [
                str(row[3])
                for row in self.legacy.connection.execute(
                    "EXPLAIN QUERY PLAN " + statement, parameters
                )
            ]
            plans[name] = {
                "ok": any(expected in detail for detail in details),
                "expected_index": expected,
                "details": details,
            }
        basis = {
            "schema": "hapa.language.wikidict-query-plan-audit.v1",
            "ok": all(value["ok"] for value in plans.values()),
            "plans": plans,
            "max_query_limit": MAX_QUERY_LIMIT,
        }
        return {**basis, "audit_sha256": _digest_json(basis)}


__all__ = [
    "CURRENT_DEBT_SCHEMA",
    "CorpusQueryCore",
    "CorpusQueryError",
    "CurrentSnapshotIndex",
    "LegacyQueryIndexBuilder",
    "LegacySnapshotIndex",
    "MAX_QUERY_LIMIT",
    "QUERY_RECEIPT_SCHEMA",
    "current_snapshot_debt",
    "persist_current_snapshot_debt",
    "validate_slice_receipt",
]
