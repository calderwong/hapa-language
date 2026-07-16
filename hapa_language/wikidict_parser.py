"""Lossless, bounded parser for the verified frozen WikiDict seed.

Legacy WikiDict rows are weak title observations with unknown namespace.  This
module preserves their exact bytes and direction but deliberately creates no
title identities, namespace-zero observations, directed graph edges, lexical
equivalence claims, or teaching Cards.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .artifacts import ArtifactError, ArtifactStore
from .contracts import ContractError
from .corpus import CorpusError, CorpusStore, stable_id, wikidict_import_digest
from .events import canonical_json
from .wikidict_acquisition import (
    CATALOG_SCOPE,
    FIXTURE_SCOPE,
    TRUTH_BOUNDARY,
    AcquisitionError,
    WikidictAcquisitionManager,
)
from .wikidict_catalog import validate_wikidict_source_catalog


PARSER_VERSION = "hapa.language.wikidict-legacy-parser.v1"
IMPORT_RECEIPT_SCHEMA = "hapa.language.wikidict-legacy-import-receipt.v1"
FILE_RECEIPT_SCHEMA = "hapa.language.wikidict-file-import-receipt.v1"
READ_CHUNK_BYTES = 64 * 1024
MAX_ROW_BYTES = 1024 * 1024
UTF8_BOM = b"\xef\xbb\xbf"


class WikidictParserError(RuntimeError):
    """A verified artifact could not cross the strict parser boundary."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        source_path: Optional[str] = None,
        line_number: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.source_path = source_path
        self.line_number = line_number


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Mapping[str, Any]) -> str:
    return _sha256(canonical_json(dict(value)).encode("utf-8"))


def _feed_framed(digest: "hashlib._Hash", value: bytes) -> None:
    digest.update(len(value).to_bytes(8, "big"))
    digest.update(value)


def derive_text_forms(exact_utf8: bytes) -> Dict[str, str]:
    """Return explicit derived forms without replacing exact source bytes."""

    if not isinstance(exact_utf8, bytes) or not exact_utf8:
        raise WikidictParserError("invalid_text", "exact UTF-8 must be non-empty bytes")
    try:
        exact_text = exact_utf8.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise WikidictParserError("invalid_utf8", "source field is not valid UTF-8") from exc
    nfc_text = unicodedata.normalize("NFC", exact_text)
    return {
        "exact_text": exact_text,
        "nfc_text": nfc_text,
        "search_text": unicodedata.normalize("NFC", nfc_text.casefold()),
    }


class WikidictLegacyImporter:
    """Import one complete verified acquisition job into one CorpusStore."""

    def __init__(
        self,
        acquisition: WikidictAcquisitionManager,
        corpus: CorpusStore,
        *,
        _test_fixture_contract: Optional[Mapping[str, Mapping[str, Any]]] = None,
        _fault_hook: Optional[Callable[[str, Mapping[str, Any]], None]] = None,
    ) -> None:
        if Path(acquisition.state_root) != Path(corpus.state_root):
            raise WikidictParserError(
                "state_root_mismatch",
                "acquisition and corpus custody must share one state root",
            )
        if not isinstance(acquisition.artifact_store, ArtifactStore):
            raise WikidictParserError(
                "artifact_store_unavailable", "acquisition artifact custody is unavailable"
            )
        self.acquisition = acquisition
        self.corpus = corpus
        self.artifacts = acquisition.artifact_store
        try:
            catalog = validate_wikidict_source_catalog(
                copy.deepcopy(acquisition.catalog)
            )
        except ContractError as exc:
            raise WikidictParserError(
                "catalog_authority_invalid",
                "the acquisition catalog is not a valid parser authority",
            ) from exc
        # A canonical string is the sealed authority.  Never expose a mutable
        # catalog object that can relabel a direction between construction and
        # import.
        self._catalog_json = canonical_json(catalog)
        self._catalog_id = catalog["catalog_id"]
        self._fixture_contract = self._validate_fixture_contract(
            _test_fixture_contract
        )
        self._fault_hook = _fault_hook

    @staticmethod
    def _validate_fixture_contract(
        value: Optional[Mapping[str, Mapping[str, Any]]]
    ) -> Optional[Dict[str, Dict[str, Any]]]:
        if value is None:
            return None
        if not isinstance(value, Mapping) or not value:
            raise WikidictParserError(
                "fixture_contract_invalid", "test fixture contract must be a non-empty mapping"
            )
        result: Dict[str, Dict[str, Any]] = {}
        fields = {
            "artifact_id",
            "artifact_kind",
            "source_language",
            "target_language",
            "language",
            "semantic_status",
        }
        for source_path, raw in value.items():
            if (
                not isinstance(source_path, str)
                or not source_path
                or not isinstance(raw, Mapping)
                or set(raw) != fields
            ):
                raise WikidictParserError(
                    "fixture_contract_invalid", "test fixture contract is not closed"
                )
            row = dict(raw)
            kind = row.get("artifact_kind")
            if kind == "directed_title_alignment":
                if (
                    not isinstance(row.get("source_language"), str)
                    or not isinstance(row.get("target_language"), str)
                    or row["source_language"] == row["target_language"]
                    or row.get("language") is not None
                    or row.get("semantic_status")
                    != "interwiki_title_alignment_only"
                ):
                    raise WikidictParserError(
                        "fixture_contract_invalid", "fixture pair authority is invalid"
                    )
            elif kind == "monolingual_title_wordlist":
                if (
                    row.get("source_language") is not None
                    or row.get("target_language") is not None
                    or not isinstance(row.get("language"), str)
                    or row.get("semantic_status")
                    != "monolingual_title_membership_only"
                ):
                    raise WikidictParserError(
                        "fixture_contract_invalid", "fixture wordlist authority is invalid"
                    )
            else:
                raise WikidictParserError(
                    "fixture_contract_invalid", "fixture artifact kind is unsupported"
                )
            result[source_path] = row
        return result

    def _fault(self, stage: str, details: Mapping[str, Any]) -> None:
        if self._fault_hook is not None:
            self._fault_hook(stage, dict(details))

    def _data_authorities(
        self, receipt: Mapping[str, Any]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        snapshot = receipt["snapshot"]
        inventory = snapshot["inventory"]
        scope = snapshot["scope"]
        if scope == CATALOG_SCOPE:
            try:
                catalog = validate_wikidict_source_catalog(
                    json.loads(self._catalog_json)
                )
            except (ContractError, json.JSONDecodeError, TypeError) as exc:
                raise WikidictParserError(
                    "catalog_authority_invalid",
                    "the sealed parser catalog authority is invalid",
                ) from exc
            catalog_rows: Dict[str, Dict[str, Any]] = {}
            for artifact in catalog["artifacts"]:
                source_path = artifact["repository_id"] + "/" + artifact["git_path"]
                catalog_rows[source_path] = dict(artifact)
            expected_paths = set(catalog_rows)
            actual_paths = {
                row["source_path"] for row in inventory if row["role"] == "data"
            }
            if actual_paths != expected_paths:
                raise WikidictParserError(
                    "catalog_data_closure_mismatch",
                    "verified acquisition data does not match the validated catalog",
                )
            authorities = catalog_rows
        elif scope == FIXTURE_SCOPE and self._fixture_contract is not None:
            actual_paths = {
                row["source_path"] for row in inventory if row["role"] == "data"
            }
            if actual_paths != set(self._fixture_contract):
                raise WikidictParserError(
                    "fixture_data_closure_mismatch",
                    "fixture data does not match its explicit test authority",
                )
            authorities = self._fixture_contract
        else:
            raise WikidictParserError(
                "source_scope_unsupported",
                "the public importer accepts only the validated pinned catalog",
            )

        repositories = {
            row["repository_id"]: row for row in snapshot["repositories"]
        }
        data_specs: List[Dict[str, Any]] = []
        all_specs: List[Dict[str, Any]] = []
        seen_paths = set()
        for inventory_row in sorted(inventory, key=lambda row: row["source_path"]):
            source_path = inventory_row["source_path"]
            if source_path in seen_paths or "/" not in source_path:
                raise WikidictParserError(
                    "snapshot_inventory_invalid", "snapshot source paths are not unique"
                )
            seen_paths.add(source_path)
            repository_id = source_path.split("/", 1)[0]
            repository = repositories.get(repository_id)
            if repository is None:
                raise WikidictParserError(
                    "snapshot_inventory_invalid", "snapshot repository lineage is incomplete"
                )
            base = {
                "source_path": source_path,
                "role": inventory_row["role"],
                "artifact_sha256": inventory_row["sha256"],
                "byte_length": inventory_row["bytes"],
                "git_blob_oid": inventory_row["git_blob_oid"],
                "source_revision": repository["commit_oid"],
            }
            if inventory_row["role"] != "data":
                base.update(
                    {
                        "artifact_id": None,
                        "artifact_kind": "source_" + inventory_row["role"],
                        "source_language": None,
                        "target_language": None,
                        "row_format": None,
                        "semantic_status": None,
                    }
                )
                all_specs.append(base)
                continue
            authority = authorities[source_path]
            if (
                scope == CATALOG_SCOPE
                and inventory_row.get("artifact_id") != authority["artifact_id"]
            ):
                raise WikidictParserError(
                    "catalog_artifact_identity_mismatch",
                    "snapshot artifact identity does not match the catalog",
                )
            if authority["artifact_kind"] == "directed_title_alignment":
                source_language = authority["source_language"]
                target_language = authority["target_language"]
                row_format = "pair_tsv"
            else:
                source_language = authority["language"]
                target_language = None
                row_format = "wordlist"
            base.update(
                {
                    "artifact_id": authority["artifact_id"],
                    "artifact_kind": authority["artifact_kind"],
                    "source_language": source_language,
                    "target_language": target_language,
                    "row_format": row_format,
                    "semantic_status": authority["semantic_status"],
                }
            )
            data_specs.append(base)
            all_specs.append(base)
        return data_specs, all_specs

    @contextmanager
    def _import_lock(self) -> Iterator[None]:
        """Serialize imports on the validated corpus-directory inode."""

        state_descriptor = -1
        corpus_descriptor = -1
        locked = False
        try:
            state_descriptor, corpus_descriptor = self.corpus._validated_roots()
            details = os.fstat(corpus_descriptor)
            if (
                not stat.S_ISDIR(details.st_mode)
                or details.st_nlink < 1
                or details.st_uid != os.getuid()
            ):
                raise WikidictParserError(
                    "import_lock_unsafe",
                    "the WikiDict import root is not a live owner directory",
                )
            # A directory inode cannot be split by unlinking and recreating a
            # replaceable marker file while another importer is waiting.
            fcntl.flock(corpus_descriptor, fcntl.LOCK_EX)
            locked = True
            after_lock = os.fstat(corpus_descriptor)
            check_state, check_corpus = self.corpus._validated_roots()
            try:
                current = os.fstat(check_corpus)
                if (
                    (after_lock.st_dev, after_lock.st_ino)
                    != (details.st_dev, details.st_ino)
                    or (current.st_dev, current.st_ino)
                    != (details.st_dev, details.st_ino)
                    or not stat.S_ISDIR(after_lock.st_mode)
                    or after_lock.st_nlink < 1
                    or after_lock.st_uid != os.getuid()
                ):
                    raise WikidictParserError(
                        "import_lock_unsafe",
                        "the WikiDict import root changed while acquiring its lock",
                    )
            finally:
                os.close(check_corpus)
                os.close(check_state)
            yield
        except OSError as exc:
            raise WikidictParserError(
                "import_lock_unavailable",
                "the WikiDict import root lock could not be acquired safely",
            ) from exc
        finally:
            if corpus_descriptor >= 0:
                try:
                    if locked:
                        fcntl.flock(corpus_descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(corpus_descriptor)
            if state_descriptor >= 0:
                os.close(state_descriptor)

    @staticmethod
    def _create_stage(connection: sqlite3.Connection) -> None:
        CorpusStore._execute_schema(
            connection,
            """
            CREATE TEMP TABLE wikidict_source_stage (
                source_row_id TEXT PRIMARY KEY,
                file_import_id TEXT NOT NULL,
                dataset_id TEXT NOT NULL,
                file_id TEXT NOT NULL,
                line_number INTEGER NOT NULL,
                byte_offset INTEGER NOT NULL,
                raw_row_bytes BLOB NOT NULL,
                raw_row_sha256 TEXT NOT NULL,
                line_terminated INTEGER NOT NULL,
                row_kind TEXT NOT NULL,
                source_language TEXT NOT NULL,
                target_language TEXT,
                source_text_utf8 BLOB NOT NULL,
                source_text_sha256 TEXT NOT NULL,
                target_text_utf8 BLOB,
                target_text_sha256 TEXT,
                classification TEXT NOT NULL DEFAULT 'source_observation',
                duplicate_of_line_number INTEGER,
                conflict_group_sha256 TEXT,
                anomaly_status TEXT NOT NULL,
                semantic_eligibility TEXT NOT NULL,
                namespace_status TEXT NOT NULL,
                semantic_status TEXT NOT NULL,
                UNIQUE (file_id, line_number)
            );
            CREATE INDEX wikidict_stage_raw_idx
                ON wikidict_source_stage (file_id, raw_row_sha256, line_number);
            CREATE INDEX wikidict_stage_source_idx
                ON wikidict_source_stage (
                    file_id, source_text_sha256, source_text_utf8,
                    target_text_utf8, line_number
                );
            """
        )
        if not connection.in_transaction:
            raise CorpusError("parser staging escaped its outer transaction")

    @staticmethod
    def _stream_records(
        descriptor: int,
        source_path: str,
        file_digest: "hashlib._Hash",
    ) -> Iterator[Tuple[int, int, bytes, bool]]:
        buffer = bytearray()
        line_number = 0
        byte_offset = 0
        eof = False
        while not eof:
            chunk = os.read(descriptor, READ_CHUNK_BYTES)
            if not chunk:
                eof = True
            else:
                file_digest.update(chunk)
            start = 0
            while True:
                newline = chunk.find(b"\n", start) if chunk else -1
                if newline < 0:
                    remainder = chunk[start:] if chunk else b""
                    if len(buffer) + len(remainder) > MAX_ROW_BYTES:
                        raise WikidictParserError(
                            "row_too_long",
                            "source row exceeds the one MiB ceiling",
                            source_path=source_path,
                            line_number=line_number + 1,
                        )
                    buffer.extend(remainder)
                    break
                fragment = chunk[start:newline]
                if len(buffer) + len(fragment) > MAX_ROW_BYTES:
                    raise WikidictParserError(
                        "row_too_long",
                        "source row exceeds the one MiB ceiling",
                        source_path=source_path,
                        line_number=line_number + 1,
                    )
                buffer.extend(fragment)
                line_number += 1
                raw = bytes(buffer)
                yield line_number, byte_offset, raw, True
                byte_offset += len(raw) + 1
                buffer.clear()
                start = newline + 1
            if eof and buffer:
                line_number += 1
                raw = bytes(buffer)
                yield line_number, byte_offset, raw, False
                byte_offset += len(raw)
                buffer.clear()
        if byte_offset == 0:
            raise WikidictParserError(
                "empty_file",
                "data artifact contains no rows",
                source_path=source_path,
                line_number=1,
            )

    @staticmethod
    def _parse_row(
        spec: Mapping[str, Any], line_number: int, byte_offset: int, raw: bytes
    ) -> Tuple[bytes, Optional[bytes]]:
        source_path = str(spec["source_path"])
        if not raw:
            raise WikidictParserError(
                "blank_row", "blank source rows are forbidden", source_path=source_path, line_number=line_number
            )
        if byte_offset == 0 and raw.startswith(UTF8_BOM):
            raise WikidictParserError(
                "utf8_bom", "a UTF-8 file signature is forbidden", source_path=source_path, line_number=line_number
            )
        if b"\x00" in raw:
            raise WikidictParserError(
                "nul_byte", "NUL is forbidden in source rows", source_path=source_path, line_number=line_number
            )
        if b"\r" in raw:
            raise WikidictParserError(
                "carriage_return", "CR and CRLF source records are forbidden", source_path=source_path, line_number=line_number
            )
        try:
            raw.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise WikidictParserError(
                "invalid_utf8", "source row is not valid UTF-8", source_path=source_path, line_number=line_number
            ) from exc
        if spec["row_format"] == "pair_tsv":
            if raw.count(b"\t") != 1:
                raise WikidictParserError(
                    "pair_field_count", "pair rows require exactly one ASCII tab", source_path=source_path, line_number=line_number
                )
            source, target = raw.split(b"\t", 1)
            if not source or not target:
                raise WikidictParserError(
                    "empty_field", "pair fields must be non-empty", source_path=source_path, line_number=line_number
                )
            return source, target
        if b"\t" in raw:
            raise WikidictParserError(
                "wordlist_field_count", "wordlist rows require exactly one field", source_path=source_path, line_number=line_number
            )
        return raw, None

    def _stage_file(
        self,
        connection: sqlite3.Connection,
        receipt: Mapping[str, Any],
        dataset_id: str,
        spec: Mapping[str, Any],
    ) -> Dict[str, Any]:
        file_id = stable_id(
            "file", dataset_id, spec["source_path"], spec["artifact_sha256"]
        )
        file_import_id = stable_id(
            "file-import", file_id, PARSER_VERSION
        )
        row_stream = hashlib.sha256()
        _feed_framed(row_stream, b"hapa.language.wikidict.raw-row-stream.v1")
        file_digest = hashlib.sha256()
        git_blob_digest = hashlib.sha1(
            ("blob %d\0" % int(spec["byte_length"])).encode("ascii")
        )
        row_count = 0
        observed_bytes = 0
        try:
            context = self.artifacts.open_verified_descriptor(
                spec["artifact_sha256"], "raw"
            )
            with context as (descriptor, metadata):
                source = metadata.get("source")
                extensions = metadata.get("extensions")
                snapshot_meta = (
                    extensions.get("dataset_snapshot")
                    if isinstance(extensions, Mapping)
                    else None
                )
                if (
                    metadata.get("byte_length") != spec["byte_length"]
                    or not isinstance(source, Mapping)
                    or spec["source_path"] not in source.get("source_paths", [])
                    or source.get("identifier") != receipt["snapshot"]["source_id"]
                    or not isinstance(snapshot_meta, Mapping)
                    or snapshot_meta.get("snapshot_id")
                    != receipt["snapshot"]["snapshot_id"]
                    or snapshot_meta.get("manifest_digest")
                    != receipt["snapshot"]["manifest_digest"]
                ):
                    raise WikidictParserError(
                        "artifact_lineage_mismatch",
                        "artifact metadata does not match the verified snapshot",
                        source_path=spec["source_path"],
                    )
                for line_number, offset, raw, terminated in self._stream_records(
                    descriptor, spec["source_path"], file_digest
                ):
                    source_field, target_field = self._parse_row(
                        spec, line_number, offset, raw
                    )
                    raw_digest = _sha256(raw)
                    source_digest = _sha256(source_field)
                    target_digest = (
                        _sha256(target_field) if target_field is not None else None
                    )
                    source_row_id = stable_id(
                        "source-row", file_import_id, line_number, offset, raw_digest
                    )
                    connection.execute(
                        """
                        INSERT INTO wikidict_source_stage(
                            source_row_id,file_import_id,dataset_id,file_id,
                            line_number,byte_offset,raw_row_bytes,raw_row_sha256,
                            line_terminated,row_kind,source_language,target_language,
                            source_text_utf8,source_text_sha256,
                            target_text_utf8,target_text_sha256,
                            anomaly_status,semantic_eligibility,
                            namespace_status,semantic_status
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            source_row_id,
                            file_import_id,
                            dataset_id,
                            file_id,
                            line_number,
                            offset,
                            raw,
                            raw_digest,
                            1 if terminated else 0,
                            "pair" if spec["row_format"] == "pair_tsv" else "wordlist",
                            spec["source_language"],
                            spec["target_language"],
                            source_field,
                            source_digest,
                            target_field,
                            target_digest,
                            (
                                "corrupt_placeholder_u0026"
                                if b"@@@u0026" in raw
                                else "none"
                            ),
                            (
                                "quarantined_corrupt_placeholder"
                                if b"@@@u0026" in raw
                                else "namespace_review_required"
                            ),
                            "unknown_namespace",
                            spec["semantic_status"],
                        ),
                    )
                    _feed_framed(row_stream, str(line_number).encode("ascii"))
                    _feed_framed(row_stream, str(offset).encode("ascii"))
                    _feed_framed(row_stream, b"1" if terminated else b"0")
                    _feed_framed(row_stream, raw)
                    git_blob_digest.update(raw)
                    if terminated:
                        git_blob_digest.update(b"\n")
                    row_count += 1
                    observed_bytes = offset + len(raw) + (1 if terminated else 0)
                    if self._fault_hook is not None:
                        self._fault(
                            "after_stage_row",
                            {
                                "source_path": spec["source_path"],
                                "line_number": line_number,
                            },
                        )
        except (ArtifactError, OSError) as exc:
            if isinstance(exc, WikidictParserError):
                raise
            raise WikidictParserError(
                "artifact_unavailable",
                "verified artifact descriptor became unavailable",
                source_path=spec["source_path"],
            ) from exc
        if (
            observed_bytes != spec["byte_length"]
            or file_digest.hexdigest() != spec["artifact_sha256"]
            or git_blob_digest.hexdigest() != spec["git_blob_oid"]
        ):
            raise WikidictParserError(
                "artifact_digest_mismatch",
                "streamed artifact bytes differ from their verified SHA/Git identity",
                source_path=spec["source_path"],
            )

        connection.execute(
            """
            UPDATE wikidict_source_stage AS current
            SET duplicate_of_line_number = (
                SELECT MIN(prior.line_number)
                FROM wikidict_source_stage AS prior
                WHERE prior.file_id=current.file_id
                  AND prior.raw_row_sha256=current.raw_row_sha256
                  AND prior.raw_row_bytes=current.raw_row_bytes
                  AND prior.line_number<current.line_number
            )
            WHERE current.file_id=?
              AND EXISTS (
                  SELECT 1 FROM wikidict_source_stage AS prior
                  WHERE prior.file_id=current.file_id
                    AND prior.raw_row_sha256=current.raw_row_sha256
                    AND prior.raw_row_bytes=current.raw_row_bytes
                    AND prior.line_number<current.line_number
              )
            """,
            (file_id,),
        )
        if spec["row_format"] == "pair_tsv":
            conflicts = connection.execute(
                """
                SELECT source_text_sha256,source_text_utf8
                FROM wikidict_source_stage
                WHERE file_id=?
                GROUP BY source_text_sha256,source_text_utf8
                HAVING COUNT(DISTINCT target_text_utf8)>1
                ORDER BY source_text_sha256,source_text_utf8
                """,
                (file_id,),
            )
            for source_digest, source_bytes in conflicts:
                conflict_digest = hashlib.sha256()
                _feed_framed(
                    conflict_digest,
                    b"hapa.language.wikidict.source-conflict.v1",
                )
                _feed_framed(conflict_digest, bytes(source_bytes))
                for target_row in connection.execute(
                    """
                    SELECT DISTINCT target_text_utf8
                    FROM wikidict_source_stage
                    WHERE file_id=? AND source_text_sha256=?
                      AND source_text_utf8=?
                    ORDER BY target_text_utf8
                    """,
                    (file_id, source_digest, source_bytes),
                ):
                    _feed_framed(conflict_digest, bytes(target_row[0]))
                connection.execute(
                    """
                    UPDATE wikidict_source_stage
                    SET classification='quarantined_source_conflict',
                        conflict_group_sha256=?,
                        semantic_eligibility=CASE anomaly_status
                            WHEN 'corrupt_placeholder_u0026'
                                THEN 'quarantined_conflict_and_corrupt_placeholder'
                            ELSE 'quarantined_source_conflict'
                        END
                    WHERE file_id=? AND source_text_sha256=? AND source_text_utf8=?
                    """,
                    (
                        conflict_digest.hexdigest(),
                        file_id,
                        source_digest,
                        source_bytes,
                    ),
                )
        connection.execute(
            """
            UPDATE wikidict_source_stage
            SET classification='exact_duplicate'
            WHERE file_id=? AND duplicate_of_line_number IS NOT NULL
              AND conflict_group_sha256 IS NULL
            """,
            (file_id,),
        )
        counts = {
            str(row[0]): int(row[1])
            for row in connection.execute(
                """
                SELECT classification,COUNT(*)
                FROM wikidict_source_stage
                WHERE file_id=? GROUP BY classification
                """,
                (file_id,),
            )
        }
        observation_rows = counts.get("source_observation", 0)
        duplicate_rows = counts.get("exact_duplicate", 0)
        conflict_rows = counts.get("quarantined_source_conflict", 0)
        anomaly_rows = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM wikidict_source_stage
                WHERE file_id=? AND anomaly_status='corrupt_placeholder_u0026'
                """,
                (file_id,),
            ).fetchone()[0]
        )
        semantic_quarantine_rows = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM wikidict_source_stage
                WHERE file_id=? AND semantic_eligibility<>'namespace_review_required'
                """,
                (file_id,),
            ).fetchone()[0]
        )
        classification_digest = hashlib.sha256()
        _feed_framed(
            classification_digest,
            b"hapa.language.wikidict.row-classification.v1",
        )
        for row in connection.execute(
            """
            SELECT raw_row_sha256,classification,
                   duplicate_of_line_number,conflict_group_sha256,
                   anomaly_status,semantic_eligibility
            FROM wikidict_source_stage
            WHERE file_id=? ORDER BY line_number
            """,
            (file_id,),
        ):
            for value in row:
                _feed_framed(
                    classification_digest,
                    b"" if value is None else str(value).encode("ascii"),
                )
        file_receipt = {
            "schema_version": FILE_RECEIPT_SCHEMA,
            "file_import_id": file_import_id,
            "file_id": file_id,
            "source_path": spec["source_path"],
            "artifact_id": spec["artifact_id"],
            "artifact_sha256": spec["artifact_sha256"],
            "git_blob_oid": spec["git_blob_oid"],
            "byte_length": spec["byte_length"],
            "source_revision": spec["source_revision"],
            "license_identifier": "CC0-1.0",
            "row_format": spec["row_format"],
            "source_language": spec["source_language"],
            "target_language": spec["target_language"],
            "semantic_status": spec["semantic_status"],
            "namespace_status": "unknown_namespace",
            "row_count": row_count,
            "observation_rows": observation_rows,
            "duplicate_rows": duplicate_rows,
            "conflict_rows": conflict_rows,
            "anomaly_rows": anomaly_rows,
            "semantic_quarantine_rows": semantic_quarantine_rows,
            "row_stream_sha256": row_stream.hexdigest(),
            "classification_sha256": classification_digest.hexdigest(),
        }
        file_receipt["receipt_sha256"] = _sha256_json(file_receipt)
        return file_receipt

    def _existing_receipt(
        self,
        connection: sqlite3.Connection,
        import_run_id: str,
        expected: Mapping[str, Any],
    ) -> Optional[Dict[str, Any]]:
        row = connection.execute(
            """
            SELECT r.dataset_id,r.receipt_sha256,r.imported_rows,r.rejected_rows,
                   r.receipt_json,a.acquisition_job_id,
                   a.acquisition_receipt_sha256,a.snapshot_id,
                   a.parser_version,a.import_digest
            FROM import_runs AS r
            JOIN import_authorities AS a ON a.import_run_id=r.import_run_id
            WHERE r.import_run_id=?
            """,
            (import_run_id,),
        ).fetchone()
        if row is None:
            return None
        try:
            receipt = json.loads(str(row[4]))
        except (json.JSONDecodeError, TypeError) as exc:
            raise CorpusError("existing WikiDict import receipt is invalid") from exc
        if (
            canonical_json(receipt) != str(row[4])
            or _sha256(str(row[4]).encode("utf-8")) != str(row[1])
            or receipt.get("import_digest") != wikidict_import_digest(receipt)
            or str(row[0]) != expected["dataset_id"]
            or str(row[5]) != expected["acquisition_job_id"]
            or str(row[6]) != expected["acquisition_receipt_sha256"]
            or str(row[7]) != expected["snapshot_id"]
            or str(row[8]) != PARSER_VERSION
            or str(row[9]) != receipt.get("import_digest")
            or receipt.get("import_run_id") != import_run_id
        ):
            raise CorpusError("existing WikiDict import identity conflicts")
        file_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM file_imports WHERE import_run_id=?",
                (import_run_id,),
            ).fetchone()[0]
        )
        source_count = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM source_rows AS s
                JOIN file_imports AS f ON f.file_import_id=s.file_import_id
                WHERE f.import_run_id=?
                """,
                (import_run_id,),
            ).fetchone()[0]
        )
        if (
            file_count != receipt.get("totals", {}).get("data_files")
            or source_count != receipt.get("totals", {}).get("rows")
            or int(row[2]) != source_count
            or int(row[3])
            != receipt.get("totals", {}).get("semantic_quarantine_rows")
        ):
            raise CorpusError("existing WikiDict import closure is incomplete")
        return receipt

    def import_job(self, job_id: str) -> Dict[str, Any]:
        """Import a verified job, serialized beyond SQLite's busy timeout."""

        with self._import_lock():
            return self._import_job_locked(job_id)

    def _import_job_locked(self, job_id: str) -> Dict[str, Any]:
        """Import every catalog data artifact from one verified acquisition job."""

        try:
            acquisition_receipt = self.acquisition.verified_receipt(job_id)
        except AcquisitionError as exc:
            raise WikidictParserError(
                "verified_receipt_unavailable",
                "a complete offline-verified acquisition receipt is required",
            ) from exc
        snapshot = acquisition_receipt["snapshot"]
        data_specs, all_specs = self._data_authorities(acquisition_receipt)
        if not data_specs:
            raise WikidictParserError(
                "data_closure_empty", "verified acquisition has no parser-owned data files"
            )
        dataset_id = stable_id("dataset", snapshot["snapshot_id"])
        import_run_id = stable_id(
            "wikidict-legacy-import-run",
            snapshot["snapshot_id"],
            PARSER_VERSION,
        )
        expected = {
            "dataset_id": dataset_id,
            "acquisition_job_id": acquisition_receipt["job_id"],
            "acquisition_receipt_sha256": acquisition_receipt["receipt_digest"],
            "snapshot_id": snapshot["snapshot_id"],
        }
        connection = self.corpus.connect()
        try:
            connection.execute("PRAGMA temp_store=FILE")
            if int(connection.execute("PRAGMA temp_store").fetchone()[0]) != 1:
                raise CorpusError("disk-backed parser staging is unavailable")
            connection.execute("BEGIN IMMEDIATE")
            existing = self._existing_receipt(connection, import_run_id, expected)
            if existing is not None:
                connection.commit()
                return existing
            self._create_stage(connection)
            file_receipts = [
                self._stage_file(
                    connection, acquisition_receipt, dataset_id, spec
                )
                for spec in sorted(data_specs, key=lambda row: row["source_path"])
            ]
            receipts_by_path = {
                row["source_path"]: row for row in file_receipts
            }
            file_records: List[Dict[str, Any]] = []
            inventory_receipts: List[Dict[str, Any]] = []
            for spec in sorted(all_specs, key=lambda row: row["source_path"]):
                file_record = {
                    "file_id": stable_id(
                        "file",
                        dataset_id,
                        spec["source_path"],
                        spec["artifact_sha256"],
                    ),
                    "dataset_id": dataset_id,
                    "artifact_sha256": spec["artifact_sha256"],
                    "source_path": spec["source_path"],
                    "artifact_id": spec["artifact_id"],
                    "git_blob_oid": spec["git_blob_oid"],
                    "artifact_kind": spec["artifact_kind"],
                    "source_language": spec["source_language"],
                    "target_language": spec["target_language"],
                    "source_revision": spec["source_revision"],
                    "byte_length": spec["byte_length"],
                    "row_count": (
                        receipts_by_path[spec["source_path"]]["row_count"]
                        if spec["role"] == "data"
                        else None
                    ),
                    "license_identifier": "CC0-1.0",
                }
                file_records.append(file_record)
                inventory_receipts.append(
                    {
                        "file_id": file_record["file_id"],
                        "source_path": file_record["source_path"],
                        "role": spec["role"],
                        "artifact_id": file_record["artifact_id"],
                        "artifact_kind": file_record["artifact_kind"],
                        "artifact_sha256": file_record["artifact_sha256"],
                        "git_blob_oid": file_record["git_blob_oid"],
                        "byte_length": file_record["byte_length"],
                        "row_count": file_record["row_count"],
                        "source_revision": file_record["source_revision"],
                        "license_identifier": file_record["license_identifier"],
                        "source_language": file_record["source_language"],
                        "target_language": file_record["target_language"],
                    }
                )
            totals = {
                "inventory_files": len(all_specs),
                "data_files": len(file_receipts),
                "pair_files": sum(
                    row["row_format"] == "pair_tsv" for row in file_receipts
                ),
                "wordlist_files": sum(
                    row["row_format"] == "wordlist" for row in file_receipts
                ),
                "bytes": sum(row["byte_length"] for row in file_receipts),
                "rows": sum(row["row_count"] for row in file_receipts),
                "observation_rows": sum(
                    row["observation_rows"] for row in file_receipts
                ),
                "duplicate_rows": sum(
                    row["duplicate_rows"] for row in file_receipts
                ),
                "conflict_rows": sum(
                    row["conflict_rows"] for row in file_receipts
                ),
                "anomaly_rows": sum(
                    row["anomaly_rows"] for row in file_receipts
                ),
                "semantic_quarantine_rows": sum(
                    row["semantic_quarantine_rows"] for row in file_receipts
                ),
                "titles_written": 0,
                "directed_edges_written": 0,
            }
            receipt_basis: Dict[str, Any] = {
                "schema_version": IMPORT_RECEIPT_SCHEMA,
                "parser_version": PARSER_VERSION,
                "import_run_id": import_run_id,
                "dataset_id": dataset_id,
                "status": (
                    "verified_with_quarantine"
                    if totals["semantic_quarantine_rows"]
                    else "verified"
                ),
                "acquisition": {
                    "job_id": acquisition_receipt["job_id"],
                    "receipt_sha256": acquisition_receipt["receipt_digest"],
                    "source_id": snapshot["source_id"],
                    "source_manifest_sha256": snapshot["source_manifest_digest"],
                    "snapshot_id": snapshot["snapshot_id"],
                    "snapshot_manifest_sha256": snapshot["manifest_digest"],
                    "scope": snapshot["scope"],
                },
                "license_identifier": "CC0-1.0",
                "truth_boundary": TRUTH_BOUNDARY,
                "namespace_status": "unknown_namespace",
                "lineage_policy": {
                    "raw_rows_lossless": True,
                    "direction_preserved": True,
                    "normalization_replaces_identity": False,
                    "namespace_zero_asserted": False,
                    "edges_created": False,
                    "lexical_equivalence_asserted": False,
                },
                "legacy_target_repository_gaps": (
                    ["vi", "ko"] if snapshot["scope"] == CATALOG_SCOPE else []
                ),
                "inventory": inventory_receipts,
                "files": file_receipts,
                "totals": totals,
            }
            receipt = dict(receipt_basis)
            # This content/parser digest intentionally excludes only the
            # acquisition receipt SHA, whose timestamps vary across otherwise
            # identical acquisitions. The terminal receipt SHA and authority
            # row separately bind that exact custody receipt.
            receipt["import_digest"] = wikidict_import_digest(receipt_basis)
            receipt_json = canonical_json(receipt)
            receipt_sha256 = _sha256(receipt_json.encode("utf-8"))

            dataset_record = {
                "dataset_id": dataset_id,
                "snapshot_id": snapshot["snapshot_id"],
                "catalog_id": self._catalog_id,
                "source_kind": "wikidict_legacy_interwiki_seed",
                "source_revision": snapshot["source_manifest_digest"],
                "artifact_manifest_sha256": snapshot["manifest_digest"],
                "license_identifier": "CC0-1.0",
                "acquisition_status": "verified",
                "extensions_json": canonical_json(
                    {
                        "acquisition_job_id": acquisition_receipt["job_id"],
                        "truth_boundary": TRUTH_BOUNDARY,
                        "namespace_status": "unknown_namespace",
                    }
                ),
            }
            self.corpus._insert_exact(
                connection, "datasets", "dataset_id", dataset_record
            )
            for file_record in file_records:
                self.corpus._insert_exact(
                    connection, "dataset_files", "file_id", file_record
                )
            import_record = {
                "import_run_id": import_run_id,
                "dataset_id": dataset_id,
                "receipt_sha256": receipt_sha256,
                "status": "verified",
                "imported_rows": totals["rows"],
                "rejected_rows": totals["semantic_quarantine_rows"],
                "receipt_json": receipt_json,
            }
            self.corpus._insert_exact(
                connection, "import_runs", "import_run_id", import_record
            )
            authority_record = {
                "import_run_id": import_run_id,
                "dataset_id": dataset_id,
                "acquisition_job_id": acquisition_receipt["job_id"],
                "acquisition_receipt_sha256": acquisition_receipt["receipt_digest"],
                "snapshot_id": snapshot["snapshot_id"],
                "snapshot_manifest_sha256": snapshot["manifest_digest"],
                "source_manifest_sha256": snapshot["source_manifest_digest"],
                "parser_version": PARSER_VERSION,
                "truth_boundary": TRUTH_BOUNDARY,
                "import_digest": receipt["import_digest"],
            }
            self.corpus._insert_exact(
                connection,
                "import_authorities",
                "import_run_id",
                authority_record,
            )
            for file_receipt in file_receipts:
                file_import_record = {
                    "file_import_id": file_receipt["file_import_id"],
                    "import_run_id": import_run_id,
                    "dataset_id": dataset_id,
                    "file_id": file_receipt["file_id"],
                    "acquisition_job_id": acquisition_receipt["job_id"],
                    "acquisition_receipt_sha256": acquisition_receipt[
                        "receipt_digest"
                    ],
                    "snapshot_id": snapshot["snapshot_id"],
                    "parser_version": PARSER_VERSION,
                    "row_format": file_receipt["row_format"],
                    "source_language": file_receipt["source_language"],
                    "target_language": file_receipt["target_language"],
                    "artifact_sha256": file_receipt["artifact_sha256"],
                    "source_path": file_receipt["source_path"],
                    "artifact_id": file_receipt["artifact_id"],
                    "git_blob_oid": file_receipt["git_blob_oid"],
                    "source_revision": file_receipt["source_revision"],
                    "license_identifier": file_receipt["license_identifier"],
                    "semantic_status": file_receipt["semantic_status"],
                    "namespace_status": file_receipt["namespace_status"],
                    "byte_length": file_receipt["byte_length"],
                    "row_count": file_receipt["row_count"],
                    "observation_rows": file_receipt["observation_rows"],
                    "duplicate_rows": file_receipt["duplicate_rows"],
                    "conflict_rows": file_receipt["conflict_rows"],
                    "anomaly_rows": file_receipt["anomaly_rows"],
                    "semantic_quarantine_rows": file_receipt[
                        "semantic_quarantine_rows"
                    ],
                    "row_stream_sha256": file_receipt["row_stream_sha256"],
                    "classification_sha256": file_receipt[
                        "classification_sha256"
                    ],
                    "receipt_sha256": file_receipt["receipt_sha256"],
                    "receipt_json": canonical_json(file_receipt),
                    "status": (
                        "verified_with_quarantine"
                        if file_receipt["semantic_quarantine_rows"]
                        else "verified"
                    ),
                }
                self.corpus._insert_exact(
                    connection,
                    "file_imports",
                    "file_import_id",
                    file_import_record,
                )
            connection.execute(
                """
                INSERT INTO source_rows(
                    source_row_id,file_import_id,dataset_id,file_id,
                    line_number,byte_offset,raw_row_bytes,raw_row_sha256,
                    line_terminated,row_kind,source_language,target_language,
                    source_text_utf8,source_text_sha256,
                    target_text_utf8,target_text_sha256,classification,
                    duplicate_of_line_number,conflict_group_sha256,
                    anomaly_status,semantic_eligibility,
                    namespace_status,semantic_status
                )
                SELECT
                    source_row_id,file_import_id,dataset_id,file_id,
                    line_number,byte_offset,raw_row_bytes,raw_row_sha256,
                    line_terminated,row_kind,source_language,target_language,
                    source_text_utf8,source_text_sha256,
                    target_text_utf8,target_text_sha256,classification,
                    duplicate_of_line_number,conflict_group_sha256,
                    anomaly_status,semantic_eligibility,
                    namespace_status,semantic_status
                FROM wikidict_source_stage
                ORDER BY file_id,line_number
                """
            )
            self._fault(
                "before_commit",
                {"import_run_id": import_run_id, "rows": totals["rows"]},
            )
            if int(
                connection.execute(
                    "SELECT COUNT(*) FROM directed_edges WHERE dataset_id=?",
                    (dataset_id,),
                ).fetchone()[0]
            ):
                raise CorpusError("legacy parser must not create directed edges")
            connection.commit()
            return receipt
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def import_verified_wikidict_legacy(
    acquisition: WikidictAcquisitionManager,
    corpus: CorpusStore,
    job_id: str,
) -> Dict[str, Any]:
    """Public closed-selection import entry point."""

    return WikidictLegacyImporter(acquisition, corpus).import_job(job_id)


__all__ = [
    "FILE_RECEIPT_SCHEMA",
    "IMPORT_RECEIPT_SCHEMA",
    "MAX_ROW_BYTES",
    "PARSER_VERSION",
    "READ_CHUNK_BYTES",
    "WikidictLegacyImporter",
    "WikidictParserError",
    "derive_text_forms",
    "import_verified_wikidict_legacy",
]
