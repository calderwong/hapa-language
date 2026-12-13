"""Read-only acceptance check for one pinned Wiktextract fixture output."""

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

MAX_BYTES = 1024 * 1024


class Rejected(ValueError):
    pass


def read_bounded(path):
    if path.is_symlink() or not path.is_file():
        raise Rejected("fixture_output_missing_or_unsafe")
    with path.open("rb") as stream:
        payload = stream.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise Rejected("fixture_output_too_large")
    return payload


def verify(output, diagnostics, expected, expected_sha256):
    try:
        report = json.loads(diagnostics.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise Rejected("invalid_parser_diagnostics") from None
    if not isinstance(report, dict) or not isinstance(report.get("errors"), list):
        raise Rejected("invalid_parser_diagnostics")
    if report["errors"]:
        raise Rejected("parser_reported_errors")

    try:
        lines = output.decode("utf-8").splitlines()
        record = json.loads(lines[0]) if len(lines) == 1 else None
    except (UnicodeError, ValueError):
        raise Rejected("invalid_fixture_jsonl") from None
    if not isinstance(record, dict):
        raise Rejected("expected_one_fixture_entry")
    identity = tuple(record.get(key) for key in ("word", "lang_code", "pos"))
    if not all(isinstance(value, str) and value for value in identity):
        raise Rejected("invalid_fixture_identity")
    nfc = lambda values: tuple(unicodedata.normalize("NFC", val) for val in values)
    if nfc(identity) != nfc(expected):
        raise Rejected("unexpected_fixture_identity")

    digest = hashlib.sha256(output).hexdigest()
    if digest != expected_sha256:
        raise Rejected("fixture_digest_mismatch")
    return {"ok": True, "scope": "single-offline-fixture", "sha256": digest}


def verify_receipt(receipt_bytes, invocation, output, diagnostics):
    """Bind accepted bytes to an independently supplied invocation ID."""
    try:
        receipt = json.loads(receipt_bytes.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise Rejected("invalid_fixture_receipt") from None
    if not isinstance(receipt, dict) or set(receipt) != {
        "schema", "invocation", "output_sha256", "diagnostics_sha256",
    } or receipt["schema"] != "hapa.wiktextract.fixture-receipt.v1":
        raise Rejected("invalid_fixture_receipt")
    if receipt["invocation"] != invocation:
        raise Rejected("fixture_receipt_invocation_mismatch")
    for field, payload in (("output_sha256", output), ("diagnostics_sha256", diagnostics)):
        if receipt[field] != hashlib.sha256(payload).hexdigest():
            raise Rejected("fixture_receipt_digest_mismatch")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("diagnostics", type=Path)
    cli.add_argument("--word", required=True)
    cli.add_argument("--language", required=True)
    cli.add_argument("--pos", required=True)
    cli.add_argument("--expected-sha256", required=True)
    cli.add_argument("--receipt", type=Path)
    cli.add_argument("--expected-invocation")
    args = cli.parse_args()
    if (args.receipt is None) != (args.expected_invocation is None):
        cli.error("--receipt and --expected-invocation must be supplied together")
    if args.expected_invocation is not None and not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", args.expected_invocation
    ):
        cli.error("invalid expected invocation ID")
    if not re.fullmatch(r"[a-f0-9]{64}", args.expected_sha256):
        cli.error("--expected-sha256 must be a lowercase SHA-256 digest")
    try:
        output, diagnostics = read_bounded(args.output), read_bounded(args.diagnostics)
        result = verify(
            output,
            diagnostics,
            (args.word, args.language, args.pos),
            args.expected_sha256,
        )
        if args.receipt is not None:
            verify_receipt(read_bounded(args.receipt), args.expected_invocation, output, diagnostics)
            result["receipt_invocation"] = args.expected_invocation
    except (OSError, Rejected) as exc:
        code = exc.args[0] if isinstance(exc, Rejected) else "fixture_output_unreadable"
        print(json.dumps({"ok": False, "code": code}), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
