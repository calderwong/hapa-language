import copy
import itertools
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.domain.conflicts import (
    LINEAGE_ACTIONS,
    OPAQUE_IDENTIFIER_PATTERN,
    PUBLIC_IDENTIFIER_PATTERN,
    create_lineage_action,
    create_lineage_receipt,
    project_artifact_conflicts,
    validate_artifact_ref,
    validate_conflict_projection,
    validate_lineage_action,
    validate_lineage_receipt,
)
from hapa_language.events import canonical_json, sha256_hex


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads(
    (ROOT / "tests/fixtures/conflicts/artifact-refs.json").read_text(encoding="utf-8")
)

PUBLIC_IDENTIFIER_REJECTED = [
    "",
    " ",
    "\u00a0",
    "\u1680",
    *[chr(codepoint) for codepoint in range(0x2000, 0x200B)],
    "\u2028",
    "\u2029",
    "\u202f",
    "\u205f",
    "\u3000",
    "\ufeff",
    " \u00a0\u2007\ufeff",
    "\u0000",
    "\u0009",
    "\u001f",
    "\u007f",
    "\u0080",
    "\u0085",
    "\u009f",
    "visible\u0085",
    "visible\n",
    "\ud800",
    "\udfff",
    "visible\ud800",
]
PUBLIC_IDENTIFIER_ACCEPTED = [
    "A",
    "漢",
    "🙂",
    "\u0301",
    " A ",
    "Kansai heritage speaker community",
    "\u00a0A\ufeff",
    "\u180e",
    "\u200b",
    "\u2060",
]
OPAQUE_IDENTIFIER_REJECTED = [
    "",
    " ",
    "opaque token",
    "opaque\n",
    "漢",
    "🙂",
    "\u0301",
    "\ud800",
    "visible\udfff",
    "Learner Alice said her home address is 123 Example Street.",
    "The learner lives at 123 Main Street near the blue school.",
]
OPAQUE_IDENTIFIER_ACCEPTED = [
    "A",
    "C01",
    "actor:fixture",
    "urn:hapa:claim:branch-a",
    "hapa://hapa.language/card/example-1",
    "section_sources.v2",
]
LEARNER_ADDRESS_SENTENCES = (
    "Learner Alice said her home address is 123 Example Street.",
    "The learner lives at 123 Main Street near the blue school.",
)


def rehash_projection(projection):
    projection["projection_id"] = (
        "urn:hapa:language:conflict-projection:"
        + sha256_hex(
            canonical_json(
                {
                    "receipt_digests": [
                        receipt["receipt_digest"] for receipt in projection["receipts"]
                    ],
                    "available_artifact_refs": [
                        canonical_json(ref)
                        for ref in projection["available_artifact_refs"]
                    ],
                    "quarantine": projection["quarantine"],
                }
            )
        )
    )
    projection["projection_digest"] = sha256_hex(
        canonical_json(
            {
                key: value
                for key, value in projection.items()
                if key != "projection_digest"
            }
        )
    )


class ArtifactConflictTests(unittest.TestCase):
    key_a = "fixture:origin-key-a"
    key_b = "fixture:origin-key-b"

    def setUp(self):
        self.refs = copy.deepcopy(FIXTURE["refs"])
        self.scope = copy.deepcopy(FIXTURE["scope"])

    def action(
        self,
        suffix,
        action,
        inputs,
        result,
        expected_heads,
        *,
        key=None,
        **overrides
    ):
        values = {
            "action_id": "urn:hapa:language:lineage-action:" + suffix,
            "action": action,
            "actor_ref": {"actor_id": "actor:fixture", "key_id": key or self.key_a},
            "card_id": "C01",
            "card_version": "1.0.0",
            "inputs": inputs,
            "result": result,
            "expected_heads": expected_heads,
            "occurred_at": "2026-07-15T00:00:00Z",
        }
        values.update(overrides)
        return create_lineage_action(**values)

    def receipt(self, action, *, key=None):
        return create_lineage_receipt(action, origin_key=key or action["actor_ref"]["key_id"])

    def test_exact_registered_actions_refs_and_presentation_allowlist(self):
        self.assertEqual(
            LINEAGE_ACTIONS,
            {"fork", "cite", "merge", "supersede", "retract", "withdraw", "compensate"},
        )
        self.assertEqual(validate_artifact_ref(self.refs["media"])["version"], None)
        invalid_ref = copy.deepcopy(self.refs["root"])
        invalid_ref["origin_key"] = self.key_a
        with self.assertRaisesRegex(ContractError, "unknown_field"):
            validate_artifact_ref(invalid_ref)
        invalid_media = copy.deepcopy(self.refs["root"])
        invalid_media["version"] = None
        with self.assertRaisesRegex(ContractError, "may be null only for immutable media"):
            validate_artifact_ref(invalid_media)
        with self.assertRaisesRegex(ContractError, "lineage_action"):
            self.action("bad", "synthesize", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        with self.assertRaisesRegex(ContractError, "unknown fields: layout"):
            self.action(
                "bad-presentation",
                "merge",
                [self.refs["root"], self.refs["branch_a"]],
                None,
                [self.refs["root"], self.refs["branch_a"]],
                strategy="presentation_mvr",
                presentation={"layout": "grid"},
            )
        with self.assertRaises(ContractError):
            self.action(
                "bad-actor",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
                actor_ref={"actor_id": "actor:\u0000fixture", "key_id": self.key_a},
            )
        with self.assertRaises(ContractError):
            self.action(
                "bad-card",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
                card_id="C" * 1025,
            )
        with self.assertRaises(ContractError):
            self.action(
                "bad-section",
                "merge",
                [self.refs["root"], self.refs["branch_a"]],
                None,
                [self.refs["root"], self.refs["branch_a"]],
                strategy="presentation_mvr",
                presentation={"collapsed_sections": ["s" * 129]},
            )

    def test_identifiers_require_non_whitespace_and_lineage_extensions_are_empty(self):
        with self.assertRaises(ContractError):
            self.action(
                "blank-actor",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
                actor_ref={"actor_id": " \u00a0 ", "key_id": self.key_a},
            )
        with self.assertRaises(ContractError):
            self.action(
                "blank-card",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
                card_id="   ",
            )
        blank_ref = copy.deepcopy(self.refs["root"])
        blank_ref["artifact_id"] = "\t"
        with self.assertRaises(ContractError):
            validate_artifact_ref(blank_ref)
        blank_scope = copy.deepcopy(self.scope)
        blank_scope["communities"] = ["   "]
        with self.assertRaises(ContractError):
            self.action(
                "blank-scope",
                "supersede",
                [self.refs["root"]],
                self.refs["same_v2"],
                [self.refs["root"]],
                scope=blank_scope,
            )
        with self.assertRaises(ContractError):
            self.action(
                "blank-section",
                "merge",
                [self.refs["root"], self.refs["branch_a"]],
                None,
                [self.refs["root"], self.refs["branch_a"]],
                strategy="presentation_mvr",
                presentation={"collapsed_sections": ["   "]},
            )
        with self.assertRaisesRegex(ContractError, "extensions"):
            self.action(
                "extension-body",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
                extensions={
                    "x-innocent": {
                        "content": "private learner sentence",
                        "bytes_as_text": "private learner sentence",
                    }
                },
            )

    def test_public_identifier_unicode_matrix_matches_python_schema_and_node(self):
        schema = json.loads(
            (ROOT / "schemas/artifact-lineage-action.schema.json").read_text(
                encoding="utf-8"
            )
        )
        schema_pattern = schema["$defs"]["publicIdentifier"]["pattern"]
        self.assertEqual(schema_pattern, PUBLIC_IDENTIFIER_PATTERN)
        schema_re = re.compile(schema_pattern)

        values = PUBLIC_IDENTIFIER_REJECTED + PUBLIC_IDENTIFIER_ACCEPTED
        expected = [False] * len(PUBLIC_IDENTIFIER_REJECTED) + [True] * len(
            PUBLIC_IDENTIFIER_ACCEPTED
        )
        self.assertEqual(
            [schema_re.fullmatch(value) is not None for value in values],
            expected,
        )

        for index, (value, allowed) in enumerate(zip(values, expected)):
            scope = copy.deepcopy(self.scope)
            scope["communities"] = [value]
            if allowed:
                action = self.action(
                    "public-label-%d" % index,
                    "supersede",
                    [self.refs["root"]],
                    self.refs["same_v2"],
                    [self.refs["root"]],
                    scope=scope,
                )
                self.assertEqual(action["scope"]["communities"], [value])
            else:
                with self.assertRaises(ContractError):
                    self.action(
                        "public-label-%d" % index,
                        "supersede",
                        [self.refs["root"]],
                        self.refs["same_v2"],
                        [self.refs["root"]],
                        scope=scope,
                    )

        node_source = (ROOT / "sidecar/hypercore.mjs").read_text(encoding="utf-8")
        declaration = (
            "const LINEAGE_PUBLIC_IDENTIFIER_PATTERN = "
            + json.dumps(PUBLIC_IDENTIFIER_PATTERN)
            + ";"
        )
        self.assertIn(declaration, node_source)
        node = shutil.which("node")
        if node is not None:
            script = (
                'const fs=require("node:fs");'
                'const pattern=new RegExp(process.argv[1],"u");'
                'const values=JSON.parse(fs.readFileSync(0,"utf8"));'
                'process.stdout.write(JSON.stringify(values.map(value=>pattern.test(value))));'
            )
            completed = subprocess.run(
                [node, "-e", script, PUBLIC_IDENTIFIER_PATTERN],
                input=json.dumps(values, ensure_ascii=True),
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout), expected)

    def test_opaque_identifier_matrix_rejects_prose_and_matches_schema_and_node(self):
        schema = json.loads(
            (ROOT / "schemas/artifact-lineage-action.schema.json").read_text(
                encoding="utf-8"
            )
        )
        schema_pattern = schema["$defs"]["opaqueIdentifier"]["pattern"]
        self.assertEqual(schema_pattern, OPAQUE_IDENTIFIER_PATTERN)
        schema_re = re.compile(schema_pattern)
        values = OPAQUE_IDENTIFIER_REJECTED + OPAQUE_IDENTIFIER_ACCEPTED
        expected = [False] * len(OPAQUE_IDENTIFIER_REJECTED) + [True] * len(
            OPAQUE_IDENTIFIER_ACCEPTED
        )
        self.assertEqual(
            [schema_re.fullmatch(value) is not None for value in values],
            expected,
        )

        for value, allowed in zip(values, expected):
            candidate = copy.deepcopy(self.refs["root"])
            candidate["artifact_id"] = value
            if allowed:
                self.assertEqual(validate_artifact_ref(candidate)["artifact_id"], value)
            else:
                with self.assertRaisesRegex(ContractError, "opaque_identifier"):
                    validate_artifact_ref(candidate)

        node_source = (ROOT / "sidecar/hypercore.mjs").read_text(encoding="utf-8")
        declaration = (
            "const LINEAGE_OPAQUE_IDENTIFIER_PATTERN = "
            + json.dumps(OPAQUE_IDENTIFIER_PATTERN)
            + ";"
        )
        self.assertIn(declaration, node_source)
        node = shutil.which("node")
        if node is not None:
            script = (
                'const fs=require("node:fs");'
                'const pattern=new RegExp(process.argv[1],"u");'
                'const values=JSON.parse(fs.readFileSync(0,"utf8"));'
                'process.stdout.write(JSON.stringify(values.map(value=>pattern.test(value))));'
            )
            completed = subprocess.run(
                [node, "-e", script, OPAQUE_IDENTIFIER_PATTERN],
                input=json.dumps(values, ensure_ascii=True),
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout), expected)

        for sentence in LEARNER_ADDRESS_SENTENCES:
            self.assertEqual(len(sentence), 58)
            with self.assertRaisesRegex(ContractError, "opaque_identifier"):
                self.action(
                    "address-prose",
                    "fork",
                    [self.refs["root"]],
                    self.refs["branch_a"],
                    [self.refs["root"]],
                    card_id=sentence,
                )

        with self.assertRaisesRegex(ContractError, "opaque_identifier"):
            self.action(
                "surrogate-card",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
                card_id="\ud800",
            )

        with self.assertRaises(ContractError):
            self.action(
                "\ufeff",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
            )

    def test_wire_reference_sets_are_canonical_and_cas_relations_fail_closed(self):
        merge = self.action(
            "wire-order",
            "merge",
            [self.refs["root"], self.refs["branch_a"]],
            self.refs["synthesis"],
            [self.refs["root"], self.refs["branch_a"]],
            strategy="explicit_synthesis",
        )
        mutated = copy.deepcopy(merge)
        mutated["inputs"] = list(reversed(mutated["inputs"]))
        mutated["expected_heads"] = list(reversed(mutated["expected_heads"]))
        mutated["request_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in mutated.items()
                    if key != "request_digest"
                }
            )
        )
        with self.assertRaisesRegex(ContractError, "canonical_order"):
            validate_lineage_action(mutated)

        with self.assertRaisesRegex(ContractError, "expected_head_cas"):
            self.action(
                "unrelated-fork-cas",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["branch_b"]],
            )
        with self.assertRaisesRegex(ContractError, "expected_head_cas"):
            self.action(
                "empty-mvr-cas",
                "merge",
                [self.refs["root"], self.refs["branch_a"]],
                None,
                [],
                strategy="presentation_mvr",
                presentation={"density": "compact"},
            )

        schema = json.loads(
            (ROOT / "schemas/artifact-lineage-action.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(schema["properties"]["extensions"]["maxProperties"], 0)
        mvr_rule = next(
            rule
            for rule in schema["allOf"]
            if rule.get("if", {}).get("properties", {}).get("strategy", {}).get("const")
            == "presentation_mvr"
        )
        self.assertEqual(
            mvr_rule["then"]["properties"]["expected_heads"]["minItems"], 2
        )
        self.assertEqual(
            schema["$defs"]["publicIdentifier"]["pattern"],
            PUBLIC_IDENTIFIER_PATTERN,
        )
        self.assertEqual(
            schema["$defs"]["opaqueIdentifier"]["pattern"],
            OPAQUE_IDENTIFIER_PATTERN,
        )
        self.assertEqual(
            schema["properties"]["card_id"]["allOf"][0]["$ref"],
            "#/$defs/opaqueIdentifier",
        )
        self.assertEqual(
            schema["$defs"]["artifactRef"]["properties"]["artifact_id"][
                "allOf"
            ][0]["$ref"],
            "#/$defs/opaqueIdentifier",
        )
        self.assertEqual(
            schema["$defs"]["stringList"]["items"]["allOf"][0]["$ref"],
            "#/$defs/publicIdentifier",
        )
        self.assertIn("correlation_id", schema["$comment"])
        self.assertIn("must be null", schema["$comment"])
        conflict_docs = (ROOT / "docs/CONFLICTS_AND_LINEAGE.md").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "exact equality of mutation `expected_heads` to `inputs`",
            conflict_docs,
        )
        self.assertIn("canonical ArtifactRef array order", conflict_docs)
        self.assertIn("Human-readable public labels", conflict_docs)
        self.assertIn("cannot infer whether permitted public", conflict_docs)
        privacy_docs = (ROOT / "docs/PRIVACY.md").read_text(encoding="utf-8")
        self.assertIn("syntactic scanner can infer whether", privacy_docs)
        self.assertNotIn("cannot smuggle protected learner content", privacy_docs)

    def test_scope_time_is_canonical_utc_and_ordered(self):
        reversed_scope = copy.deepcopy(self.scope)
        reversed_scope["time"] = {
            "start": "2026-07-16T00:00:00Z",
            "end": "2026-07-15T00:00:00Z",
        }
        with self.assertRaisesRegex(ContractError, "scope_time_order"):
            self.action(
                "bad-scope-order",
                "supersede",
                [self.refs["root"]],
                self.refs["same_v2"],
                [self.refs["root"]],
                scope=reversed_scope,
            )
        offset_scope = copy.deepcopy(self.scope)
        offset_scope["time"] = {"start": "2026-07-15T00:00:00+00:00", "end": None}
        with self.assertRaisesRegex(ContractError, "timestamp"):
            self.action(
                "bad-scope-offset",
                "supersede",
                [self.refs["root"]],
                self.refs["same_v2"],
                [self.refs["root"]],
                scope=offset_scope,
            )
        valid_scope = copy.deepcopy(self.scope)
        valid_scope["time"] = {
            "start": "2026-07-15T00:00:00.000001Z",
            "end": "2026-07-15T00:00:00.000002Z",
        }
        action = self.action(
            "valid-scope-time",
            "supersede",
            [self.refs["root"]],
            self.refs["same_v2"],
            [self.refs["root"]],
            scope=valid_scope,
        )
        self.assertEqual(action["scope"]["time"], valid_scope["time"])

    def test_forks_coexist_and_projection_is_permutation_invariant(self):
        first = self.receipt(
            self.action("fork-a", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        )
        second = self.receipt(
            self.action("fork-b", "fork", [self.refs["root"]], self.refs["branch_b"], [self.refs["root"]])
        )
        forward = project_artifact_conflicts([first, second])
        reverse = project_artifact_conflicts([second, first])
        self.assertEqual(canonical_json(forward), canonical_json(reverse))
        self.assertEqual(len(forward["conflicts"]), 1)
        self.assertFalse(forward["conflicts"][0]["settled"])
        self.assertEqual(
            {ref["artifact_id"] for ref in forward["conflicts"][0]["active_heads"]},
            {"urn:hapa:claim:root", "urn:hapa:claim:branch-a", "urn:hapa:claim:branch-b"},
        )
        self.assertEqual(forward["pending_refs"][0]["ref"], self.refs["root"])
        resolved = project_artifact_conflicts([second, first], available_artifacts=[self.refs["root"]])
        self.assertEqual(resolved["pending_refs"], [])

    def test_explicit_synthesis_and_presentation_mvr_do_not_erase_claims(self):
        fork = self.receipt(
            self.action("fork-a", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        )
        synthesis = self.receipt(
            self.action(
                "merge-synthesis",
                "merge",
                [self.refs["root"], self.refs["branch_a"]],
                self.refs["synthesis"],
                [self.refs["root"], self.refs["branch_a"]],
                strategy="explicit_synthesis",
            )
        )
        presentation = self.receipt(
            self.action(
                "merge-presentation",
                "merge",
                [self.refs["root"], self.refs["branch_a"]],
                None,
                [self.refs["root"], self.refs["branch_a"]],
                strategy="presentation_mvr",
                presentation={
                    "card_form": "detail",
                    "density": "compact",
                    "collapsed_sections": ["sources"],
                    "media_visibility": "auto",
                },
            )
        )
        result = project_artifact_conflicts([presentation, synthesis, fork])
        self.assertEqual(result["syntheses"][0]["epistemic_resolution"], "explicit_synthesis_without_erasure")
        self.assertEqual(
            {item["field"] for item in result["presentation_registers"]},
            {
                "presentation.card_form",
                "presentation.density",
                "presentation.collapsed_sections",
                "presentation.media_visibility",
            },
        )
        self.assertTrue(all(item["epistemic_resolution"] == "none" for item in result["presentation_registers"]))
        self.assertTrue(result["conflicts"])

    def test_scoped_supersede_is_not_a_global_terminal(self):
        origin = self.receipt(
            self.action("fork-origin", "fork", [self.refs["branch_a"]], self.refs["root"], [self.refs["branch_a"]])
        )
        supersede = self.receipt(
            self.action(
                "supersede-v2",
                "supersede",
                [self.refs["root"]],
                self.refs["same_v2"],
                [self.refs["root"]],
                scope=self.scope,
            )
        )
        result = project_artifact_conflicts([supersede, origin])
        self.assertFalse(result["supersessions"][0]["global_terminal"])
        state = next(item for item in result["artifacts"] if item["ref"] == self.refs["root"])
        self.assertEqual(state["lifecycle"], "active")

    def test_terminal_actions_are_origin_owned_and_payload_free(self):
        fork = self.receipt(
            self.action("fork-owned", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        )
        retract = self.receipt(
            self.action("retract-owned", "retract", [self.refs["branch_a"]], None, [self.refs["branch_a"]])
        )
        self.assertEqual(set(retract["tombstone"]), {"state", "target", "protected_payload_retained"})
        self.assertFalse(retract["tombstone"]["protected_payload_retained"])
        accepted = project_artifact_conflicts([retract, fork])
        state = next(item for item in accepted["artifacts"] if item["ref"] == self.refs["branch_a"])
        self.assertEqual(state["lifecycle"], "retracted")

        withdraw = self.receipt(
            self.action(
                "withdraw-owned",
                "withdraw",
                [self.refs["branch_a"]],
                None,
                [self.refs["branch_a"]],
                withdrawal={
                    "reason_code": "origin_request",
                    "protected_payload_retained": False,
                    "media_access": "withdraw_where_possible",
                    "replicated_bytes": "may_remain",
                },
            )
        )
        both_terminal = project_artifact_conflicts([withdraw, retract, fork])
        state = next(
            item
            for item in both_terminal["artifacts"]
            if item["ref"] == self.refs["branch_a"]
        )
        self.assertEqual(state["lifecycle"], "withdrawn")
        self.assertEqual(
            set(state["terminal_action_ids"]),
            {retract["action"]["action_id"], withdraw["action"]["action_id"]},
        )

        foreign = self.receipt(
            self.action(
                "retract-foreign",
                "retract",
                [self.refs["branch_a"]],
                None,
                [self.refs["branch_a"]],
                key=self.key_b,
            )
        )
        denied = project_artifact_conflicts([foreign, fork])
        self.assertEqual(denied["quarantine"][0]["reason"], "terminal_origin_denied")

    def test_compensation_cannot_resurrect_terminal_action(self):
        fork_action = self.action(
            "fork-owned", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]]
        )
        retract_action = self.action(
            "retract-owned", "retract", [self.refs["branch_a"]], None, [self.refs["branch_a"]]
        )
        compensation = self.receipt(
            self.action(
                "compensate-retract",
                "compensate",
                [],
                None,
                [],
                compensates_action_id=retract_action["action_id"],
            )
        )
        result = project_artifact_conflicts(
            [compensation, self.receipt(retract_action), self.receipt(fork_action)]
        )
        self.assertIn("invalid_compensation", {item["reason"] for item in result["quarantine"]})
        state = next(item for item in result["artifacts"] if item["ref"] == self.refs["branch_a"])
        self.assertEqual(state["lifecycle"], "retracted")

    def test_compensating_terminal_ancestor_cannot_indirectly_resurrect_target(self):
        fork_action = self.action(
            "fork-before-terminal",
            "fork",
            [self.refs["root"]],
            self.refs["branch_a"],
            [self.refs["root"]],
        )
        receipts = [
            self.receipt(fork_action),
            self.receipt(
                self.action(
                    "retract-after-fork",
                    "retract",
                    [self.refs["branch_a"]],
                    None,
                    [self.refs["branch_a"]],
                )
            ),
            self.receipt(
                self.action(
                    "compensate-fork-after-terminal",
                    "compensate",
                    [],
                    None,
                    [],
                    compensates_action_id=fork_action["action_id"],
                )
            ),
        ]
        projections = [
            project_artifact_conflicts(order, available_artifacts=[self.refs["root"]])
            for order in itertools.permutations(receipts)
        ]
        self.assertEqual(
            {canonical_json(projection) for projection in projections},
            {canonical_json(projections[0])},
        )
        self.assertNotIn(
            "terminal_origin_denied",
            {item["reason"] for item in projections[0]["quarantine"]},
        )
        state = next(
            item
            for item in projections[0]["artifacts"]
            if item["ref"] == self.refs["branch_a"]
        )
        self.assertEqual(state["lifecycle"], "retracted")
        fork_relation = next(
            item
            for item in projections[0]["relations"]
            if item["action_id"] == fork_action["action_id"]
        )
        self.assertFalse(fork_relation["effective"])

    def test_transport_collisions_and_lineage_cycles_quarantine_all_candidates(self):
        first = self.receipt(
            self.action("same-id", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        )
        second = self.receipt(
            self.action("same-id", "fork", [self.refs["root"]], self.refs["branch_b"], [self.refs["root"]])
        )
        collision = project_artifact_conflicts([second, first])
        self.assertEqual(collision["receipts"], [])
        self.assertEqual(
            {item["reason"] for item in collision["quarantine"]},
            {"transport_identity_collision"},
        )

        edge_ab = self.receipt(
            self.action("edge-ab", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        )
        edge_ba = self.receipt(
            self.action("edge-ba", "fork", [self.refs["branch_a"]], self.refs["root"], [self.refs["branch_a"]])
        )
        cycle = project_artifact_conflicts([edge_ba, edge_ab])
        self.assertEqual(cycle["receipts"], [])
        self.assertEqual(
            {item["reason"] for item in cycle["quarantine"]},
            {"invalid_lineage_cycle"},
        )

    def test_version_ancestry_and_exact_head_cas_fail_closed(self):
        with self.assertRaisesRegex(ContractError, "expected_head_cas"):
            self.action("bad-cas", "fork", [self.refs["root"]], self.refs["branch_a"], [])
        same_version = copy.deepcopy(self.refs["root"])
        same_version["digest"] = "2" * 64
        with self.assertRaisesRegex(ContractError, "version_ancestry"):
            self.action(
                "bad-version",
                "supersede",
                [self.refs["root"]],
                same_version,
                [self.refs["root"]],
                scope=self.scope,
            )

    def test_receipt_and_projection_digests_fail_closed(self):
        receipt = self.receipt(
            self.action("fork-a", "fork", [self.refs["root"]], self.refs["branch_a"], [self.refs["root"]])
        )
        validate_lineage_action(receipt["action"])
        validate_lineage_receipt(receipt)
        projection = project_artifact_conflicts([receipt])
        validate_conflict_projection(projection)
        tampered = copy.deepcopy(projection)
        tampered["merge_policy"]["knowledge"] = "last_write_wins"
        with self.assertRaises(ContractError):
            validate_conflict_projection(tampered)

    def test_invalid_receipt_replay_is_set_idempotent(self):
        invalid = self.receipt(
            self.action(
                "fork-invalid-replay",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
            )
        )
        invalid["receipt_digest"] = "0" * 64
        once = project_artifact_conflicts([invalid])
        replayed = project_artifact_conflicts([invalid, copy.deepcopy(invalid)])
        self.assertEqual(canonical_json(once), canonical_json(replayed))
        self.assertEqual(len(once["quarantine"]), 1)

    def test_quarantine_fingerprints_preserve_distinct_invalid_variants(self):
        valid = self.receipt(
            self.action(
                "invalid-variants",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
            )
        )
        first = copy.deepcopy(valid)
        second = copy.deepcopy(valid)
        first["unexpected"] = "variant-alpha-private-body"
        second["unexpected"] = "variant-beta-private-body"
        projection = project_artifact_conflicts([second, first])
        self.assertEqual(len(projection["quarantine"]), 2)
        self.assertEqual(
            len(
                {
                    item["observed_input_fingerprint"]
                    for item in projection["quarantine"]
                }
            ),
            2,
        )
        serialized = canonical_json(projection)
        self.assertNotIn("variant-alpha-private-body", serialized)
        self.assertNotIn("variant-beta-private-body", serialized)
        validate_conflict_projection(
            projection, source_receipts=[second, first]
        )

    def test_observed_input_fingerprint_preserves_bytes_and_canonicalizes_mappings(self):
        compact = b'{"receipt_id":"same","action":{}}'
        spaced = b'{ "receipt_id" : "same", "action" : {} }'
        projection = project_artifact_conflicts(
            [compact, spaced, copy.deepcopy(compact)]
        )
        self.assertEqual(len(projection["quarantine"]), 2)
        self.assertEqual(
            {
                item["observed_input_fingerprint"]
                for item in projection["quarantine"]
            },
            {sha256_hex(compact), sha256_hex(spaced)},
        )
        validate_conflict_projection(
            projection,
            source_receipts=[compact, spaced, copy.deepcopy(compact)],
        )

        first_mapping = {
            "receipt_id": "mapping-order",
            "action": {},
            "unexpected": "same-value",
        }
        second_mapping = {
            "unexpected": "same-value",
            "action": {},
            "receipt_id": "mapping-order",
        }
        canonical_projection = project_artifact_conflicts(
            [first_mapping, second_mapping]
        )
        self.assertEqual(len(canonical_projection["quarantine"]), 1)
        self.assertEqual(
            canonical_projection["quarantine"][0]["observed_input_fingerprint"],
            sha256_hex(canonical_json(first_mapping)),
        )

    def test_projection_quarantine_requires_exact_source_basis_and_cannot_be_forged_or_erased(self):
        valid = self.receipt(
            self.action(
                "quarantine-basis",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
            )
        )
        invalid = copy.deepcopy(valid)
        invalid["receipt_digest"] = "0" * 64
        quarantined = project_artifact_conflicts([invalid])
        with self.assertRaisesRegex(ContractError, "quarantine_basis_required"):
            validate_conflict_projection(quarantined)
        validate_conflict_projection(quarantined, source_receipts=[invalid])

        forged = project_artifact_conflicts([valid])
        forged["quarantine"] = copy.deepcopy(quarantined["quarantine"])
        rehash_projection(forged)
        with self.assertRaisesRegex(ContractError, "projection_derivation"):
            validate_conflict_projection(forged, source_receipts=[valid])

        erased = copy.deepcopy(quarantined)
        erased["quarantine"] = []
        rehash_projection(erased)
        with self.assertRaisesRegex(ContractError, "projection_derivation"):
            validate_conflict_projection(erased, source_receipts=[invalid])

    def test_projection_validator_rederives_materialized_fields(self):
        first = self.receipt(
            self.action(
                "fork-closure-a",
                "fork",
                [self.refs["root"]],
                self.refs["branch_a"],
                [self.refs["root"]],
            )
        )
        second = self.receipt(
            self.action(
                "fork-closure-b",
                "fork",
                [self.refs["root"]],
                self.refs["branch_b"],
                [self.refs["root"]],
            )
        )
        projection = project_artifact_conflicts(
            [second, first], available_artifacts=[self.refs["root"]]
        )
        validate_conflict_projection(projection)

        mutations = []
        changed_id = copy.deepcopy(projection)
        changed_id["projection_id"] = (
            "urn:hapa:language:conflict-projection:" + "f" * 64
        )
        mutations.append(changed_id)
        changed_artifact = copy.deepcopy(projection)
        changed_artifact["artifacts"][0]["lifecycle"] = "withdrawn"
        mutations.append(changed_artifact)
        changed_relation = copy.deepcopy(projection)
        changed_relation["relations"][0]["effective"] = not changed_relation["relations"][0]["effective"]
        mutations.append(changed_relation)
        changed_conflict = copy.deepcopy(projection)
        changed_conflict["conflicts"][0]["settled"] = True
        mutations.append(changed_conflict)

        for mutated in mutations:
            mutated["projection_digest"] = sha256_hex(
                canonical_json(
                    {
                        key: value
                        for key, value in mutated.items()
                        if key != "projection_digest"
                    }
                )
            )
            with self.assertRaises(ContractError):
                validate_conflict_projection(mutated)


if __name__ == "__main__":
    unittest.main()
