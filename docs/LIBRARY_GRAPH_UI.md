# Library graph console

The Library / Meaning Atlas is a resident master-detail surface over the protected Card, graph, claim, and source responses. It is a reader of returned records, not an ontology editor and not an authority-settlement system.

## Protected data contract

The browser uses the same-origin authenticated session for these existing reads:

- `GET /v1/cards` supplies the Card collection summary.
- `GET /v1/cards/{candidate_code}` supplies the selected Card bundle.
- `GET /v1/graph/{candidate_code}` supplies the selected graph and scoped claims. The Library also indexes this endpoint across returned Cards so graph-object fields are filterable.
- `GET /v1/sources` supplies the source registry used for evidence counts, source search, and the Sources view.

The UI does not cache these records in local storage, session storage, IndexedDB, or cookies. API-authored values are inserted as text. Returned source URLs are displayed as inspectable text rather than converted into navigable attributes.

## Browse dimensions

The Library filters only on returned data:

- **Card type** uses `card_type`.
- **Language** uses the Card language list.
- **Meaning field** uses graph object `kind` values. The status line explicitly calls these “returned object kinds”; it does not present them as a universal ontology.
- **Truth / review** uses Card truth facets together with claim validation facets and explicit dissent links. “Review needed” means candidate/inference material with no returned reviewed or attested facet. It is not a review decision.
- **Evidence** uses source anchors, named availability gaps, and missing/unavailable media states.
- **Search** includes returned Card labels, scope, graph objects and links, and matching source metadata.

Empty results, partially indexed graphs, and missing source anchors remain written states. A missing record is never replaced with a synthesized relationship or source.

## Relation reading key

Every selected Card’s Relations view displays the complete reading vocabulary even when no matching assertion exists:

| Relation | What the UI may count as returned evidence |
| --- | --- |
| Overlap | A returned graph relation or external mapping containing an overlap term |
| Broader | A returned broader/superordinate relation or mapping |
| Narrower | A returned narrower/subordinate relation or mapping |
| Construal | A returned construal/viewpoint relation or an explicit Card construal reference |
| Contrast | A returned contrast relation/mapping or scoped `contrast_set` object |
| Disagreement | A disputed claim facet, competing/retracting claim link, or explicit disagreement relation |

The distinction between an asserted edge, an explicit Card reference, and a scoped graph object stays visible in the row copy. An absent row says “Not asserted”; absence of disagreement explicitly says it is not evidence of consensus. Returned edges remain directional and scoped. The UI does not imply equivalence, hierarchy, one canonical meaning, or one source with final authority.

## Resident detail behavior

The selected Card stays in a side-by-side inspector on desktop, with independent collection and inspector scrolling. Its truth facets, source-anchor count, and dissent count are above the Overview, Relations, and Evidence & dissent tabs, so the core state is visible immediately.

On narrow screens the inspector stacks after the collection. Selecting a Card scrolls the inspector into view, while reduced-motion preference switches that movement to immediate positioning. Card arrow-key navigation and tablist Left/Right/Home/End navigation are supported. All controls retain a minimum 42-pixel target, focus treatment, and forced-colors boundaries.

## Current backend/data gaps

These are response limitations, not values the UI fills in:

1. The current fixtures do not expose a normalized cross-Card `meaning_field` facet. The filter therefore uses returned graph object kinds such as `contrast_set`, `construction`, or `lexical_sense` and labels that choice explicitly.
2. The current fixture graph links use `assembles_for_candidate_lesson`; they do not currently assert overlap, broader, narrower, or disagreement edges. Those vocabulary rows correctly render “Not asserted.”
3. The current fixture claim facets are candidate-only and have no `competes_with` links. Reviewed and disputed filters can therefore return an honest empty result until those facets are supplied.
4. Card collection summaries do not return `graph_refs.source` or a normalized source count. Collection evidence counts therefore match the registry’s explicit `supports` identifiers to candidate codes; the selected full Card bundle remains the authoritative source-reference response.
5. Current source records expose authority, license, permitted use, risk, and support identifiers, but do not expose per-record `modification_status` or scope fields. The UI is ready to display those fields when returned and does not synthesize them meanwhile.

## Validation

- `node --check web/app.js` checks JavaScript syntax.
- `tests/test_library_graph_ui.py` checks the five filter dimensions, protected endpoint parity, the six-relation vocabulary, resident inspector, keyboard and responsive behavior, source/claim visibility, safe text rendering, and unique markup IDs.
- Existing UI, onboarding, API-contract, content, service, and security tests remain the wider regression boundary.
