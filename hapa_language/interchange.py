"""Deterministic JSON-LD boundary over native Hapa Language objects.

JSON-LD is an interchange projection, never the application store. The complete
native object is retained under ``hapa:native`` so namespaced extensions and
Hapa-specific truth mechanics survive a round trip.
"""

import copy
from typing import Any, Dict, Mapping, Sequence

from .contracts import ContractError, fail, require_fields, require_mapping, require_string
from .domain import validate_card_manifest, validate_claim, validate_meaning_graph
from .domain.conflicts import (
    validate_conflict_projection,
    validate_lineage_receipt,
)
from .events import canonical_json, sha256_hex


CONTEXT_ID = "https://hapa.local/schemas/hapa-language/context.jsonld"
BUNDLE_SCHEMA = "hapa.language.jsonld-bundle.v1"


def _node(native: Mapping[str, Any], expected_kind: str = "") -> Dict[str, Any]:
    identity = require_mapping(native.get("identity"), "$.identity")
    global_id = require_string(identity.get("global_id"), "$.identity.global_id")
    entity_kind = require_string(identity.get("entity_kind"), "$.identity.entity_kind")
    if expected_kind and entity_kind != expected_kind:
        fail("entity_kind", "$.identity.entity_kind", "unexpected JSON-LD node kind")
    return {"@id": global_id, "@type": "hapa:" + entity_kind, "hapa:native": copy.deepcopy(dict(native))}


def build_jsonld_bundle(*, bundle_id: str, generated_at: str, cards: Sequence[Mapping[str, Any]], graphs: Sequence[Mapping[str, Any]], claim_sets: Sequence[Mapping[str, Any]], source_registry: Mapping[str, Any], provenance: Mapping[str, Any], extensions: Mapping[str, Any] = None, lineage_receipts: Sequence[Mapping[str, Any]] = (), conflict_projections: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    validated_cards = [validate_card_manifest(card) for card in cards]
    validated_graphs = [validate_meaning_graph(graph) for graph in graphs]
    validated_claims = []
    for claim_set in claim_sets:
        for claim in claim_set.get("claims", []):
            validated_claims.append(validate_claim(claim))
    sources = []
    for source in source_registry.get("sources", []):
        identity = require_mapping(source.get("identity"), "$.sources.identity")
        require_string(identity.get("global_id"), "$.sources.identity.global_id")
        sources.append(copy.deepcopy(dict(source)))
    nodes = [_node(card, "card_manifest") for card in validated_cards]
    nodes += [_node(graph, "meaning_graph") for graph in validated_graphs]
    nodes += [_node(claim, "claim") for claim in validated_claims]
    nodes += [_node(source, "source") for source in sources]
    for raw in lineage_receipts:
        receipt = validate_lineage_receipt(raw)
        nodes.append(
            {
                "@id": receipt["receipt_id"],
                "@type": "hapa:artifact_lineage_receipt",
                "hapa:native": receipt,
            }
        )
    for raw in conflict_projections:
        projection = validate_conflict_projection(raw)
        nodes.append(
            {
                "@id": projection["projection_id"],
                "@type": "hapa:artifact_conflict_projection",
                "hapa:native": projection,
            }
        )
    nodes.sort(key=lambda node: node["@id"])
    bundle = {
        "@context": CONTEXT_ID,
        "@id": require_string(bundle_id, "$.bundle_id"),
        "@type": "hapa:LanguageInterchangeBundle",
        "schema_version": BUNDLE_SCHEMA,
        "generated_at": require_string(generated_at, "$.generated_at"),
        "@graph": nodes,
        "provenance": copy.deepcopy(dict(provenance)),
        "extensions": copy.deepcopy(dict(extensions or {})),
    }
    bundle["content_digest"] = sha256_hex(canonical_json({key: value for key, value in bundle.items() if key != "content_digest"}))
    return bundle


def import_jsonld_bundle(value: Any) -> Dict[str, Any]:
    bundle = require_mapping(value, "$")
    required = {"@context", "@id", "@type", "schema_version", "generated_at", "@graph", "provenance", "extensions", "content_digest"}
    require_fields(bundle, required, "$")
    if bundle["@context"] != CONTEXT_ID or bundle["schema_version"] != BUNDLE_SCHEMA:
        fail("jsonld_contract", "$", "unsupported JSON-LD context or bundle schema")
    expected = sha256_hex(canonical_json({key: value for key, value in bundle.items() if key != "content_digest"}))
    if bundle["content_digest"] != expected:
        fail("jsonld_digest", "$.content_digest", "bundle content digest mismatch")
    result = {"cards": [], "graphs": [], "claims": [], "sources": [], "extensions": copy.deepcopy(dict(require_mapping(bundle["extensions"], "$.extensions"))), "provenance": copy.deepcopy(dict(require_mapping(bundle["provenance"], "$.provenance")))}
    seen = set()
    graph = bundle["@graph"]
    if not isinstance(graph, list):
        fail("type", "$.@graph", "must be an array")
    for index, node_value in enumerate(graph):
        node = require_mapping(node_value, "$.@graph[%d]" % index)
        require_fields(node, {"@id", "@type", "hapa:native"}, "$.@graph[%d]" % index)
        node_id = require_string(node["@id"], "$.@graph[%d].@id" % index)
        if node_id in seen:
            fail("duplicate_id", "$.@graph[%d].@id" % index, "JSON-LD nodes must be unique")
        seen.add(node_id)
        native = copy.deepcopy(dict(require_mapping(node["hapa:native"], "$.@graph[%d].hapa:native" % index)))
        node_type = node["@type"]
        if node_type in {
            "hapa:card_manifest",
            "hapa:meaning_graph",
            "hapa:claim",
            "hapa:source",
        } and native.get("identity", {}).get("global_id") != node_id:
            fail("identity_mismatch", "$.@graph[%d]" % index, "native and JSON-LD identity differ")
        if node_type == "hapa:card_manifest":
            card = validate_card_manifest(native)
            if "accepted_for_teaching" in card["validation_facets"]:
                fail("import_promotion", "$.@graph[%d]" % index, "interchange cannot promote a candidate Card")
            result["cards"].append(card)
        elif node_type == "hapa:meaning_graph":
            result["graphs"].append(validate_meaning_graph(native))
        elif node_type == "hapa:claim":
            claim = validate_claim(native)
            if any(facet["facet"] == "accepted_for_teaching" for facet in claim["validation_facets"]):
                fail("import_promotion", "$.@graph[%d]" % index, "interchange cannot introduce teaching acceptance")
            result["claims"].append(claim)
        elif node_type == "hapa:source":
            result["sources"].append(native)
        elif node_type == "hapa:artifact_lineage_receipt":
            receipt = validate_lineage_receipt(native)
            if receipt["receipt_id"] != node_id:
                fail("identity_mismatch", "$.@graph[%d]" % index, "lineage receipt ID differs")
            result.setdefault("lineage_receipts", []).append(receipt)
        elif node_type == "hapa:artifact_conflict_projection":
            projection = validate_conflict_projection(native)
            if projection["projection_id"] != node_id:
                fail("identity_mismatch", "$.@graph[%d]" % index, "conflict projection ID differs")
            result.setdefault("conflict_projections", []).append(projection)
        else:
            fail("jsonld_type", "$.@graph[%d].@type" % index, "unsupported native projection")
    for key in ("cards", "graphs", "claims", "sources"):
        result[key].sort(key=lambda item: item["identity"]["global_id"])
    if "lineage_receipts" in result:
        result["lineage_receipts"].sort(key=lambda item: item["receipt_id"])
    if "conflict_projections" in result:
        result["conflict_projections"].sort(key=lambda item: item["projection_id"])
    return result
