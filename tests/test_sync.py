import base64
import copy
import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import (
    GENESIS_DIGEST,
    canonical_json,
    create_event,
    event_digest,
    sha256_hex,
)
from hapa_language.sync import (
    HypercoreSidecar,
    PeerSyncError,
    PeerTrustPolicy,
    TrustRegistry,
    build_card_bundle,
    build_catalog_metadata,
    catalog_entry_from_bundle,
    reconstruct_selected_bundles,
    select_catalog_entries,
    sync_status,
)


ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class FixtureSigner:
    def __init__(
        self,
        key_id="fixture:peer-sync-key",
        secret=b"peer-sync-fixture",
    ):
        self.key_id = key_id
        self.secret = secret

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return base64.b64encode(
            hmac.new(self.secret, message, hashlib.sha256).digest()
        ).decode()

    def verify(self, message, signature, *, key_id=None):
        if key_id != self.key_id:
            return False
        expected = self.sign(message)
        return hmac.compare_digest(expected, signature)


class PeerBundleTests(unittest.TestCase):
    def setUp(self):
        self.signer = FixtureSigner()
        self.card = load("data/cards/c01.json")
        self.graph = load("data/graph/c01.json")
        self.claims = load("data/claims/c01.json")
        self.sources = load("data/source-registry.json")

    def bundle(self, **overrides):
        values = {
            "card": self.card,
            "graph": self.graph,
            "claim_set": self.claims,
            "source_registry": self.sources,
            "signer": self.signer,
            "feed_id": "bundle:c01:origin",
            "actor_id": "curator:fixture",
            "generated_at": "2026-07-14T00:00:00.000Z",
            "media": [
                {
                    "digest": "a" * 64,
                    "media_type": "audio/wav",
                    "required": False,
                    "available": True,
                    "license": "fixture-only",
                    "fallback": "Use the text-only contrast.",
                }
            ],
        }
        values.update(overrides)
        return build_card_bundle(**values)

    def test_signed_bundle_catalog_and_selection_are_deterministic(self):
        first = self.bundle()
        second = self.bundle()
        self.assertEqual(first, second)
        self.assertEqual(first["signature_status"], "signed_unverified")
        self.assertEqual(first["privacy_class"], "public_knowledge")

        entry = catalog_entry_from_bundle(
            first, feed_key="1" * 64, block_index=1, feed_length=2
        )
        catalog = build_catalog_metadata(
            [entry],
            signer=self.signer,
            feed_id="catalog:origin",
            actor_id="curator:fixture",
            generated_at="2026-07-14T00:01:00.000Z",
        )
        selected = select_catalog_entries(
            catalog,
            languages=["ja"],
            trust={self.signer.key_id: "trusted"},
            verifier={self.signer.key_id: self.signer},
        )
        self.assertEqual(selected, [entry])
        self.assertEqual(select_catalog_entries(catalog, languages=["zu"]), [])

    def test_private_field_is_denied_before_sign_or_sidecar(self):
        card = copy.deepcopy(self.card)
        card["extensions"]["x-test-private"] = {"raw_transcript": "must never publish"}
        with self.assertRaisesRegex(PeerSyncError, "private fields denied"):
            self.bundle(card=card)

    def test_unknown_and_invalid_peers_are_quarantined(self):
        event = self.bundle()
        unknown = reconstruct_selected_bundles(
            [event], trust=PeerTrustPolicy(), verifier=self.signer
        )
        self.assertEqual(unknown["status"], "quarantined")
        self.assertEqual(unknown["quarantine"][0]["reason"], "unknown_peer")

        tampered = copy.deepcopy(event)
        tampered["payload"]["card_version"] = "9.9.9"
        invalid = reconstruct_selected_bundles(
            [tampered], trust={self.signer.key_id: "trusted"}, verifier=self.signer
        )
        self.assertEqual(invalid["status"], "quarantined")
        self.assertEqual(invalid["quarantine"][0]["reason"], "invalid_event")

    def test_reconstruction_scans_the_complete_signed_event_envelope(self):
        event = self.bundle()
        event["private_note"] = "signed top-level learner material"
        event["digest"] = event_digest(event)
        event["signature"] = self.signer.sign(event["digest"].encode("ascii"))

        result = reconstruct_selected_bundles(
            [event],
            trust={self.signer.key_id: "trusted"},
            verifier=self.signer,
        )
        self.assertEqual(result["status"], "quarantined")
        self.assertEqual(result["quarantine"][0]["reason"], "private_payload")
        self.assertIn(
            "prohibited_private_field:event.private_note",
            result["quarantine"][0]["errors"],
        )

    def test_trust_is_pinned_to_signing_key_not_claimed_aliases(self):
        event = self.bundle()
        for attacker_controlled_alias in (event["feed_id"], event["actor_id"]):
            registry = TrustRegistry({attacker_controlled_alias: "trusted"})
            result = reconstruct_selected_bundles(
                [event], trust=registry, verifier=self.signer
            )
            self.assertEqual(result["status"], "quarantined")
            self.assertEqual(result["quarantine"][0]["reason"], "unknown_peer")
        trusted = reconstruct_selected_bundles(
            [event],
            trust=TrustRegistry({self.signer.key_id: "trusted"}),
            verifier=self.signer,
        )
        self.assertIn(event["event_id"], trusted["accepted_event_ids"])

    def test_bundle_requires_exact_card_graph_claim_and_source_closure(self):
        with self.assertRaisesRegex(PeerSyncError, "bundle closure mismatch.*graph_"):
            self.bundle(graph=load("data/graph/c02.json"))
        with self.assertRaisesRegex(PeerSyncError, "bundle closure mismatch.*claim_"):
            self.bundle(claim_set=load("data/claims/c02.json"))

        foreign_subject_claims = copy.deepcopy(self.claims)
        foreign_subject_claims["claims"][0]["subject_id"] = load(
            "data/graph/c02.json"
        )["objects"][0]["identity"]["global_id"]
        with self.assertRaisesRegex(PeerSyncError, "claim_subject_foreign"):
            self.bundle(claim_set=foreign_subject_claims)

        foreign_facet_claims = copy.deepcopy(self.claims)
        foreign_facet_claims["claims"][0]["validation_facets"][0][
            "evidence_ids"
        ] = [load("data/claims/c02.json")["claims"][0]["evidence"][0]]
        with self.assertRaisesRegex(PeerSyncError, "claim_facet_evidence_foreign"):
            self.bundle(claim_set=foreign_facet_claims)

        valid = self.bundle()
        payload = copy.deepcopy(valid["payload"])
        foreign_graph = load("data/graph/c02.json")
        graph_node = next(
            node
            for node in payload["interchange"]["@graph"]
            if node["@type"] == "hapa:meaning_graph"
        )
        graph_node["@id"] = foreign_graph["identity"]["global_id"]
        graph_node["hapa:native"] = foreign_graph
        payload["interchange"]["content_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in payload["interchange"].items()
                    if key != "content_digest"
                }
            )
        )
        payload["content_digest"] = sha256_hex(
            canonical_json(
                {key: value for key, value in payload.items() if key != "content_digest"}
            )
        )
        malicious = create_event(
            event_type="peer.card_bundle.published",
            aggregate_id=payload["card_id"],
            aggregate_type="card_bundle",
            aggregate_version=1,
            feed_id="bundle:mixed:origin",
            feed_sequence=0,
            previous_digest=GENESIS_DIGEST,
            actor_id="curator:fixture",
            payload=payload,
            privacy_class="public_knowledge",
            export_class="public_feed",
            occurred_at="2026-07-14T00:04:00.000Z",
            signer=self.signer,
        )
        reconstructed = reconstruct_selected_bundles(
            [malicious],
            trust={self.signer.key_id: "trusted"},
            verifier=self.signer,
        )
        self.assertEqual(reconstructed["status"], "quarantined")
        self.assertEqual(
            reconstructed["quarantine"][0]["reason"], "invalid_bundle_closure"
        )

    def test_reconstruction_rejects_claim_subject_and_facet_closure_escape(self):
        foreign_subject = load("data/graph/c02.json")["objects"][0]["identity"][
            "global_id"
        ]
        foreign_evidence = load("data/claims/c02.json")["claims"][0]["evidence"][0]

        for label, mutate in (
            (
                "subject",
                lambda claim: claim.__setitem__("subject_id", foreign_subject),
            ),
            (
                "facet",
                lambda claim: claim["validation_facets"][0].__setitem__(
                    "evidence_ids", [foreign_evidence]
                ),
            ),
        ):
            with self.subTest(label=label):
                payload = copy.deepcopy(self.bundle()["payload"])
                claim_node = next(
                    node
                    for node in payload["interchange"]["@graph"]
                    if node["@type"] == "hapa:claim"
                )
                mutate(claim_node["hapa:native"])
                payload["interchange"]["content_digest"] = sha256_hex(
                    canonical_json(
                        {
                            key: value
                            for key, value in payload["interchange"].items()
                            if key != "content_digest"
                        }
                    )
                )
                payload["content_digest"] = sha256_hex(
                    canonical_json(
                        {
                            key: value
                            for key, value in payload.items()
                            if key != "content_digest"
                        }
                    )
                )
                malicious = create_event(
                    event_type="peer.card_bundle.published",
                    aggregate_id=payload["card_id"],
                    aggregate_type="card_bundle",
                    aggregate_version=1,
                    feed_id="bundle:claim-closure:%s" % label,
                    feed_sequence=0,
                    previous_digest=GENESIS_DIGEST,
                    actor_id="curator:fixture",
                    payload=payload,
                    privacy_class="public_knowledge",
                    export_class="public_feed",
                    occurred_at="2026-07-14T00:05:00.000Z",
                    signer=self.signer,
                )
                result = reconstruct_selected_bundles(
                    [malicious],
                    trust={self.signer.key_id: "trusted"},
                    verifier=self.signer,
                )
                self.assertEqual(result["status"], "quarantined")
                self.assertEqual(
                    result["quarantine"][0]["reason"], "invalid_bundle_closure"
                )
                self.assertIn(label, result["quarantine"][0]["errors"][0])

    def test_reconstruction_verifies_feed_ancestry_before_projection(self):
        first = self.bundle()
        second = self.bundle(
            generated_at="2026-07-14T00:01:00.000Z",
            feed_sequence=1,
            previous_digest=first["digest"],
        )
        trust = {self.signer.key_id: "trusted"}
        complete = reconstruct_selected_bundles(
            [second, first], trust=trust, verifier={self.signer.key_id: self.signer}
        )
        self.assertEqual(complete["accepted_event_ids"], sorted([first["event_id"], second["event_id"]]))

        broken = self.bundle(
            generated_at="2026-07-14T00:02:00.000Z",
            feed_sequence=1,
            previous_digest="f" * 64,
        )
        result = reconstruct_selected_bundles(
            [first, broken], trust=trust, verifier=self.signer
        )
        self.assertEqual(result["quarantine"][0]["reason"], "invalid_feed_chain")

    def test_reconstruction_rejects_trusted_key_spliced_ancestry(self):
        signer_b = FixtureSigner(
            key_id="fixture:peer-sync-key-b",
            secret=b"peer-sync-fixture-b",
        )
        genesis = self.bundle()
        spliced = self.bundle(
            signer=signer_b,
            generated_at="2026-07-14T00:01:00.000Z",
            feed_sequence=1,
            previous_digest=genesis["digest"],
        )
        result = reconstruct_selected_bundles(
            [genesis, spliced],
            trust={
                self.signer.key_id: "trusted",
                signer_b.key_id: "trusted",
            },
            verifier={
                self.signer.key_id: self.signer,
                signer_b.key_id: signer_b,
            },
        )

        self.assertEqual(result["accepted_event_ids"], [genesis["event_id"]])
        receipt = next(
            item for item in result["quarantine"] if item["event_id"] == spliced["event_id"]
        )
        self.assertEqual(receipt["reason"], "feed_origin_key_splice")
        self.assertEqual(receipt["errors"], ["signing_key_changed"])

    def test_reconstruction_quarantines_colliding_genesis_without_order_bias(self):
        signer_b = FixtureSigner(
            key_id="fixture:peer-sync-key-collision-b",
            secret=b"peer-sync-fixture-collision-b",
        )
        event_id = "urn:hapa:language:event:colliding-genesis"
        first = self.bundle(event_id=event_id)
        second = self.bundle(
            signer=signer_b,
            event_id=event_id,
            media=[
                {
                    "digest": "b" * 64,
                    "media_type": "audio/wav",
                    "required": False,
                    "available": True,
                    "license": "fixture-only",
                    "fallback": "Use the text-only contrast.",
                }
            ],
        )
        trust = {
            self.signer.key_id: "trusted",
            signer_b.key_id: "trusted",
        }
        verifiers = {
            self.signer.key_id: self.signer,
            signer_b.key_id: signer_b,
        }

        forward = reconstruct_selected_bundles(
            [first, second], trust=trust, verifier=verifiers
        )
        reversed_result = reconstruct_selected_bundles(
            [second, first], trust=trust, verifier=verifiers
        )
        self.assertEqual(forward, reversed_result)
        self.assertEqual(forward["status"], "quarantined")
        self.assertEqual(forward["accepted_event_ids"], [])
        self.assertEqual(len(forward["quarantine"]), 2)
        self.assertEqual(
            {item["reason"] for item in forward["quarantine"]},
            {"event_identity_conflict"},
        )
        for receipt in forward["quarantine"]:
            self.assertIn("event_id_digest_collision", receipt["errors"])
            self.assertIn("feed_position_collision", receipt["errors"])

    def test_quarantine_receipts_have_a_total_permutation_invariant_order(self):
        event = self.bundle()
        altered_actor = copy.deepcopy(event)
        altered_actor["actor_id"] = "curator:altered"
        altered_payload = copy.deepcopy(event)
        altered_payload["payload"]["card_version"] = "altered"
        trust = {self.signer.key_id: "trusted"}

        forward = reconstruct_selected_bundles(
            [altered_actor, altered_payload], trust=trust, verifier=self.signer
        )
        reversed_result = reconstruct_selected_bundles(
            [altered_payload, altered_actor], trust=trust, verifier=self.signer
        )
        self.assertEqual(canonical_json(forward), canonical_json(reversed_result))
        self.assertEqual(len(forward["quarantine"]), 2)
        self.assertEqual(
            {item["reason"] for item in forward["quarantine"]}, {"invalid_event"}
        )
        self.assertNotEqual(
            forward["quarantine"][0]["errors"],
            forward["quarantine"][1]["errors"],
        )

    def test_missing_media_is_partial_and_projection_is_byte_deterministic(self):
        event = self.bundle()
        trust = {self.signer.key_id: "trusted"}
        first = reconstruct_selected_bundles(
            [event], trust=trust, verifier=self.signer, available_media_digests=[]
        )
        second = reconstruct_selected_bundles(
            [copy.deepcopy(event)], trust=trust, verifier=self.signer, available_media_digests=[]
        )
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["projection"]["availability"]["missing_media"], ["a" * 64])
        self.assertEqual(len(first["projection"]["sources"]), 2)
        self.assertEqual(first["projection_digest"], second["projection_digest"])
        self.assertIn("placeholder", first["projection"]["media"][0])

    def test_truthful_unavailable_and_pending_status(self):
        with tempfile.TemporaryDirectory() as state:
            missing = HypercoreSidecar(state, script_path=Path(state) / "missing.mjs")
            unavailable = sync_status(missing)
            self.assertEqual(unavailable["status"], "unavailable")
            self.assertFalse(unavailable["acknowledged"])

            adapter = HypercoreSidecar(state)

            class PendingStorage:
                @staticmethod
                def pending_publications():
                    return [{"event_id": "event:pending"}]

            pending = sync_status(adapter, storage=PendingStorage())
            self.assertEqual(pending["status"], "pending")
            self.assertEqual(pending["state"], "local-unacknowledged")
            self.assertFalse(pending["acknowledged"])


if __name__ == "__main__":
    unittest.main()
