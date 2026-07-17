;(function (global) {
  "use strict";

  const DIMENSIONS = Object.freeze([
    { key: "recognition", label: "Recognition", copy: "Notice the distinction when it appears." },
    { key: "production", label: "Production", copy: "Use the form or behavior in a fresh context." },
    { key: "conceptual_interpretation", label: "Conceptual interpretation", copy: "Track the meaning or perspective without flattening the residual." },
    { key: "pronunciation", label: "Pronunciation", copy: "A bounded pronunciation observation, never accent scoring." },
    { key: "cultural_nuance", label: "Cultural nuance", copy: "Notice scoped social or cultural conditions." },
    { key: "gesture_observation", label: "Gesture observation", copy: "Notice a gesture without treating every gesture as a sign." },
    { key: "gesture_interpretation", label: "Gesture interpretation", copy: "Interpret an embodied cue within its returned scope." },
    { key: "gesture_imitation", label: "Gesture imitation", copy: "Reproduce a returned form without implying contextual fluency." },
    { key: "gesture_context_production", label: "Gesture in context", copy: "Use an embodied form in an appropriate returned context." },
    { key: "confidence", label: "Confidence", copy: "Learner confidence stays separate from correctness." },
    { key: "retention", label: "Retention", copy: "What remained in a delayed or later observation." },
    { key: "teach_back", label: "Teach-back", copy: "Explain the distinction and one limit in your own way." }
  ]);
  const DIMENSION_KEYS = new Set(DIMENSIONS.map((item) => item.key));
  const EVIDENCE_SOURCES = new Set([
    "unobserved", "self_report", "learner_action", "coded_lesson_observation",
    "direct_observation", "delayed_recall", "verified_retest"
  ]);
  const STAGES = new Set([
    "initial_interpretation", "confidence", "attempt", "error_or_hesitation",
    "intervention", "revised_interpretation", "novel_application", "delayed_recall",
    "spontaneous_use"
  ]);
  const REVIEW_DIMENSIONS = new Set(["recognition", "production", "interpretation", "confidence"]);
  const CARD_CODE = /^[A-Za-z0-9._:-]{1,80}$/;
  const LANGUAGE_CODE = /^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$/;

  function finite(value, fallback) {
    const number = Number(value);
    return Number.isFinite(number) ? number : fallback;
  }

  function bounded(value, fallback) {
    return Math.max(0, Math.min(1, finite(value, fallback)));
  }

  function count(value) {
    return Math.max(0, Math.floor(finite(value, 0)));
  }

  function safeCode(value, fallback) {
    const text = String(value || "").trim();
    return CARD_CODE.test(text) ? text : fallback;
  }

  function safeLanguages(card) {
    const values = card && Array.isArray(card.languages) ? card.languages : [];
    const safe = values.map((value) => String(value || "").trim()).filter((value) => LANGUAGE_CODE.test(value));
    return [...new Set(safe.length ? safe : ["und"])];
  }

  function cardCode(card) {
    if (card && typeof card.candidate_code === "string") return safeCode(card.candidate_code, "CARD");
    if (card && card.scope && typeof card.scope.candidate_code === "string") return safeCode(card.scope.candidate_code, "CARD");
    return "CARD";
  }

  function cardTitle(card, code) {
    if (card && typeof card.title === "string" && card.title.trim()) return card.title.trim().slice(0, 180);
    if (card && Array.isArray(card.labels)) {
      const label = card.labels.find((item) => item && typeof item.text === "string" && item.text.trim());
      if (label) return label.text.trim().slice(0, 180);
    }
    return code === "CARD" ? "Unlabelled concept Card" : code + " concept Card";
  }

  function dimensionSummary(raw) {
    const source = raw && typeof raw === "object" ? raw : {};
    const observations = count(source.observation_count);
    const latestRaw = source.latest && typeof source.latest === "object" ? source.latest : null;
    const latestSource = latestRaw && EVIDENCE_SOURCES.has(latestRaw.evidence_source) ? latestRaw.evidence_source : "unobserved";
    const latestStage = latestRaw && STAGES.has(latestRaw.source_stage) ? latestRaw.source_stage : null;
    const evidenceSources = Array.isArray(source.evidence_sources)
      ? [...new Set(source.evidence_sources.filter((item) => EVIDENCE_SOURCES.has(item)))]
      : [];
    const observed = observations > 0 && source.evidence_weighted_value != null;
    return {
      observed,
      observationCount: observations,
      value: observed ? bounded(source.evidence_weighted_value, 0) : null,
      meanEvidenceStrength: observed ? bounded(source.mean_evidence_strength, 0) : 0,
      meanUncertainty: observed ? bounded(source.mean_uncertainty, 1) : 1,
      uncertaintyRange: observed && Array.isArray(source.uncertainty_range) && source.uncertainty_range.length === 2
        ? [bounded(source.uncertainty_range[0], 1), bounded(source.uncertainty_range[1], 1)]
        : [1, 1],
      evidenceSources,
      latest: observed && latestRaw ? {
        value: bounded(latestRaw.value, 0),
        evidenceStrength: bounded(latestRaw.evidence_strength, 0),
        uncertainty: bounded(latestRaw.uncertainty, 1),
        evidenceSource: latestSource,
        sourceStage: latestStage,
        masteryClaimed: false
      } : null,
      masteryClaimed: false
    };
  }

  function emptyDimensions(raw) {
    const source = raw && typeof raw === "object" ? raw : {};
    return Object.fromEntries(DIMENSIONS.map((item) => [item.key, dimensionSummary(source[item.key])]));
  }

  function reviewForCode(reviews, code) {
    return reviews
      .filter((item) => item && safeCode(item.candidate_code, "") === code)
      .sort((left, right) => String(left.due_at || "").localeCompare(String(right.due_at || "")));
  }

  function build(progressPayload, cards, reviewPayload) {
    const progress = progressPayload && progressPayload.progress && typeof progressPayload.progress === "object"
      ? progressPayload.progress
      : null;
    const sheet = progress && progress.character_sheet && typeof progress.character_sheet === "object"
      ? progress.character_sheet
      : {};
    const cardRows = sheet.cards && typeof sheet.cards === "object" ? sheet.cards : {};
    const safeCards = Array.isArray(cards) ? cards.filter((item) => item && typeof item === "object") : [];
    const reviews = reviewPayload && Array.isArray(reviewPayload.reviews) ? reviewPayload.reviews : [];
    const metadata = new Map(safeCards.map((card) => [cardCode(card), card]));
    const codes = [...new Set([...metadata.keys(), ...Object.keys(cardRows).map((code) => safeCode(code, "")).filter(Boolean)])].sort();
    const concepts = codes.map((code) => {
      const card = metadata.get(code) || null;
      const dimensions = emptyDimensions(cardRows[code]);
      const observationCount = Object.values(dimensions).reduce((total, row) => total + row.observationCount, 0);
      return {
        code,
        title: cardTitle(card, code),
        languages: safeLanguages(card),
        dimensions,
        observationCount,
        observedDimensionCount: Object.values(dimensions).filter((row) => row.observed).length,
        reviewCount: reviewForCode(reviews, code).length
      };
    });
    const languageCodes = [...new Set(concepts.flatMap((concept) => concept.languages))].sort();
    const creditRaw = sheet.learning_credit && typeof sheet.learning_credit === "object" ? sheet.learning_credit : {};
    const trajectoryRaw = sheet.trajectory && typeof sheet.trajectory === "object" ? sheet.trajectory : {};
    const observedStages = Array.isArray(trajectoryRaw.observed_stages)
      ? trajectoryRaw.observed_stages.filter((stage) => STAGES.has(stage))
      : [];
    return {
      available: Boolean(progress),
      truthState: progress && progress.truth_state === "private_observation_not_pedagogical_proof"
        ? progress.truth_state
        : "progress_unavailable_no_mastery_inferred",
      concepts,
      languages: languageCodes.map((code) => ({
        code,
        label: languageLabel(code),
        conceptCount: concepts.filter((concept) => concept.languages.includes(code)).length,
        observedConceptCount: concepts.filter((concept) => concept.languages.includes(code) && concept.observationCount > 0).length
      })),
      overallDimensions: emptyDimensions(sheet.dimensions),
      practiceEvents: count(progress && progress.practice_events),
      reviews: reviews.map((review) => ({
        candidateCode: safeCode(review && review.candidate_code, "CARD"),
        dueAt: typeof (review && review.due_at) === "string" && Number.isFinite(Date.parse(review.due_at)) ? review.due_at : null,
        completionQuality: ["completed_with_evidence", "completed_with_evidence_gaps"].includes(review && review.completion_quality)
          ? review.completion_quality
          : "completion_quality_unavailable",
        dimensions: Array.isArray(review && review.dimensions)
          ? review.dimensions.filter((item) => REVIEW_DIMENSIONS.has(item))
          : [],
        truthState: "private_observation_not_pedagogical_proof"
      })),
      credit: {
        total: finite(creditRaw.total, 0),
        acceptedReceipts: count(creditRaw.accepted_receipts),
        ignoredReceipts: count(creditRaw.ignored_receipts),
        reversals: count(creditRaw.reversals),
        reversible: creditRaw.reversible === true,
        evidenceDerived: creditRaw.evidence_derived === true,
        independentVerification: false,
        pedagogicalProof: false
      },
      trajectory: {
        observedStages,
        coverage: bounded(trajectoryRaw.coverage, 0)
      }
    };
  }

  function languageLabel(code) {
    if (code === "und") return "Unspecified language scope";
    try {
      if (global.Intl && typeof global.Intl.DisplayNames === "function") {
        const label = new global.Intl.DisplayNames([global.navigator && global.navigator.language || "en"], { type: "language" }).of(code);
        if (label) return label + " · " + code;
      }
    } catch (_error) { /* the language code remains the safe fallback */ }
    return code;
  }

  function aggregate(concepts) {
    const rows = Array.isArray(concepts) ? concepts : [];
    const dimensions = {};
    DIMENSIONS.forEach(({ key }) => {
      const observed = rows.map((concept) => concept.dimensions && concept.dimensions[key]).filter((row) => row && row.observed);
      const observations = observed.reduce((total, row) => total + row.observationCount, 0);
      const totalStrength = observed.reduce((total, row) => total + row.meanEvidenceStrength * row.observationCount, 0);
      const value = totalStrength > 0
        ? observed.reduce((total, row) => total + row.value * row.meanEvidenceStrength * row.observationCount, 0) / totalStrength
        : null;
      const uncertainty = observations > 0
        ? observed.reduce((total, row) => total + row.meanUncertainty * row.observationCount, 0) / observations
        : 1;
      dimensions[key] = {
        observed: observations > 0,
        observationCount: observations,
        value: value == null ? null : bounded(value, 0),
        meanEvidenceStrength: observations > 0 ? bounded(totalStrength / observations, 0) : 0,
        meanUncertainty: bounded(uncertainty, 1),
        masteryClaimed: false
      };
    });
    return dimensions;
  }

  function percent(value) {
    return value == null ? "Not observed" : Math.round(bounded(value, 0) * 100) + "%";
  }

  function evidenceTruth(summary) {
    if (!summary || !summary.observed) return "No linked observation";
    const sources = new Set(summary.evidenceSources || (summary.latest ? [summary.latest.evidenceSource] : []));
    if (sources.size === 1 && sources.has("self_report")) return "Self-report only · preserved with zero credit";
    if (sources.has("delayed_recall")) return "Includes delayed-recall evidence · not independent proof";
    if (sources.has("verified_retest")) return "Includes a coded retest source · not pedagogical proof";
    return "Schema-validated local attestation · not independently verified";
  }

  function reviewReason(review, nowValue) {
    const dueAt = review && typeof review.dueAt === "string" ? review.dueAt : review && review.due_at;
    const due = Date.parse(dueAt || "");
    const now = Number.isFinite(Number(nowValue)) ? Number(nowValue) : Date.now();
    const code = safeCode(review && (review.candidateCode || review.candidate_code), "This Card");
    if (!Number.isFinite(due)) {
      return {
        timing: "Schedule unavailable",
        state: "unavailable",
        reason: "The protected queue did not return a valid review time for " + code + ". No due date is inferred."
      };
    }
    const deltaDays = Math.ceil((due - now) / 86400000);
    const dueText = new Date(due).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    const ready = due <= now;
    const timing = ready ? "Due now" : deltaDays <= 1 ? "Due within a day" : "Due in " + deltaDays + " days";
    const quality = review && (review.completionQuality || review.completion_quality);
    const qualityReason = quality === "completed_with_evidence_gaps"
      ? " The completed lesson had observation gaps, so this review can add a new bounded observation without rewriting the earlier gap."
      : quality === "completed_with_evidence"
        ? " The earlier lesson returned all four lesson observations; this review checks what remains after time."
        : " The completion evidence detail is unavailable, so no stronger reason is inferred.";
    const opening = ready
      ? code + " reached its saved delayed-recall time (" + dueText + ")."
      : code + " is scheduled to return on " + dueText + ", after its saved review interval.";
    return {
      timing,
      state: ready ? "due" : "scheduled",
      reason: opening + qualityReason + " A review adds evidence; it does not claim mastery."
    };
  }

  global.HapaPortfolio = Object.freeze({
    DIMENSIONS,
    DIMENSION_KEYS,
    aggregate,
    build,
    evidenceTruth,
    languageLabel,
    percent,
    reviewReason
  });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  const STATES = Object.freeze([
    "ready", "unverified", "quarantined", "partial-gap", "partial-media",
    "conflict", "discarded", "materialized"
  ]);
  const STATE_SET = new Set(STATES);
  const DIGEST = /^[0-9a-f]{64}$/;
  const OPERATIONS = new Set(["verify", "materialize", "retry", "rebase", "discard"]);

  function object(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  function integer(value) {
    return Number.isInteger(value) && value >= 0 ? value : null;
  }

  function fact(value, allowed) {
    const source = object(value);
    return allowed.includes(source.status) ? source.status : "unknown";
  }

  function label(value) {
    const source = object(value);
    return DIGEST.test(source.digest) && typeof source.label === "string"
      ? { digest: source.digest, label: source.label.slice(0, 256) }
      : null;
  }

  function action(value, effect) {
    const source = object(value);
    return { eligible: source.eligible === true, effect: source.effect === effect ? effect : "unavailable" };
  }

  function record(value) {
    const source = object(value);
    if (!DIGEST.test(source.snapshot_digest) || typeof source.replica_id !== "string") return null;
    const snapshotVersion = integer(source.replica_version);
    const currentVersion = integer(source.replica_current_version);
    if (snapshotVersion == null || snapshotVersion < 1 || currentVersion == null || currentVersion < snapshotVersion) return null;
    const actions = object(source.actions);
    const rebase = object(actions.rebase);
    const targets = (Array.isArray(rebase.targets) ? rebase.targets : []).map((item) => {
      const target = object(item);
      const version = integer(target.replica_version);
      return DIGEST.test(target.snapshot_digest) && version != null && version >= 1 && typeof target.label === "string"
        ? { snapshotDigest: target.snapshot_digest, replicaVersion: version, label: target.label.slice(0, 256) }
        : null;
    }).filter(Boolean);
    const labels = object(source.labels);
    const truth = object(source.truth);
    return {
      snapshotDigest: source.snapshot_digest,
      replicaId: source.replica_id.slice(0, 512),
      replicaVersion: snapshotVersion,
      replicaCurrentVersion: currentVersion,
      sourcePeerId: typeof source.source_peer_id === "string" ? source.source_peer_id.slice(0, 512) : "unavailable",
      state: STATE_SET.has(source.state) ? source.state : "unverified",
      conditions: (Array.isArray(source.conditions) ? source.conditions : []).filter((item) => STATE_SET.has(item)),
      recordDigest: DIGEST.test(source.record_digest) ? source.record_digest : null,
      truth: {
        localCommittedBytes: truth.local_committed_bytes === "present" ? "present" : "unknown",
        byteIntegrity: truth.byte_integrity === "validated_on_this_read" ? "validated_on_this_read" : "unknown",
        custodyVerification: ["verified", "unverified", "quarantined"].includes(truth.custody_verification) ? truth.custody_verification : "unverified",
        localVerification: truth.local_verification === "verified" ? "verified" : "not_verified",
        materializedReconstruction: truth.materialized_reconstruction === "present" ? "present" : "not_materialized",
        publicationIntent: ["none", "recorded", "unknown"].includes(truth.publication_intent) ? truth.publication_intent : "unknown",
        peerAcknowledgement: ["none", "acknowledged", "unknown"].includes(truth.peer_acknowledgement) ? truth.peer_acknowledgement : "unknown"
      },
      labels: {
        gaps: (Array.isArray(labels.gaps) ? labels.gaps : []).map(label).filter(Boolean),
        missingMedia: (Array.isArray(labels.missing_media) ? labels.missing_media : []).map(label).filter(Boolean),
        heads: (Array.isArray(labels.heads) ? labels.heads : []).map(label).filter(Boolean)
      },
      actions: {
        verify: action(actions.verify, "local_trust_state_only"),
        materialize: action(actions.materialize, "local_reconstruction_state_only"),
        retry: action(actions.retry, "record_local_retry_only"),
        rebase: { eligible: rebase.eligible === true && targets.length > 0, effect: rebase.effect === "record_local_rebase_only" ? rebase.effect : "unavailable", targets },
        discard: action(actions.discard, "local_workflow_state_only_bytes_retained")
      }
    };
  }

  function status(payload) {
    const outer = object(payload);
    const source = object(outer.recovery || outer);
    const context = object(source.context);
    const rawCounts = object(source.counts);
    const records = (Array.isArray(source.records) ? source.records : []).map(record).filter(Boolean);
    const offlineClaims = object(source.offline_claims);
    return {
      context: {
        network: fact(context.network, ["available", "unavailable", "unknown"]),
        resident: fact(context.resident, ["available", "unavailable", "unknown"]),
        peer: fact(context.peer, ["reachable", "unreachable", "unknown"]),
        publicationIntent: fact(context.publication_intent, ["none", "recorded", "unknown"]),
        peerAcknowledgement: fact(context.peer_acknowledgement, ["none", "acknowledged", "unknown"])
      },
      counts: Object.fromEntries(STATES.map((name) => [name, integer(rawCounts[name]) || 0])),
      records,
      projectionDigest: DIGEST.test(source.projection_digest) ? source.projection_digest : null,
      offlineClaimsValid: offlineClaims.scope === "stored_snapshot_reads_only" && offlineClaims.navigator_online_used === false,
      navigatorOnlineUsed: offlineClaims.navigator_online_used === true
    };
  }

  function command(item, operation, options) {
    const selected = item && DIGEST.test(item.snapshotDigest) ? item : record(item);
    const supplied = object(options);
    if (!selected || !OPERATIONS.has(operation) || supplied.stale === true) return null;
    const actionState = selected.actions[operation];
    const base = {
      schema_version: "hapa.language.peer-snapshot-command.v1",
      replica_id: selected.replicaId,
      expected_replica_version: selected.replicaCurrentVersion
    };
    if (["verify", "materialize", "discard"].includes(operation)) {
      if (!actionState.eligible) return null;
      return { ...base, snapshot_digest: selected.snapshotDigest };
    }
    if (operation === "rebase") {
      const target = selected.actions.rebase.targets.find((item) => item.snapshotDigest === supplied.targetSnapshotDigest);
      return selected.actions.rebase.eligible && target
        ? { ...base, snapshot_digest: selected.snapshotDigest, target_snapshot_digest: target.snapshotDigest }
        : null;
    }
    const prior = typeof supplied.priorOperationId === "string" ? supplied.priorOperationId : "";
    return prior.startsWith("urn:hapa:language:peer-operation:")
      ? { ...base, prior_operation_id: prior }
      : null;
  }

  function canonical(value) {
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
    if (value && typeof value === "object") return "{" + Object.keys(value).sort().map((name) => JSON.stringify(name) + ":" + canonical(value[name])).join(",") + "}";
    return JSON.stringify(value);
  }

  async function key(operation, value) {
    const bytes = new TextEncoder().encode(canonical(value));
    const hash = await global.crypto.subtle.digest("SHA-256", bytes);
    const hex = Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
    return "recovery-" + operation + ":" + hex;
  }

  function routeAvailable(routes, method, path) {
    return (Array.isArray(routes) ? routes : []).some((route) => {
      if (!route || route.method !== method || !String(route.status || "").startsWith("available")) return false;
      if (route.path === path) return true;
      return method === "GET" && path.startsWith("/v1/sync/snapshots/") && route.path === "/v1/sync/snapshots/{digest}";
    });
  }

  global.HapaRecovery = Object.freeze({ STATES, canonical, command, key, record, routeAvailable, status });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  const TIERS = Object.freeze([
    { key: "speech", label: "Speech" },
    { key: "prosody", label: "Prosody" },
    { key: "hands", label: "Hands" },
    { key: "head", label: "Head" },
    { key: "gaze", label: "Gaze" },
    { key: "face", label: "Face" },
    { key: "posture", label: "Posture" },
    { key: "phase", label: "Gesture phase" },
    { key: "function", label: "Hypothesized function" },
    { key: "interpretation", label: "Cultural interpretation" }
  ]);
  const RECORDS = Object.freeze({
    production: Object.freeze([
      { kind: "Raw media slot", id: "hapa://hapa.language/raw_media_slot/1da260b2-f4a0-50ba-9a3f-f8f79d4715c8", version: "1.0.0", state: "Licensed media missing" },
      { kind: "Annotation set", id: "hapa://hapa.language/annotation_set/c0ce61a8-83a2-5c30-b1ca-c8c2ab73cac5", version: "1.0.0", state: "Skeleton · no timed assertions" },
      { kind: "Derived pose", id: "hapa://hapa.language/derived_pose/b18f778a-0b77-528c-95aa-ac4289ccb046", version: "1.0.0", state: "Unavailable · no raw media" },
      { kind: "Timeline claim set", id: "hapa://hapa.language/timeline_claim_set/8417c6b6-6eac-5af3-b561-b8e8eb727da0", version: "1.0.0", state: "Candidate text claims · not time-aligned" }
    ]),
    synthetic: Object.freeze([
      { kind: "Raw media slot", id: "hapa://hapa.language/raw_media_slot/38f69876-8f1c-517a-8cef-a6ea3f7983cd", version: "0.1.0-synthetic", state: "No media bytes · geometry only" },
      { kind: "Annotation set", id: "hapa://hapa.language/annotation_set/ef636b6e-79c4-50f5-8340-ae2168999165", version: "0.2.0-synthetic", state: "Synthetic protocol · non-evidence" },
      { kind: "Derived pose", id: "hapa://hapa.language/derived_pose/ebb0db80-4fc0-5b00-ae23-a8b02cf60b65", version: "0.3.0-synthetic", state: "Placeholder · no pose extraction" },
      { kind: "Timeline claim set", id: "hapa://hapa.language/timeline_claim_set/ef09dd54-a0dc-5e9a-9225-e93bc33cda5a", version: "0.4.0-synthetic", state: "Empty by design · no claims" }
    ])
  });
  const SYNTHETIC_SEGMENTS = Object.freeze({
    speech: Object.freeze([
      { id: "syn-speech-a", start: 250, end: 1400, value: "Synthetic speech block A" },
      { id: "syn-speech-b", start: 1650, end: 3100, value: "Synthetic speech block B" }
    ]),
    prosody: Object.freeze([{ id: "syn-prosody-a", start: 800, end: 1800, value: "Synthetic contour marker" }]),
    hands: Object.freeze([{ id: "syn-hands-a", start: 600, end: 2300, value: "Synthetic hand track A" }]),
    head: Object.freeze([{ id: "syn-head-a", start: 1000, end: 1700, value: "Synthetic head track A" }]),
    gaze: Object.freeze([{ id: "syn-gaze-a", start: 500, end: 1250, value: "Synthetic gaze track A" }]),
    face: Object.freeze([{ id: "syn-face-a", start: 900, end: 1900, value: "Synthetic face track A" }]),
    posture: Object.freeze([{ id: "syn-posture-a", start: 0, end: 3000, value: "Synthetic posture track A" }]),
    phase: Object.freeze([
      { id: "syn-phase-preparation", start: 300, end: 800, value: "Preparation" },
      { id: "syn-phase-stroke", start: 800, end: 1600, value: "Stroke" },
      { id: "syn-phase-hold", start: 1600, end: 2100, value: "Hold" },
      { id: "syn-phase-retraction", start: 2100, end: 2700, value: "Retraction" }
    ]),
    function: Object.freeze([]),
    interpretation: Object.freeze([])
  });

  function cardCode(card) {
    const value = card && (card.candidate_code || card.scope && card.scope.candidate_code);
    return /^C[0-9]{2}$/.test(String(value || "")) ? String(value) : "CARD";
  }

  function production(card) {
    const gaps = card && card.availability && card.availability.gaps || {};
    const reason = typeof gaps.licensed_audio_video === "string"
      ? gaps.licensed_audio_video.slice(0, 300)
      : "No licensed synchronized video was returned; no timing is inferred.";
    return {
      mode: "production",
      candidateCode: cardCode(card),
      title: "Production record · video unavailable",
      truthState: "candidate_media_unavailable",
      duration: null,
      playable: false,
      mediaReason: reason,
      languages: [{ code: "it", label: "Italian", modality: "spoken", role: "Candidate co-speech context" }],
      records: RECORDS.production.map((record) => ({ ...record })),
      tiers: TIERS.map((tier) => ({ ...tier, segments: [], provenance: "Unavailable · no licensed synchronized source · no assertion" })),
      captions: [],
      captionState: "Captions unavailable because no licensed media or transcript exists.",
      claimsState: "Existing scoped text claims remain candidate and are not aligned to invented time bounds.",
      boundary: "No playable source, pose, cultural timing, function, or interpretation is inferred."
    };
  }

  function synthetic() {
    return {
      mode: "synthetic",
      candidateCode: "C08",
      title: "Synthetic protocol fixture · non-evidence",
      truthState: "synthetic_protocol_non_evidence",
      duration: 4000,
      playable: false,
      mediaReason: "There are no media bytes. The bars below are arbitrary UI geometry for testing overlap and keyboard navigation.",
      languages: [
        { code: "it", label: "Italian", modality: "spoken", role: "UI geometry label only · no observed content" },
        { code: "ase", label: "American Sign Language", modality: "signed", role: "Language-record type example only · no language content or tier" }
      ],
      records: RECORDS.synthetic.map((record) => ({ ...record })),
      tiers: TIERS.map((tier) => ({
        ...tier,
        segments: (SYNTHETIC_SEGMENTS[tier.key] || []).map((segment) => ({
          ...segment,
          provenance: "Synthetic protocol · arbitrary geometry · non-evidence"
        })),
        provenance: tier.key === "function" || tier.key === "interpretation"
          ? "Empty on purpose · synthetic fixture makes no assertion"
          : "Synthetic protocol · arbitrary geometry · non-evidence"
      })),
      captions: [
        { id: "syn-caption-a", start: 250, end: 1400, text: "Synthetic protocol marker A — not speech evidence." },
        { id: "syn-caption-b", start: 1650, end: 3100, text: "Synthetic protocol marker B — arbitrary UI geometry." }
      ],
      captionState: "Synthetic captions describe protocol markers, not speech or cultural evidence.",
      claimsState: "Claim layer intentionally empty. Function and cultural interpretation lanes make no assertion.",
      boundary: "Arbitrary UI geometry only · no media, cultural timing, function, interpretation, or pedagogical evidence."
    };
  }

  function allSegments(model) {
    return (model && Array.isArray(model.tiers) ? model.tiers : []).flatMap((tier) =>
      (tier.segments || []).map((segment) => ({ ...segment, tier: tier.key, tierLabel: tier.label }))
    ).sort((left, right) => left.start - right.start || left.end - right.end || left.id.localeCompare(right.id));
  }

  function captionAt(model, time) {
    const value = Math.max(0, Number(time) || 0);
    return (model && model.captions || []).find((cue) => cue.start <= value && value < cue.end) || null;
  }

  function formatTime(milliseconds) {
    if (!Number.isFinite(Number(milliseconds))) return "time unavailable";
    const seconds = Math.max(0, Number(milliseconds)) / 1000;
    return Math.floor(seconds / 60).toString().padStart(2, "0") + ":" + (seconds % 60).toFixed(2).padStart(5, "0");
  }

  global.HapaMultimodal = Object.freeze({ TIERS, allSegments, captionAt, formatTime, production, synthetic });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  const SCOPE_FIELDS = Object.freeze([
    "languages", "regions", "communities", "age_groups", "registers",
    "interaction_contexts", "media"
  ]);
  const ACTIONS = Object.freeze([
    { key: "attest", label: "Attest", facet: "select", evidence: true },
    { key: "challenge", label: "Challenge", facet: "disputed", evidence: true, needed: true, dissent: true },
    { key: "narrow", label: "Narrow scope", facet: null, evidence: true, resolves: true },
    { key: "defer", label: "Defer", facet: null, needed: true },
    { key: "deprecate", label: "Deprecate", facet: "deprecated", evidence: true },
    { key: "retract", label: "Retract exact version", facet: null },
    { key: "accept_for_teaching", label: "Accept for teaching", facet: "accepted_for_teaching", evidence: true }
  ]);
  const ACTION_KEYS = new Set(ACTIONS.map((item) => item.key));
  const FACETS = new Set([
    "candidate", "machine_inferred", "community_attested", "expert_reviewed",
    "corpus_supported", "disputed", "deprecated", "accepted_for_teaching"
  ]);
  const IDENTIFIER = /^[A-Za-z0-9._:/-]{1,512}$/;

  function text(value, fallback) {
    const result = typeof value === "string" ? value.trim() : "";
    return result || (fallback === undefined ? "" : fallback);
  }

  function identifier(value) {
    const result = text(value);
    return IDENTIFIER.test(result) ? result : "";
  }

  function strings(value, limit) {
    const seen = new Set();
    return (Array.isArray(value) ? value : []).slice(0, limit || 64).map((item) => text(item)).filter((item) => {
      if (!item || seen.has(item)) return false;
      seen.add(item);
      return true;
    });
  }

  function scope(value) {
    const source = value && typeof value === "object" && !Array.isArray(value) ? value : {};
    const result = Object.fromEntries(SCOPE_FIELDS.map((field) => [field, strings(source[field])]));
    const time = source.time && typeof source.time === "object" && !Array.isArray(source.time) ? source.time : {};
    result.time = Object.fromEntries(Object.entries(time).slice(0, 16).filter(([key, item]) => {
      return typeof key === "string" && key.length > 0 && key.length <= 64 && (item == null || ["string", "number", "boolean"].includes(typeof item));
    }));
    return result;
  }

  function actor(value) {
    const source = value && typeof value === "object" ? value : {};
    const authority = source.declared_authority && typeof source.declared_authority === "object" ? source.declared_authority : {};
    return {
      actorId: identifier(source.actor_id),
      roles: strings(source.declared_roles),
      reviewDomain: text(authority.review_domain, "unavailable"),
      authorityStatus: authority.status === "declared_not_verified" ? authority.status : "unavailable",
      authorityScope: scope(authority.scope),
      conflicts: strings(source.conflict_disclosures)
    };
  }

  function decision(value, resolved) {
    const source = value && typeof value === "object" ? value : {};
    const action = ["challenge", "defer", "deprecate"].includes(source.action) ? source.action : "unavailable";
    const result = {
      actionId: identifier(source.action_id),
      action,
      actorId: identifier(source.actor_id),
      decisionScope: scope(source.scope),
      reason: text(source.reason, "Reason unavailable"),
      neededEvidence: strings(source.needed_evidence),
      sequence: Number.isInteger(source.sequence) && source.sequence > 0 ? source.sequence : null
    };
    if (resolved) result.resolvedByActionId = identifier(source.resolved_by_action_id);
    return result;
  }

  function dissent(value) {
    const source = value && typeof value === "object" ? value : {};
    return {
      actionId: identifier(source.action_id),
      actorId: identifier(source.actor_id),
      authorityStatus: source.authority_status === "declared_not_verified" ? source.authority_status : "unavailable",
      decisionScope: scope(source.scope),
      statement: text(source.statement, "Dissent statement unavailable"),
      competingClaimIds: strings(source.competing_claim_ids),
      neededEvidence: strings(source.needed_evidence),
      resolvedByActionId: source.resolved_by_action_id == null ? null : identifier(source.resolved_by_action_id)
    };
  }

  function facet(value) {
    const source = value && typeof value === "object" ? value : {};
    return {
      facet: FACETS.has(source.facet) ? source.facet : "unavailable",
      actorId: identifier(source.actor_id),
      authorityRole: text(source.authority_role, "unavailable"),
      authorityStatus: source.authority_status === "declared_not_verified" ? source.authority_status : null,
      eventId: identifier(source.event_id),
      evidenceIds: strings(source.evidence_ids),
      facetScope: scope(source.scope)
    };
  }

  function action(value) {
    const source = value && typeof value === "object" ? value : {};
    const actionName = ACTION_KEYS.has(source.action) ? source.action : "unavailable";
    const dissentSource = source.dissent && typeof source.dissent === "object" ? source.dissent : {};
    return {
      actionId: identifier(source.action_id),
      sequence: Number.isInteger(source.sequence) && source.sequence > 0 ? source.sequence : null,
      occurredAt: text(source.occurred_at, "Time unavailable"),
      action: actionName,
      actor: actor(source.actor),
      actionScope: scope(source.scope),
      facet: source.facet == null ? null : text(source.facet, "unavailable"),
      reason: text(source.reason, "Reason unavailable"),
      evidenceIds: strings(source.evidence_ids),
      neededEvidence: strings(source.needed_evidence),
      dissent: {
        statement: dissentSource.statement == null ? null : text(dissentSource.statement),
        competingClaimIds: strings(dissentSource.competing_claim_ids)
      },
      resolvesActionIds: strings(source.resolves_action_ids),
      previousActionId: source.previous_action_id == null ? null : identifier(source.previous_action_id)
    };
  }

  function caseModel(value) {
    const payload = value && typeof value === "object" ? value : {};
    const record = payload.review_case && typeof payload.review_case === "object" ? payload.review_case : {};
    const target = record.target && typeof record.target === "object" ? record.target : {};
    const projection = payload.projection && typeof payload.projection === "object" ? payload.projection : {};
    const resume = payload.resume && typeof payload.resume === "object" ? payload.resume : {};
    const id = identifier(record.review_case_id);
    if (!id) return null;
    return {
      id,
      target: {
        kind: ["claim", "contribution"].includes(target.kind) ? target.kind : "unavailable",
        id: identifier(target.target_id),
        version: identifier(target.target_version),
        cardId: identifier(target.card_id),
        originActorId: identifier(target.origin_actor_id),
        snapshotDigest: /^[0-9a-f]{64}$/.test(text(target.snapshot_digest)) ? target.snapshot_digest : "",
        commitStatus: text(target.commit_status, "unavailable"),
        baseStatus: text(target.base_status, "unavailable"),
        baseScope: scope(target.base_scope),
        baseFacets: (Array.isArray(target.base_validation_facets) ? target.base_validation_facets : []).map(facet),
        competingClaimIds: strings(target.competing_claim_ids)
      },
      openedBy: identifier(record.opened_by),
      openedAt: text(record.opened_at, "Time unavailable"),
      custody: {
        privacyClass: record.privacy_class === "local_private" ? record.privacy_class : "unavailable",
        exportClass: record.export_class === "never" ? record.export_class : "unavailable"
      },
      actions: (Array.isArray(record.actions) ? record.actions : []).map(action),
      projection: {
        status: text(projection.status, "unavailable"),
        terminal: projection.terminal === true,
        teachingAccepted: projection.teaching_accepted === true,
        servingExcluded: projection.serving_excluded === true,
        effectiveScope: scope(projection.effective_scope),
        facets: (Array.isArray(projection.validation_facets) ? projection.validation_facets : []).map(facet),
        dissent: (Array.isArray(projection.dissent) ? projection.dissent : []).map(dissent),
        unresolved: (Array.isArray(projection.unresolved_decisions) ? projection.unresolved_decisions : []).map((item) => decision(item, false)),
        resolved: (Array.isArray(projection.resolved_decisions) ? projection.resolved_decisions : []).map((item) => decision(item, true)),
        teachingScopes: (Array.isArray(projection.teaching_acceptance_scopes) ? projection.teaching_acceptance_scopes : []).map((item) => ({
          actionId: identifier(item && item.action_id),
          acceptanceScope: scope(item && item.scope),
          active: Boolean(item && item.active),
          suspendedByActionIds: strings(item && item.suspended_by_action_ids)
        })),
        authorityStatus: projection.authority_status === "declared_not_verified" ? projection.authority_status : "unavailable",
        privacyClass: projection.privacy_class === "local_private" ? projection.privacy_class : "unavailable",
        exportClass: projection.export_class === "never" ? projection.export_class : "unavailable"
      },
      resume: {
        expectedVersion: Number.isInteger(resume.expected_version) && resume.expected_version > 0 ? resume.expected_version : null,
        previousActionId: resume.previous_action_id == null ? null : identifier(resume.previous_action_id),
        terminal: resume.terminal === true
      }
    };
  }

  function evidenceModel(value) {
    const source = value && typeof value === "object" ? value : {};
    return {
      sourceId: identifier(source.source_id),
      licenseMarker: identifier(source.license_marker),
      rightsRecorded: source.rights_recorded === true,
      reviewDomains: strings(source.review_domains)
    };
  }

  function listing(value) {
    const payload = value && typeof value === "object" ? value : {};
    const registry = payload.evidence_registry && typeof payload.evidence_registry === "object" ? payload.evidence_registry : {};
    return {
      cases: (Array.isArray(payload.review_cases) ? payload.review_cases : []).map(caseModel).filter(Boolean),
      evidenceAuthority: registry.authority === "local_registered_references_not_truth_verification" ? registry.authority : "unavailable",
      evidence: (Array.isArray(registry.sources) ? registry.sources : []).map(evidenceModel).filter((item) => item.sourceId)
    };
  }

  function viewModel(value) {
    const payload = value && typeof value === "object" ? value : {};
    const view = payload.curated_view && typeof payload.curated_view === "object" ? payload.curated_view : {};
    if (!identifier(view.view_id)) return null;
    return {
      viewId: identifier(view.view_id),
      cardId: identifier(view.card_id),
      labels: (Array.isArray(view.labels) ? view.labels : []).map((item) => ({ language: text(item && item.language), text: text(item && item.text) })).filter((item) => item.text),
      generatedAt: text(view.generated_at, "Time unavailable"),
      authority: view.view_authority === "local_curated_projection_not_consensus" ? view.view_authority : "unavailable",
      privacyClass: view.privacy_class === "local_private" ? view.privacy_class : "unavailable",
      exportClass: view.export_class === "never" ? view.export_class : "unavailable",
      viewScope: scope(view.scope),
      curator: actor(view.curator),
      includedClaimIds: strings(view.included_claim_ids, 4096),
      dissentClaimIds: strings(view.dissent_claim_ids, 4096),
      excludedClaims: (Array.isArray(view.excluded_claims) ? view.excluded_claims : []).map((item) => ({
        claimId: identifier(item && item.claim_id),
        reason: text(item && item.reason, "unavailable"),
        reviewCaseId: item && item.review_case_id == null ? null : identifier(item && item.review_case_id),
        actionIds: strings(item && item.action_ids, 4096)
      })),
      entries: (Array.isArray(view.claim_entries) ? view.claim_entries : []).map((item) => ({
        claimId: identifier(item && item.claim_id),
        targetVersion: identifier(item && item.target_version),
        selection: ["included", "dissent", "excluded"].includes(item && item.selection) ? item.selection : "unavailable",
        digest: /^[0-9a-f]{64}$/.test(text(item && item.base_claim_digest)) ? item.base_claim_digest : "",
        entryScope: scope(item && item.effective_scope),
        status: text(item && item.status, "unavailable"),
        teachingAccepted: Boolean(item && item.teaching_accepted),
        facets: (Array.isArray(item && item.validation_facets) ? item.validation_facets : []).map(facet),
        dissent: (Array.isArray(item && item.dissent) ? item.dissent : []).map(dissent),
        unresolved: (Array.isArray(item && item.unresolved_decisions) ? item.unresolved_decisions : []).map((row) => decision(row, false)),
        resolved: (Array.isArray(item && item.resolved_decisions) ? item.resolved_decisions : []).map((row) => decision(row, true)),
        teachingScopes: (Array.isArray(item && item.teaching_acceptance_scopes) ? item.teaching_acceptance_scopes : []).map((row) => ({
          actionId: identifier(row && row.action_id),
          active: Boolean(row && row.active),
          suspendedByActionIds: strings(row && row.suspended_by_action_ids),
          acceptanceScope: scope(row && row.scope)
        })),
        reviewCaseId: item && item.review_case_id == null ? null : identifier(item && item.review_case_id),
        actionIds: strings(item && item.action_ids, 4096),
        authorityStatus: item && item.authority_status === "declared_not_verified" ? item.authority_status : "unavailable"
      }))
    };
  }

  function canonical(value) {
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
    if (value && typeof value === "object") return "{" + Object.keys(value).sort().map((key) => JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
    return JSON.stringify(value);
  }

  async function key(prefix, value) {
    const digest = await global.crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical(value)));
    const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
    return prefix + ":" + hex;
  }

  function routeAvailable(routes, method, path) {
    return (Array.isArray(routes) ? routes : []).some((route) => route && route.method === method && route.path === path && String(route.status || "").startsWith("available"));
  }

  function mutationReady(authority, endpoint, readPath) {
    const value = authority && typeof authority === "object" ? authority : {};
    const paths = value.capabilityPaths instanceof Set ? value.capabilityPaths : new Set(value.capabilityPaths || []);
    return Boolean(value.authorized && value.csrf && paths.has(endpoint) && (!readPath || routeAvailable(value.routes, "GET", readPath)));
  }

  function scopeSubset(childValue, parentValue) {
    const child = scope(childValue);
    const parent = scope(parentValue);
    for (const field of SCOPE_FIELDS) {
      if (parent[field].length && (!child[field].length || child[field].some((item) => !parent[field].includes(item)))) return false;
    }
    if (Object.keys(parent.time).length && canonical(child.time) !== canonical(parent.time)) return false;
    return true;
  }

  function scopeStrictSubset(child, parent) {
    return scopeSubset(child, parent) && canonical(scope(child)) !== canonical(scope(parent));
  }

  function actionEvidenceLaneIssue(value) {
    const actionValue = value && typeof value === "object" ? value : {};
    const authority = actionValue.actor && typeof actionValue.actor === "object"
      && actionValue.actor.declared_authority && typeof actionValue.actor.declared_authority === "object"
      ? actionValue.actor.declared_authority
      : {};
    if (["attest", "accept_for_teaching"].includes(actionValue.action) && authority.review_domain !== "linguistic_cultural") {
      return "This decision requires the linguistic/cultural Evidence lane; pedagogical or rights evidence cannot substitute for linguistic or cultural review.";
    }
    return null;
  }

  global.HapaGovernance = Object.freeze({
    ACTIONS, SCOPE_FIELDS, action, actionEvidenceLaneIssue, actor, canonical, caseModel, key, listing,
    mutationReady, routeAvailable, scope, scopeStrictSubset, scopeSubset, viewModel
  });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  const ACTIONS = Object.freeze([
    { key: "fork", label: "Fork", epistemic: true },
    { key: "cite", label: "Cite", epistemic: true },
    { key: "compatible_merge", label: "Compatible presentation merge", epistemic: false },
    { key: "supersede", label: "Scoped supersession", epistemic: true },
    { key: "retract", label: "Retract exact artifact", epistemic: true }
  ]);
  const ACTION_KEYS = new Set(ACTIONS.map((item) => item.key));
  const CUSTODY_STATES = new Set(["local_private", "local_unacknowledged", "acknowledged"]);
  const SCOPE_FIELDS = Object.freeze([
    "languages", "regions", "communities", "age_groups", "registers",
    "interaction_contexts", "media"
  ]);
  const OPAQUE = /^[A-Za-z0-9][A-Za-z0-9:._/-]*$/;
  const KIND = /^[a-z][a-z0-9_]{1,63}$/;
  const SEMVER = /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/;
  const HEX = /^[0-9a-f]{64}$/;
  const REASON = /^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$/;
  const CANONICAL_UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/;
  const PRESENTATION_CHOICES = Object.freeze({
    card_form: new Set(["chip", "mini", "standard", "detail", "hero"]),
    density: new Set(["compact", "comfortable", "expanded"]),
    media_visibility: new Set(["auto", "visible", "hidden"])
  });

  function object(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  function text(value, fallback, limit) {
    const result = typeof value === "string" ? value.trim() : "";
    const bounded = result && Array.from(result).length <= (limit || 1024) ? result : "";
    return bounded || (fallback === undefined ? "" : fallback);
  }

  function publicLabel(value, limit) {
    if (typeof value !== "string" || !value || !value.trim() || Array.from(value).length > (limit || 256)) return "";
    for (const scalar of Array.from(value)) {
      const point = scalar.codePointAt(0);
      if (point <= 0x1f || (point >= 0x7f && point <= 0x9f) || (point >= 0xd800 && point <= 0xdfff)) return "";
    }
    return value;
  }

  function publicLabels(value, limit) {
    const seen = new Set();
    return (Array.isArray(value) ? value : []).slice(0, limit || 64).map((item) => publicLabel(item, 256)).filter((item) => {
      if (!item || seen.has(item)) return false;
      seen.add(item);
      return true;
    });
  }

  function opaque(value, limit) {
    const result = text(value, "", limit || 1024);
    return OPAQUE.test(result) ? result : "";
  }

  function digest(value) {
    const result = text(value, "", 64);
    return HEX.test(result) ? result : "";
  }

  function version(value) {
    const result = text(value, "", 128);
    return SEMVER.test(result) ? result : "";
  }

  function strings(value, limit) {
    const seen = new Set();
    return (Array.isArray(value) ? value : []).slice(0, limit || 64).map((item) => text(item, "", 256)).filter((item) => {
      if (!item || seen.has(item)) return false;
      seen.add(item);
      return true;
    });
  }

  function scope(value) {
    if (value == null) return null;
    const source = object(value);
    const result = Object.fromEntries(SCOPE_FIELDS.map((field) => [field, publicLabels(source[field])]));
    const time = object(source.time);
    result.time = {
      start: time.start == null ? null : text(time.start, "", 32),
      end: time.end == null ? null : text(time.end, "", 32)
    };
    return result;
  }

  function artifactRef(value) {
    const source = object(value);
    const kind = text(source.artifact_kind || source.kind, "", 64);
    const id = opaque(source.artifact_id || source.id, 1024);
    const refVersion = source.version == null ? null : version(source.version);
    const refDigest = digest(source.digest);
    if (!KIND.test(kind) || !id || (!refVersion && source.version != null) || !refDigest) return null;
    return { kind, id, version: refVersion, digest: refDigest };
  }

  function refs(value, limit) {
    return (Array.isArray(value) ? value : []).slice(0, limit || 128).map(artifactRef).filter(Boolean);
  }

  function mergePolicy(value) {
    const source = object(value);
    return {
      knowledge: source.knowledge === "set_union_no_last_write_wins" ? source.knowledge : "unavailable",
      presentation: source.presentation === "multi_value_register_allowlist" ? source.presentation : "unavailable",
      epistemicResolution: source.epistemic_resolution === "explicit_actions_only" ? source.epistemic_resolution : "unavailable"
    };
  }

  function custodySummary(value) {
    const source = object(value);
    return {
      localPrivate: Math.max(0, Number.isInteger(source.local_private) ? source.local_private : 0),
      localUnacknowledged: Math.max(0, Number.isInteger(source.local_unacknowledged) ? source.local_unacknowledged : 0),
      acknowledged: Math.max(0, Number.isInteger(source.acknowledged) ? source.acknowledged : 0),
      peerObserved: Math.max(0, Number.isInteger(source.peer_observed) ? source.peer_observed : 0)
    };
  }

  function conflict(value) {
    const source = object(value);
    const id = opaque(source.conflict_id, 512);
    if (!id) return null;
    return {
      id,
      artifactRefs: refs(source.artifact_refs),
      activeHeads: refs(source.active_heads),
      reasons: strings(source.reasons),
      settled: source.settled === true
    };
  }

  function relation(value) {
    const source = object(value);
    const action = ["fork", "cite", "merge", "supersede", "retract", "withdraw", "compensate"].includes(source.action) ? source.action : "unavailable";
    return {
      actionId: opaque(source.action_id, 512),
      action,
      strategy: ["explicit_synthesis", "presentation_mvr"].includes(source.strategy) ? source.strategy : null,
      inputs: refs(source.inputs),
      result: source.result == null ? null : artifactRef(source.result),
      relationScope: scope(source.scope),
      effective: source.effective === true,
      compensatedBy: strings(source.compensated_by)
    };
  }

  function presentationRegister(value) {
    const source = object(value);
    return {
      cardId: opaque(source.card_id, 1024),
      cardVersion: version(source.card_version),
      field: ["presentation.card_form", "presentation.density", "presentation.collapsed_sections", "presentation.media_visibility"].includes(source.field) ? source.field : "unavailable",
      strategy: source.strategy === "multi_value_register" ? source.strategy : "unavailable",
      epistemicResolution: source.epistemic_resolution === "none" ? "none" : "unavailable",
      values: (Array.isArray(source.values) ? source.values : []).slice(0, 64).map((item) => {
        const row = object(item);
        const raw = Array.isArray(row.value) ? strings(row.value) : opaque(row.value, 128);
        return { value: raw, actionId: opaque(row.action_id, 512), originKey: opaque(row.origin_key, 256) };
      })
    };
  }

  function pendingRef(value) {
    const source = object(value);
    const ref = artifactRef(source.ref);
    return ref ? { ref, roles: strings(source.roles) } : null;
  }

  function normalizedAction(value) {
    const source = object(value);
    const actionName = ["fork", "cite", "merge", "supersede", "retract", "withdraw", "compensate"].includes(source.action) ? source.action : "unavailable";
    const actor = object(source.actor_ref);
    const publication = object(source.publication);
    const inverse = source.inverse == null ? null : object(source.inverse);
    return {
      actionId: opaque(source.action_id, 512),
      action: actionName,
      strategy: ["explicit_synthesis", "presentation_mvr"].includes(source.strategy) ? source.strategy : null,
      occurredAt: text(source.occurred_at, "Time unavailable", 40),
      actorId: opaque(actor.actor_id, 512),
      keyId: opaque(actor.key_id, 256),
      cardId: opaque(source.card_id, 1024),
      cardVersion: version(source.card_version),
      inputs: refs(source.inputs),
      result: source.result == null ? null : artifactRef(source.result),
      expectedHeads: refs(source.expected_heads),
      actionScope: scope(source.scope),
      evidenceRefs: refs(source.evidence_refs),
      governanceRef: source.governance_ref == null ? null : artifactRef(source.governance_ref),
      presentation: source.presentation == null ? null : presentation(source.presentation),
      publication: {
        privacyClass: ["public_knowledge", "public_contribution"].includes(publication.privacy_class) ? publication.privacy_class : "unavailable",
        exportClass: publication.export_class === "public_feed" ? publication.export_class : "unavailable",
        payloadPolicy: publication.payload_policy === "receipt_only" ? publication.payload_policy : "unavailable",
        acknowledgementState: publication.acknowledgement_state === "pending" ? "pending" : "unavailable"
      },
      requestDigest: digest(source.request_digest),
      inverse: inverse ? {
        action: inverse.action === "compensate" ? "compensate" : "unavailable",
        compensatesActionId: opaque(inverse.compensates_action_id, 512),
        available: inverse.available === true
      } : null
    };
  }

  function receipt(value) {
    const source = object(value);
    const tombstone = source.tombstone == null ? null : object(source.tombstone);
    return {
      receiptId: opaque(source.receipt_id, 512),
      originKey: opaque(source.origin_key, 256),
      digest: digest(source.receipt_digest),
      tombstone: tombstone ? {
        state: ["retracted", "withdrawn"].includes(tombstone.state) ? tombstone.state : "unavailable",
        target: artifactRef(tombstone.target),
        protectedPayloadRetained: tombstone.protected_payload_retained === true
      } : null
    };
  }

  function publication(value) {
    const source = object(value);
    const acknowledgement = source.receipt == null ? null : object(source.receipt);
    return {
      state: ["not_queued", "local_unacknowledged", "acknowledged"].includes(source.state) ? source.state : "unavailable",
      acknowledged: source.acknowledged === true,
      eventId: source.event_id == null ? null : opaque(source.event_id, 512),
      intentId: source.intent_id == null ? null : opaque(source.intent_id, 512),
      receipt: acknowledgement ? {
        feedKey: opaque(acknowledgement.feed_key, 256),
        blockIndex: Number.isInteger(acknowledgement.block_index) ? acknowledgement.block_index : null,
        feedLength: Number.isInteger(acknowledgement.feed_length) ? acknowledgement.feed_length : null,
        eventId: opaque(acknowledgement.event_id, 512),
        digest: digest(acknowledgement.digest)
      } : null
    };
  }

  function record(value) {
    const source = object(value);
    const actionSource = source.action && typeof source.action === "object" ? source.action : source;
    const action = normalizedAction(actionSource);
    if (!action.actionId) return null;
    const custody = CUSTODY_STATES.has(source.custody_state) ? source.custody_state : "unavailable";
    return {
      actionId: opaque(source.action_id, 512) || action.actionId,
      version: Number.isInteger(source.version) && source.version > 0 ? source.version : null,
      custody,
      action,
      receipt: receipt(source.receipt),
      publicEventId: source.public_event_id == null ? null : opaque(source.public_event_id, 512),
      publication: publication(source.publication)
    };
  }

  function listing(value) {
    const source = object(value);
    return {
      status: ["empty", "ready", "conflicted", "partial"].includes(source.status) ? source.status : "partial",
      projectionDigest: digest(source.projection_digest),
      mergePolicy: mergePolicy(source.merge_policy),
      custody: custodySummary(source.custody_summary),
      conflictCount: Math.max(0, Number.isInteger(source.conflict_count) ? source.conflict_count : 0),
      conflicts: (Array.isArray(source.conflicts) ? source.conflicts : []).map(conflict).filter(Boolean),
      availableArtifactRefs: refs(source.available_artifact_refs, 512),
      pendingRefCount: Math.max(0, Number.isInteger(source.pending_ref_count) ? source.pending_ref_count : 0),
      quarantineCount: Math.max(0, Number.isInteger(source.quarantine_count) ? source.quarantine_count : 0)
    };
  }

  function detail(value) {
    const source = object(value);
    const artifactId = opaque(source.artifact_id, 1024);
    if (!artifactId) return null;
    return {
      artifactId,
      projectionDigest: digest(source.projection_digest),
      conflicts: (Array.isArray(source.conflicts) ? source.conflicts : []).map(conflict).filter(Boolean),
      artifacts: (Array.isArray(source.artifacts) ? source.artifacts : []).slice(0, 256).map((item) => {
        const row = object(item);
        const ref = artifactRef(row.ref);
        return ref ? { ref, lifecycle: ["active", "retracted", "withdrawn"].includes(row.lifecycle) ? row.lifecycle : "unavailable", terminalActionIds: strings(row.terminal_action_ids) } : null;
      }).filter(Boolean),
      relations: (Array.isArray(source.relations) ? source.relations : []).map(relation),
      actions: (Array.isArray(source.actions) ? source.actions : []).map(record).filter(Boolean),
      presentationRegisters: (Array.isArray(source.presentation_registers) ? source.presentation_registers : []).map(presentationRegister),
      pendingRefs: (Array.isArray(source.pending_refs) ? source.pending_refs : []).map(pendingRef).filter(Boolean),
      custody: custodySummary(source.custody_summary)
    };
  }

  function actionList(value) {
    const source = object(value);
    return {
      projectionDigest: digest(source.projection_digest),
      records: (Array.isArray(source.actions) ? source.actions : []).map(record).filter(Boolean),
      custody: custodySummary(source.custody_summary)
    };
  }

  function trustRegistry(value) {
    const source = object(value);
    const policy = object(source.policy);
    return {
      policy: {
        basis: policy.basis === "exact_signing_key_only" ? policy.basis : "unavailable",
        unknown: policy.unknown === "quarantine" ? policy.unknown : "unavailable",
        aliases: policy.aliases === "never_authoritative" ? policy.aliases : "unavailable"
      },
      states: (Array.isArray(source.states) ? source.states : []).slice(0, 1024).map((item) => {
        const row = object(item);
        return {
          keyId: opaque(row.key_id, 256),
          state: ["trusted", "blocked"].includes(row.state) ? row.state : "unavailable",
          reasonCode: REASON.test(text(row.reason_code, "", 128)) ? row.reason_code : "unavailable",
          version: Number.isInteger(row.version) && row.version >= 1 ? row.version : null,
          updatedAt: text(row.updated_at, "Time unavailable", 40)
        };
      }).filter((item) => item.keyId),
      digest: digest(source.digest)
    };
  }

  function parseReference(value) {
    const parts = String(value || "").split("|").map((item) => item.trim());
    if (parts.length !== 4) return null;
    return artifactRef({ artifact_kind: parts[0], artifact_id: parts[1], version: parts[2] === "null" ? null : parts[2], digest: parts[3] });
  }

  function parseReferences(value, limit) {
    const lines = String(value || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    if (lines.length > (limit || 64)) return null;
    const result = lines.map(parseReference);
    return result.every(Boolean) ? result : null;
  }

  function wireRef(value) {
    return value ? { artifact_kind: value.kind, artifact_id: value.id, version: value.version, digest: value.digest } : null;
  }

  function wireScope(value) {
    if (value == null) return null;
    const source = object(value);
    const expected = new Set(SCOPE_FIELDS.concat(["time"]));
    if (Object.keys(source).length !== expected.size || Object.keys(source).some((field) => !expected.has(field))) return null;
    const result = {};
    for (const field of SCOPE_FIELDS) {
      if (!Array.isArray(source[field]) || source[field].length > 64) return null;
      const labels = source[field].map((item) => publicLabel(item, 256));
      if (labels.some((item) => !item) || new Set(labels).size !== labels.length) return null;
      result[field] = labels;
    }
    const time = object(source.time);
    if (Object.keys(time).length !== 2 || !("start" in time) || !("end" in time)) return null;
    for (const field of ["start", "end"]) {
      if (time[field] != null && (typeof time[field] !== "string" || !CANONICAL_UTC.test(time[field]) || Number.isNaN(Date.parse(time[field])))) return null;
    }
    if (time.start && time.end && Date.parse(time.start) > Date.parse(time.end)) return null;
    result.time = { start: time.start == null ? null : time.start, end: time.end == null ? null : time.end };
    return result;
  }

  function presentation(value) {
    const source = object(value);
    const keys = Object.keys(source);
    if (!keys.length || keys.some((key) => !["card_form", "density", "collapsed_sections", "media_visibility"].includes(key))) return null;
    const result = {};
    for (const key of keys.sort()) {
      if (key === "collapsed_sections") {
        if (!Array.isArray(source[key]) || !source[key].length || source[key].length > 64) return null;
        const sections = source[key].map((item) => opaque(item, 128));
        if (sections.some((item) => !item) || new Set(sections).size !== sections.length) return null;
        result[key] = sections;
      } else {
        const item = text(source[key], "", 32);
        if (!PRESENTATION_CHOICES[key].has(item)) return null;
        result[key] = item;
      }
    }
    return result;
  }

  function actionCommand(value) {
    const source = object(value);
    const action = text(source.action, "", 64);
    const inputs = Array.isArray(source.inputs) ? source.inputs.map(artifactRef) : [];
    const result = source.result == null ? null : artifactRef(source.result);
    const evidence = Array.isArray(source.evidence_refs) ? source.evidence_refs.map(artifactRef) : [];
    const governance = source.governance_ref == null ? null : artifactRef(source.governance_ref);
    const commandScope = source.scope == null ? null : wireScope(source.scope);
    const commandPresentation = source.presentation == null ? null : presentation(source.presentation);
    if (!ACTION_KEYS.has(action) || !inputs.length || inputs.some((item) => !item) || evidence.some((item) => !item) || (source.result != null && !result) || (source.governance_ref != null && !governance)) return null;
    if ((source.scope != null && !commandScope) || (source.presentation != null && !commandPresentation)) return null;
    if (action === "fork" && (inputs.length !== 1 || !result)) return null;
    if (action === "cite" && result) return null;
    if (action === "compatible_merge" && (inputs.length < 2 || result || !source.presentation)) return null;
    if (action === "supersede" && (!result || !source.scope)) return null;
    if (action === "retract" && (inputs.length !== 1 || result)) return null;
    if (action !== "compatible_merge" && source.presentation != null) return null;
    const actorId = opaque(source.actor_id, 512);
    const cardId = opaque(source.card_id, 1024);
    const cardVersion = version(source.card_version);
    const projectionDigest = digest(source.expected_projection_digest);
    if (!actorId || !cardId || !cardVersion || !projectionDigest) return null;
    return {
      schema_version: "hapa.language.lineage-action-command.v1",
      action,
      actor_id: actorId,
      card_id: cardId,
      card_version: cardVersion,
      inputs: inputs.map(wireRef),
      result: wireRef(result),
      scope: commandScope,
      evidence_refs: evidence.map(wireRef),
      governance_ref: wireRef(governance),
      presentation: action === "compatible_merge" ? commandPresentation : null,
      expected_projection_digest: projectionDigest
    };
  }

  function publicationCommand(value) {
    const source = object(value);
    const actionId = opaque(source.action_id, 512);
    const expectedVersion = Number(source.expected_version);
    const mode = ["queue", "push"].includes(source.mode) ? source.mode : "";
    if (!actionId || !Number.isInteger(expectedVersion) || expectedVersion < 1 || !mode) return null;
    return { action_id: actionId, expected_version: expectedVersion, mode, audience: "public", license: "CC-BY-4.0", identity_mode: "signed_origin" };
  }

  function trustCommand(value) {
    const source = object(value);
    const keyId = opaque(source.key_id, 256);
    const state = ["trusted", "blocked"].includes(source.state) ? source.state : "";
    const reasonCode = text(source.reason_code, "", 128);
    const expectedVersion = Number(source.expected_version);
    if (!keyId || !state || !REASON.test(reasonCode) || !Number.isInteger(expectedVersion) || expectedVersion < 0) return null;
    return { key_id: keyId, state, reason_code: reasonCode, expected_version: expectedVersion };
  }

  function canonical(value) {
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
    if (value && typeof value === "object") return "{" + Object.keys(value).sort().map((key) => JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
    return JSON.stringify(value);
  }

  async function key(prefix, value) {
    const bytes = new TextEncoder().encode(canonical(value));
    const hash = await global.crypto.subtle.digest("SHA-256", bytes);
    const hex = Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
    return prefix + ":" + hex;
  }

  function routeAvailable(routes, method, path) {
    return (Array.isArray(routes) ? routes : []).some((route) => {
      if (!route || route.method !== method || !String(route.status || "").startsWith("available")) return false;
      if (route.path === path) return true;
      return method === "GET" && path.startsWith("/v1/lineage/conflicts/") && route.path === "/v1/lineage/conflicts/{artifact_id}";
    });
  }

  function mutationReady(authority, endpoint, readPath) {
    const source = object(authority);
    const paths = source.capabilityPaths instanceof Set ? source.capabilityPaths : new Set(source.capabilityPaths || []);
    return Boolean(source.authorized && source.csrf && paths.has(endpoint) && (!readPath || routeAvailable(source.routes, "GET", readPath)));
  }

  function custodyLabel(value) {
    if (value === "local_private") return "Local private · no publication intent";
    if (value === "local_unacknowledged") return "Local unacknowledged · queued or pushed without verified receipt";
    if (value === "acknowledged") return "Acknowledged · exact immutable feed receipt verified";
    return "Custody unavailable · no publication state inferred";
  }

  global.HapaConflict = Object.freeze({
    ACTIONS, SCOPE_FIELDS, actionCommand, actionList, artifactRef, canonical, conflict,
    custodyLabel, detail, key, listing, mutationReady, parseReference, parseReferences,
    publicationCommand, record, routeAvailable, scope, trustCommand, trustRegistry
  });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  function parameters(value) {
    const text = typeof value === "string" ? value.replace(/^[?#]/, "") : "";
    return new URLSearchParams(text);
  }

  function hasBootstrapKey(value) {
    return Array.from(parameters(value).keys()).some((key) => key.toLocaleLowerCase() === "bootstrap");
  }

  function scrubPlan(locationLike) {
    const source = locationLike && typeof locationLike === "object" ? locationLike : {};
    const pathname = typeof source.pathname === "string" && source.pathname.startsWith("/") ? source.pathname : "/";
    const search = typeof source.search === "string" ? source.search : "";
    const hash = typeof source.hash === "string" ? source.hash : "";
    const query = parameters(search);
    const unsafeQueryKeys = Array.from(query.keys()).filter((key) => key.toLocaleLowerCase() === "bootstrap");
    unsafeQueryKeys.forEach((key) => query.delete(key));
    const unsafeFragment = hasBootstrapKey(hash);
    const safeSearch = unsafeQueryKeys.length ? (query.toString() ? "?" + query.toString() : "") : search;
    return Object.freeze({
      unsafe: Boolean(unsafeQueryKeys.length || unsafeFragment),
      url: pathname + safeSearch + (unsafeFragment ? "" : hash),
      queryRejected: Boolean(unsafeQueryKeys.length),
      fragmentRejected: unsafeFragment
    });
  }

  function scrubLocation(locationLike, history) {
    const plan = scrubPlan(locationLike);
    if (plan.unsafe) history.replaceState(null, "", plan.url);
    return plan;
  }

  global.HapaSession = Object.freeze({ hasBootstrapKey, scrubLocation, scrubPlan });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  const SCHEMA = "hapa.language.documentation-manifest.v1";
  const KINDS = new Set(["document", "evidence"]);
  const STATUSES = new Set(["current", "historical_evidence"]);
  const SAFE_PATH = /^\/docs\/[A-Za-z0-9._/-]+\.md$/;
  const DIGEST = /^[0-9a-f]{64}$/;

  function text(value, limit) {
    return typeof value === "string" && value.trim() ? value.trim().slice(0, limit) : "";
  }

  function safePath(value) {
    return SAFE_PATH.test(value) && !value.split("/").some((part, index) => index > 1 && (!part || part === "." || part === ".."));
  }

  function normalize(payload) {
    if (!payload || payload.schema_version !== SCHEMA || !Array.isArray(payload.entries)) return [];
    const seen = new Set();
    return payload.entries.flatMap((entry) => {
      if (!entry || !KINDS.has(entry.kind) || !STATUSES.has(entry.status)) return [];
      const requestPath = text(entry.request_path, 240);
      const digest = text(entry.sha256, 64);
      const id = text(entry.id, 180);
      if (!id || seen.has(id) || !safePath(requestPath) || !DIGEST.test(digest)) return [];
      const record = {
        id,
        title: text(entry.title, 180),
        kind: entry.kind,
        category: text(entry.category, 40),
        status: entry.status,
        sourcePath: text(entry.source_path, 240),
        requestPath,
        digest,
        reviewedOn: text(entry.reviewed_on, 10),
        evidenceClass: text(entry.evidence_class, 80),
        summary: text(entry.summary, 280)
      };
      if (!record.title || !record.category || !record.sourcePath || !record.reviewedOn || !record.evidenceClass || !record.summary) return [];
      seen.add(id);
      return [record];
    }).sort((left, right) => left.title.localeCompare(right.title));
  }

  function filter(entries, query, category) {
    const needle = String(query || "").trim().toLocaleLowerCase();
    return entries.filter((entry) => {
      if (category && category !== "all" && entry.category !== category) return false;
      return !needle || [entry.title, entry.category, entry.status, entry.sourcePath, entry.summary, entry.evidenceClass].join(" ").toLocaleLowerCase().includes(needle);
    });
  }

  global.HapaDocs = Object.freeze({ normalize, filter });
})(typeof window === "undefined" ? globalThis : window);

;(function (global) {
  "use strict";

  const LANGUAGES = Object.freeze([
    { code: "en", label: "English" },
    { code: "it", label: "Italiano" },
    { code: "ja", label: "日本語" },
    { code: "zh", label: "中文" },
    { code: "vi", label: "Tiếng Việt" },
    { code: "ko", label: "한국어" }
  ]);
  const LANGUAGE_CODES = new Set(LANGUAGES.map((item) => item.code));
  const SNAPSHOT_STATES = new Set([
    "current", "verified", "local", "historical", "current-debt", "partial",
    "stale", "quarantined", "missing", "unavailable"
  ]);
  const TRIAGE_ACTIONS = new Set([
    "needs_evidence", "shortlist", "defer", "reject", "route_data_repair", "supersede"
  ]);
  const PORTABLE_ID = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,511}$/;

  function object(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  function text(value, fallback, limit) {
    return typeof value === "string" && value.trim()
      ? value.trim().slice(0, limit || 512)
      : (fallback == null ? null : fallback);
  }

  function optionalInteger(value) {
    return Number.isInteger(value) && value >= 0 ? value : null;
  }

  function optionalBoolean(value) {
    return typeof value === "boolean" ? value : null;
  }

  function portableIds(value) {
    if (!Array.isArray(value)) return [];
    return [...new Set(value.filter((item) => typeof item === "string" && PORTABLE_ID.test(item)).map((item) => item.slice(0, 512)))].sort();
  }

  function snapshotState(source) {
    const explicit = text(source.snapshot_state || source.snapshotState, "unavailable", 64).replace(/_/g, "-");
    if (SNAPSHOT_STATES.has(explicit)) return explicit;
    if (source.quarantined === true) return "quarantined";
    if (source.partial === true) return "partial";
    if (source.stale === true) return "stale";
    if (source.current_debt === true) return "current-debt";
    if (source.current === true) return "current";
    if (source.verified === true) return "verified";
    if (source.local === true) return "local";
    return "unavailable";
  }

  function normalizeLanguage(value, fallback) {
    const source = object(value);
    const state = snapshotState(source);
    return {
      code: fallback.code,
      label: text(source.label, fallback.label, 80),
      snapshotState: state,
      snapshotId: text(source.snapshot_id, null, 512),
      revision: text(source.revision, null, 160),
      license: text(source.license, null, 160),
      local: source.local === true,
      verified: source.verified === true,
      current: source.current === true,
      historical: source.historical === true || state === "historical",
      stale: source.stale === true || state === "stale",
      eligibleRows: optionalInteger(source.eligible_rows),
      quarantinedRows: optionalInteger(source.quarantined_rows)
    };
  }

  function normalizeJob(value) {
    const source = object(value);
    const id = text(source.job_id || source.id, null, 256);
    const name = text(source.label || source.name || source.kind, null, 160);
    if (!id && !name) return null;
    return {
      id: id || name,
      name: name || id,
      state: text(source.state || source.status, "unknown", 64),
      progressBasisPoints: optionalInteger(source.progress_basis_points),
      copy: text(source.message || source.summary, "No job detail returned.", 500),
      receiptId: text(source.receipt_id, null, 512)
    };
  }

  function status(value) {
    const source = object(value);
    const byLanguage = new Map();
    const languageRows = Array.isArray(source.language_custody)
      ? source.language_custody
      : Array.isArray(source.languages) ? source.languages : [];
    languageRows.forEach((row) => {
      const item = object(row);
      const code = text(item.language || item.code || item.language_code, null, 16);
      if (code && LANGUAGE_CODES.has(code)) byLanguage.set(code, item);
    });
    const corpus = object(source.corpus);
    const coverage = object(source.coverage);
    const disk = object(source.disk);
    const reservations = object(disk.capacity_reservations);
    const reservationDenials = Array.isArray(reservations.recent_denials)
      ? reservations.recent_denials.map(object)
      : [];
    const latestReservationDenial = reservationDenials.length
      ? reservationDenials[reservationDenials.length - 1]
      : {};
    const backup = object(source.backup);
    const science = object(source.opportunity_science);
    const hybrid = object(source.hybrid_projection);
    const hybridAuthority = object(hybrid.authority);
    const elasticsearch = object(hybrid.elasticsearch);
    const redis = object(hybrid.redis);
    const overwind = object(hybrid.overwind);
    return {
      schemaVersion: text(source.schema_version, null, 128),
      truthStatus: text(source.truth_status, "unavailable", 96),
      languages: LANGUAGES.map((fallback) => normalizeLanguage(byLanguage.get(fallback.code), fallback)),
      corpus: {
        physicalRows: optionalInteger(corpus.physical_rows),
        queryState: text(corpus.query_state, "unavailable", 96)
      },
      coverage: {
        directionCount: optionalInteger(coverage.direction_count),
        availableDirections: optionalInteger(coverage.available_directions),
        resourceGapDirections: optionalInteger(coverage.resource_gap_directions)
      },
      disk: {
        freeBytes: optionalInteger(disk.immediately_free_bytes != null ? disk.immediately_free_bytes : disk.free_bytes),
        volumeTotalBytes: optionalInteger(disk.volume_total_bytes),
        immediatelyFreeBytes: optionalInteger(disk.immediately_free_bytes != null ? disk.immediately_free_bytes : disk.free_bytes),
        importantUsageAvailableBytes: optionalInteger(disk.important_usage_available_bytes),
        importantUsageMeasurementStatus: text(disk.important_usage_measurement_status, "unavailable", 96),
        estimatedReclaimableBytes: optionalInteger(disk.estimated_reclaimable_bytes),
        buildPeakBytes: optionalInteger(disk.build_peak_bytes),
        untouchedReserveBytes: optionalInteger(disk.untouched_reserve_bytes),
        availableForStartGateBytes: optionalInteger(disk.available_for_start_gate_bytes),
        requiredCurrentBytes: optionalInteger(disk.required_current_bytes),
        capacityStatus: text(disk.capacity_status, "unavailable", 96),
        capacityBasis: text(disk.capacity_basis, "unavailable", 96),
        measuredAt: text(disk.measured_at, null, 64),
        expiresAt: text(disk.expires_at, null, 64),
        receiptDigest: /^[0-9a-f]{64}$/.test(disk.capacity_receipt_sha256 || "") ? disk.capacity_receipt_sha256 : null,
        receiptState: text(disk.capacity_receipt_state, "unavailable", 64),
        reservations: {
          ledgerPresent: optionalBoolean(reservations.ledger_present),
          activeCount: optionalInteger(reservations.active_reservation_count),
          liveCount: optionalInteger(reservations.live_reservation_count),
          recoverableCount: optionalInteger(reservations.recoverable_reservation_count),
          queuedCount: optionalInteger(reservations.queued_reservation_count),
          aggregatePeakBytes: optionalInteger(reservations.aggregate_reserved_peak_bytes),
          queuePolicy: text(reservations.queue_policy, "unavailable", 160),
          latestDenialReason: text(latestReservationDenial.reason, null, 96),
          latestDenialQueueState: text(latestReservationDenial.queue_state, null, 96),
          pathsRedacted: optionalBoolean(reservations.paths_redacted),
          processIdentitiesRedacted: optionalBoolean(reservations.process_identities_redacted),
          idempotencyKeysRedacted: optionalBoolean(reservations.idempotency_keys_redacted)
        }
      },
      backup: {
        status: text(backup.status, "unavailable", 96),
        verified: optionalBoolean(backup.verified),
        storageTruth: text(backup.storage_truth, "unavailable", 160),
        path: text(backup.path, null, 1024)
      },
      jobs: (Array.isArray(source.jobs) ? source.jobs : []).map(normalizeJob).filter(Boolean),
      science: {
        status: text(science.status, "unavailable", 96),
        candidateCount: optionalInteger(science.candidate_count),
        resourceGapCount: optionalInteger(science.resource_gap_count),
        calibrationStatus: text(science.calibration_status, "unavailable", 96)
      },
      hybrid: {
        schemaVersion: text(hybrid.schema_version, null, 128),
        ok: optionalBoolean(hybrid.ok),
        truthStatus: text(hybrid.truth_status, "unavailable", 96),
        canonicalStore: text(hybridAuthority.canonical_store, "unavailable", 96),
        activeReadFallback: text(hybridAuthority.active_read_fallback, "unavailable", 96),
        elasticsearchStatus: text(elasticsearch.status, "unavailable", 96),
        elasticsearchReason: text(elasticsearch.reason, "unavailable", 160),
        expectedDocuments: optionalInteger(elasticsearch.expected_document_count),
        observedDocuments: optionalInteger(elasticsearch.observed_document_count),
        invalidReceipts: optionalInteger(elasticsearch.invalid_receipt_count),
        redisStatus: text(redis.status, "unavailable", 160),
        overwindStatus: text(overwind.status, "unavailable", 160),
        readOnly: optionalBoolean(hybrid.read_only),
        networkUsed: optionalBoolean(hybrid.network_used),
        stateMutated: optionalBoolean(hybrid.state_mutated),
        aliasActivationPerformed: optionalBoolean(hybrid.alias_activation_performed),
        sqliteRemainsCanonical: optionalBoolean(hybrid.sqlite_remains_canonical),
        acceptedForTeaching: optionalBoolean(hybrid.accepted_for_teaching)
      },
      candidateOnly: optionalBoolean(source.candidate_only),
      acceptedForTeaching: optionalBoolean(source.accepted_for_teaching)
    };
  }

  function currentRefresh(value) {
    const source = object(value);
    if (
      source.ok !== true ||
      source.schema_version !== "hapa.language.wikidict-current-refresh-status.v1" ||
      source.snapshot_date !== "20260701" ||
      source.read_only !== true ||
      source.state_mutated !== false ||
      source.network_used !== false ||
      source.mutation_surfaces_exposed !== false ||
      source.production_current_coverage_claimed !== false ||
      source.lexical_equivalence_claimed !== false ||
      source.accepted_for_teaching !== false
    ) return null;
    const capacity = object(source.capacity);
    const acquisition = object(source.acquisition);
    const snapshots = object(source.snapshots);
    const lineage = object(source.lineage);
    const gates = object(source.gates);
    const truthStatus = text(source.truth_status, null, 96);
    if (!new Set(["current_debt", "partial", "current_staged"]).has(truthStatus)) return null;
    const normalizeGate = (value) => {
      const gate = object(value);
      const status = text(gate.status, null, 64);
      const ready = optionalBoolean(gate.ready);
      const reasonCodes = portableIds(gate.reason_codes);
      if (!new Set(["ready", "satisfied", "blocked"]).has(status)) return null;
      if (ready !== new Set(["ready", "satisfied"]).has(status)) return null;
      if (status === "blocked" && !reasonCodes.length) return null;
      return {
        status,
        ready,
        reasonCodes
      };
    };
    const normalizedGates = {
      acquisition: normalizeGate(gates.acquisition),
      build: normalizeGate(gates.build),
      activation: normalizeGate(gates.activation),
      rollback: normalizeGate(gates.rollback)
    };
    if (Object.values(normalizedGates).some((gate) => !gate)) return null;
    const expectedRecords = optionalInteger(acquisition.expected_records);
    const verifiedRecords = optionalInteger(acquisition.verified_records);
    const partialRecords = optionalInteger(acquisition.partial_records);
    const missingRecords = optionalInteger(acquisition.missing_records);
    const expectedBytes = optionalInteger(acquisition.expected_bytes);
    const verifiedBytes = optionalInteger(acquisition.verified_bytes);
    const partialBytes = optionalInteger(acquisition.partial_bytes);
    const downloadedBytes = optionalInteger(acquisition.downloaded_bytes);
    const remainingBytes = optionalInteger(acquisition.remaining_bytes);
    const downloadBasisPoints = optionalInteger(acquisition.download_basis_points);
    const complete = optionalBoolean(acquisition.complete);
    if (
      expectedRecords !== 24 ||
      verifiedRecords == null || partialRecords == null || missingRecords == null ||
      verifiedRecords + partialRecords + missingRecords !== expectedRecords ||
      expectedBytes == null || expectedBytes <= 0 || verifiedBytes == null || partialBytes == null ||
      downloadedBytes !== verifiedBytes + partialBytes ||
      remainingBytes == null || downloadedBytes + remainingBytes !== expectedBytes ||
      downloadBasisPoints !== Math.floor(downloadedBytes * 10000 / expectedBytes) ||
      complete !== (verifiedRecords === 24 && partialRecords === 0 && missingRecords === 0 && verifiedBytes === expectedBytes && partialBytes === 0)
    ) return null;
    const snapshotItems = (Array.isArray(snapshots.items) ? snapshots.items : []).flatMap((value) => {
      const item = object(value);
      const id = text(item.snapshot_id, null, 512);
      const digest = text(item.semantic_digest, null, 64);
      const registrationState = text(object(item.registration).state, null, 64);
      if (
        !id || !PORTABLE_ID.test(id) || !/^[0-9a-f]{64}$/.test(digest || "") ||
        item.synthetic_fixture !== true && item.synthetic_fixture !== false ||
        item.truth_state !== "current_staged" ||
        optionalInteger(item.database_bytes) == null ||
        !new Set(["missing", "recovery_required", "self_digest_only", "metadata_bound_shallow"]).has(registrationState) ||
        item.deep_database_verification_performed !== false
      ) return [];
      return [{
        id,
        digest,
        synthetic: item.synthetic_fixture,
        truthStatus: "current_staged",
        databaseBytes: item.database_bytes,
        registrationState,
        deepVerified: false
      }];
    });
    const snapshotCount = optionalInteger(snapshots.count);
    const productionCount = optionalInteger(snapshots.production_count);
    const syntheticCount = optionalInteger(snapshots.synthetic_count);
    const unsealedStageCount = optionalInteger(snapshots.unsealed_stage_count);
    if (
      snapshotCount == null || productionCount == null || syntheticCount == null || unsealedStageCount == null ||
      snapshotCount !== productionCount + syntheticCount || snapshotItems.length !== snapshotCount ||
      snapshotItems.filter((item) => item.synthetic).length !== syntheticCount
    ) return null;
    const receiptState = text(capacity.receipt_state, null, 64);
    const capacityStatus = text(capacity.status, null, 96);
    const actionable = optionalBoolean(capacity.actionable);
    const receiptDigest = /^[0-9a-f]{64}$/.test(capacity.receipt_sha256 || "") ? capacity.receipt_sha256 : null;
    if (!new Set(["missing", "live", "expired", "not_yet_valid", "wrong_target"]).has(receiptState)) return null;
    if (!new Set(["missing", "capacity_not_measured", "capacity_ready_for_attempt_only", "capacity_blocked", "capacity_wrong_target"]).has(capacityStatus)) return null;
    if (actionable == null || (actionable && receiptState !== "live")) return null;
    if ((receiptState === "missing") !== (receiptDigest === null)) return null;
    const lineageState = text(lineage.state, null, 64);
    const activeSnapshotId = text(lineage.active_snapshot_id, null, 512);
    const previousSnapshotId = text(lineage.previous_snapshot_id, null, 512);
    const lineageReasonCode = text(lineage.reason_code, null, 128);
    const currentSnapshotActive = optionalBoolean(lineage.current_snapshot_active);
    if (!new Set(["absent", "recovery_required", "active"]).has(lineageState)) return null;
    if (activeSnapshotId && !PORTABLE_ID.test(activeSnapshotId)) return null;
    if (previousSnapshotId && !PORTABLE_ID.test(previousSnapshotId)) return null;
    if (lineageReasonCode && !PORTABLE_ID.test(lineageReasonCode)) return null;
    if (lineageState === "active" && !activeSnapshotId) return null;
    if (currentSnapshotActive == null) return null;
    return {
      truthStatus,
      snapshotDate: "20260701",
      capacity: {
        status: capacityStatus,
        receiptState,
        actionable,
        measuredAt: text(capacity.measured_at, null, 64),
        expiresAt: text(capacity.expires_at, null, 64),
        receiptDigest
      },
      acquisition: {
        expectedRecords, verifiedRecords, partialRecords, missingRecords,
        expectedBytes, verifiedBytes, partialBytes, downloadedBytes,
        remainingBytes, downloadBasisPoints, complete
      },
      snapshots: {
        count: snapshotCount,
        productionCount,
        syntheticCount,
        unsealedStageCount,
        items: snapshotItems
      },
      lineage: {
        state: lineageState,
        activeSnapshotId,
        previousSnapshotId,
        reasonCode: lineageReasonCode,
        activatedAt: text(lineage.activated_at, null, 64),
        currentSnapshotActive
      },
      gates: normalizedGates,
      readOnly: true,
      stateMutated: false,
      networkUsed: false,
      mutationSurfacesExposed: false,
      acceptedForTeaching: false
    };
  }

  const CURRENT_JOB_STATES = new Set([
    "requested", "queued", "running", "partial", "cancelling", "cancelled",
    "failed", "blocked", "interrupted", "recovered", "complete"
  ]);
  const CURRENT_JOB_OPERATIONS = new Set(["plan", "fetch", "build", "verify"]);
  const CURRENT_JOB_ID = /^current-refresh-job:sha256:[0-9a-f]{64}$/;

  function currentRefreshJob(value) {
    const source = object(value);
    const progress = object(source.progress);
    const error = object(source.error);
    const lease = object(source.lease);
    const id = text(source.job_id, null, 128);
    const operation = text(source.operation, null, 32);
    const state = text(source.state, null, 32);
    const version = optionalInteger(source.version);
    const receiptDigest = /^[0-9a-f]{64}$/.test(source.receipt_sha256 || "") ? source.receipt_sha256 : null;
    if (
      source.ok !== true || source.schema_version !== "hapa.language.current-refresh-job.v1" ||
      !CURRENT_JOB_ID.test(id || "") || !CURRENT_JOB_OPERATIONS.has(operation) ||
      !CURRENT_JOB_STATES.has(state) || version == null || version < 1 || !receiptDigest ||
      source.activation_performed !== false ||
      source.production_current_coverage_claimed !== false ||
      source.accepted_for_teaching !== false ||
      source.privacy_class !== "local_private" || source.export_class !== "never"
    ) return null;
    const networkAuthority = text(source.network_authority, null, 64);
    if (!new Set(["none", "allow_exact_wikimedia_https"]).has(networkAuthority)) return null;
    if ((networkAuthority === "allow_exact_wikimedia_https") !== (source.network_authorized === true)) return null;
    const basisPoints = optionalInteger(progress.basis_points);
    if (basisPoints != null && basisPoints > 10000) return null;
    return {
      id,
      operation,
      state,
      version,
      createdAt: text(source.created_at, null, 64),
      updatedAt: text(source.updated_at, null, 64),
      networkAuthority,
      networkAuthorized: source.network_authorized === true,
      progress: {
        phase: text(progress.phase, state, 64),
        basisPoints,
        completedMembers: optionalInteger(progress.completed_members),
        totalMembers: optionalInteger(progress.total_members),
        currentLanguage: text(progress.current_language, null, 16),
        currentTable: text(progress.current_table, null, 32),
        capacityResult: text(progress.capacity_result, null, 96),
        capacityExpiresAt: text(progress.capacity_expires_at, null, 64)
      },
      error: Object.keys(error).length ? {
        code: text(error.code, "job_failed", 128),
        message: text(error.message, "Job failed without a public detail.", 240),
        retryable: error.retryable === true
      } : null,
      leaseExpiresAt: text(lease.expires_at, null, 64),
      receiptDigest,
      activationPerformed: false,
      acceptedForTeaching: false
    };
  }

  function currentRefreshJobs(value) {
    const source = object(value);
    if (
      source.ok !== true ||
      source.schema_version !== "hapa.language.current-refresh-job-list.v1" ||
      source.results_redacted !== true || !Array.isArray(source.items)
    ) return null;
    const items = source.items.map(currentRefreshJob).filter(Boolean);
    if (items.length !== source.items.length) return null;
    return {
      items,
      total: optionalInteger(source.total),
      bounded: source.bounded === true,
      workerModel: text(source.worker_model, "unavailable", 96)
    };
  }

  function wiktionaryAcquisition(value) {
    const source = object(value);
    const readiness = object(source.production_readiness);
    const rights = object(source.rights);
    const members = Array.isArray(source.members) ? source.members : [];
    const expectedMembers = optionalInteger(source.expected_members);
    const receiptMembers = optionalInteger(source.receipt_members);
    const verifiedMembers = optionalInteger(source.verified_members);
    const partialMembers = optionalInteger(source.partial_members);
    const quarantinedMembers = optionalInteger(source.quarantined_members);
    const missingMembers = optionalInteger(source.missing_members);
    const expectedRelations = optionalInteger(source.expected_relations);
    const relationReceipts = optionalInteger(source.relation_receipts);
    const verifiedRelations = optionalInteger(source.verified_relations);
    const expectedBytes = optionalInteger(source.expected_total_bytes);
    const expectedMetadataBytes = optionalInteger(source.expected_metadata_bytes);
    const expectedXmlBytes = optionalInteger(source.expected_xml_bytes);
    const downloadedBytes = optionalInteger(source.downloaded_bytes_lower_bound);
    if (
      source.ok !== true ||
      source.schema_version !== "hapa.language.wiktionary-acquisition-status.v3" ||
      source.source_lock_id !== "source-lock:wiktionary:core-six:20260701" ||
      !/^[0-9a-f]{64}$/.test(source.source_lock_sha256 || "") ||
      source.snapshot_date !== "20260701" || source.read_only !== true ||
      source.network_used_by_status !== false || source.state_mutated_by_status !== false ||
      source.queryable !== false || source.extraction_performed !== false ||
      source.backup_verified !== false || source.promotion_allowed !== false ||
      expectedMembers !== 18 || expectedRelations !== 6 || verifiedRelations !== 0 ||
      relationReceipts == null || relationReceipts < 0 || relationReceipts > 6 ||
      verifiedMembers !== 0 || receiptMembers == null || partialMembers == null ||
      quarantinedMembers == null || missingMembers == null ||
      receiptMembers + partialMembers + quarantinedMembers + missingMembers !== 18 ||
      expectedMetadataBytes !== 169059 || expectedXmlBytes !== 2161677694 ||
      expectedBytes !== 2161846753 || expectedMetadataBytes + expectedXmlBytes !== expectedBytes ||
      downloadedBytes == null ||
      downloadedBytes < 0 || downloadedBytes > expectedBytes ||
      members.length !== 6 || rights.attribution_required !== true ||
      rights.share_alike !== true || readiness.accepted_for_teaching !== false ||
      readiness.queryable !== false || readiness.extraction_performed !== false ||
      typeof readiness.ready !== "boolean" || !Array.isArray(readiness.blockers) ||
      readiness.ready !== (readiness.blockers.length === 0) ||
      source.integrity_evaluation !== "receipt_and_length_only_no_current_content_rehash" ||
      source.cohort_sealed !== false
    ) return null;
    const cohortDigest = /^[0-9a-f]{64}$/.test(source.cohort_receipt_sha256 || "");
    const inventoryDigest = /^[0-9a-f]{64}$/.test(source.inventory_sha256 || "");
    if (
      source.cohort_receipt_present !== (cohortDigest && inventoryDigest) ||
      (source.cohort_receipt_present !== true && (source.cohort_receipt_sha256 !== null || source.inventory_sha256 !== null))
    ) return null;
    const normalizedMembers = members.flatMap((value, index) => {
      const row = object(value);
      const expected = LANGUAGES[index];
      const memberBytes = optionalInteger(row.expected_bytes);
      const xmlBytes = optionalInteger(row.expected_xml_bytes);
      const partialBytes = optionalInteger(row.partial_bytes);
      const state = text(row.acquisition_state, null, 32);
      const expectedArtifacts = optionalInteger(row.expected_artifacts);
      const receiptArtifacts = optionalInteger(row.receipt_artifacts);
      const verifiedArtifacts = optionalInteger(row.verified_artifacts);
      const artifacts = Array.isArray(row.artifacts) ? row.artifacts : [];
      const roles = ["dumpstatus_json", "publisher_sha1_manifest", "pages_articles_xml_bz2"];
      const suffixes = ["dumpstatus", "sha1sums", "pages-articles"];
      const normalizedArtifacts = artifacts.flatMap((value, artifactIndex) => {
        const artifact = object(value);
        const expectedArtifactBytes = optionalInteger(artifact.expected_bytes);
        const artifactPartialBytes = optionalInteger(artifact.partial_bytes);
        const artifactState = text(artifact.acquisition_state, null, 32);
        if (
          artifact.role !== roles[artifactIndex] ||
          artifact.member_id !== "wiktionary:" + expected.code + ":20260701:" + suffixes[artifactIndex] ||
          expectedArtifactBytes == null || expectedArtifactBytes <= 0 || artifactPartialBytes == null ||
          artifactPartialBytes > expectedArtifactBytes ||
          !new Set(["missing", "partial", "quarantined", "receipt_present"]).has(artifactState) ||
          artifact.path_disclosed !== false || artifact.url_disclosed !== false ||
          artifact.receipt_present !== (artifactState === "receipt_present") ||
          artifact.verified !== false ||
          artifact.current_integrity !== (artifact.receipt_present ? "not_recomputed" : "not_available") ||
          (artifact.local_sha256 !== null && !/^[0-9a-f]{64}$/.test(artifact.local_sha256 || ""))
        ) return [];
        return [{ role: artifact.role, expectedBytes: expectedArtifactBytes, partialBytes: artifactPartialBytes, state: artifactState, receiptPresent: artifact.receipt_present === true, verified: false }];
      });
      if (
        row.language !== expected.code ||
        row.relation_id !== "wiktionary:" + expected.code + ":20260701:pages-articles" ||
        !new Set(["articlesdump", "articlesdumprecombine"]).has(row.dumpstatus_job) ||
        row.dumpstatus_job !== ((expected.code === "en" || expected.code === "zh") ? "articlesdumprecombine" : "articlesdump") ||
        expectedArtifacts !== 3 || receiptArtifacts == null || receiptArtifacts < 0 || receiptArtifacts > 3 || verifiedArtifacts !== 0 ||
        normalizedArtifacts.length !== 3 || normalizedArtifacts.filter((item) => item.receiptPresent).length !== receiptArtifacts ||
        memberBytes == null || memberBytes <= 0 || partialBytes == null ||
        xmlBytes == null || xmlBytes !== normalizedArtifacts[2].expectedBytes ||
        memberBytes !== normalizedArtifacts.reduce((total, item) => total + item.expectedBytes, 0) ||
        partialBytes !== normalizedArtifacts.reduce((total, item) => total + item.partialBytes, 0) ||
        !new Set(["missing", "partial", "quarantined", "receipt_present"]).has(state) ||
        row.path_disclosed !== false || row.url_disclosed !== false ||
        row.relation_receipt_present !== (state === "receipt_present") ||
        row.relation_verified !== false ||
        row.current_integrity !== (row.relation_receipt_present ? "not_recomputed" : "not_available") ||
        (row.relation_receipt_sha256 !== null && !/^[0-9a-f]{64}$/.test(row.relation_receipt_sha256 || "")) ||
        row.relation_receipt_present !== /^[0-9a-f]{64}$/.test(row.relation_receipt_sha256 || "")
      ) return [];
      return [{
        language: expected.code,
        label: expected.label,
        relationId: row.relation_id,
        expectedBytes: memberBytes,
        expectedXmlBytes: xmlBytes,
        partialBytes,
        state,
        relationReceiptPresent: row.relation_receipt_present === true,
        relationVerified: false,
        receiptArtifacts,
        verifiedArtifacts,
        artifacts: normalizedArtifacts
      }];
    });
    if (normalizedMembers.length !== 6) return null;
    const allArtifacts = normalizedMembers.flatMap((item) => item.artifacts);
    const stateCount = (name) => allArtifacts.filter((item) => item.state === name).length;
    if (
      normalizedMembers.reduce((total, item) => total + item.expectedBytes, 0) !== expectedBytes ||
      normalizedMembers.reduce((total, item) => total + item.expectedXmlBytes, 0) !== expectedXmlBytes ||
      normalizedMembers.filter((item) => item.relationReceiptPresent).length !== relationReceipts ||
      stateCount("receipt_present") !== receiptMembers || stateCount("partial") !== partialMembers ||
      stateCount("quarantined") !== quarantinedMembers || stateCount("missing") !== missingMembers ||
      allArtifacts.reduce((total, item) => total + (item.receiptPresent ? item.expectedBytes : item.partialBytes), 0) !== downloadedBytes
    ) return null;
    return {
      truthState: text(source.truth_state, "unavailable", 64),
      expectedMembers,
      expectedRelations,
      receiptMembers,
      relationReceipts,
      verifiedMembers,
      verifiedRelations,
      partialMembers,
      quarantinedMembers,
      missingMembers,
      expectedBytes,
      expectedMetadataBytes,
      expectedXmlBytes,
      downloadedBytes,
      cohortReceiptPresent: source.cohort_receipt_present === true,
      cohortSealed: false,
      cohortReceiptSha256: cohortDigest ? source.cohort_receipt_sha256 : null,
      inventorySha256: inventoryDigest ? source.inventory_sha256 : null,
      readiness: {
        ready: readiness.ready,
        blockers: readiness.blockers.filter((item) => PORTABLE_ID.test(item || "")),
        toolchainDebtCodes: portableIds(readiness.toolchain_debt_codes)
      },
      members: normalizedMembers,
      rights: {
        attributionRequired: true,
        shareAlike: true,
        contributorHistoryRequired: rights.contributor_history_required === true
      },
      queryable: false,
      extractionPerformed: false,
      backupVerified: false,
      acceptedForTeaching: false
    };
  }

  const WIKTIONARY_JOB_STATES = new Set([
    "requested", "queued", "running", "partial", "cancelling", "cancelled",
    "failed", "blocked", "interrupted", "recovered", "complete"
  ]);
  const WIKTIONARY_JOB_OPERATIONS = new Set(["plan", "acquire", "verify"]);
  const WIKTIONARY_JOB_ID = /^wiktionary-acquisition-job:sha256:[0-9a-f]{64}$/;

  function wiktionaryAcquisitionJob(value) {
    const source = object(value);
    const progress = object(source.progress);
    const error = object(source.error);
    const id = text(source.job_id, null, 128);
    const operation = text(source.operation, null, 32);
    const jobState = text(source.state, null, 32);
    const version = optionalInteger(source.version);
    const networkAuthority = text(source.network_authority, null, 64);
    if (
      source.ok !== true ||
      source.schema_version !== "hapa.language.wiktionary-acquisition-job.v2" ||
      !WIKTIONARY_JOB_ID.test(id || "") || !WIKTIONARY_JOB_OPERATIONS.has(operation) ||
      !WIKTIONARY_JOB_STATES.has(jobState) || version == null || version < 1 ||
      !/^[0-9a-f]{64}$/.test(source.receipt_sha256 || "") ||
      !new Set(["none", "allow_exact_locked_wikimedia_https"]).has(networkAuthority) ||
      (networkAuthority === "allow_exact_locked_wikimedia_https") !== (source.network_authorized === true) ||
      source.activation_performed !== false || source.queryable !== false ||
      source.extraction_performed !== false || source.backup_verified !== false ||
      source.promotion_allowed !== false || source.accepted_for_teaching !== false ||
      source.privacy_class !== "local_private" || source.export_class !== "never"
    ) return null;
    const basisPoints = optionalInteger(progress.basis_points);
    if (basisPoints != null && basisPoints > 10000) return null;
    return {
      id,
      operation,
      state: jobState,
      version,
      networkAuthority,
      networkAuthorized: source.network_authorized === true,
      progress: {
        phase: text(progress.phase, jobState, 64),
        basisPoints,
        completedMembers: optionalInteger(progress.completed_members),
        totalMembers: optionalInteger(progress.total_members),
        currentLanguage: text(progress.current_language, null, 16),
        currentMemberId: text(progress.current_member_id, null, 160),
        capacityResult: text(progress.capacity_result, null, 96),
        capacityExpiresAt: text(progress.capacity_expires_at, null, 64)
      },
      error: Object.keys(error).length ? {
        code: text(error.code, "job_failed", 128),
        message: text(error.message, "Job failed without a public detail.", 240),
        retryable: error.retryable === true
      } : null,
      receiptSha256: source.receipt_sha256,
      queryable: false,
      extractionPerformed: false,
      backupVerified: false,
      acceptedForTeaching: false
    };
  }

  function wiktionaryAcquisitionJobs(value) {
    const source = object(value);
    if (
      source.ok !== true ||
      source.schema_version !== "hapa.language.wiktionary-acquisition-job-list.v2" ||
      source.results_redacted !== true || !Array.isArray(source.items)
    ) return null;
    const items = source.items.map(wiktionaryAcquisitionJob).filter(Boolean);
    if (items.length !== source.items.length) return null;
    return { items, total: optionalInteger(source.total), bounded: source.bounded === true };
  }

  function normalizeScore(value) {
    const source = object(value);
    if (!Object.keys(source).length) return null;
    const components = object(source.components);
    const componentRows = Object.entries(components).filter((entry) => optionalInteger(entry[1]) != null).map((entry) => ({
      key: entry[0].slice(0, 96), value: entry[1]
    })).sort((left, right) => left.key.localeCompare(right.key));
    const gates = object(source.hard_gates);
    return {
      calibrationStatus: text(source.calibration_status, "unavailable", 96),
      scientificConfidenceBasisPoints: optionalInteger(source.scientific_confidence_basis_points),
      totalBasisPoints: optionalInteger(source.total_basis_points),
      positiveBasisPoints: optionalInteger(source.positive_basis_points),
      penaltyBasisPoints: optionalInteger(source.penalty_basis_points),
      uncertaintyBasisPoints: optionalInteger(source.uncertainty_basis_points),
      rankEligible: optionalBoolean(source.rank_eligible),
      route: text(source.route, "unavailable", 96),
      components: componentRows,
      hardGates: {
        provenanceVerified: optionalBoolean(gates.provenance_verified),
        rightsCleared: optionalBoolean(gates.rights_cleared),
        integrityVerified: optionalBoolean(gates.integrity_verified),
        resourceComplete: optionalBoolean(gates.resource_complete),
        duplicateOf: text(gates.duplicate_of, null, 512),
        supersededBy: text(gates.superseded_by, null, 512)
      },
      exclusionReasonCodes: portableIds(source.exclusion_reason_codes),
      blockingCounterevidence: optionalBoolean(source.blocking_counterevidence),
      scoreSha256: /^[0-9a-f]{64}$/.test(source.score_sha256 || "") ? source.score_sha256 : null
    };
  }

  function normalizeOpportunity(value, scoreValue, boundary) {
    const source = object(value);
    const score = normalizeScore(scoreValue || source.score);
    const defaults = object(boundary);
    const id = text(source.opportunity_id || source.id, null, 512);
    if (!id || !PORTABLE_ID.test(id)) return null;
    const truthStatus = text(source.truth_status || (scoreValue && scoreValue.truth_status), "unavailable", 96);
    const evidenceIds = portableIds([].concat(
      Array.isArray(source.lexical_evidence_ids) ? source.lexical_evidence_ids : [],
      Array.isArray(source.usage_evidence_ids) ? source.usage_evidence_ids : [],
      Array.isArray(source.evidence_ids) ? source.evidence_ids : []
    ));
    return {
      id,
      sourceLanguage: text(source.source_language, "und", 16),
      targetLanguage: text(source.target_language, "und", 16),
      sourceSenseId: text(source.source_lexical_sense_id, null, 512),
      targetRealization: text(source.target_realization, "unavailable", 96),
      method: text(source.method, "unavailable", 160),
      methodVersion: text(source.method_version, null, 160),
      domain: text(source.domain || (scoreValue && scoreValue.domain), "unavailable", 160),
      truthStatus,
      reviewStatus: text(source.review_status || (scoreValue && scoreValue.review_status), "unavailable", 96),
      candidateOnly: optionalBoolean(source.candidate_only) == null ? optionalBoolean(defaults.candidate_only) : source.candidate_only,
      acceptedForTeaching: optionalBoolean(source.accepted_for_teaching) == null ? optionalBoolean(defaults.accepted_for_teaching) : source.accepted_for_teaching,
      publicationStatus: text(source.publication_status, text(defaults.publication_status, "unavailable", 96), 96),
      resourceGap: truthStatus === "resource_gap" || source.target_realization === "resource_gap" || source.resource_gap === true || source.kind === "resource_gap",
      mappingSeed: truthStatus === "mapping_seed" || source.mapping_seed === true || source.kind === "mapping_seed",
      evidenceIds,
      lexicalEvidenceIds: portableIds(source.lexical_evidence_ids),
      usageEvidenceIds: portableIds(source.usage_evidence_ids),
      counterevidenceIds: portableIds(source.counterevidence_ids),
      evidenceObligations: portableIds(source.evidence_obligations || (scoreValue && scoreValue.evidence_obligations)),
      signalIds: portableIds(source.signal_ids),
      snapshotIds: portableIds(source.snapshot_ids),
      evidenceSha256: /^[0-9a-f]{64}$/.test(source.evidence_sha256 || "") ? source.evidence_sha256 : null,
      lineageSha256: /^[0-9a-f]{64}$/.test(source.lineage_sha256 || "") ? source.lineage_sha256 : null,
      score
    };
  }

  function listing(value) {
    const source = object(value);
    const boundary = {
      candidate_only: source.candidate_only,
      accepted_for_teaching: source.accepted_for_teaching,
      publication_status: source.publication_status
    };
    const opportunities = (Array.isArray(source.opportunities) ? source.opportunities : [])
      .map((row) => normalizeOpportunity(row, object(row).score, boundary)).filter(Boolean);
    const page = object(source.page);
    return {
      schemaVersion: text(source.schema_version, null, 128),
      truthStatus: text(source.truth_status, "unavailable", 96),
      opportunities,
      candidateOnly: optionalBoolean(source.candidate_only),
      acceptedForTeaching: optionalBoolean(source.accepted_for_teaching),
      limit: optionalInteger(page.limit),
      nextCursor: text(page.next_cursor, null, 512)
    };
  }

  function receipt(value) {
    const source = object(value);
    if (!Object.keys(source).length) return null;
    return {
      id: text(source.receipt_id || source.marker_receipt_id || source.marker_id || source.draft_receipt_id || source.draft_id || source.event_id, null, 512),
      eventId: text(source.event_id, null, 512),
      digest: /^[0-9a-f]{64}$/.test(source.receipt_sha256 || source.digest || source.decision_sha256 || "") ? (source.receipt_sha256 || source.digest || source.decision_sha256) : null,
      status: text(source.status || source.triage_status || source.truth_status || source.route, "acknowledged_without_status", 128),
      idempotent: optionalBoolean(source.idempotent == null ? source.ledger_idempotent : source.idempotent),
      candidateOnly: optionalBoolean(source.candidate_only),
      acceptedForTeaching: optionalBoolean(source.accepted_for_teaching),
      publicationStatus: text(source.publication_status, null, 96),
      missingContent: portableIds(source.missing_content || source.missing_evidence || source.evidence_obligations)
    };
  }

  function detail(value) {
    const source = object(value);
    const boundary = {candidate_only: source.candidate_only, accepted_for_teaching: source.accepted_for_teaching, publication_status: source.publication_status};
    const row = normalizeOpportunity(source.opportunity, source.score, boundary);
    if (!row) return null;
    const decision = object(source.current_decision);
    const history = Array.isArray(source.decision_history) ? source.decision_history : null;
    const explicitVersion = optionalInteger(decision.decision_version == null ? decision.version : decision.decision_version);
    const expectedVersion = explicitVersion == null && source.current_decision === null && history && history.length === 0 ? 0 : explicitVersion;
    const markerSource = source.marker_receipt || source.marker;
    const marker = receipt(markerSource);
    const draft = object(source.draft);
    const forgeSource = object(source.card_forge || source.forge || source.marker_status || markerSource);
    const gateResults = object(forgeSource.gate_results);
    return {
      opportunity: row,
      currentDecision: Object.keys(decision).length ? {
        version: explicitVersion,
        action: text(decision.action, "unavailable", 96),
        status: text(decision.triage_status || decision.status, "unavailable", 96),
        reasonCode: text(decision.reason_code, null, 256),
        actorId: text(decision.actor_id, null, 256),
        evidenceIds: portableIds(decision.evidence_ids)
      } : null,
      expectedVersion,
      decisionHistoryCount: history ? history.length : null,
      markerReceipt: marker,
      forge: {
        gateResults: Object.entries(gateResults).map((entry) => {
          const gate = object(entry[1]);
          if (typeof entry[1] === "boolean") return {key: entry[0].slice(0, 96), passed: entry[1], reasonCodes: []};
          if (typeof entry[1] === "string") return {key: entry[0].slice(0, 96), passed: null, reasonCodes: [], status: entry[1].slice(0, 160)};
          if (typeof gate.passed !== "boolean") return null;
          return {key: entry[0].slice(0, 96), passed: gate.passed, reasonCodes: portableIds(gate.reason_codes)};
        }).filter(Boolean).sort((left, right) => left.key.localeCompare(right.key)),
        missingContent: portableIds(forgeSource.missing_content),
        markingAllowed: optionalBoolean(forgeSource.marking_allowed),
        draftingAllowed: optionalBoolean(forgeSource.drafting_allowed),
        route: text(forgeSource.route, null, 128),
        reasonCodes: portableIds(forgeSource.reason_codes)
      },
      draft: Object.keys(draft).length ? {
        id: text(draft.draft_id || draft.candidate_draft_id, null, 512),
        status: text(draft.status, "candidate_draft", 96),
        missingContent: portableIds(draft.missing_content || draft.evidence_obligations),
        receipt: receipt(draft.receipt)
      } : null
    };
  }

  function filter(rows, filters) {
    const source = object(filters);
    return (Array.isArray(rows) ? rows : []).filter((row) => {
      if (source.source && source.source !== "all" && row.sourceLanguage !== source.source) return false;
      if (source.target && source.target !== "all" && row.targetLanguage !== source.target) return false;
      if (source.method && source.method !== "all" && row.method !== source.method) return false;
      if (source.domain && source.domain !== "all" && row.domain !== source.domain) return false;
      if (!source.status || source.status === "all") return true;
      return [row.truthStatus, row.reviewStatus, row.score && row.score.calibrationStatus, row.resourceGap ? "resource_gap" : null, row.mappingSeed ? "mapping_seed" : null].includes(source.status);
    });
  }

  function actionGates(model, action) {
    const value = model && model.opportunity ? model : null;
    const row = value && value.opportunity;
    const score = row && row.score;
    const boundary = Boolean(row && row.candidateOnly === true && row.acceptedForTeaching === false && row.publicationStatus === "not_published");
    const version = Boolean(value && value.expectedVersion != null);
    const hard = Boolean(score && score.hardGates.provenanceVerified === true && score.hardGates.rightsCleared === true && score.hardGates.integrityVerified === true && score.hardGates.resourceComplete === true && !score.hardGates.duplicateOf && !score.hardGates.supersededBy && score.blockingCounterevidence !== true);
    const calibrated = Boolean(score && score.calibrationStatus === "pair_calibrated");
    const evidence = Boolean(row && row.evidenceIds.length);
    const triageAction = TRIAGE_ACTIONS.has(action) ? action : "needs_evidence";
    const triageRouteValid = Boolean(row && (!row.resourceGap || triageAction === "route_data_repair") && (calibrated || ["needs_evidence", "defer", "route_data_repair", "reject"].includes(triageAction)) && (triageAction !== "shortlist" || evidence));
    const forgeMark = !value || !value.forge || value.forge.markingAllowed !== false;
    const forgeDraft = !value || !value.forge || value.forge.draftingAllowed !== false;
    return {
      boundary,
      version,
      calibrated,
      hardGates: hard,
      evidence,
      triage: boundary && version && triageRouteValid,
      mark: boundary && version && calibrated && hard && evidence && score.rankEligible === true && !row.resourceGap && forgeMark,
      draft: boundary && version && calibrated && hard && evidence && !row.resourceGap && forgeDraft && Boolean(value.markerReceipt && value.markerReceipt.id)
    };
  }

  global.HapaDataFoundation = Object.freeze({ LANGUAGES, TRIAGE_ACTIONS, actionGates, currentRefresh, currentRefreshJob, currentRefreshJobs, detail, filter, listing, receipt, status, wiktionaryAcquisition, wiktionaryAcquisitionJob, wiktionaryAcquisitionJobs });
})(typeof window === "undefined" ? globalThis : window);

(function () {
  "use strict";

  const ROUTES = Object.freeze({
    sessionBootstrap: "/session/bootstrap",
    cards: "/v1/cards",
    status: "/v1/status",
    capabilities: "/capabilities",
    profile: "/v1/profile",
    onboard: "/v1/profile/onboarding",
    consent: "/v1/profile/consent",
    sources: "/v1/sources",
    graph: "/v1/graph/",
    lessonStart: "/v1/lessons/start",
    lessonStep: "/v1/lessons/step",
    lessonComplete: "/v1/lessons/complete",
    lessons: "/v1/lessons/",
    practice: "/v1/practice",
    progress: "/v1/progress",
    reviews: "/v1/reviews",
    contributions: "/v1/contributions",
    contributionPropose: "/v1/contributions/propose",
    governanceCases: "/v1/governance/review-cases",
    governanceOpen: "/v1/governance/review-cases/open",
    governanceActions: "/v1/governance/review-cases/actions",
    governanceCuratedView: "/v1/governance/curated-views/project",
    lineageConflicts: "/v1/lineage/conflicts",
    lineageActions: "/v1/lineage/actions",
    lineagePublish: "/v1/lineage/publish",
    lineageTrust: "/v1/lineage/trust",
    recovery: "/v1/sync/recovery",
    recoverySnapshots: "/v1/sync/snapshots",
    recoveryVerify: "/v1/sync/snapshots/verify",
    recoveryMaterialize: "/v1/sync/materialize",
    recoveryRetry: "/v1/sync/recovery/retry",
    recoveryRebase: "/v1/sync/recovery/rebase",
    recoveryDiscard: "/v1/sync/recovery/discard",
    cardPlaneStatus: "/v1/card-plane/status",
    cardPlaneDeliveryEligibility: "/v1/card-plane/delivery-eligibility",
    cardPlaneExport: "/v1/card-plane/export",
    cardPlaneStage: "/v1/card-plane/stage",
    recommendationPolicy: "/v1/recommendations/policy",
    recommendationPreview: "/v1/recommendations/preview",
    dataFoundationStatus: "/v1/data-foundation/status",
    dataFoundationHybridProjection: "/v1/data-foundation/hybrid-projection",
    dataFoundationCapacityReservations: "/v1/data-foundation/capacity-reservations",
    dataFoundationCurrentRefresh: "/v1/data-foundation/current-refresh",
    dataFoundationCurrentJobs: "/v1/data-foundation/current-refresh/jobs",
    dataFoundationCurrentJobTemplate: "/v1/data-foundation/current-refresh/jobs/{job_id}",
    dataFoundationCurrentJobActionsTemplate: "/v1/data-foundation/current-refresh/jobs/{job_id}/actions",
    dataFoundationWiktionary: "/v1/data-foundation/wiktionary-acquisition",
    dataFoundationWiktionaryJobs: "/v1/data-foundation/wiktionary-acquisition/jobs",
    dataFoundationWiktionaryJobTemplate: "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}",
    dataFoundationWiktionaryJobActionsTemplate: "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}/actions",
    opportunities: "/v1/opportunities",
    opportunityDetailTemplate: "/v1/opportunities/{opportunity_id}",
    opportunityTriageTemplate: "/v1/opportunities/{opportunity_id}/triage",
    opportunityMarkTemplate: "/v1/opportunities/{opportunity_id}/mark",
    opportunityDraftTemplate: "/v1/opportunities/{opportunity_id}/draft"
  });
  const RECOMMENDATION_FACTORS = Object.freeze([
    { key: "functional_communicative_leverage", label: "Functional leverage" },
    { key: "compositional_leverage", label: "Compositional leverage" },
    { key: "conceptual_divergence", label: "Conceptual divergence" },
    { key: "transfer_risk", label: "Transfer risk" },
    { key: "social_misunderstanding_risk", label: "Social misunderstanding risk" },
    { key: "cultural_perspective_gain", label: "Cultural perspective gain" },
    { key: "emotional_leverage", label: "Emotional leverage" },
    { key: "personal_relevance", label: "Personal relevance" },
    { key: "evidence_confidence", label: "Evidence confidence" },
    { key: "retention_gain", label: "Retention gain" },
    { key: "bridge_strength", label: "Bridge strength" },
    { key: "interaction_cost", label: "Interaction cost" }
  ]);
  const RECOMMENDATION_FACTOR_KEYS = new Set(RECOMMENDATION_FACTORS.map((factor) => factor.key));
  const RECOMMENDATION_ACTIONS = new Set(["review_due", "resolve_coded_error", "close_evidence_gap", "begin_growth_mission"]);
  const RECOMMENDATION_REQUEST_SCHEMA = "hapa.language.recommendation-request.v1";
  const LESSON_PHASES = Object.freeze([
    { key: "scene_elicitation", label: "Scene elicitation" },
    { key: "transfer_detection", label: "Your meaning map" },
    { key: "contrast_construal", label: "Contrast & construal" },
    { key: "forms", label: "Forms" },
    { key: "residual", label: "Residual" },
    { key: "production", label: "Production" },
    { key: "teach_back", label: "Teach-back" },
    { key: "contribution_invitation", label: "Contribution choice" },
    { key: "delayed_review_handoff", label: "Review handoff" }
  ]);
  const INSPECTABLE_CARD_DIMENSIONS = Object.freeze([
    { key: "concept", label: "Concept" },
    { key: "sense", label: "Sense" },
    { key: "construction", label: "Construction" },
    { key: "pronunciation", label: "Pronunciation" },
    { key: "gesture", label: "Gesture" },
    { key: "residual", label: "Residual" }
  ]);
  const INSPECTABLE_DIMENSION_STATUSES = new Set([
    "available", "not_asserted", "unavailable_missing_licensed_media"
  ]);
  const LESSON_MUTATION_ROUTES = Object.freeze([
    ROUTES.lessonStart,
    ROUTES.lessonStep,
    ROUTES.practice,
    ROUTES.lessonComplete
  ]);
  const LEGACY_LESSON_PHASE = Object.freeze({
    ground_scene: "scene_elicitation",
    elicit_prior_model: "transfer_detection",
    reveal_contrast: "residual",
    novel_practice: "production",
    teach_back: "teach_back"
  });
  const RATING_OPTIONS = Object.freeze([
    { key: "not_yet", label: "Not yet", copy: "Skipped or not available today", value: 0 },
    { key: "with_support", label: "With support", copy: "Possible with the Card in view", value: 0.5 },
    { key: "independent", label: "Independent", copy: "Possible in this attempt without prompts", value: 1 }
  ]);
  const VOICE_MAX_MS = 30000;
  const VOICE_STRENGTH_OPTIONS = Object.freeze([
    { value: 0.25, label: "One self-observation", copy: "A single internal impression or attempt" },
    { value: 0.5, label: "Repeated or replayed", copy: "Compared across attempts or listened back once" }
  ]);
  const VOICE_DEGRADED_CODES = Object.freeze({
    offline: "offline",
    insecure: "insecure_context",
    unsupported: "unsupported",
    host: "host_capability_unavailable",
    policy: "permission_policy_blocked",
    playback: "playback_policy_blocked",
    permission: "permission_denied",
    device: "no_device",
    busy: "device_unavailable",
    error: "capture_error"
  });
  const RELATION_VOCABULARY = Object.freeze([
    { key: "overlap", label: "Overlap", terms: ["overlap"] },
    { key: "broader", label: "Broader", terms: ["broader", "superordinate"] },
    { key: "narrower", label: "Narrower", terms: ["narrower", "subordinate"] },
    { key: "construal", label: "Construal", terms: ["construal", "perspective", "viewpoint"] },
    { key: "contrast", label: "Contrast", terms: ["contrast", "opposition"] },
    { key: "disagreement", label: "Disagreement", terms: ["disagree", "dispute", "compete", "retract"] }
  ]);
  const CONTRIBUTION_PRIVATE_KEYS = new Set([
    "biometric_template", "camera_recording", "hesitation_pattern", "learner_email", "learner_id",
    "learner_profile", "lesson_answer", "lesson_answers", "lesson_id", "mastery_evidence", "microphone_recording",
    "private_id", "private_note", "private_notes", "session_id", "transcript", "audio_recording", "video_recording",
    "raw_attempt", "raw_audio", "raw_transcript", "raw_video", "recording_bytes", "sensitive_attribute",
    "voiceprint", "authorization", "bearer_token", "access_token", "csrf"
  ]);
  const CONTRIBUTION_PRIVATE_PATTERNS = Object.freeze([
    { pattern: /HAPA_PRIVATE_CANARY_/i, label: "private canary" },
    { pattern: /\b(?:learner|lesson|session):[a-z0-9._:-]+/i, label: "learner, lesson, or session identifier" },
    { pattern: /\b(?:raw\s+)?transcript\b/i, label: "transcript" },
    { pattern: /\b(?:audio|video|camera|microphone)\s+(?:file|recording|capture)\b/i, label: "recording or media capture" },
    { pattern: /\b(?:biometric|voiceprint|hesitation\s+pattern|mastery\s+evidence|private\s+notes?)\b/i, label: "private learner evidence" },
    { pattern: /accepted_for_teaching/i, label: "self-promotion marker" },
    { pattern: /\b(?:csrf|bearer)\s*[:=_-]\s*[a-z0-9._-]{6,}/i, label: "credential-like token" }
  ]);
  const VIEWS = new Set(["today", "atlas", "practice", "character", "opportunities", "contribute", "review", "conflicts", "data-foundation", "sources", "card-plane", "sync", "privacy", "docs", "settings"]);
  const state = {
    csrf: null,
    cards: [],
    visibleCards: [],
    selectedIndex: -1,
    capabilityPaths: new Set(),
    voiceCapability: null,
    authorized: false,
    profile: null,
    onboardingStep: 0,
    customLanguages: [],
    onboardingKey: null,
    sources: [],
    sourceStatus: "unavailable",
    graphByCard: new Map(),
    graphFailed: new Set(),
    detailByCard: new Map(),
    selectedBundle: null,
    inspectorTab: "overview",
    multimodalMode: "production",
    multimodalSegmentId: null,
    graphIndexing: false,
    routeInventory: [],
    lesson: null,
    lessonStartKey: null,
    progress: null,
    reviews: [],
    reviewsFailed: true,
    portfolioModel: null,
    portfolioLanguage: null,
    portfolioCardCode: null,
    contributions: [],
    contributionSelectedId: null,
    contributionReceipt: null,
    contributionAttempt: null,
    governanceCases: [],
    governanceEvidence: [],
    governanceEvidenceAuthority: "unavailable",
    governanceSelectedId: null,
    governanceLoaded: false,
    governanceFailed: false,
    governanceTargets: new Map(),
    governanceCuratedView: null,
    governanceStale: null,
    governanceReceipt: null,
    conflictListing: null,
    conflictDetails: new Map(),
    conflictActions: [],
    conflictTrust: null,
    conflictSelectedArtifactId: null,
    conflictLoaded: false,
    conflictFailed: false,
    conflictStale: null,
    conflictRequestSerial: 0,
    conflictPushAvailable: false,
    recoveryStatus: null,
    recoverySelectedDigest: null,
    recoverySelectedVersion: null,
    recoveryDetail: null,
    recoveryStale: null,
    recoveryRequestSerial: 0,
    recoveryDetailSerial: 0,
    recoveryBusy: false,
    recoveryPriorOperations: new Map(),
    cardPlaneStatus: null,
    cardPlaneDeliveryEligibility: null,
    cardPlaneBusy: false,
    recommendationPolicy: null,
    recommendationProjection: null,
    recommendationWeights: {},
    recommendationAsOf: null,
    recommendationBusy: false,
    recommendationRequestSerial: 0,
    recommendationTimer: null,
    missionCode: null,
    missionRecommendation: null,
    missionPinned: false,
    unsafeBootstrapLocation: false,
    sessionConnectBusy: false,
    docsEntries: [],
    docsVisible: [],
    docsSelectedPath: null,
    docsLoaded: false,
    docsFailed: false,
    docsRequestSerial: 0,
    dataFoundation: null,
    dataFoundationLoaded: false,
    dataFoundationFailed: false,
    dataFoundationRequestSerial: 0,
    currentRefresh: null,
    currentRefreshLoaded: false,
    currentRefreshFailed: false,
    currentRefreshRequestSerial: 0,
    currentRefreshJob: null,
    currentRefreshJobsLoaded: false,
    currentRefreshJobBusy: false,
    currentRefreshJobPoll: null,
    wiktionaryAcquisition: null,
    wiktionaryAcquisitionLoaded: false,
    wiktionaryAcquisitionRequestSerial: 0,
    wiktionaryAcquisitionJob: null,
    wiktionaryAcquisitionJobsLoaded: false,
    wiktionaryAcquisitionJobBusy: false,
    wiktionaryAcquisitionJobPoll: null,
    opportunityListing: null,
    opportunities: [],
    visibleOpportunities: [],
    opportunitySelectedId: null,
    opportunityDetails: new Map(),
    opportunityLoaded: false,
    opportunityFailed: false,
    opportunityRequestSerial: 0,
    opportunityDetailSerial: 0,
    opportunityBusy: false,
    opportunityReceipt: null
  };
  if (
    typeof window !== "undefined"
    && typeof location !== "undefined"
    && typeof history !== "undefined"
  ) {
    state.unsafeBootstrapLocation = window.HapaSession.scrubLocation(location, history).unsafe;
  }
  const idempotencyKeys = new WeakMap();
  const opportunityMutationAttempts = new WeakMap();
  let sessionBootstrapPromise = null;
  let voiceRuntime = blankVoiceRuntime(null);
  const byId = (id) => document.getElementById(id);
  const all = (selector, root) => Array.from((root || document).querySelectorAll(selector));

  function setText(id, value) {
    const node = byId(id);
    if (node) node.textContent = value == null || value === "" ? "—" : String(value);
  }

  function element(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = String(value);
    return node;
  }

  function docsBadge(id, symbol, copy, stateName) {
    const node = byId(id);
    node.replaceChildren();
    const icon = element("span", "", symbol);
    icon.setAttribute("aria-hidden", "true");
    node.append(icon, document.createTextNode(" " + copy));
    node.dataset.state = stateName || "idle";
  }

  function docsCollectionState(kind, heading, copy, retry) {
    const root = byId("docs-state");
    root.replaceChildren();
    const symbols = { loading: "◌", empty: "○", error: "!" };
    const symbol = element("span", "state-symbol", symbols[kind] || "◌");
    symbol.setAttribute("aria-hidden", "true");
    const body = element("div");
    body.append(element("strong", "", heading), element("p", "", copy));
    root.append(symbol, body);
    if (retry) {
      const button = element("button", "hapa-button secondary", "Retry manifest");
      button.type = "button";
      button.addEventListener("click", loadDocumentation);
      root.append(button);
    }
    root.hidden = false;
  }

  function docsReaderState(kind, heading, copy) {
    const root = byId("docs-reader-state");
    root.replaceChildren();
    const symbol = element("span", "state-symbol", kind === "error" ? "!" : kind === "loading" ? "◌" : "○");
    symbol.setAttribute("aria-hidden", "true");
    const body = element("div");
    body.append(element("strong", "", heading), element("p", "", copy));
    root.append(symbol, body);
    root.hidden = false;
  }

  function docsCardType(category) {
    if (["security", "audit"].includes(category)) return "danger";
    if (["operations", "curator"].includes(category)) return "quest";
    if (["developer", "api_cli"].includes(category)) return "node";
    if (category === "learning") return "skill";
    if (category === "product") return "protocol";
    return "resource";
  }

  function renderDocumentationList() {
    const query = byId("docs-search").value;
    const category = byId("docs-category").value;
    state.docsVisible = window.HapaDocs.filter(state.docsEntries, query, category);
    const root = byId("docs-list");
    root.replaceChildren();
    const selectedVisible = state.docsVisible.some((entry) => entry.requestPath === state.docsSelectedPath);
    state.docsVisible.forEach((entry, index) => {
      const selected = entry.requestPath === state.docsSelectedPath;
      const button = element("button", "docs-record hapa-card");
      button.type = "button";
      button.dataset.docPath = entry.requestPath;
      button.dataset.cardType = docsCardType(entry.category);
      button.dataset.granularity = "mini";
      button.dataset.state = selected ? "selected" : "idle";
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", String(selected));
      button.setAttribute("aria-controls", "docs-reader");
      button.tabIndex = selected || (!selectedVisible && index === 0) ? 0 : -1;
      button.append(element("span", "micro-label", humanize(entry.category) + " · " + humanize(entry.status)), element("strong", "", entry.title), element("span", "", entry.summary));
      root.append(button);
    });
    setText("docs-count", state.docsVisible.length + " of " + state.docsEntries.length + " records");
    if (state.docsVisible.length) byId("docs-state").hidden = true;
    else docsCollectionState("empty", "No matching documents", "Change the search or category. The installed manifest remains loaded.", false);
  }

  function syncDocumentationSelection() {
    all("[data-doc-path]", byId("docs-list")).forEach((button) => {
      const selected = button.dataset.docPath === state.docsSelectedPath;
      button.dataset.state = selected ? "selected" : "idle";
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
    });
  }

  async function docsDigest(textValue) {
    const bytes = new TextEncoder().encode(textValue);
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  async function selectDocumentation(path, reveal) {
    const entry = state.docsEntries.find((item) => item.requestPath === path);
    if (!entry) return;
    state.docsSelectedPath = entry.requestPath;
    syncDocumentationSelection();
    const serial = ++state.docsRequestSerial;
    byId("docs-reader").setAttribute("aria-busy", "true");
    byId("docs-content").textContent = "";
    setText("docs-reader-category", humanize(entry.category) + " · " + humanize(entry.evidenceClass));
    setText("docs-reader-title", entry.title);
    setText("docs-reader-summary", entry.summary);
    setText("docs-source", entry.sourcePath);
    setText("docs-review", entry.reviewedOn + " · " + humanize(entry.status));
    setText("docs-evidence", humanize(entry.evidenceClass));
    setText("docs-digest", entry.digest);
    byId("docs-raw-link").href = entry.requestPath;
    docsBadge("docs-reader-status", "◌", "Loading", "loading");
    docsReaderState("loading", "Loading installed source", "Verifying its bytes against the closed manifest digest.");
    try {
      const response = await fetch(entry.requestPath, { credentials: "same-origin", cache: "no-store", headers: { Accept: "text/markdown" } });
      if (!response.ok) throw new Error("documentation_request_failed");
      const content = await response.text();
      const digest = await docsDigest(content);
      if (digest !== entry.digest) throw new Error("documentation_digest_mismatch");
      if (serial !== state.docsRequestSerial) return;
      byId("docs-content").textContent = content;
      byId("docs-reader-state").hidden = true;
      docsBadge("docs-reader-status", "◆", humanize(entry.status), "success");
    } catch (error) {
      if (serial !== state.docsRequestSerial) return;
      docsBadge("docs-reader-status", "!", "Unavailable", "error");
      docsReaderState("error", "Document unavailable", error.message === "documentation_digest_mismatch" ? "Installed bytes did not match the reviewed digest. Nothing was rendered." : "The allowlisted local source could not be loaded. No absence or current truth is inferred.");
    } finally {
      if (serial === state.docsRequestSerial) byId("docs-reader").setAttribute("aria-busy", "false");
    }
    if (reveal && window.matchMedia("(max-width: 1120px)").matches) {
      const reader = byId("docs-reader");
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      reader.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
      reader.focus({ preventScroll: true });
    }
  }

  async function loadDocumentation() {
    state.docsLoaded = false;
    state.docsFailed = false;
    byId("docs-list").setAttribute("aria-busy", "true");
    docsBadge("docs-summary", "◌", "Loading manifest", "loading");
    docsCollectionState("loading", "Loading documentation", "Reading the digest-verified local manifest.", false);
    try {
      const response = await fetch("/docs/manifest.json", { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error("manifest_unavailable");
      const entries = window.HapaDocs.normalize(await response.json());
      if (!entries.length) throw new Error("manifest_invalid");
      state.docsEntries = entries;
      state.docsLoaded = true;
      const categories = [...new Set(entries.map((entry) => entry.category))].sort();
      const select = byId("docs-category");
      select.replaceChildren();
      const allOption = element("option", "", "All categories");
      allOption.value = "all";
      select.append(allOption);
      categories.forEach((category) => {
        const option = element("option", "", humanize(category));
        option.value = category;
        select.append(option);
      });
      renderDocumentationList();
      docsBadge("docs-summary", "◆", entries.length + " verified records", "success");
      const initial = entries.find((entry) => entry.requestPath === "/docs/USER_GUIDE.md") || entries.find((entry) => entry.requestPath === "/docs/README.md") || entries[0];
      await selectDocumentation(initial.requestPath, false);
    } catch (_error) {
      state.docsEntries = [];
      state.docsVisible = [];
      state.docsFailed = true;
      byId("docs-list").replaceChildren();
      setText("docs-count", "0 records");
      docsBadge("docs-summary", "!", "Manifest unavailable", "error");
      docsCollectionState("error", "Documentation unavailable", "The closed local manifest could not be verified. No arbitrary files were discovered.", true);
    } finally {
      byId("docs-list").setAttribute("aria-busy", "false");
    }
  }

  function bindDocumentation() {
    byId("docs-search").addEventListener("input", renderDocumentationList);
    byId("docs-category").addEventListener("change", renderDocumentationList);
    byId("docs-refresh").addEventListener("click", loadDocumentation);
    byId("docs-list").addEventListener("click", (event) => {
      const button = event.target.closest("[data-doc-path]");
      if (button) selectDocumentation(button.dataset.docPath, true);
    });
    byId("docs-list").addEventListener("keydown", (event) => {
      if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter'].includes(event.key)) return;
      const buttons = all("[data-doc-path]", event.currentTarget);
      const current = event.target.closest("[data-doc-path]");
      if (!current || !buttons.length) return;
      if (event.key === "Enter") current.click();
      else {
        let index = buttons.indexOf(current);
        if (event.key === "Home") index = 0;
        else if (event.key === "End") index = buttons.length - 1;
        else index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
        buttons[index].focus();
        selectDocumentation(buttons[index].dataset.docPath, false);
      }
      event.preventDefault();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key !== "/" || byId("docs").hidden || /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return;
      event.preventDefault();
      byId("docs-search").focus();
    });
  }

  function runtime(kind, message) {
    const node = byId("runtime-status");
    node.dataset.state = kind;
    setText("runtime-status-text", message);
  }

  function toast(message, success) {
    const region = byId("toast-region");
    if (success) all(".toast.success", region).forEach((current) => current.remove());
    const node = element("div", success ? "toast hapa-toast success" : "toast hapa-toast");
    node.dataset.intent = success ? "success" : "danger";
    node.setAttribute("role", success ? "status" : "alert");
    node.setAttribute("aria-live", success ? "polite" : "assertive");
    node.setAttribute("aria-atomic", "true");
    node.append(element("span", "toast-message", message));
    if (!success) {
      const dismiss = element("button", "toast-dismiss", "Dismiss");
      dismiss.type = "button";
      dismiss.setAttribute("aria-label", "Dismiss error notification");
      dismiss.addEventListener("click", () => node.remove());
      node.append(dismiss);
    }
    region.append(node);
    if (success) window.setTimeout(() => { if (node.isConnected) node.remove(); }, 6500);
  }

  function newIdempotencyKey(prefix) {
    return prefix + ":" + crypto.randomUUID();
  }

  async function deterministicLessonKey(prefix, lessonId) {
    const input = new TextEncoder().encode(prefix + ":" + lessonId);
    const digest = await crypto.subtle.digest("SHA-256", input);
    const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
    return prefix + ":" + hex;
  }

  function showOnboardingState(kind, heading, message, retry) {
    byId("onboarding").hidden = false;
    byId("app-shell").hidden = true;
    byId("skip-link").href = "#onboarding-main";
    byId("skip-link").textContent = "Skip to onboarding";
    byId("onboarding-form").hidden = true;
    const panel = byId("onboarding-state");
    panel.replaceChildren();
    const symbols = { loading: "◌", empty: "○", error: "!", unauthorized: "×", offline: "◇", retrying: "↻" };
    const symbol = element("span", "state-symbol", symbols[kind] || "◌");
    symbol.setAttribute("aria-hidden", "true");
    const copy = element("div");
    copy.append(element("strong", "", heading), element("p", "", message));
    panel.append(symbol, copy);
    if (retry) {
      const button = element("button", "hapa-button secondary", "Retry profile");
      button.type = "button";
      button.addEventListener("click", load);
      panel.append(button);
    }
    panel.hidden = false;
    byId("onboarding-main").focus({ preventScroll: true });
  }

  function showApplication(profile) {
    state.profile = profile;
    byId("onboarding").hidden = true;
    byId("app-shell").hidden = false;
    byId("skip-link").href = "#main-content";
    byId("skip-link").textContent = "Skip to mission workspace";
    updateProfileControls(profile);
    const active = location.hash.slice(1);
    if (active === "data-foundation" && !state.dataFoundationLoaded) refreshDataFoundation(true);
    if (active === "data-foundation" && !state.currentRefreshLoaded) refreshCurrentRefresh(true);
    if (active === "data-foundation" && !state.currentRefreshJobsLoaded) refreshCurrentRefreshJobs(true);
    if (active === "data-foundation" && !state.wiktionaryAcquisitionLoaded) refreshWiktionaryAcquisition(true);
    if (active === "data-foundation" && !state.wiktionaryAcquisitionJobsLoaded) refreshWiktionaryAcquisitionJobs(true);
    if (active === "opportunities" && !state.opportunityLoaded) refreshOpportunities(true, true);
  }

  function activateView(name, focusMain) {
    const next = VIEWS.has(name) ? name : "today";
    if (next !== "practice" && voiceRuntime.lessonId) disposeVoiceMedia("view_exit", true);
    all("[data-view]").forEach((view) => {
      const active = view.dataset.view === next;
      view.hidden = !active;
      view.classList.toggle("is-active", active);
    });
    all("[data-view-link]").forEach((link) => {
      const active = link.dataset.viewLink === next;
      link.classList.toggle("is-current", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    if (next === "card-plane" && state.authorized) refreshCardPlane(true);
    if (next === "data-foundation" && state.authorized && !state.dataFoundationLoaded) refreshDataFoundation(true);
    if (next === "data-foundation" && state.authorized && !state.currentRefreshLoaded) refreshCurrentRefresh(true);
    if (next === "data-foundation" && state.authorized && !state.currentRefreshJobsLoaded) refreshCurrentRefreshJobs(true);
    if (next === "data-foundation" && state.authorized && !state.wiktionaryAcquisitionLoaded) refreshWiktionaryAcquisition(true);
    if (next === "data-foundation" && state.authorized && !state.wiktionaryAcquisitionJobsLoaded) refreshWiktionaryAcquisitionJobs(true);
    if (next === "opportunities" && state.authorized && !state.opportunityLoaded) refreshOpportunities(true, true);
    if (focusMain) byId("main-content").focus({ preventScroll: true });
  }

  function bindNavigation() {
    all("[data-view-link]").forEach((link) => link.addEventListener("click", (event) => {
      event.preventDefault();
      const name = link.dataset.viewLink;
      history.pushState(null, "", "#" + name);
      activateView(name, false);
    }));
    window.addEventListener("popstate", () => {
      const plan = window.HapaSession.scrubLocation(location, history);
      if (plan.unsafe) {
        state.unsafeBootstrapLocation = true;
        showSessionConnection("Unsafe credential URL removed. Reconnect through the automatic first-party session handshake.", true);
        return;
      }
      activateView(location.hash.slice(1), false);
    });
  }

  async function requestJson(path, options) {
    const response = await fetch(path, Object.assign({
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" }
    }, options || {}));
    let payload = null;
    try { payload = await response.json(); } catch (_error) { payload = null; }
    if (!response.ok) {
      const error = new Error("request_failed");
      error.status = response.status;
      error.code = payload && payload.error && payload.error.code;
      error.detail = payload && payload.error && payload.error.message;
      error.stage = payload && payload.stage;
      throw error;
    }
    return payload || {};
  }

  function dataFoundationApi() {
    return window.HapaDataFoundation && typeof window.HapaDataFoundation.status === "function"
      ? window.HapaDataFoundation
      : null;
  }

  function routePatternMatches(pattern, path) {
    const expected = String(pattern || "").split("/");
    const actual = String(path || "").split("/");
    return expected.length === actual.length && expected.every((part, index) => {
      return /^\{[^}]+\}$/.test(part) ? Boolean(actual[index]) : part === actual[index];
    });
  }

  function dataRouteAvailable(method, path, template) {
    const patterns = [path, template].filter(Boolean);
    return state.routeInventory.some((route) => {
      if (!route || route.method !== method || !String(route.status || "").startsWith("available")) return false;
      return patterns.some((pattern) => route.path === pattern || routePatternMatches(route.path, path) || routePatternMatches(pattern, route.path));
    });
  }

  function opportunityMutationAvailable(path, template) {
    const capability = [path, template].some((pattern) => pattern && state.capabilityPaths.has(pattern));
    return Boolean(navigator.onLine && state.authorized && state.csrf && capability && dataRouteAvailable("POST", path, template));
  }

  function formatFoundationCount(value) {
    return value == null ? "—" : Number(value).toLocaleString();
  }

  function formatFoundationBytes(value) {
    if (value == null) return "Not returned";
    if (value === 0) return "0 B";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    const index = Math.min(units.length - 1, Math.floor(Math.log(value) / Math.log(1024)));
    return (value / Math.pow(1024, index)).toLocaleString([], { maximumFractionDigits: index ? 1 : 0 }) + " " + units[index];
  }

  function dataFoundationState(kind, heading, copy, retry) {
    const root = byId("data-foundation-state");
    const symbols = { loading: "◌", ready: "◆", partial: "◐", stale: "↻", quarantined: "×", empty: "○", error: "!", unauthorized: "×", offline: "◇", unavailable: "×" };
    root.replaceChildren();
    root.dataset.state = kind;
    const symbol = element("span", "state-symbol", symbols[kind] || "○");
    symbol.setAttribute("aria-hidden", "true");
    const body = element("div");
    body.append(element("strong", "", heading), element("p", "", copy));
    root.append(symbol, body);
    if (retry) {
      const control = element("button", "hapa-button secondary", "Retry local truth");
      control.type = "button";
      control.addEventListener("click", () => refreshDataFoundation(false));
      root.append(control);
    }
  }

  function currentRefreshPanelState(kind, copy) {
    const badge = byId("current-refresh-state");
    const symbols = { loading: "◌", ready: "◆", partial: "◐", stale: "↻", error: "!", unauthorized: "×", offline: "◇", unavailable: "○" };
    badge.dataset.state = kind;
    badge.textContent = (symbols[kind] || "○") + " " + copy;
  }

  function compactRefreshId(value) {
    const text = String(value || "");
    return text.length > 42 ? text.slice(0, 24) + "…" + text.slice(-12) : text;
  }

  function renderCurrentRefresh(model, kind, stateCopy) {
    state.currentRefresh = model;
    currentRefreshPanelState(kind || (model ? foundationTruthKind(model) : "unavailable"), stateCopy || (model ? humanize(model.truthStatus) : "Unavailable"));
    setText("current-refresh-records", model ? formatFoundationCount(model.acquisition.verifiedRecords) + " / " + formatFoundationCount(model.acquisition.expectedRecords) + " verified" : "— / 24 verified");
    setText(
      "current-refresh-bytes",
      model
        ? formatFoundationBytes(model.acquisition.verifiedBytes) + " verified + " + formatFoundationBytes(model.acquisition.partialBytes) + " partial of " + formatFoundationBytes(model.acquisition.expectedBytes)
        : "Byte progress unavailable"
    );
    const progress = byId("current-refresh-progress");
    progress.max = model && model.acquisition.expectedBytes > 0 ? model.acquisition.expectedBytes : 1;
    progress.value = model ? Math.min(model.acquisition.downloadedBytes || 0, progress.max) : 0;
    setText("current-refresh-capacity", model ? humanize(model.capacity.receiptState) : "Unavailable");
    setText(
      "current-refresh-capacity-time",
      model
        ? humanize(model.capacity.status) + " · measured " + (model.capacity.measuredAt || "not returned") + " · expires " + (model.capacity.expiresAt || "not returned")
        : "No immutable observation returned"
    );
    setText("current-refresh-snapshots", model ? formatFoundationCount(model.snapshots.productionCount) + " production staged" : "—");
    setText(
      "current-refresh-snapshot-copy",
      model
        ? formatFoundationCount(model.snapshots.syntheticCount) + " synthetic · " + formatFoundationCount(model.snapshots.unsealedStageCount) + " unsealed stages · deep verification stays separate"
        : "Inventory unavailable"
    );
    setText("current-refresh-lineage", model ? humanize(model.lineage.state) : "Unavailable");
    setText(
      "current-refresh-lineage-copy",
      model
        ? (model.lineage.activeSnapshotId ? "Active " + compactRefreshId(model.lineage.activeSnapshotId) : "No active snapshot") + " · " + (model.lineage.previousSnapshotId ? "previous " + compactRefreshId(model.lineage.previousSnapshotId) : "no previous snapshot")
        : "No active or previous snapshot inferred"
    );
    if (model) {
      const labels = { acquisition: "Acquisition", build: "Build", activation: "Activation", rollback: "Rollback" };
      const rows = Object.keys(labels).map((key) => {
        const gate = model.gates[key];
        const reasons = gate.reasonCodes.length ? " — " + gate.reasonCodes.map(humanize).join(", ") : "";
        return labels[key] + " " + humanize(gate.status) + reasons;
      });
      setText("current-refresh-gates", rows.join(" · "));
      setText(
        "current-refresh-boundary",
        model.readOnly && model.stateMutated === false && model.networkUsed === false && model.mutationSurfacesExposed === false
          ? "Verified read-only projection. This status request did not measure capacity, use the network, mutate state, expose acquisition/build controls, or create teaching authority."
          : "The complete read-only boundary was not returned; no operation or current-data authority is inferred."
      );
    } else {
      setText("current-refresh-gates", "Acquisition, build, activation, and rollback gates unavailable.");
      setText("current-refresh-boundary", "Read-only projection unavailable. No capacity, acquisition, snapshot, lineage, or gate state is inferred.");
    }
  }

  async function refreshCurrentRefresh(silent) {
    const api = dataFoundationApi();
    const serial = ++state.currentRefreshRequestSerial;
    const control = byId("current-refresh-refresh");
    control.disabled = true;
    control.setAttribute("aria-busy", "true");
    if (!silent || !state.currentRefreshLoaded) currentRefreshPanelState("loading", "Loading current refresh");
    try {
      if (!state.authorized) {
        state.currentRefreshLoaded = true;
        state.currentRefreshFailed = true;
        renderCurrentRefresh(null, "unauthorized", "Unauthorized");
        return;
      }
      if (!api || typeof api.currentRefresh !== "function" || !dataRouteAvailable("GET", ROUTES.dataFoundationCurrentRefresh, ROUTES.dataFoundationCurrentRefresh)) {
        state.currentRefreshLoaded = true;
        state.currentRefreshFailed = true;
        renderCurrentRefresh(null, "unavailable", "Route unavailable");
        return;
      }
      const model = api.currentRefresh(await requestJson(ROUTES.dataFoundationCurrentRefresh));
      if (serial !== state.currentRefreshRequestSerial) return;
      if (!model) throw new Error("current_refresh_contract_invalid");
      state.currentRefreshLoaded = true;
      state.currentRefreshFailed = false;
      renderCurrentRefresh(model);
    } catch (error) {
      if (serial !== state.currentRefreshRequestSerial) return;
      state.currentRefreshLoaded = true;
      state.currentRefreshFailed = true;
      const unauthorized = error.status === 401 || error.status === 403;
      const offline = !navigator.onLine;
      renderCurrentRefresh(null, unauthorized ? "unauthorized" : offline ? "offline" : "error", unauthorized ? "Unauthorized" : offline ? "Offline" : "Unavailable");
    } finally {
      if (serial === state.currentRefreshRequestSerial) {
        control.disabled = !state.authorized;
        control.removeAttribute("aria-busy");
      }
    }
  }

  function currentRefreshJobActive(job) {
    return Boolean(job && ["requested", "queued", "running", "partial", "cancelling", "recovered"].includes(job.state));
  }

  function currentRefreshJobPath(jobId) {
    return ROUTES.dataFoundationCurrentJobs + "/" + encodeURIComponent(jobId);
  }

  function currentRefreshJobActionPath(jobId) {
    return currentRefreshJobPath(jobId) + "/actions";
  }

  function updateCurrentRefreshJobControls() {
    const job = state.currentRefreshJob;
    const canSubmit = Boolean(
      state.authorized && state.csrf && !state.currentRefreshJobBusy &&
      state.capabilityPaths.has(ROUTES.dataFoundationCurrentJobs) &&
      dataRouteAvailable("POST", ROUTES.dataFoundationCurrentJobs, ROUTES.dataFoundationCurrentJobs)
    );
    byId("current-refresh-job-submit").disabled = !canSubmit || currentRefreshJobActive(job);
    const actionRoute = Boolean(
      job && state.authorized && state.csrf && !state.currentRefreshJobBusy &&
      state.capabilityPaths.has(ROUTES.dataFoundationCurrentJobActionsTemplate) &&
      dataRouteAvailable("POST", currentRefreshJobActionPath(job.id), ROUTES.dataFoundationCurrentJobActionsTemplate)
    );
    byId("current-refresh-job-cancel").disabled = !actionRoute || ["complete", "cancelled"].includes(job && job.state);
    byId("current-refresh-job-resume").disabled = !actionRoute || !["cancelled", "failed", "blocked", "interrupted"].includes(job && job.state);
    byId("current-refresh-job-recover").disabled = !actionRoute || !["running", "cancelling", "interrupted"].includes(job && job.state);
    const fetchSelected = byId("current-refresh-job-operation").value === "fetch";
    byId("current-refresh-network-authority").disabled = !canSubmit || currentRefreshJobActive(job) || !fetchSelected;
    if (!fetchSelected) byId("current-refresh-network-authority").checked = false;
  }

  function renderCurrentRefreshJob(job, kind, message) {
    state.currentRefreshJob = job;
    const badge = byId("current-refresh-job-state");
    const symbols = { requested: "◌", queued: "◌", running: "↻", partial: "◐", cancelling: "↻", cancelled: "×", failed: "!", blocked: "×", interrupted: "!", recovered: "↻", complete: "◆", unavailable: "○", unauthorized: "×", offline: "◇", error: "!" };
    const stateName = kind || (job ? job.state : "unavailable");
    badge.dataset.state = stateName;
    badge.textContent = (symbols[stateName] || "○") + " " + (job ? humanize(job.state) : (message || "No job loaded"));
    const progress = byId("current-refresh-job-progress");
    progress.value = job && job.progress.basisPoints != null ? job.progress.basisPoints : 0;
    if (job) {
      const member = job.progress.totalMembers != null ? " · " + formatFoundationCount(job.progress.completedMembers) + "/" + formatFoundationCount(job.progress.totalMembers) + " members" : "";
      const capacity = job.progress.capacityExpiresAt ? " · capacity expires " + job.progress.capacityExpiresAt : "";
      const failure = job.error ? " · " + humanize(job.error.code) + ": " + job.error.message : "";
      setText("current-refresh-job-detail", humanize(job.operation) + " · version " + job.version + " · " + humanize(job.progress.phase) + member + capacity + failure + " · activation not performed");
    } else {
      setText("current-refresh-job-detail", message || "Protected job ledger has not been read. No queued, running, or complete state is inferred.");
    }
    updateCurrentRefreshJobControls();
  }

  function scheduleCurrentRefreshJobPoll() {
    if (state.currentRefreshJobPoll) window.clearTimeout(state.currentRefreshJobPoll);
    state.currentRefreshJobPoll = null;
    if (currentRefreshJobActive(state.currentRefreshJob) && state.authorized) {
      state.currentRefreshJobPoll = window.setTimeout(() => refreshCurrentRefreshJobs(true), 2000);
    }
  }

  async function refreshCurrentRefreshJobs(silent) {
    const api = dataFoundationApi();
    if (!silent) renderCurrentRefreshJob(null, "unavailable", "Reading protected append-only job ledger…");
    try {
      if (!state.authorized) {
        state.currentRefreshJobsLoaded = true;
        renderCurrentRefreshJob(null, "unauthorized", "Reconnect through the automatic same-origin session. No job state is inferred.");
        return;
      }
      if (!api || typeof api.currentRefreshJobs !== "function" || !dataRouteAvailable("GET", ROUTES.dataFoundationCurrentJobs, ROUTES.dataFoundationCurrentJobs)) {
        renderCurrentRefreshJob(null, "unavailable", "Durable job read route is unavailable.");
        return;
      }
      const listing = api.currentRefreshJobs(await requestJson(ROUTES.dataFoundationCurrentJobs + "?limit=10"));
      if (!listing) throw new Error("current_refresh_job_list_invalid");
      state.currentRefreshJobsLoaded = true;
      renderCurrentRefreshJob(listing.items[0] || null, listing.items.length ? null : "unavailable", listing.items.length ? null : "No durable current-refresh job has been requested.");
    } catch (error) {
      const unauthorized = error.status === 401 || error.status === 403;
      const offline = !navigator.onLine;
      renderCurrentRefreshJob(null, unauthorized ? "unauthorized" : offline ? "offline" : "error", unauthorized ? "Durable job ledger unauthorized." : offline ? "Local service is offline; prior job state is not presented as current." : "Durable job ledger unavailable.");
    } finally {
      scheduleCurrentRefreshJobPoll();
    }
  }

  async function submitCurrentRefreshJob() {
    const operation = byId("current-refresh-job-operation").value;
    const networkAuthorized = byId("current-refresh-network-authority").checked;
    if (operation === "fetch" && !networkAuthorized) {
      toast("Fetch remains blocked until exact pinned Wikimedia HTTPS authority is checked.", false);
      byId("current-refresh-network-authority").focus();
      return;
    }
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.dataFoundationCurrentJobs)) {
      renderCurrentRefreshJob(null, "unauthorized", "A fresh same-origin session and CSRF authority are required.");
      return;
    }
    const control = byId("current-refresh-job-submit");
    state.currentRefreshJobBusy = true;
    updateCurrentRefreshJobControls();
    control.setAttribute("aria-busy", "true");
    const key = newIdempotencyKey("current-refresh-" + operation);
    try {
      const payload = await requestJson(ROUTES.dataFoundationCurrentJobs, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": key },
        body: JSON.stringify({
          operation,
          expected_state: "absent",
          expected_version: 0,
          network_authority: operation === "fetch" ? "allow_exact_wikimedia_https" : "none"
        })
      });
      const job = dataFoundationApi().currentRefreshJob(payload);
      if (!job) throw new Error("current_refresh_job_invalid");
      renderCurrentRefreshJob(job);
      toast("Durable current-refresh job queued. The request no longer owns the work.", true);
    } catch (error) {
      const copy = error.code === "job_conflict" ? "A conflicting current-refresh job is already active. Refresh the ledger before acting." : "Job was not acknowledged. Refresh the ledger before retrying; ambiguous requests are not replayed automatically.";
      renderCurrentRefreshJob(null, error.status === 401 || error.status === 403 ? "unauthorized" : "error", copy);
      toast(copy, false);
    } finally {
      state.currentRefreshJobBusy = false;
      control.removeAttribute("aria-busy");
      updateCurrentRefreshJobControls();
      await refreshCurrentRefreshJobs(true);
    }
  }

  async function controlCurrentRefreshJob(action) {
    const job = state.currentRefreshJob;
    if (!job || state.currentRefreshJobBusy) return;
    if (action === "cancel" && !window.confirm("Cancel this durable job at its next safe phase boundary? A completed build cannot be undone by cancellation.")) return;
    state.currentRefreshJobBusy = true;
    updateCurrentRefreshJobControls();
    const control = byId("current-refresh-job-" + action);
    control.setAttribute("aria-busy", "true");
    try {
      const payload = await requestJson(currentRefreshJobActionPath(job.id), {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": newIdempotencyKey("current-refresh-" + action) },
        body: JSON.stringify({ action, expected_state: job.state, expected_version: job.version })
      });
      const updated = dataFoundationApi().currentRefreshJob(payload);
      if (!updated) throw new Error("current_refresh_job_action_invalid");
      renderCurrentRefreshJob(updated);
      toast("Durable " + action + " transition acknowledged.", true);
    } catch (error) {
      const copy = error.code === "stale_job_state" || error.code === "job_lease_conflict" ? "Job version or lease changed. Refresh before retrying." : "Job action was not acknowledged; no transition is inferred.";
      toast(copy, false);
    } finally {
      state.currentRefreshJobBusy = false;
      control.removeAttribute("aria-busy");
      await refreshCurrentRefreshJobs(true);
      updateCurrentRefreshJobControls();
    }
  }

  function renderWiktionaryAcquisition(model, kind, message) {
    state.wiktionaryAcquisition = model;
    const badge = byId("wiktionary-acquisition-state");
    const stateName = kind || (model ? (model.cohortSealed ? "ready" : model.downloadedBytes ? "partial" : "unavailable") : "unavailable");
    const symbols = { ready: "◆", partial: "◐", unavailable: "○", unauthorized: "×", offline: "◇", error: "!", loading: "◌" };
    badge.dataset.state = stateName;
    badge.textContent = (symbols[stateName] || "○") + " " + (model ? humanize(model.truthState) : (message || "Unavailable"));
    setText("wiktionary-acquisition-members", model ? formatFoundationCount(model.receiptMembers) + " / 18 artifact receipts present" : "— / 18 artifact receipts present");
    setText(
      "wiktionary-acquisition-member-copy",
      model
        ? formatFoundationCount(model.relationReceipts) + " / 6 relation receipts · current deep integrity is recomputed only by verify · " + formatFoundationCount(model.partialMembers) + " partial · " + formatFoundationCount(model.quarantinedMembers) + " quarantined · " + formatFoundationCount(model.missingMembers) + " missing"
        : "Exact publisher SHA-1 and local SHA-256 receipts unavailable"
    );
    setText("wiktionary-acquisition-bytes", model ? formatFoundationBytes(model.downloadedBytes) : "—");
    setText("wiktionary-acquisition-total", model ? "of exact " + formatFoundationBytes(model.expectedBytes) + " locked bytes" : "Expected locked bytes unavailable");
    setText("wiktionary-acquisition-cohort", model ? (model.cohortReceiptPresent ? "Cohort receipt present · current deep integrity not recomputed" : "No cohort receipt") : "Unavailable");
    setText("wiktionary-acquisition-readiness", model ? (model.readiness.ready ? "Ready" : "Blocked") : "Blocked");
    setText(
      "wiktionary-acquisition-blockers",
      model
        ? (model.readiness.blockers.length ? model.readiness.blockers.map(humanize).join(" · ") : "Every production gate satisfied")
        : "Toolchain, builder, capacity, and backup gates unavailable"
    );
    const progress = byId("wiktionary-acquisition-progress");
    progress.max = model && model.expectedBytes ? model.expectedBytes : 1;
    progress.value = model ? model.downloadedBytes : 0;
    setText(
      "wiktionary-acquisition-boundary",
      model
        ? "Receipt presence and current lengths only · run verify for a fresh deep integrity result · attribution and ShareAlike required · no extraction, query, backup, promotion, teaching acceptance, or Card authority is claimed."
        : "Byte custody status unavailable. No acquisition, integrity, query, backup, or readiness state is inferred."
    );
  }

  async function refreshWiktionaryAcquisition(silent) {
    const api = dataFoundationApi();
    const serial = ++state.wiktionaryAcquisitionRequestSerial;
    const control = byId("wiktionary-acquisition-refresh");
    control.disabled = true;
    control.setAttribute("aria-busy", "true");
    if (!silent || !state.wiktionaryAcquisitionLoaded) {
      renderWiktionaryAcquisition(null, "loading", "Loading exact-lock status");
    }
    try {
      if (!state.authorized) {
        state.wiktionaryAcquisitionLoaded = true;
        renderWiktionaryAcquisition(null, "unauthorized", "Unauthorized");
        return;
      }
      if (!api || typeof api.wiktionaryAcquisition !== "function" || !dataRouteAvailable("GET", ROUTES.dataFoundationWiktionary, ROUTES.dataFoundationWiktionary)) {
        state.wiktionaryAcquisitionLoaded = true;
        renderWiktionaryAcquisition(null, "unavailable", "Route unavailable");
        return;
      }
      const model = api.wiktionaryAcquisition(await requestJson(ROUTES.dataFoundationWiktionary));
      if (serial !== state.wiktionaryAcquisitionRequestSerial) return;
      if (!model) throw new Error("wiktionary_acquisition_contract_invalid");
      state.wiktionaryAcquisitionLoaded = true;
      renderWiktionaryAcquisition(model);
    } catch (error) {
      if (serial !== state.wiktionaryAcquisitionRequestSerial) return;
      state.wiktionaryAcquisitionLoaded = true;
      const unauthorized = error.status === 401 || error.status === 403;
      renderWiktionaryAcquisition(null, unauthorized ? "unauthorized" : !navigator.onLine ? "offline" : "error", unauthorized ? "Unauthorized" : !navigator.onLine ? "Offline" : "Unavailable");
    } finally {
      if (serial === state.wiktionaryAcquisitionRequestSerial) {
        control.disabled = !state.authorized;
        control.removeAttribute("aria-busy");
      }
    }
  }

  function wiktionaryAcquisitionJobActive(job) {
    return Boolean(job && ["requested", "queued", "running", "partial", "cancelling", "recovered"].includes(job.state));
  }

  function wiktionaryAcquisitionJobPath(jobId) {
    return ROUTES.dataFoundationWiktionaryJobs + "/" + encodeURIComponent(jobId);
  }

  function wiktionaryAcquisitionJobActionPath(jobId) {
    return wiktionaryAcquisitionJobPath(jobId) + "/actions";
  }

  function updateWiktionaryAcquisitionJobControls() {
    const job = state.wiktionaryAcquisitionJob;
    const canSubmit = Boolean(
      state.authorized && state.csrf && !state.wiktionaryAcquisitionJobBusy &&
      state.capabilityPaths.has(ROUTES.dataFoundationWiktionaryJobs) &&
      dataRouteAvailable("POST", ROUTES.dataFoundationWiktionaryJobs, ROUTES.dataFoundationWiktionaryJobs)
    );
    byId("wiktionary-acquisition-job-submit").disabled = !canSubmit || wiktionaryAcquisitionJobActive(job);
    const actionRoute = Boolean(
      job && state.authorized && state.csrf && !state.wiktionaryAcquisitionJobBusy &&
      state.capabilityPaths.has(ROUTES.dataFoundationWiktionaryJobActionsTemplate) &&
      dataRouteAvailable("POST", wiktionaryAcquisitionJobActionPath(job.id), ROUTES.dataFoundationWiktionaryJobActionsTemplate)
    );
    byId("wiktionary-acquisition-job-cancel").disabled = !actionRoute || ["complete", "cancelled"].includes(job && job.state);
    byId("wiktionary-acquisition-job-resume").disabled = !actionRoute || !["cancelled", "failed", "blocked", "interrupted"].includes(job && job.state);
    byId("wiktionary-acquisition-job-recover").disabled = !actionRoute || !["running", "cancelling", "interrupted"].includes(job && job.state);
    const acquireSelected = byId("wiktionary-acquisition-job-operation").value === "acquire";
    byId("wiktionary-acquisition-network-authority").disabled = !canSubmit || wiktionaryAcquisitionJobActive(job) || !acquireSelected;
    if (!acquireSelected) byId("wiktionary-acquisition-network-authority").checked = false;
  }

  function renderWiktionaryAcquisitionJob(job, kind, message) {
    state.wiktionaryAcquisitionJob = job;
    const badge = byId("wiktionary-acquisition-job-state");
    const symbols = { requested: "◌", queued: "◌", running: "↻", partial: "◐", cancelling: "↻", cancelled: "×", failed: "!", blocked: "×", interrupted: "!", recovered: "↻", complete: "◆", unavailable: "○", unauthorized: "×", offline: "◇", error: "!" };
    const stateName = kind || (job ? job.state : "unavailable");
    badge.dataset.state = stateName;
    badge.textContent = (symbols[stateName] || "○") + " " + (job ? humanize(job.state) : (message || "No job loaded"));
    const progress = byId("wiktionary-acquisition-job-progress");
    progress.value = job && job.progress.basisPoints != null ? job.progress.basisPoints : 0;
    if (job) {
      const member = job.progress.totalMembers != null ? " · " + formatFoundationCount(job.progress.completedMembers) + "/" + formatFoundationCount(job.progress.totalMembers) + " members" : "";
      const capacity = job.progress.capacityExpiresAt ? " · capacity expires " + job.progress.capacityExpiresAt : "";
      const failure = job.error ? " · " + humanize(job.error.code) + ": " + job.error.message : "";
      setText("wiktionary-acquisition-job-detail", humanize(job.operation) + " · version " + job.version + " · " + humanize(job.progress.phase) + member + capacity + failure + " · source bytes remain non-queryable and unbacked-up");
    } else {
      setText("wiktionary-acquisition-job-detail", message || "Protected job ledger has not been read. No queued, running, or complete state is inferred.");
    }
    updateWiktionaryAcquisitionJobControls();
  }

  function scheduleWiktionaryAcquisitionJobPoll() {
    if (state.wiktionaryAcquisitionJobPoll) window.clearTimeout(state.wiktionaryAcquisitionJobPoll);
    state.wiktionaryAcquisitionJobPoll = null;
    if (wiktionaryAcquisitionJobActive(state.wiktionaryAcquisitionJob) && state.authorized) {
      state.wiktionaryAcquisitionJobPoll = window.setTimeout(() => refreshWiktionaryAcquisitionJobs(true), 2000);
    }
  }

  async function refreshWiktionaryAcquisitionJobs(silent) {
    const api = dataFoundationApi();
    if (!silent) renderWiktionaryAcquisitionJob(null, "unavailable", "Reading protected append-only job ledger…");
    try {
      if (!state.authorized) {
        state.wiktionaryAcquisitionJobsLoaded = true;
        renderWiktionaryAcquisitionJob(null, "unauthorized", "Reconnect through the automatic same-origin session. No job state is inferred.");
        return;
      }
      if (!api || typeof api.wiktionaryAcquisitionJobs !== "function" || !dataRouteAvailable("GET", ROUTES.dataFoundationWiktionaryJobs, ROUTES.dataFoundationWiktionaryJobs)) {
        renderWiktionaryAcquisitionJob(null, "unavailable", "Durable acquisition job route is unavailable.");
        return;
      }
      const listing = api.wiktionaryAcquisitionJobs(await requestJson(ROUTES.dataFoundationWiktionaryJobs + "?limit=10"));
      if (!listing) throw new Error("wiktionary_acquisition_job_list_invalid");
      state.wiktionaryAcquisitionJobsLoaded = true;
      renderWiktionaryAcquisitionJob(listing.items[0] || null, listing.items.length ? null : "unavailable", listing.items.length ? null : "No durable Wiktionary acquisition job has been requested.");
    } catch (error) {
      const unauthorized = error.status === 401 || error.status === 403;
      renderWiktionaryAcquisitionJob(null, unauthorized ? "unauthorized" : !navigator.onLine ? "offline" : "error", unauthorized ? "Durable job ledger unauthorized." : !navigator.onLine ? "Local service is offline; prior job state is not presented as current." : "Durable job ledger unavailable.");
    } finally {
      scheduleWiktionaryAcquisitionJobPoll();
    }
  }

  async function submitWiktionaryAcquisitionJob() {
    const operation = byId("wiktionary-acquisition-job-operation").value;
    const networkAuthorized = byId("wiktionary-acquisition-network-authority").checked;
    if (operation === "acquire" && !networkAuthorized) {
      toast("Acquisition remains blocked until exact locked Wikimedia HTTPS authority is checked.", false);
      byId("wiktionary-acquisition-network-authority").focus();
      return;
    }
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.dataFoundationWiktionaryJobs)) {
      renderWiktionaryAcquisitionJob(null, "unauthorized", "A fresh same-origin session and CSRF authority are required.");
      return;
    }
    const control = byId("wiktionary-acquisition-job-submit");
    state.wiktionaryAcquisitionJobBusy = true;
    updateWiktionaryAcquisitionJobControls();
    control.setAttribute("aria-busy", "true");
    try {
      const payload = await requestJson(ROUTES.dataFoundationWiktionaryJobs, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": newIdempotencyKey("wiktionary-acquisition-" + operation) },
        body: JSON.stringify({
          operation,
          expected_state: "absent",
          expected_version: 0,
          network_authority: operation === "acquire" ? "allow_exact_locked_wikimedia_https" : "none"
        })
      });
      const job = dataFoundationApi().wiktionaryAcquisitionJob(payload);
      if (!job) throw new Error("wiktionary_acquisition_job_invalid");
      renderWiktionaryAcquisitionJob(job);
      toast("Durable exact-lock acquisition job queued. The request no longer owns the work.", true);
    } catch (error) {
      const copy = error.code === "job_conflict" ? "A conflicting acquisition job is already active. Refresh the ledger before acting." : "Job was not acknowledged. Refresh the ledger before retrying; ambiguous requests are not replayed automatically.";
      renderWiktionaryAcquisitionJob(null, error.status === 401 || error.status === 403 ? "unauthorized" : "error", copy);
      toast(copy, false);
    } finally {
      state.wiktionaryAcquisitionJobBusy = false;
      control.removeAttribute("aria-busy");
      updateWiktionaryAcquisitionJobControls();
      await refreshWiktionaryAcquisitionJobs(true);
    }
  }

  async function controlWiktionaryAcquisitionJob(action) {
    const job = state.wiktionaryAcquisitionJob;
    if (!job || state.wiktionaryAcquisitionJobBusy) return;
    if (action === "cancel" && !window.confirm("Cancel this durable acquisition job at its next bounded phase boundary? Verified source objects are retained.")) return;
    state.wiktionaryAcquisitionJobBusy = true;
    updateWiktionaryAcquisitionJobControls();
    const control = byId("wiktionary-acquisition-job-" + action);
    control.setAttribute("aria-busy", "true");
    try {
      const payload = await requestJson(wiktionaryAcquisitionJobActionPath(job.id), {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": newIdempotencyKey("wiktionary-acquisition-" + action) },
        body: JSON.stringify({ action, expected_state: job.state, expected_version: job.version })
      });
      const updated = dataFoundationApi().wiktionaryAcquisitionJob(payload);
      if (!updated) throw new Error("wiktionary_acquisition_job_action_invalid");
      renderWiktionaryAcquisitionJob(updated);
      toast("Durable " + action + " transition acknowledged.", true);
    } catch (error) {
      toast(error.code === "stale_job_state" || error.code === "job_lease_conflict" ? "Job version or lease changed. Refresh before retrying." : "Job action was not acknowledged; no transition is inferred.", false);
    } finally {
      state.wiktionaryAcquisitionJobBusy = false;
      control.removeAttribute("aria-busy");
      await refreshWiktionaryAcquisitionJobs(true);
      updateWiktionaryAcquisitionJobControls();
      if (state.wiktionaryAcquisitionJob && state.wiktionaryAcquisitionJob.state === "complete") refreshWiktionaryAcquisition(true);
    }
  }

  function foundationTruthKind(model) {
    const truth = String(model && model.truthStatus || "unavailable").toLocaleLowerCase();
    if (truth.includes("quarantin")) return "quarantined";
    if (truth.includes("stale")) return "stale";
    if (truth.includes("partial") || truth.includes("debt") || truth.includes("blocked")) return "partial";
    if (truth === "unavailable" || truth.includes("unavailable")) return "unavailable";
    return "ready";
  }

  function languageCustodyBadge(copy, kind) {
    const node = element("span", "status-badge", copy);
    node.dataset.state = kind || "idle";
    return node;
  }

  function renderLanguageCustody(row) {
    const card = element("article", "hapa-card language-custody-card");
    card.dataset.cardType = "resource";
    card.dataset.granularity = "mini";
    card.dataset.state = ["quarantined", "stale", "partial", "current-debt"].includes(row.snapshotState) ? "blocked" : row.verified ? "active" : "disabled";
    card.setAttribute("role", "listitem");
    const header = element("header");
    const title = element("strong", "", row.label);
    title.lang = row.code;
    header.append(title, element("code", "", row.code));
    const badges = element("div", "language-custody-badges");
    badges.append(
      languageCustodyBadge(row.local ? "◆ Local" : "○ Local not established", row.local ? "ready" : "unavailable"),
      languageCustodyBadge(row.verified ? "◆ Verified" : "○ Verification not established", row.verified ? "ready" : "unavailable"),
      languageCustodyBadge(row.current ? "◆ Current" : "↓ Current not established", row.current ? "ready" : "warning"),
      languageCustodyBadge(row.historical ? "○ Historical" : "○ Historical status not returned", row.historical ? "historical" : "unavailable")
    );
    if (row.stale || row.snapshotState === "stale") badges.append(languageCustodyBadge("↻ Stale", "stale"));
    if (row.snapshotState === "partial") badges.append(languageCustodyBadge("◐ Partial", "partial"));
    if (row.snapshotState === "current-debt") badges.append(languageCustodyBadge("↓ Current debt", "warning"));
    if (row.snapshotState === "quarantined" || row.quarantinedRows > 0) badges.append(languageCustodyBadge("× Quarantined", "danger"));
    const counts = element("p", "language-custody-counts", "Eligible rows " + formatFoundationCount(row.eligibleRows) + " · quarantined rows " + formatFoundationCount(row.quarantinedRows));
    const provenance = element("footer", "card-provenance");
    provenance.textContent = [row.snapshotId ? "Snapshot " + row.snapshotId : "Snapshot ID not returned", row.revision ? "revision " + row.revision : "revision not returned", row.license ? "license " + row.license : "license not returned"].join(" · ");
    card.append(header, badges, counts, provenance);
    return card;
  }

  function renderDataFoundation(model) {
    state.dataFoundation = model;
    const root = byId("data-foundation-languages");
    root.replaceChildren();
    const languages = model ? model.languages : window.HapaDataFoundation.LANGUAGES.map((item) => ({
      code: item.code, label: item.label, snapshotState: "unavailable", snapshotId: null,
      revision: null, license: null, local: false, verified: false, current: false,
      historical: false, stale: false, eligibleRows: null, quarantinedRows: null
    }));
    languages.forEach((row) => root.append(renderLanguageCustody(row)));
    setText("data-foundation-language-count", (model ? languages.filter((row) => row.verified).length : 0) + " / 6 verified");
    setText("data-foundation-physical-rows", model ? formatFoundationCount(model.corpus.physicalRows) : "—");
    setText("data-foundation-query-state", model ? humanize(model.corpus.queryState) : "Awaiting exact query state");
    setText("data-foundation-direction-coverage", model ? formatFoundationCount(model.coverage.availableDirections) + " / " + formatFoundationCount(model.coverage.directionCount) : "— / —");
    setText("data-foundation-resource-debt", model ? formatFoundationCount(model.coverage.resourceGapDirections) + " resource-gap directions" : "Resource-gap count unavailable");
    setText("data-foundation-disk-state", model ? humanize(model.disk.capacityStatus) : "Unavailable");
    if (model) {
      const disk = model.disk;
      const reclaimable = disk.importantUsageAvailableBytes != null
        ? formatFoundationBytes(disk.importantUsageAvailableBytes) + " important-use available · " + formatFoundationBytes(disk.estimatedReclaimableBytes) + " estimated reclaimable"
        : "important-use/reclaimable unavailable (" + humanize(disk.importantUsageMeasurementStatus) + ")";
      setText(
        "data-foundation-disk-copy",
        formatFoundationBytes(disk.immediatelyFreeBytes) + " immediately free of " + formatFoundationBytes(disk.volumeTotalBytes) +
        " · " + reclaimable +
        " · " + formatFoundationBytes(disk.buildPeakBytes) + " build peak + " + formatFoundationBytes(disk.untouchedReserveBytes) + " reserve" +
        " · measured " + (disk.measuredAt || "time unavailable") + ", expires " + (disk.expiresAt || "unavailable")
      );
    } else {
      setText("data-foundation-disk-copy", "Live capacity fields and receipt expiry not returned");
    }
    const reservations = model ? model.disk.reservations : null;
    const reservationRedactionsVerified = reservations
      ? reservations.pathsRedacted === true &&
        reservations.processIdentitiesRedacted === true &&
        reservations.idempotencyKeysRedacted === true
      : false;
    setText(
      "data-foundation-reservation-state",
      reservations
        ? formatFoundationCount(reservations.liveCount) + " live · " +
          formatFoundationCount(reservations.recoverableCount) + " recoverable"
        : "Unavailable"
    );
    setText(
      "data-foundation-reservation-copy",
      reservations
        ? formatFoundationBytes(reservations.aggregatePeakBytes) + " aggregate peak reserved · " +
          formatFoundationCount(reservations.queuedCount) + " queued (" + humanize(reservations.queuePolicy) + ")" +
          (reservations.latestDenialReason
            ? " · latest denial " + humanize(reservations.latestDenialReason) + " / " + humanize(reservations.latestDenialQueueState)
            : " · no denial recorded") +
          (reservationRedactionsVerified
            ? " · paths, process identities, and idempotency keys redacted"
            : " · redaction proof unavailable; inspect the protected capacity status")
        : "Redacted device lease ledger not returned"
    );
    setText("data-foundation-backup-state", model ? humanize(model.backup.status) : "Unavailable");
    setText("data-foundation-backup-copy", model ? (model.backup.verified === true ? "Verified · " : model.backup.verified === false ? "Not verified · " : "Verification not returned · ") + humanize(model.backup.storageTruth) : "Verification and storage truth not returned");
    setText("data-foundation-science-state", model ? humanize(model.science.status) : "Unavailable");
    setText("data-foundation-science-copy", model ? formatFoundationCount(model.science.candidateCount) + " candidates · " + formatFoundationCount(model.science.resourceGapCount) + " resource gaps · " + humanize(model.science.calibrationStatus) : "Candidate and calibration counts not returned");
    const hybrid = model ? model.hybrid : null;
    byId("hybrid-projection-state").dataset.state = hybrid
      ? (hybrid.ok === false ? "danger" : hybrid.truthStatus)
      : "unavailable";
    setText("hybrid-projection-state", hybrid ? humanize(hybrid.truthStatus) : "Awaiting protected status");
    setText("hybrid-canonical-store", hybrid && hybrid.canonicalStore === "hapa_language_sqlite" ? "SQLite canonical" : "Unavailable");
    setText("hybrid-canonical-copy", hybrid ? "Active fallback " + humanize(hybrid.activeReadFallback) + " · projection authority remains false" : "Canonical authority has not been returned");
    setText("hybrid-elasticsearch-state", hybrid ? humanize(hybrid.elasticsearchStatus) : "Unavailable");
    setText("hybrid-elasticsearch-copy", hybrid ? formatFoundationCount(hybrid.observedDocuments) + " / " + formatFoundationCount(hybrid.expectedDocuments) + " documents · " + formatFoundationCount(hybrid.invalidReceipts) + " invalid receipts" : "No verified shadow receipt returned");
    setText("hybrid-redis-state", hybrid ? humanize(hybrid.redisStatus) : "Unavailable");
    setText("hybrid-overwind-state", hybrid ? humanize(hybrid.overwindStatus) : "Unavailable");
    setText(
      "hybrid-projection-boundary",
      hybrid && hybrid.readOnly === true && hybrid.networkUsed === false && hybrid.stateMutated === false && hybrid.aliasActivationPerformed === false && hybrid.sqliteRemainsCanonical === true && hybrid.acceptedForTeaching === false
        ? "Read-only receipt projection. No socket, state write, alias activation, corpus-authority transfer, or teaching acceptance occurred."
        : "Hybrid safety boundary was not fully returned. SQLite remains the only permitted corpus authority and no projection activation is inferred."
    );
    const jobs = byId("data-foundation-jobs");
    jobs.replaceChildren();
    setText("data-foundation-job-count", model ? model.jobs.length + " jobs" : "— jobs");
    if (!model || !model.jobs.length) {
      jobs.append(element("p", "operator-note", model ? "The protected response returned no managed jobs." : "No job ledger returned."));
    } else {
      model.jobs.forEach((job) => {
        const record = element("article", "data-job-record");
        record.setAttribute("role", "listitem");
        const heading = element("header");
        heading.append(element("strong", "", job.name), languageCustodyBadge(humanize(job.state), job.state));
        record.append(heading, element("p", "", job.copy));
        if (job.progressBasisPoints != null) {
          const progress = element("progress");
          progress.max = 10000;
          progress.value = Math.min(job.progressBasisPoints, 10000);
          progress.setAttribute("aria-label", job.name + " progress");
          record.append(progress);
        }
        record.append(element("code", "", job.receiptId || "Receipt not returned"));
        jobs.append(record);
      });
    }
    if (model) {
      const kind = foundationTruthKind(model);
      const boundary = model.candidateOnly === true && model.acceptedForTeaching === false
        ? "Opportunity outputs remain candidate-only and not accepted for teaching."
        : "Opportunity authority boundary was not fully returned; candidate actions remain locked where required.";
      dataFoundationState(kind, humanize(model.truthStatus), "Protected status loaded. " + boundary, false);
    }
  }

  async function refreshDataFoundation(silent) {
    const api = dataFoundationApi();
    const serial = ++state.dataFoundationRequestSerial;
    byId("data-foundation-refresh").disabled = true;
    if (!silent) dataFoundationState("loading", "Loading data foundation", "Requesting exact local snapshot, corpus, disk, backup, job, and opportunity-science truth.", false);
    if (!state.authorized) {
      state.dataFoundationLoaded = true;
      state.dataFoundationFailed = true;
      renderDataFoundation(null);
      dataFoundationState("unauthorized", "Data foundation unauthorized", "Reconnect through the automatic same-origin session. No local corpus state is inferred.", false);
      return;
    }
    if (!api || !dataRouteAvailable("GET", ROUTES.dataFoundationStatus, ROUTES.dataFoundationStatus)) {
      state.dataFoundationLoaded = true;
      state.dataFoundationFailed = true;
      renderDataFoundation(null);
      dataFoundationState("unavailable", "Data foundation route unavailable", "The local service did not advertise the protected status route. No snapshot, backup, or capacity state is inferred.", false);
      return;
    }
    try {
      const model = api.status(await requestJson(ROUTES.dataFoundationStatus));
      if (serial !== state.dataFoundationRequestSerial) return;
      state.dataFoundationLoaded = true;
      state.dataFoundationFailed = false;
      renderDataFoundation(model);
    } catch (error) {
      if (serial !== state.dataFoundationRequestSerial) return;
      state.dataFoundationLoaded = true;
      state.dataFoundationFailed = true;
      renderDataFoundation(null);
      const unauthorized = error.status === 401 || error.status === 403;
      const offline = !navigator.onLine;
      dataFoundationState(unauthorized ? "unauthorized" : offline ? "offline" : "error", unauthorized ? "Data foundation unauthorized" : offline ? "Data foundation offline" : "Data foundation unavailable", unauthorized ? "Reconnect through the automatic same-origin session. No local corpus state is inferred." : "The protected status read failed. Existing browser content is not presented as current truth.", !unauthorized);
    } finally {
      if (serial === state.dataFoundationRequestSerial) byId("data-foundation-refresh").disabled = !state.authorized;
    }
  }

  function opportunityCollectionState(kind, heading, copy, retry) {
    const root = byId("opportunity-list-state");
    const symbols = { loading: "◌", empty: "○", partial: "◐", stale: "↻", error: "!", unauthorized: "×", offline: "◇", unavailable: "×" };
    root.hidden = false;
    root.dataset.state = kind;
    root.replaceChildren();
    const symbol = element("span", "state-symbol", symbols[kind] || "○");
    symbol.setAttribute("aria-hidden", "true");
    const body = element("div");
    body.append(element("strong", "", heading), element("p", "", copy));
    root.append(symbol, body);
    if (retry) {
      const control = element("button", "hapa-button secondary", "Retry opportunities");
      control.type = "button";
      control.addEventListener("click", () => refreshOpportunities(false, true));
      root.append(control);
    }
  }

  function opportunityLabel(value) {
    const code = String(value || "und");
    const match = window.HapaDataFoundation.LANGUAGES.find((row) => row.code === code);
    return match ? match.label + " · " + code : code;
  }

  function opportunityBoundaryLabels(row) {
    return {
      candidate: row && row.candidateOnly === true ? "○ Candidate only" : "× Candidate-only boundary unverified",
      teaching: row && row.acceptedForTeaching === false ? "× Not accepted for teaching" : "× Teaching boundary unverified",
      publication: row && row.publicationStatus === "not_published" ? "× Not published" : "× Publication boundary " + humanize(row && row.publicationStatus || "unverified")
    };
  }

  function formatBasisPoints(value) {
    return value == null ? "Not returned" : (value / 100).toFixed(1) + "%";
  }

  function opportunityFilters() {
    return {
      source: byId("opportunity-source-filter").value,
      target: byId("opportunity-target-filter").value,
      method: byId("opportunity-method-filter").value,
      domain: byId("opportunity-domain-filter").value,
      status: byId("opportunity-status-filter").value
    };
  }

  function fillOpportunityFilter(id, firstLabel, values) {
    const control = byId(id);
    const prior = control.value;
    control.replaceChildren();
    const first = element("option", "", firstLabel);
    first.value = "all";
    control.append(first);
    [...new Set(values.filter(Boolean))].sort((left, right) => String(left).localeCompare(String(right))).forEach((value) => {
      const option = element("option", "", id.includes("source") || id.includes("target") ? opportunityLabel(value) : humanize(value));
      option.value = value;
      control.append(option);
    });
    control.value = Array.from(control.options).some((option) => option.value === prior) ? prior : "all";
  }

  function populateOpportunityFilters(rows) {
    fillOpportunityFilter("opportunity-source-filter", "All sources", rows.map((row) => row.sourceLanguage));
    fillOpportunityFilter("opportunity-target-filter", "All targets", rows.map((row) => row.targetLanguage));
    fillOpportunityFilter("opportunity-method-filter", "All methods", rows.map((row) => row.method));
    fillOpportunityFilter("opportunity-domain-filter", "All domains", rows.map((row) => row.domain));
    fillOpportunityFilter("opportunity-status-filter", "All statuses", rows.flatMap((row) => [row.truthStatus, row.reviewStatus, row.score && row.score.calibrationStatus, row.resourceGap ? "resource_gap" : null, row.mappingSeed ? "mapping_seed" : null]));
  }

  function opportunityListRecord(row, index, total) {
    const button = element("button", "hapa-card opportunity-list-item");
    button.type = "button";
    button.dataset.cardType = row.resourceGap ? "resource" : "quest";
    button.dataset.granularity = "mini";
    button.dataset.state = row.id === state.opportunitySelectedId ? "selected" : row.resourceGap ? "blocked" : "idle";
    button.dataset.opportunityId = row.id;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", row.id === state.opportunitySelectedId ? "true" : "false");
    button.setAttribute("aria-controls", "opportunity-detail");
    button.setAttribute("aria-posinset", String(index + 1));
    button.setAttribute("aria-setsize", String(total));
    const header = element("header");
    header.append(element("strong", "", row.sourceLanguage + " → " + row.targetLanguage), languageCustodyBadge(row.resourceGap ? "Data repair" : humanize(row.truthStatus), row.resourceGap ? "warning" : "idle"));
    const title = element("span", "opportunity-list-title", row.sourceSenseId || row.id);
    const meta = element("p", "", humanize(row.method) + " · " + humanize(row.domain) + " · " + humanize(row.targetRealization));
    const score = element("div", "opportunity-list-score");
    score.append(element("span", "", "Confidence " + formatBasisPoints(row.score && row.score.scientificConfidenceBasisPoints)), element("span", "", "Value " + formatBasisPoints(row.score && row.score.totalBasisPoints)));
    const boundary = opportunityBoundaryLabels(row);
    const footer = element("footer", "card-provenance", boundary.candidate + " · " + boundary.teaching + " · " + boundary.publication);
    button.append(header, title, meta, score, footer);
    return button;
  }

  function syncOpportunitySelection() {
    all("[data-opportunity-id]", byId("opportunity-list")).forEach((button) => {
      const selected = button.dataset.opportunityId === state.opportunitySelectedId;
      button.setAttribute("aria-selected", selected ? "true" : "false");
      button.dataset.state = selected ? "selected" : button.dataset.cardType === "resource" ? "blocked" : "idle";
    });
  }

  function renderOpportunityList() {
    const api = dataFoundationApi();
    const root = byId("opportunity-list");
    root.replaceChildren();
    const rows = api ? api.filter(state.opportunities, opportunityFilters()) : [];
    state.visibleOpportunities = rows;
    setText("opportunity-count", rows.length + " / " + state.opportunities.length + " results");
    if (!state.opportunityLoaded) {
      opportunityCollectionState("loading", "Loading opportunities", "No candidate, resource gap, score, or queue state is inferred until the protected list route answers.", false);
      return;
    }
    if (state.opportunityFailed) return;
    if (!rows.length) {
      const filtered = state.opportunities.length > 0;
      opportunityCollectionState("empty", filtered ? "No matching opportunities" : "No opportunities returned", filtered ? "Change a filter to inspect the protected candidate queue. No filtered record is hidden as a success." : "The protected list returned no candidates or resource gaps. No lexical-gap claim is inferred.", false);
      return;
    }
    rows.forEach((row, index) => root.append(opportunityListRecord(row, index, rows.length)));
    const truth = String(state.opportunityListing && state.opportunityListing.truthStatus || "").toLocaleLowerCase();
    if (truth.includes("partial") || truth.includes("resource_gap")) {
      opportunityCollectionState("partial", "Partial opportunity projection", "The protected response includes incomplete resource directions or another declared partial state. Listed records retain their individual gates.", false);
    } else if (truth.includes("stale")) {
      opportunityCollectionState("stale", "Stale opportunity projection", "The list response declared stale state. Candidate mutations remain subject to exact detail and expected-version checks.", false);
    } else {
      byId("opportunity-list-state").hidden = true;
    }
  }

  function opportunityFact(label, value) {
    const wrapper = element("div");
    wrapper.append(element("dt", "", label), element("dd", "", value == null || value === "" ? "Not returned" : value));
    return wrapper;
  }

  function opportunityListSection(title, values, emptyCopy) {
    const section = element("section", "opportunity-detail-section");
    section.append(element("h4", "", title));
    const list = element("ul", "plain-list");
    const rows = Array.isArray(values) ? values : [];
    if (rows.length) rows.forEach((value) => list.append(element("li", "", value)));
    else list.append(element("li", "", emptyCopy));
    section.append(list);
    return section;
  }

  function renderOpportunityDetail(model, stateKind, message) {
    const root = byId("opportunity-detail-body");
    root.replaceChildren();
    if (!model) {
      setText("opportunity-detail-title", stateKind === "loading" ? "Loading exact opportunity" : "Choose an opportunity");
      setText("opportunity-detail-summary", message || "No evidence, gap classification, confidence, score, lineage, or action eligibility is inferred without an exact detail response.");
      const panel = element("div", "collection-state");
      panel.dataset.state = stateKind || "empty";
      const symbol = element("span", "state-symbol", stateKind === "loading" ? "◌" : stateKind === "error" ? "!" : stateKind === "unauthorized" ? "×" : "○");
      symbol.setAttribute("aria-hidden", "true");
      const copy = element("div");
      copy.append(element("strong", "", stateKind === "loading" ? "Loading exact detail" : stateKind === "error" ? "Opportunity detail unavailable" : stateKind === "unauthorized" ? "Opportunity detail unauthorized" : "No opportunity selected"), element("p", "", message || "Select a protected list record to inspect its exact evidence and gates."));
      panel.append(symbol, copy);
      root.append(panel);
      updateOpportunityActions();
      return;
    }
    const row = model.opportunity;
    const score = row.score;
    const boundary = opportunityBoundaryLabels(row);
    setText("opportunity-detail-title", row.sourceLanguage + " → " + row.targetLanguage + " opportunity");
    setText("opportunity-detail-summary", row.sourceSenseId || row.id);

    const authority = element("div", "opportunity-detail-authority");
    authority.append(languageCustodyBadge(boundary.candidate, row.candidateOnly === true ? "ready" : "danger"), languageCustodyBadge(boundary.teaching, row.acceptedForTeaching === false ? "ready" : "danger"), languageCustodyBadge(boundary.publication, row.publicationStatus === "not_published" ? "ready" : "danger"));
    root.append(authority);

    if (row.resourceGap) {
      const gap = element("section", "hapa-panel opportunity-gap");
      gap.dataset.intent = "warning";
      gap.append(element("p", "micro-label", "Resource gap · data repair"), element("h4", "", "Missing or incomplete source coverage"), element("p", "", "This record routes to data repair. It is not a translation, lexical-gap finding, or claim that the target language cannot express the source meaning. Marking and drafting are disabled."));
      root.append(gap);
    } else if (row.mappingSeed) {
      const seed = element("section", "hapa-panel opportunity-gap");
      seed.dataset.intent = "warning";
      seed.append(element("p", "micro-label", "Mapping seed"), element("h4", "", "A lead for investigation, not a translation"), element("p", "", "A mapping seed needs aligned sense, usage, counterevidence, calibration, and bilingual review before it can support an expression-opportunity hypothesis."));
      root.append(seed);
    }

    const facts = element("dl", "opportunity-fact-grid");
    facts.append(
      opportunityFact("Opportunity ID", row.id),
      opportunityFact("Direction", opportunityLabel(row.sourceLanguage) + " → " + opportunityLabel(row.targetLanguage)),
      opportunityFact("Method", humanize(row.method) + (row.methodVersion ? " · " + row.methodVersion : "")),
      opportunityFact("Domain", humanize(row.domain)),
      opportunityFact("Realization", humanize(row.targetRealization)),
      opportunityFact("Truth status", humanize(row.truthStatus)),
      opportunityFact("Review status", humanize(row.reviewStatus)),
      opportunityFact("Expected decision version", model.expectedVersion == null ? "Not returned · mutations locked" : String(model.expectedVersion))
    );
    root.append(facts);

    const science = element("section", "opportunity-detail-section");
    science.append(element("h4", "", "Calibration, confidence, and value stay separate"));
    const scienceFacts = element("dl", "opportunity-fact-grid");
    scienceFacts.append(
      opportunityFact("Calibration", score ? humanize(score.calibrationStatus) : "Score receipt not returned"),
      opportunityFact("Scientific confidence", score ? formatBasisPoints(score.scientificConfidenceBasisPoints) : "Not returned"),
      opportunityFact("Learning value", score ? formatBasisPoints(score.totalBasisPoints) : "Not returned"),
      opportunityFact("Uncertainty", score ? formatBasisPoints(score.uncertaintyBasisPoints) : "Not returned"),
      opportunityFact("Rank eligibility", score && score.rankEligible === true ? "Eligible" : score && score.rankEligible === false ? "Excluded" : "Not returned"),
      opportunityFact("Queue route", score ? humanize(score.route) : "Not returned")
    );
    science.append(scienceFacts);
    if (score && score.components.length) {
      const factors = element("div", "opportunity-value-factors");
      score.components.forEach((factor) => {
        const record = element("div");
        record.append(element("span", "", humanize(factor.key)), element("strong", "", formatBasisPoints(factor.value)));
        if (factor.key === "uncertainty") record.dataset.factorRole = "uncertainty";
        if (factor.key === "review_cost") record.dataset.factorRole = "review-cost";
        factors.append(record);
      });
      science.append(factors);
    } else science.append(element("p", "operator-note", "No inspectable value factors were returned; the interface does not invent a score."));
    root.append(science);

    if (score) {
      const gates = score.hardGates;
      root.append(opportunityListSection("Hard gates and exclusions", [
        "Provenance " + (gates.provenanceVerified === true ? "verified" : "not verified"),
        "Rights " + (gates.rightsCleared === true ? "cleared" : "not cleared"),
        "Integrity " + (gates.integrityVerified === true ? "verified" : "not verified"),
        "Resource coverage " + (gates.resourceComplete === true ? "complete" : "incomplete"),
        gates.duplicateOf ? "Duplicate of " + gates.duplicateOf : "No duplicate ID returned",
        gates.supersededBy ? "Superseded by " + gates.supersededBy : "No superseding ID returned"
      ].concat(score.exclusionReasonCodes.map((value) => "Exclusion: " + value)), "No hard-gate receipt returned."));
    }

    root.append(
      opportunityListSection("Lexical and usage evidence", row.evidenceIds, "No evidence IDs returned; marking and drafting remain locked."),
      opportunityListSection("Counterevidence", row.counterevidenceIds, "No counterevidence IDs returned. This is not proof that counterevidence does not exist."),
      opportunityListSection("Evidence and review obligations", row.evidenceObligations, "No typed obligations returned."),
      opportunityListSection("Discovery signals and snapshots", row.signalIds.concat(row.snapshotIds), "No signal or snapshot IDs returned.")
    );

    const lineage = element("section", "opportunity-detail-section");
    lineage.append(element("h4", "", "Lineage and integrity"));
    const lineageFacts = element("dl", "opportunity-fact-grid");
    lineageFacts.append(opportunityFact("Evidence digest", row.evidenceSha256), opportunityFact("Lineage digest", row.lineageSha256), opportunityFact("Score digest", score && score.scoreSha256));
    lineage.append(lineageFacts);
    root.append(lineage);

    const decisionCopy = model.currentDecision
      ? ["Version " + (model.currentDecision.version == null ? "not returned" : model.currentDecision.version), humanize(model.currentDecision.action), humanize(model.currentDecision.status), model.currentDecision.reasonCode || "reason not returned"].join(" · ")
      : "No current curator decision returned.";
    root.append(opportunityListSection("Curator history", [decisionCopy, model.decisionHistoryCount == null ? "History count not returned" : model.decisionHistoryCount + " append-only decisions"], "No decision state returned."));
    const forge = [];
    if (model.forge.route) forge.push("Forge route: " + humanize(model.forge.route));
    if (model.forge.markingAllowed != null) forge.push("Marking allowed: " + (model.forge.markingAllowed ? "yes" : "no"));
    if (model.forge.draftingAllowed != null) forge.push("Drafting allowed: " + (model.forge.draftingAllowed ? "yes" : "no"));
    model.forge.gateResults.forEach((gate) => {
      forge.push("Gate " + humanize(gate.key) + ": " + (gate.passed === true ? "pass" : gate.passed === false ? "blocked" : humanize(gate.status || "unavailable")));
      gate.reasonCodes.forEach((reason) => forge.push("Gate reason: " + reason));
    });
    model.forge.reasonCodes.forEach((item) => forge.push("Reason: " + item));
    model.forge.missingContent.forEach((item) => forge.push("Typed missing content: " + item));
    if (model.markerReceipt) forge.push("Marker receipt: " + (model.markerReceipt.id || "ID not returned") + " · " + humanize(model.markerReceipt.status));
    else forge.push("No marker receipt returned; draft generation remains locked.");
    if (model.draft) {
      forge.push("Draft: " + (model.draft.id || "ID not returned") + " · " + humanize(model.draft.status));
      model.draft.missingContent.forEach((item) => forge.push("Typed missing content: " + item));
    } else forge.push("No candidate draft returned.");
    root.append(opportunityListSection("Candidate Card forge", forge, "No candidate forge state returned."));
    updateOpportunityActions();
  }

  function selectedOpportunityDetail() {
    return state.opportunitySelectedId ? state.opportunityDetails.get(state.opportunitySelectedId) || null : null;
  }

  function opportunityEndpoint(suffix) {
    return ROUTES.opportunities + "/" + encodeURIComponent(state.opportunitySelectedId || "") + "/" + suffix;
  }

  function resetOpportunityAttempts() {
    ["opportunity-triage-submit", "opportunity-mark-submit", "opportunity-draft-submit"].forEach((id) => opportunityMutationAttempts.delete(byId(id)));
  }

  function opportunityFormIdentityValid() {
    const pattern = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/;
    return pattern.test(byId("opportunity-actor").value.trim()) && pattern.test(byId("opportunity-reason-code").value.trim());
  }

  function updateOpportunityActions() {
    const api = dataFoundationApi();
    const model = selectedOpportunityDetail();
    const row = model && model.opportunity;
    const select = byId("opportunity-triage-action");
    Array.from(select.options).forEach((option) => {
      option.disabled = Boolean(row && row.resourceGap && option.value !== "route_data_repair");
    });
    if (row && row.resourceGap && select.value !== "route_data_repair") select.value = "route_data_repair";
    const action = select.value;
    const gates = api && model ? api.actionGates(model, action) : { triage: false, mark: false, draft: false, calibrated: false, hardGates: false, boundary: false, version: false };
    const identity = opportunityFormIdentityValid();
    const triagePath = state.opportunitySelectedId ? opportunityEndpoint("triage") : "";
    const markPath = state.opportunitySelectedId ? opportunityEndpoint("mark") : "";
    const draftPath = state.opportunitySelectedId ? opportunityEndpoint("draft") : "";
    const triageCapability = Boolean(triagePath && opportunityMutationAvailable(triagePath, ROUTES.opportunityTriageTemplate));
    const markCapability = Boolean(markPath && opportunityMutationAvailable(markPath, ROUTES.opportunityMarkTemplate));
    const draftCapability = Boolean(draftPath && opportunityMutationAvailable(draftPath, ROUTES.opportunityDraftTemplate));
    byId("opportunity-triage-submit").disabled = state.opportunityBusy || !identity || !gates.triage || !triageCapability;
    byId("opportunity-mark-submit").disabled = state.opportunityBusy || !identity || !gates.mark || !markCapability;
    byId("opportunity-draft-submit").disabled = state.opportunityBusy || !gates.draft || !draftCapability;

    const gate = byId("opportunity-action-gate");
    let message = "× Select exact detail";
    let stateName = "blocked";
    if (model && !gates.boundary) message = "× Candidate authority boundary unverified";
    else if (model && !gates.version) message = "× Expected version not returned";
    else if (row && row.resourceGap) { message = triageCapability ? "↓ Data repair triage only" : "× Data repair capability unavailable"; stateName = triageCapability ? "warning" : "blocked"; }
    else if (model && !gates.calibrated) { message = "◐ Pair uncalibrated · evidence triage only"; stateName = "warning"; }
    else if (model && !gates.hardGates) message = "× Hard gates incomplete";
    else if (model && !identity) { message = "○ Add actor and reason IDs for triage or marking"; stateName = "warning"; }
    else if (model && (!triageCapability || !markCapability || !draftCapability)) { message = "◐ Partial mutation capability"; stateName = "warning"; }
    else if (model) { message = "◆ Exact candidate gates ready"; stateName = "ready"; }
    gate.textContent = message;
    gate.dataset.state = stateName;
  }

  async function selectOpportunity(id, reveal, focusDetail, force) {
    const api = dataFoundationApi();
    const row = state.opportunities.find((item) => item.id === id);
    if (!api || !row) return;
    state.opportunitySelectedId = id;
    state.opportunityReceipt = null;
    resetOpportunityAttempts();
    syncOpportunitySelection();
    const cached = !force && state.opportunityDetails.get(id);
    if (cached) {
      renderOpportunityDetail(cached);
    } else {
      const serial = ++state.opportunityDetailSerial;
      renderOpportunityDetail(null, "loading", "Requesting the exact protected opportunity, value receipt, decision version, marker receipt, and typed draft obligations.");
      const path = ROUTES.opportunities + "/" + encodeURIComponent(id);
      if (!dataRouteAvailable("GET", path, ROUTES.opportunityDetailTemplate)) {
        renderOpportunityDetail(null, "error", "The local service did not advertise the exact opportunity-detail route. No summary value is promoted to detail truth.");
        return;
      }
      try {
        const model = api.detail(await requestJson(path));
        if (serial !== state.opportunityDetailSerial || state.opportunitySelectedId !== id) return;
        if (!model || model.opportunity.id !== id) throw new Error("invalid_opportunity_detail");
        state.opportunityDetails.set(id, model);
        renderOpportunityDetail(model);
      } catch (error) {
        if (serial !== state.opportunityDetailSerial || state.opportunitySelectedId !== id) return;
        renderOpportunityDetail(null, error.status === 401 || error.status === 403 ? "unauthorized" : "error", error.status === 401 || error.status === 403 ? "Reconnect through the automatic same-origin session. No opportunity detail is inferred." : "The exact detail response failed validation or could not be read. The list summary is not presented as exact detail truth.");
        return;
      }
    }
    const detail = byId("opportunity-detail");
    detail.scrollTop = 0;
    if (focusDetail) detail.focus({ preventScroll: true });
    if (reveal && window.matchMedia("(max-width: 860px)").matches) {
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      detail.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
      detail.focus({ preventScroll: true });
    }
  }

  function resetOpportunityWorkbench(kind, copy) {
    state.opportunityListing = null;
    state.opportunities = [];
    state.visibleOpportunities = [];
    state.opportunitySelectedId = null;
    state.opportunityDetails.clear();
    state.opportunityReceipt = null;
    renderOpportunityList();
    renderOpportunityDetail(null, kind, copy);
    updateOpportunityActions();
  }

  async function refreshOpportunities(silent, preserveSelection) {
    const api = dataFoundationApi();
    const serial = ++state.opportunityRequestSerial;
    const prior = preserveSelection ? state.opportunitySelectedId : null;
    byId("opportunity-refresh").disabled = true;
    if (!silent) opportunityCollectionState("loading", "Loading opportunities", "Requesting the protected candidate and resource-gap projection.", false);
    if (!state.authorized) {
      state.opportunityLoaded = true;
      state.opportunityFailed = true;
      resetOpportunityWorkbench("unauthorized", "Reconnect through the automatic same-origin session. No opportunity queue is inferred.");
      opportunityCollectionState("unauthorized", "Opportunity Lab unauthorized", "Reconnect through the automatic same-origin session. No candidate or resource-gap count is inferred.", false);
      return;
    }
    if (!api || !dataRouteAvailable("GET", ROUTES.opportunities, ROUTES.opportunities)) {
      state.opportunityLoaded = true;
      state.opportunityFailed = true;
      resetOpportunityWorkbench("error", "The protected list route is not advertised. No opportunity detail is inferred.");
      opportunityCollectionState("unavailable", "Opportunity route unavailable", "The local service did not advertise the protected opportunity list. No queue state is inferred.", false);
      return;
    }
    try {
      const listing = api.listing(await requestJson(ROUTES.opportunities));
      if (serial !== state.opportunityRequestSerial) return;
      state.opportunityListing = listing;
      state.opportunities = listing.opportunities;
      state.opportunityLoaded = true;
      state.opportunityFailed = false;
      populateOpportunityFilters(state.opportunities);
      state.opportunitySelectedId = prior && state.opportunities.some((row) => row.id === prior) ? prior : null;
      renderOpportunityList();
      if (state.opportunitySelectedId) await selectOpportunity(state.opportunitySelectedId, false, false, false);
      else if (state.opportunities.length) await selectOpportunity(state.opportunities[0].id, false, false, false);
      else renderOpportunityDetail(null, "empty", "The protected list returned no exact candidate to inspect. No gap or teaching claim is inferred.");
    } catch (error) {
      if (serial !== state.opportunityRequestSerial) return;
      state.opportunityLoaded = true;
      state.opportunityFailed = true;
      const unauthorized = error.status === 401 || error.status === 403;
      const offline = !navigator.onLine;
      resetOpportunityWorkbench(unauthorized ? "unauthorized" : "error", unauthorized ? "Reconnect through the automatic same-origin session. No opportunity detail is inferred." : "The exact list response failed validation or could not be read.");
      opportunityCollectionState(unauthorized ? "unauthorized" : offline ? "offline" : "error", unauthorized ? "Opportunity Lab unauthorized" : offline ? "Opportunity Lab offline" : "Opportunity ledger unavailable", unauthorized ? "Reconnect through the automatic same-origin session. No candidate queue is inferred." : "The protected list read failed. Existing browser content is not presented as current truth.", !unauthorized);
    } finally {
      if (serial === state.opportunityRequestSerial) byId("opportunity-refresh").disabled = !state.authorized;
    }
  }

  function parseOpportunityIds(raw, field) {
    const pattern = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,511}$/;
    const values = [...new Set(String(raw || "").split(/[\s,]+/).map((value) => value.trim()).filter(Boolean))].sort();
    if (values.some((value) => !pattern.test(value))) {
      const error = new Error("invalid_identifier");
      error.userMessage = field + " must contain comma-separated portable IDs.";
      throw error;
    }
    return values;
  }

  function opportunityMutationCommand(kind) {
    const model = selectedOpportunityDetail();
    if (!model || model.expectedVersion == null) throw new Error("opportunity_detail_required");
    const actor = byId("opportunity-actor").value.trim();
    const reason = byId("opportunity-reason-code").value.trim();
    if (kind !== "draft" && !opportunityFormIdentityValid()) {
      const error = new Error("invalid_curator_identity");
      error.userMessage = "Actor ID and reason code must be portable Hapa identifiers.";
      throw error;
    }
    const dryRun = byId("opportunity-dry-run").checked;
    if (kind === "triage") return {
      action: byId("opportunity-triage-action").value,
      reason_code: reason,
      evidence_ids: model.opportunity.evidenceIds.slice(),
      actor_id: actor,
      expected_version: model.expectedVersion,
      occurred_at: new Date().toISOString(),
      extensions: { ui_surface: "opportunity_lab", authority_boundary: "candidate_only_local_private" },
      dry_run: dryRun
    };
    if (kind === "mark") return {
      actor_id: actor,
      expected_version: model.expectedVersion,
      reason_code: reason,
      evidence_ids: model.opportunity.evidenceIds.slice(),
      dry_run: dryRun
    };
    if (!model.markerReceipt || !model.markerReceipt.id) throw new Error("marker_receipt_required");
    const content = {};
    const explanation = byId("opportunity-natural-explanation").value.trim();
    const register = byId("opportunity-register-scope").value.trim();
    const pronunciation = parseOpportunityIds(byId("opportunity-pronunciation-evidence").value, "Pronunciation evidence");
    const contexts = parseOpportunityIds(byId("opportunity-context-evidence").value, "Rights-cleared contexts");
    if (explanation) content.natural_target_explanation = explanation;
    if (pronunciation.length) content.pronunciation_evidence_ids = pronunciation;
    if (contexts.length) content.rights_cleared_context_ids = contexts;
    if (register) content.register_scope = register;
    return { marker_receipt_id: model.markerReceipt.id, content_inputs: content, dry_run: dryRun };
  }

  function renderOpportunityMutationReceipt(payload, kind, dryRun) {
    const api = dataFoundationApi();
    const candidates = [payload && payload.receipt, payload && payload.marker_receipt, payload && payload.draft_receipt, payload && payload.draft && payload.draft.receipt, payload];
    const receipt = candidates.map((value) => api.receipt(value)).find((value) => value && (value.id || value.digest || value.status !== "acknowledged_without_status")) || null;
    state.opportunityReceipt = receipt;
    const root = byId("opportunity-action-state");
    root.replaceChildren();
    const heading = element("strong", "", dryRun ? "Dry run returned · no saved state inferred" : receipt ? humanize(kind) + " receipt returned" : "Response returned without an inspectable canonical receipt");
    root.append(heading);
    if (!receipt) {
      root.append(element("p", "", "No durable decision, marker, draft, publication, or teaching authority is claimed from this response."));
      return;
    }
    const facts = element("dl", "opportunity-receipt-facts");
    facts.append(
      opportunityFact("Receipt ID", receipt.id),
      opportunityFact("Event ID", receipt.eventId),
      opportunityFact("Digest", receipt.digest),
      opportunityFact("Status", humanize(receipt.status)),
      opportunityFact("Replay", receipt.idempotent === true ? "Idempotent replay" : receipt.idempotent === false ? "First acknowledgement" : "Not returned"),
      opportunityFact("Candidate boundary", receipt.candidateOnly === true ? "Candidate only" : "Not returned"),
      opportunityFact("Teaching authority", receipt.acceptedForTeaching === false ? "Not accepted for teaching" : "Not returned"),
      opportunityFact("Publication", receipt.publicationStatus ? humanize(receipt.publicationStatus) : "Not returned")
    );
    root.append(facts);
    if (receipt.missingContent.length) root.append(opportunityListSection("Typed missing evidence", receipt.missingContent, "No typed missing evidence returned."));
  }

  async function submitOpportunityMutation(kind) {
    const controls = { triage: byId("opportunity-triage-submit"), mark: byId("opportunity-mark-submit"), draft: byId("opportunity-draft-submit") };
    const templates = { triage: ROUTES.opportunityTriageTemplate, mark: ROUTES.opportunityMarkTemplate, draft: ROUTES.opportunityDraftTemplate };
    const control = controls[kind];
    if (!control || control.disabled || !state.opportunitySelectedId) return;
    let attempt = opportunityMutationAttempts.get(control);
    try {
      if (!attempt) {
        const body = opportunityMutationCommand(kind);
        attempt = { opportunityId: state.opportunitySelectedId, endpoint: opportunityEndpoint(kind), template: templates[kind], body, key: newIdempotencyKey("opportunity-" + kind) };
        opportunityMutationAttempts.set(control, attempt);
      }
      if (attempt.opportunityId !== state.opportunitySelectedId || !opportunityMutationAvailable(attempt.endpoint, attempt.template)) throw new Error("capability_unavailable");
      state.opportunityBusy = true;
      updateOpportunityActions();
      control.setAttribute("aria-busy", "true");
      byId("opportunity-action-state").replaceChildren(element("p", "", "Submitting an exact " + humanize(kind) + " request. Candidate-only, teaching, and publication gates remain fixed."));
      const payload = await requestJson(attempt.endpoint, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": attempt.key },
        body: JSON.stringify(attempt.body)
      });
      renderOpportunityMutationReceipt(payload, kind, attempt.body.dry_run === true);
      opportunityMutationAttempts.delete(control);
      if (attempt.body.dry_run !== true) {
        state.opportunityDetails.delete(state.opportunitySelectedId);
        await refreshOpportunities(true, true);
      }
    } catch (error) {
      const root = byId("opportunity-action-state");
      root.replaceChildren();
      root.append(element("strong", "", error.status === 409 ? "Expected version changed" : "Opportunity action not acknowledged"), element("p", "", error.userMessage || (error.status === 409 ? "Refresh exact detail before retrying. The visible command remains unsaved." : "No decision, marker, draft, publication, or teaching authority is inferred. Retry reuses the exact idempotency key and body.")));
    } finally {
      state.opportunityBusy = false;
      control.removeAttribute("aria-busy");
      updateOpportunityActions();
    }
  }

  function renderCardPlane(status, failed) {
    state.cardPlaneStatus = status && status.ok === true ? status : null;
    const truth = state.cardPlaneStatus ? state.cardPlaneStatus.truth_state : "unavailable";
    const labels = {
      local_unacknowledged: ["○", "Local unacknowledged", "warning"],
      local_stale: ["!", "Local stale", "danger"],
      acknowledged: ["◆", "Acknowledged", "success"],
      unavailable: ["×", "Unavailable", "danger"]
    };
    const label = labels[truth] || labels.unavailable;
    const badge = byId("card-plane-truth");
    badge.className = "status-badge " + label[2];
    badge.replaceChildren();
    const icon = element("span", "", label[0]);
    icon.setAttribute("aria-hidden", "true");
    badge.append(icon, document.createTextNode(" " + label[1]));
    const headings = {
      local_unacknowledged: "Waiting for strict imported receipts",
      local_stale: "Committed Card content changed after staging",
      acknowledged: "Every current Card revision has an operator-attested receipt",
      unavailable: failed ? "Local Card-plane status unavailable" : "No status returned"
    };
    const copy = {
      local_unacknowledged: "Events may be absent or staged locally. Nothing is described as delivered.",
      local_stale: "Export and stage a new revision before considering the current catalog deliverable.",
      acknowledged: "Acknowledgement means an exact operator-attested import declaring durable Postgres acceptance; producer and durability authenticity are not independently verified.",
      unavailable: "No delivery state is inferred while the protected local status route is unavailable."
    };
    setText("card-plane-state", headings[truth] || headings.unavailable);
    setText("card-plane-state-copy", copy[truth] || copy.unavailable);
    setText("card-plane-events", state.cardPlaneStatus && state.cardPlaneStatus.event_count);
    setText("card-plane-receipts", state.cardPlaneStatus && state.cardPlaneStatus.receipt_count);
    setText("card-plane-quarantine", state.cardPlaneStatus && state.cardPlaneStatus.quarantine_count);
    byId("card-plane-stage").disabled = state.cardPlaneBusy || !state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.cardPlaneStage);
    byId("card-plane-download").disabled = state.cardPlaneBusy || !state.authorized || !advertisedRoute("GET", ROUTES.cardPlaneExport);
    byId("card-plane-refresh").disabled = state.cardPlaneBusy || !state.authorized || !advertisedRoute("GET", ROUTES.cardPlaneStatus);
  }

  function renderCardPlaneDeliveryEligibility(payload, failed) {
    const valid = payload
      && payload.ok === true
      && payload.schema_version === "hapa.language.overwind-card-delivery-eligibility.v1"
      && payload.status === "blocked"
      && Number.isInteger(payload.eligible_event_count)
      && payload.eligible_event_count >= 0;
    state.cardPlaneDeliveryEligibility = valid ? payload : null;
    const eligibility = state.cardPlaneDeliveryEligibility;
    const reviewRequired = eligibility && eligibility.reason_code === "review_required";
    setText(
      "card-plane-delivery-state",
      reviewRequired
        ? "Blocked — reviewer approval required"
        : eligibility
          ? "Blocked — no reviewed event source"
          : failed
            ? "Delivery eligibility unavailable"
            : "No eligibility result returned"
    );
    setText(
      "card-plane-delivery-copy",
      reviewRequired
        ? String(eligibility.review_required_count || 0) + " candidate/inference Cards require explicit reviewer approval before any Overwind delivery can be considered."
        : eligibility
          ? "No reviewed Card event source is eligible for Overwind delivery."
          : "No delivery eligibility or side effect is inferred while the protected read is unavailable."
    );
    setText(
      "card-plane-eligible-events",
      eligibility ? eligibility.eligible_event_count : null
    );
    const effectsClosed = eligibility
      && eligibility.network_attempted === false
      && eligibility.token_loaded === false
      && eligibility.outbox_mutated === false;
    setText(
      "card-plane-delivery-effects",
      effectsClosed
        ? "Network not attempted · token not loaded · outbox unchanged"
        : "No effect state inferred"
    );
  }

  async function refreshCardPlane(silent) {
    if (!state.authorized) {
      renderCardPlane(null, true);
      renderCardPlaneDeliveryEligibility(null, true);
      return;
    }
    const statusAvailable = advertisedRoute("GET", ROUTES.cardPlaneStatus);
    const eligibilityAvailable = advertisedRoute("GET", ROUTES.cardPlaneDeliveryEligibility);
    const results = await Promise.all([
      statusAvailable
        ? requestJson(ROUTES.cardPlaneStatus).then((value) => ({ value })).catch(() => ({ failed: true }))
        : Promise.resolve({ failed: true }),
      eligibilityAvailable
        ? requestJson(ROUTES.cardPlaneDeliveryEligibility).then((value) => ({ value })).catch(() => ({ failed: true }))
        : Promise.resolve({ failed: true })
    ]);
    if (results[0].value) renderCardPlane(results[0].value, false);
    else renderCardPlane(null, true);
    if (results[1].value) renderCardPlaneDeliveryEligibility(results[1].value, false);
    else renderCardPlaneDeliveryEligibility(null, true);
    if ((results[0].failed || results[1].failed) && !silent) {
      toast("Some Card-plane truth could not be refreshed.", false);
    }
  }

  async function stageCardPlane() {
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.cardPlaneStage)) {
      toast("Local Card-plane staging is not advertised for this session.", false);
      return;
    }
    state.cardPlaneBusy = true;
    renderCardPlane(state.cardPlaneStatus, false);
    setText("card-plane-action-state", "Staging immutable events in the dedicated local outbox. No network or sync path is invoked.");
    try {
      const result = await requestJson(ROUTES.cardPlaneStage, {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
          "X-Hapa-CSRF": state.csrf,
          "Idempotency-Key": newIdempotencyKey("card-plane-stage")
        },
        body: "{}"
      });
      setText("card-plane-action-state", String(result.staged || 0) + " new and " + String(result.reused || 0) + " existing events staged locally. Nothing was sent or synced.");
      toast("Card events staged locally; no delivery was attempted.", true);
    } catch (_error) {
      setText("card-plane-action-state", "Local staging failed closed. No delivery was attempted.");
      toast("Card-plane staging failed without a network effect.", false);
    } finally {
      state.cardPlaneBusy = false;
      await refreshCardPlane(true);
    }
  }

  async function downloadCardPlane() {
    if (!state.authorized || !advertisedRoute("GET", ROUTES.cardPlaneExport)) {
      toast("Offline Card-plane export is not advertised for this session.", false);
      return;
    }
    state.cardPlaneBusy = true;
    renderCardPlane(state.cardPlaneStatus, false);
    setText("card-plane-action-state", "Building deterministic offline bytes. No destination service is contacted.");
    try {
      const result = await requestJson(ROUTES.cardPlaneExport);
      const packet = result && result.export;
      if (!packet || typeof packet.package_id !== "string") throw new Error("invalid_export");
      const encoded = JSON.stringify(packet, null, 2) + "\n";
      const url = URL.createObjectURL(new Blob([encoded], { type: "application/json" }));
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "hapa-language-card-plane-" + packet.package_id.slice(-12) + ".json";
      anchor.click();
      URL.revokeObjectURL(url);
      setText("card-plane-action-state", "Offline package prepared. Download is not delivery, sync, or acknowledgement.");
      toast("Offline Card-plane package prepared.", true);
    } catch (_error) {
      setText("card-plane-action-state", "Offline package was not prepared. No delivery was attempted.");
      toast("Card-plane export failed without a network effect.", false);
    } finally {
      state.cardPlaneBusy = false;
      renderCardPlane(state.cardPlaneStatus, false);
    }
  }

  function setSessionConnectionState(kind, message) {
    const node = byId("session-connect-state");
    node.dataset.state = kind;
    node.textContent = message;
  }

  function showSessionConnection(message, failed, focus) {
    const panel = byId("session-connect");
    const retry = byId("session-connect-retry");
    panel.hidden = false;
    setSessionConnectionState(
      failed ? "error" : "working",
      message || "◌ Establishing a bounded local session automatically"
    );
    retry.disabled = state.sessionConnectBusy;
    if (focus) retry.focus({ preventScroll: true });
  }

  function hideSessionConnection() {
    byId("session-connect-retry").disabled = false;
    byId("session-connect").hidden = true;
  }

  async function establishLocalSession(reason) {
    if (sessionBootstrapPromise) return sessionBootstrapPromise;
    state.sessionConnectBusy = true;
    const retry = byId("session-connect-retry");
    retry.disabled = true;
    retry.setAttribute("aria-busy", "true");
    runtime("loading", reason === "recovery" ? "Reconnecting local session" : "Establishing local session");
    showSessionConnection(
      reason === "recovery"
        ? "◌ Re-establishing the protected same-origin session"
        : "◌ Establishing the protected same-origin session automatically",
      false,
      false
    );
    sessionBootstrapPromise = (async () => {
      const payload = await requestJson(ROUTES.sessionBootstrap, {
        method: "POST",
        headers: { Accept: "application/json", "X-Hapa-Bootstrap": "first-party-ui-v1" }
      });
      state.csrf = typeof payload.csrf_token === "string" && payload.csrf_token ? payload.csrf_token : null;
      if (!state.csrf || payload.auth_method !== "same_origin_session") {
        const error = new Error("invalid_session_bootstrap");
        error.code = "invalid_session_bootstrap";
        throw error;
      }
      state.unsafeBootstrapLocation = false;
      setSessionConnectionState("success", "◆ Local session sealed · loading protected local state");
      return payload;
    })();
    try {
      return await sessionBootstrapPromise;
    } catch (error) {
      state.csrf = null;
      showSessionConnection(
        "× Automatic local session connection failed. No browser token was exposed or stored; retry after the loopback service is ready.",
        true,
        true
      );
      throw error;
    } finally {
      sessionBootstrapPromise = null;
      state.sessionConnectBusy = false;
      retry.disabled = false;
      retry.removeAttribute("aria-busy");
    }
  }

  async function reconnectLocalSession() {
    state.authorized = false;
    state.csrf = null;
    try {
      await establishLocalSession("recovery");
      await load(false);
      if (state.authorized) hideSessionConnection();
    } catch (_error) {
      runtime("unauthorized", "Automatic local session unavailable");
      showOnboardingState(
        "unauthorized",
        "Local session unavailable",
        "The loopback first-party handshake did not complete. Retry after confirming the local service is running.",
        true
      );
    }
  }

  function selectedValues(name) {
    return all('input[name="' + name + '"]:checked', byId("onboarding-form")).map((input) => input.value);
  }

  function knownLanguages() {
    const values = selectedValues("known_language").concat(state.customLanguages);
    const seen = new Set();
    return values.filter((value) => {
      const key = value.toLocaleLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  function renderCustomLanguages() {
    const root = byId("custom-language-list");
    root.replaceChildren();
    if (!state.customLanguages.length) {
      root.append(element("p", "", "No custom languages added."));
      return;
    }
    state.customLanguages.forEach((language, index) => {
      const chip = element("span", "language-chip");
      chip.append(element("span", "", language));
      const remove = element("button", "", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", "Remove custom language");
      remove.addEventListener("click", () => {
        state.customLanguages.splice(index, 1);
        state.onboardingKey = null;
        renderCustomLanguages();
      });
      chip.append(remove);
      root.append(chip);
    });
  }

  function addCustomLanguage() {
    const input = byId("custom-language");
    const value = input.value.trim();
    if (!value) {
      input.setCustomValidity("Enter a language name before adding it.");
      input.reportValidity();
      return;
    }
    if (knownLanguages().length >= 12 && !knownLanguages().some((item) => item.toLocaleLowerCase() === value.toLocaleLowerCase())) {
      byId("languages-error").textContent = "A local profile can contain at most 12 language names.";
      byId("languages-error").hidden = false;
      byId("languages-error").focus();
      return;
    }
    input.setCustomValidity("");
    if (!state.customLanguages.some((item) => item.toLocaleLowerCase() === value.toLocaleLowerCase())) state.customLanguages.push(value);
    state.onboardingKey = null;
    input.value = "";
    renderCustomLanguages();
    byId("languages-error").hidden = true;
    input.focus();
  }

  function validateOnboardingStep(step) {
    if (step === 0) {
      const count = knownLanguages().length;
      const valid = count > 0 && count <= 12;
      byId("languages-error").textContent = count > 12 ? "A local profile can contain at most 12 language names." : "Select or add at least one language.";
      byId("languages-error").hidden = valid;
      if (!valid) byId("languages-error").focus();
      return valid;
    }
    if (step === 1) {
      const valid = selectedValues("goal").length > 0;
      byId("goals-error").hidden = valid;
      if (!valid) byId("goals-error").focus();
      return valid;
    }
    if (step === 2) {
      const valid = byId("privacy-acknowledged").checked;
      byId("privacy-error").hidden = valid;
      if (!valid) byId("privacy-error").focus();
      return valid;
    }
    return true;
  }

  function onboardingPayload() {
    const voice = document.querySelector('input[name="voice_preference"]:checked');
    const sync = document.querySelector('input[name="sync_preference"]:checked');
    return {
      learner_id: "learner:local",
      known_languages: knownLanguages(),
      goals: selectedValues("goal"),
      privacy_acknowledged: byId("privacy-acknowledged").checked,
      voice_preference: voice ? voice.value : "not_now",
      sync_preference: sync ? sync.value : "local_only"
    };
  }

  function updateOnboardingReview() {
    const payload = onboardingPayload();
    const goalLabels = {
      notice_meaning_differences: "Notice meaning differences",
      conversation: "Conversation",
      reading_writing: "Reading & writing",
      heritage_reconnection: "Heritage reconnection",
      travel_daily_life: "Travel & daily life",
      teaching_research: "Teaching or research"
    };
    setText("review-languages", payload.known_languages.join(" · "));
    setText("review-goals", payload.goals.map((goal) => goalLabels[goal] || goal).join(" · "));
    setText("review-voice", payload.voice_preference === "ask_if_available" ? "Ask if capability becomes available · no consent granted" : "Keep voice off");
    setText("review-sync", payload.sync_preference === "ask_if_available" ? "Ask if selective sync becomes available · no consent granted" : "Keep profile local only");
  }

  function setOnboardingStep(next, focus) {
    state.onboardingStep = Math.max(0, Math.min(4, next));
    all("[data-onboarding-step]").forEach((step) => { step.hidden = Number(step.dataset.onboardingStep) !== state.onboardingStep; });
    all("[data-step-marker]").forEach((marker) => {
      const number = Number(marker.dataset.stepMarker);
      marker.classList.toggle("is-complete", number < state.onboardingStep);
      if (number === state.onboardingStep) marker.setAttribute("aria-current", "step");
      else marker.removeAttribute("aria-current");
    });
    byId("onboarding-back").disabled = state.onboardingStep === 0;
    byId("onboarding-next").hidden = state.onboardingStep === 4;
    byId("onboarding-next").textContent = state.onboardingStep === 3 ? "Review choices" : "Next";
    byId("onboarding-finish").hidden = state.onboardingStep !== 4;
    setText("step-readout", "Step " + (state.onboardingStep + 1) + " of 5");
    if (state.onboardingStep === 4) updateOnboardingReview();
    if (focus) {
      const legend = document.querySelector('[data-onboarding-step="' + state.onboardingStep + '"] legend');
      if (legend) legend.focus();
    }
  }

  function beginOnboarding() {
    byId("onboarding").hidden = false;
    byId("app-shell").hidden = true;
    byId("onboarding-state").hidden = true;
    byId("onboarding-form").hidden = false;
    byId("skip-link").href = "#onboarding-main";
    byId("skip-link").textContent = "Skip to onboarding";
    state.onboardingKey = null;
    setOnboardingStep(0, true);
  }

  async function finishOnboarding() {
    if (![0, 1, 2, 3].every(validateOnboardingStep)) {
      const invalid = [0, 1, 2].find((step) => !validateOnboardingStep(step));
      setOnboardingStep(invalid < 0 ? 0 : invalid, true);
      return;
    }
    const status = byId("onboarding-save-state");
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.onboard)) {
      status.dataset.state = "error";
      status.textContent = "A fresh authorized local session is required to save this profile.";
      return;
    }
    if (!state.onboardingKey) state.onboardingKey = newIdempotencyKey("onboarding");
    byId("onboarding-finish").disabled = true;
    byId("onboarding-form").setAttribute("aria-busy", "true");
    status.dataset.state = "working";
    status.textContent = "Saving one private profile event…";
    try {
      const result = await requestJson(ROUTES.onboard, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": state.onboardingKey },
        body: JSON.stringify(onboardingPayload())
      });
      status.dataset.state = "success";
      status.textContent = "Private profile saved. Opening today’s mission.";
      showApplication(result.profile);
      renderCards();
      state.recommendationAsOf = new Date().toISOString();
      state.missionPinned = false;
      await refreshRecommendations(false);
      byId("main-content").focus({ preventScroll: true });
    } catch (error) {
      status.dataset.state = "error";
      status.textContent = error.status === 409 ? "This profile is already complete. Refresh to continue." : "The profile was not saved. Review the choices and retry.";
      byId("onboarding-finish").disabled = false;
    } finally {
      byId("onboarding-form").removeAttribute("aria-busy");
    }
  }

  function normalizeCards(payload) {
    if (Array.isArray(payload)) return payload;
    if (payload && Array.isArray(payload.cards)) return payload.cards;
    if (payload && payload.data && Array.isArray(payload.data.cards)) return payload.data.cards;
    return [];
  }

  function normalizeSources(payload) {
    if (Array.isArray(payload)) return payload;
    return payload && Array.isArray(payload.sources) ? payload.sources : [];
  }

  function normalizeClaims(payload) {
    if (Array.isArray(payload)) return payload;
    return payload && Array.isArray(payload.claims) ? payload.claims : [];
  }

  function cardTitle(card) {
    if (typeof card.title === "string") return card.title;
    if (Array.isArray(card.labels) && card.labels[0] && typeof card.labels[0].text === "string") return card.labels[0].text;
    return "Untitled versioned Card";
  }

  function cardCode(card) {
    if (typeof card.candidate_code === "string") return card.candidate_code;
    if (card.scope && typeof card.scope.candidate_code === "string") return card.scope.candidate_code;
    return "CARD";
  }

  function cardId(card) {
    if (typeof card.card_id === "string") return card.card_id;
    if (card.identity && typeof card.identity.global_id === "string") return card.identity.global_id;
    return cardCode(card);
  }

  function cardLanguages(card) {
    return Array.isArray(card.languages) && card.languages.length ? card.languages.join(" · ") : "Unscoped";
  }

  function availability(card) {
    return card.availability && typeof card.availability.state === "string" ? card.availability.state : "candidate";
  }

  function graphKey(card) {
    return cardCode(card).toLocaleUpperCase();
  }

  function words(value) {
    if (value == null) return "";
    if (["string", "number", "boolean"].includes(typeof value)) return String(value);
    if (Array.isArray(value)) return value.map(words).filter(Boolean).join(" · ");
    if (typeof value === "object") return Object.values(value).map(words).filter(Boolean).join(" · ");
    return "";
  }

  function humanize(value) {
    return String(value || "unspecified").replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toLocaleUpperCase());
  }

  function truthFacets(card) {
    if (Array.isArray(card.validation_facets)) return card.validation_facets.map(String);
    if (Array.isArray(card.truth_facets)) return card.truth_facets.map(String);
    return [];
  }

  function claimFacets(claim) {
    return Array.isArray(claim && claim.validation_facets) ? claim.validation_facets.map((facet) => typeof facet === "string" ? facet : facet && facet.facet).filter(Boolean) : [];
  }

  function graphBundleFor(card) {
    return state.graphByCard.get(graphKey(card)) || null;
  }

  function graphObjects(card) {
    const payload = graphBundleFor(card);
    return payload && payload.graph && Array.isArray(payload.graph.objects) ? payload.graph.objects : [];
  }

  function graphLinks(card) {
    const payload = graphBundleFor(card);
    return payload && payload.graph && Array.isArray(payload.graph.links) ? payload.graph.links : [];
  }

  function claimsForCard(card) {
    const payload = graphBundleFor(card);
    return payload ? normalizeClaims(payload.claims) : [];
  }

  function sourceSupportsCard(source, card) {
    const code = graphKey(card).toLocaleLowerCase();
    return Array.isArray(source && source.supports) && source.supports.some((support) => String(support).toLocaleLowerCase().split(/[^a-z0-9]+/).includes(code));
  }

  function sourceId(source) {
    if (source && source.identity && typeof source.identity.global_id === "string") return source.identity.global_id;
    return source && (source.source_id || source.slug_id) ? String(source.source_id || source.slug_id) : "";
  }

  function sourcesForCard(card, detailSources) {
    if (Array.isArray(detailSources)) return detailSources;
    const refs = card && card.graph_refs && Array.isArray(card.graph_refs.source) ? new Set(card.graph_refs.source.map(String)) : new Set();
    return state.sources.filter((source) => refs.has(sourceId(source)) || sourceSupportsCard(source, card));
  }

  function sourceRegistryResolved() {
    return !["unavailable", "unauthorized"].includes(state.sourceStatus);
  }

  function evidenceGaps(card) {
    const gaps = card && card.availability && card.availability.gaps;
    if (!gaps || typeof gaps !== "object") return [];
    return Object.entries(gaps).map(([key, value]) => humanize(key) + ": " + words(value));
  }

  function inspectableDimensionRows(bundle) {
    const projection = bundle && bundle.inspectableDimensions;
    const returned = projection && Array.isArray(projection.dimensions)
      ? new Map(projection.dimensions.map((row) => [row && row.key, row]))
      : new Map();
    return INSPECTABLE_CARD_DIMENSIONS.map((spec) => {
      const source = returned.get(spec.key);
      const status = source && INSPECTABLE_DIMENSION_STATUSES.has(source.status)
        ? source.status
        : "response_unavailable";
      const truth = source && source.truth_labels && typeof source.truth_labels === "object"
        ? source.truth_labels
        : {};
      return {
        key: spec.key,
        label: spec.label,
        status,
        refs: source && Array.isArray(source.refs)
          ? [...new Set(source.refs.filter((value) => typeof value === "string" && value.length <= 1024))]
          : [],
        reason: source && typeof source.reason === "string" && source.reason.trim()
          ? source.reason.slice(0, 1000)
          : "The protected dimension projection is unavailable; no assertion is inferred.",
        fixtureTruth: typeof truth.fixture === "string" ? truth.fixture.slice(0, 96) : "unavailable",
        runtimeTruth: typeof truth.runtime === "string" ? truth.runtime.slice(0, 96) : "response_unavailable",
        teachingTruth: typeof truth.teaching === "string" ? truth.teaching.slice(0, 96) : "candidate_not_accepted_for_teaching"
      };
    });
  }

  function dissentClaims(claims) {
    return normalizeClaims(claims).filter((claim) => {
      const facets = claimFacets(claim).map((facet) => facet.toLocaleLowerCase());
      const relation = String(claim && claim.relation || "").toLocaleLowerCase();
      return facets.includes("disputed") || ["competes_with", "retracts"].some((key) => Array.isArray(claim && claim[key]) && claim[key].length) || /disagree|dispute|compete|retract/.test(relation);
    });
  }

  function normalizeContributions(payload) {
    if (Array.isArray(payload)) return payload;
    return payload && Array.isArray(payload.contributions) ? payload.contributions : [];
  }

  function contributionId(contribution) {
    return contribution && contribution.contribution_id ? String(contribution.contribution_id) : "";
  }

  function splitContributionList(value) {
    const seen = new Set();
    return String(value || "").split(/[\n,]+/).map((item) => item.trim()).filter((item) => {
      const key = item.toLocaleLowerCase();
      if (!item || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  function contributionValue(id) {
    const control = byId(id);
    return control ? String(control.value || "").trim() : "";
  }

  function contributionScope() {
    return {
      languages: splitContributionList(contributionValue("contribution-languages")),
      regions: splitContributionList(contributionValue("contribution-regions")),
      communities: splitContributionList(contributionValue("contribution-communities")),
      age_groups: splitContributionList(contributionValue("contribution-age-groups")),
      registers: splitContributionList(contributionValue("contribution-registers")),
      interaction_contexts: splitContributionList(contributionValue("contribution-interaction-contexts")),
      media: splitContributionList(contributionValue("contribution-media")),
      time: {
        from: contributionValue("contribution-time-from") || null,
        to: contributionValue("contribution-time-to") || null
      }
    };
  }

  function contributionExtensions() {
    const raw = contributionValue("contribution-extensions");
    if (!raw) return {};
    let parsed;
    try { parsed = JSON.parse(raw); }
    catch (_error) {
      const error = new Error("extensions_invalid_json");
      error.userMessage = "Extensions must be valid JSON.";
      throw error;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      const error = new Error("extensions_not_object");
      error.userMessage = "Extensions must be a JSON object, not a list or scalar.";
      throw error;
    }
    return parsed;
  }

  function contributionCommand() {
    const card = state.selectedBundle && state.selectedBundle.card || state.cards[state.selectedIndex];
    if (!card) {
      const error = new Error("card_required");
      error.userMessage = "Choose a Card before building a contribution.";
      throw error;
    }
    const statement = contributionValue("contribution-statement");
    const objectId = contributionValue("contribution-object-id");
    const objectValue = contributionValue("contribution-object-value") || statement;
    const scope = contributionScope();
    const sourceIds = splitContributionList(contributionValue("contribution-source-ids"));
    const license = contributionValue("contribution-license") || "unspecified_review_required";
    const claimObject = {
      kind: contributionValue("contribution-object-kind") || "statement",
      id: objectId || null,
      value: objectValue || null
    };
    return {
      card_id: cardCode(card),
      author_id: contributionValue("contribution-author"),
      proposal: {
        schema_version: "hapa.language.contribution-proposal.v1",
        kind: contributionValue("contribution-kind") || "example",
        status: "candidate_proposal",
        statement,
        author: {
          actor_id: contributionValue("contribution-author"),
          attribution_mode: "named_or_public_pseudonym"
        },
        claim: {
          subject_id: contributionValue("contribution-subject"),
          relation: contributionValue("contribution-relation") || "candidate_statement",
          object: claimObject
        },
        scope,
        evidence: {
          references: splitContributionList(contributionValue("contribution-evidence-refs")),
          source_ids: sourceIds,
          note: contributionValue("contribution-evidence-note")
        },
        rights: {
          license,
          rights_note: contributionValue("contribution-rights-note"),
          consent_note: contributionValue("contribution-consent-note")
        },
        confidence: {
          value: Number(contributionValue("contribution-confidence") || 0),
          basis: contributionValue("contribution-confidence-basis"),
          uncertainty: contributionValue("contribution-uncertainty")
        },
        dissent: {
          note: contributionValue("contribution-dissent"),
          competes_with: splitContributionList(contributionValue("contribution-competes-with"))
        },
        authority_boundary: "independent_review_required",
        extensions: contributionExtensions()
      },
      scope,
      source_ids: sourceIds,
      license
    };
  }

  function contributionPrivacyIssues(value, path, issues) {
    const found = issues || [];
    const location = path || "proposal";
    if (Array.isArray(value)) {
      value.forEach((item, index) => contributionPrivacyIssues(item, location + "[" + index + "]", found));
      return found;
    }
    if (value && typeof value === "object") {
      Object.entries(value).forEach(([key, child]) => {
        const normalized = key.trim().replace(/([a-z0-9])([A-Z])/g, "$1_$2").replace(/[\s-]+/g, "_").toLocaleLowerCase();
        const readableKey = normalized.replace(/_/g, " ");
        const keyMatchesPrivatePattern = CONTRIBUTION_PRIVATE_PATTERNS.some((rule) => {
          rule.pattern.lastIndex = 0;
          if (rule.pattern.test(normalized)) return true;
          rule.pattern.lastIndex = 0;
          return rule.pattern.test(readableKey);
        });
        if (CONTRIBUTION_PRIVATE_KEYS.has(normalized) || keyMatchesPrivatePattern) found.push(location + "." + key + " uses a prohibited private field");
        contributionPrivacyIssues(child, location + "." + key, found);
      });
      return found;
    }
    if (typeof value === "string") CONTRIBUTION_PRIVATE_PATTERNS.forEach((rule) => {
      rule.pattern.lastIndex = 0;
      if (rule.pattern.test(value)) found.push(location + " contains " + rule.label);
    });
    return found;
  }

  function canonicalContributionJson(value) {
    if (Array.isArray(value)) return "[" + value.map(canonicalContributionJson).join(",") + "]";
    if (value && typeof value === "object") return "{" + Object.keys(value).sort().map((key) => JSON.stringify(key) + ":" + canonicalContributionJson(value[key])).join(",") + "}";
    return JSON.stringify(value);
  }

  async function contributionIdempotencyKey(serialized) {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(serialized));
    const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
    return "contribution-propose:" + hex;
  }

  function contributionStudioReady() {
    return Boolean(
      state.authorized && state.csrf && state.capabilityPaths.has(ROUTES.contributionPropose) &&
      advertisedRoute("GET", ROUTES.contributions) &&
      (state.selectedBundle && state.selectedBundle.card || state.cards[state.selectedIndex])
    );
  }

  function setContributionSubmitState(message, kind) {
    const node = byId("contribution-submit-state");
    node.textContent = message;
    node.dataset.state = kind || "idle";
  }

  function updateContributionFormState() {
    const form = byId("contribution-form");
    const submit = byId("contribution-submit");
    const warning = byId("contribution-privacy-warning");
    let issues = [];
    let parseMessage = "";
    if (!byId("contribution-fields").disabled) {
      try { issues = contributionPrivacyIssues(contributionCommand()); }
      catch (error) { parseMessage = error.userMessage || "Complete the proposal before saving."; }
    }
    if (issues.length || parseMessage) {
      warning.hidden = false;
      setText("contribution-privacy-copy", parseMessage || issues.slice(0, 3).join(" · "));
    } else {
      warning.hidden = true;
    }
    const ready = contributionStudioReady();
    const complete = ready && form.checkValidity() && !issues.length && !parseMessage;
    submit.disabled = !complete;
    if (!ready) return;
    if (parseMessage) setContributionSubmitState(parseMessage, "error");
    else if (issues.length) setContributionSubmitState("Privacy gate blocked the candidate. Remove the flagged material.", "error");
    else if (!form.checkValidity()) setContributionSubmitState("Complete the required attribution, claim, and acknowledgements.", "idle");
    else setContributionSubmitState("Ready to save. Repeating this exact proposal safely reuses its deterministic key.", "ready");
  }

  function updateContributionAvailability() {
    const canRead = state.authorized && advertisedRoute("GET", ROUTES.contributions);
    const canWrite = contributionStudioReady();
    byId("contribution-fields").disabled = !canWrite;
    byId("contribution-refresh").disabled = !canRead;
    const node = byId("contribution-availability");
    node.dataset.state = canWrite ? "ready" : canRead ? "read-only" : state.authorized ? "unavailable" : "unauthorized";
    node.replaceChildren();
    const symbol = element("span", "", canWrite ? "◆" : canRead ? "◐" : "×");
    symbol.setAttribute("aria-hidden", "true");
    let copy = "Contribution routes are unavailable; no draft is treated as saved.";
    if (!state.authorized) copy = "Reconnect to inspect or save private candidate proposals.";
    else if (canWrite) copy = "Protected read and propose routes are ready. CSRF and capability checks passed.";
    else if (canRead && !state.csrf) copy = "Read-only ledger available. Relaunch or reconnect for page-scoped mutation authority.";
    else if (canRead) copy = "Read-only ledger available. The service did not advertise the complete propose capability.";
    node.append(symbol, element("span", "", copy));
    updateContributionFormState();
  }

  function prefillContributionField(id, nextValue) {
    const control = byId(id);
    if (!control) return;
    const previousPrefill = control.dataset.cardPrefill || "";
    if (!control.value || control.value === previousPrefill) control.value = nextValue;
    control.dataset.cardPrefill = nextValue;
  }

  function populateContributionContext(card) {
    if (!card) {
      setText("contribution-context-title", "No Card selected");
      setText("contribution-card-code", "SESSION REQUIRED");
      ["contribution-card-id", "contribution-card-languages", "contribution-card-version", "contribution-card-claims", "contribution-card-sources", "contribution-card-gaps"].forEach((id) => setText(id, "—"));
      byId("contribution-context-references").replaceChildren();
      updateContributionAvailability();
      return;
    }
    const claims = claimsForCard(card);
    const sources = sourcesForCard(card);
    const gaps = evidenceGaps(card);
    const sourceRefs = new Set(sources.map(sourceId).filter(Boolean));
    const graphSourceRefs = card.graph_refs && Array.isArray(card.graph_refs.source) ? card.graph_refs.source : [];
    graphSourceRefs.forEach((ref) => sourceRefs.add(String(ref)));
    const claimRefs = card.graph_refs && Array.isArray(card.graph_refs.claim) ? card.graph_refs.claim.map(String) : [];
    setText("contribution-context-title", cardTitle(card));
    setText("contribution-card-code", cardCode(card));
    setText("contribution-card-id", cardId(card));
    setText("contribution-card-languages", cardLanguages(card));
    setText("contribution-card-version", card.version || card.content_version || card.identity && card.identity.version || "Not supplied");
    setText("contribution-card-claims", claims.length + (state.selectedBundle && state.selectedBundle.claimsResolved ? " inspectable" : " known"));
    setText("contribution-card-sources", sourceRefs.size + " referenced");
    setText("contribution-card-gaps", gaps.length ? gaps.length + " visible" : "None returned; not proof of completeness");
    byId("contribution-card-truth").textContent = "◐ " + humanize(availability(card));
    const referenceRoot = byId("contribution-context-references");
    referenceRoot.replaceChildren();
    if (sourceRefs.size) [...sourceRefs].sort().forEach((ref) => referenceRoot.append(element("span", "context-reference", ref)));
    else referenceRoot.append(element("p", "", "No source references returned for this Card."));
    const languages = Array.isArray(card.languages) ? card.languages.map(words).filter(Boolean).join(", ") : "";
    prefillContributionField("contribution-subject", cardId(card));
    prefillContributionField("contribution-languages", languages);
    prefillContributionField("contribution-source-ids", [...sourceRefs].join(", "));
    prefillContributionField("contribution-evidence-refs", claimRefs.join(", "));
    updateContributionAvailability();
  }

  function contributionDate(value) {
    if (!value) return "Not supplied";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString();
  }

  function setContributionLedgerState(kind, title, copy) {
    const panel = byId("contribution-ledger-state");
    panel.hidden = false;
    panel.dataset.state = kind;
    panel.replaceChildren();
    const symbol = element("span", "state-symbol", kind === "loading" ? "◌" : kind === "empty" ? "○" : kind === "unauthorized" ? "×" : "!");
    symbol.setAttribute("aria-hidden", "true");
    const text = element("div");
    text.append(element("strong", "", title), element("p", "", copy));
    panel.append(symbol, text);
  }

  function renderContributionReceipt(contribution) {
    const root = byId("contribution-receipt-facts");
    root.replaceChildren();
    if (!contribution) {
      setText("contribution-receipt-title", "No proposal selected");
      setText("contribution-receipt-copy", "Save or select a candidate to inspect its private status and receipt. A list record without a current-page receipt is labeled honestly.");
      return;
    }
    const proposal = contribution.proposal && typeof contribution.proposal === "object" ? contribution.proposal : {};
    const receiptState = state.contributionReceipt && state.contributionReceipt.contributionId === contributionId(contribution) ? state.contributionReceipt.receipt : null;
    setText("contribution-receipt-title", (proposal.kind ? humanize(proposal.kind) : "Candidate proposal") + " · " + (contribution.candidate_code || "Card"));
    setText("contribution-receipt-copy", proposal.statement || "No candidate statement was returned. The interface does not infer one.");
    const facts = [
      ["Contribution ID", contributionId(contribution)],
      ["Status", humanize(contribution.status || "proposed")],
      ["Candidate marker", humanize(proposal.status || "proposed")],
      ["Teaching authority", contribution.accepted_for_teaching === true ? "Reported granted" : "No — independent review required"],
      ["Version", contribution.version == null ? "Not supplied" : contribution.version],
      ["Attribution", contribution.author_id || proposal.author && proposal.author.actor_id || "Not supplied"],
      ["License", contribution.license || proposal.rights && proposal.rights.license || "Not supplied"],
      ["Created", contributionDate(contribution.created_at)],
      ["Receipt", receiptState ? (receiptState.idempotent ? "Replay confirmed" : "First write acknowledged") : "Not retained after page reload"],
      ["Event ID", receiptState && receiptState.event_id || "Not available in list response"],
      ["Digest", receiptState && receiptState.digest || "Not available in list response"],
      ["Operation", receiptState && receiptState.operation || "Not available in list response"],
      ["Partition", receiptState && receiptState.partition || "Private list record"]
    ];
    facts.forEach(([label, value]) => {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value || "—"));
      root.append(row);
    });
  }

  function selectContribution(id, focusReceipt) {
    const contribution = state.contributions.find((item) => contributionId(item) === id) || null;
    state.contributionSelectedId = contribution ? id : null;
    all(".contribution-list-item", byId("contribution-list")).forEach((button) => {
      const selected = button.dataset.contributionId === state.contributionSelectedId;
      button.setAttribute("aria-selected", selected ? "true" : "false");
      button.tabIndex = selected ? 0 : -1;
    });
    renderContributionReceipt(contribution);
    if (contribution && focusReceipt && matchMedia("(max-width: 860px)").matches) {
      const receipt = byId("contribution-receipt");
      receipt.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      receipt.focus({ preventScroll: true });
    }
  }

  function renderContributionLedger(payload, error) {
    const root = byId("contribution-list");
    root.replaceChildren();
    root.setAttribute("aria-busy", "false");
    if (error) {
      state.contributions = [];
      setContributionLedgerState(error.status === 401 || error.status === 403 ? "unauthorized" : navigator.onLine ? "error" : "offline", error.status === 401 || error.status === 403 ? "Contribution ledger unauthorized" : navigator.onLine ? "Proposal ledger unavailable" : "Offline", "Retry the protected read route. No proposal state is inferred from an unavailable response.");
      renderContributionReceipt(null);
      renderGovernanceTargets();
      return;
    }
    state.contributions = normalizeContributions(payload).slice().sort((left, right) => String(right.created_at || "").localeCompare(String(left.created_at || "")));
    if (!state.contributions.length) {
      setContributionLedgerState("empty", "No candidate proposals", "The protected ledger returned an empty list. Saving a candidate will create a private, review-pending record.");
      state.contributionSelectedId = null;
      renderContributionReceipt(null);
      renderGovernanceTargets();
      return;
    }
    byId("contribution-ledger-state").hidden = true;
    state.contributions.forEach((contribution, index) => {
      const proposal = contribution.proposal && typeof contribution.proposal === "object" ? contribution.proposal : {};
      const button = element("button", "contribution-list-item");
      button.type = "button";
      button.id = "contribution-option-" + index;
      button.dataset.contributionId = contributionId(contribution);
      button.setAttribute("role", "option");
      button.setAttribute("aria-controls", "contribution-receipt");
      button.append(
        element("span", "proposal-kind", humanize(proposal.kind || "candidate")),
        element("strong", "", proposal.statement || contribution.candidate_code || "Candidate proposal"),
        element("span", "proposal-meta", (contribution.candidate_code || "Card") + " · " + humanize(contribution.status || "proposed") + " · " + contributionDate(contribution.created_at))
      );
      root.append(button);
    });
    const selectedExists = state.contributions.some((item) => contributionId(item) === state.contributionSelectedId);
    selectContribution(selectedExists ? state.contributionSelectedId : contributionId(state.contributions[0]), false);
    renderGovernanceTargets();
  }

  async function refreshContributions(silent) {
    if (!state.authorized || !advertisedRoute("GET", ROUTES.contributions)) {
      renderContributionLedger(null, { status: state.authorized ? 404 : 401 });
      return;
    }
    byId("contribution-list").setAttribute("aria-busy", "true");
    setContributionLedgerState("loading", "Loading proposals", "Requesting the protected private candidate ledger.");
    try { renderContributionLedger(await requestJson(ROUTES.contributions), null); }
    catch (error) {
      renderContributionLedger(null, error);
      if (!silent) toast("The proposal ledger is unavailable; no contribution state was inferred.", false);
    }
  }

  async function submitContribution() {
    const form = byId("contribution-form");
    if (!contributionStudioReady()) {
      setContributionSubmitState("Protected read, propose, session, and CSRF authority are all required.", "error");
      toast("Contribution proposal authority is unavailable.", false);
      return;
    }
    if (!form.checkValidity()) {
      form.reportValidity();
      setContributionSubmitState("Complete the required attribution, claim, and acknowledgements.", "error");
      return;
    }
    let command;
    try { command = contributionCommand(); }
    catch (error) {
      setContributionSubmitState(error.userMessage || "The proposal could not be constructed.", "error");
      updateContributionFormState();
      return;
    }
    const issues = contributionPrivacyIssues(command);
    if (issues.length) {
      updateContributionFormState();
      byId("contribution-privacy-warning").focus({ preventScroll: false });
      return;
    }
    const serialized = canonicalContributionJson(command);
    const button = byId("contribution-submit");
    button.disabled = true;
    form.setAttribute("aria-busy", "true");
    setContributionSubmitState("Saving the exact minimized candidate…", "working");
    let outcome = null;
    try {
      const key = await contributionIdempotencyKey(serialized);
      state.contributionAttempt = { serialized, key };
      const payload = await requestJson(ROUTES.contributionPropose, {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
          "X-Hapa-CSRF": state.csrf,
          "Idempotency-Key": key
        },
        body: serialized
      });
      const contribution = payload && payload.contribution;
      if (!contribution) throw new Error("contribution_missing");
      const existing = state.contributions.filter((item) => contributionId(item) !== contributionId(contribution));
      state.contributions = [contribution].concat(existing);
      state.contributionSelectedId = contributionId(contribution);
      state.contributionReceipt = { contributionId: contributionId(contribution), receipt: payload.receipt || null };
      renderContributionLedger({ contributions: state.contributions }, null);
      const replayed = Boolean(payload.receipt && payload.receipt.idempotent);
      outcome = { message: replayed ? "Replay confirmed. The stable key returned the original candidate receipt without duplication." : "Private candidate saved. Independent review remains required.", kind: "success" };
      toast(replayed ? "Candidate replay confirmed without duplication." : "Private candidate proposal saved.", true);
      byId("contribution-receipt").focus({ preventScroll: true });
    } catch (error) {
      const privacy = error.code === "private_field_forbidden" || error.code === "promotion_forbidden";
      outcome = { message: privacy ? "The service rejected prohibited private or promotion material. Remove it and retry." : error.status === 409 ? "The candidate conflicts with current service state. Inspect and retry without changing the original attempt." : "Candidate not acknowledged. Your visible form remains available for a safe retry.", kind: "error" };
      toast("Candidate proposal was not acknowledged; no saved state is claimed.", false);
    } finally {
      form.removeAttribute("aria-busy");
      updateContributionFormState();
      if (outcome) setContributionSubmitState(outcome.message, outcome.kind);
    }
  }

  function governanceApi() {
    return window.HapaGovernance && typeof window.HapaGovernance.listing === "function" ? window.HapaGovernance : null;
  }

  const GOVERNANCE_SCOPE_IDS = Object.freeze({
    languages: "languages",
    regions: "regions",
    communities: "communities",
    age_groups: "age-groups",
    registers: "registers",
    interaction_contexts: "interaction-contexts",
    media: "media"
  });

  function governanceSelectedCase() {
    return state.governanceCases.find((item) => item.id === state.governanceSelectedId) || null;
  }

  function governanceMutationReady(endpoint, requireCases) {
    const api = governanceApi();
    if (!api) return false;
    return api.mutationReady({
      authorized: state.authorized,
      csrf: state.csrf,
      capabilityPaths: state.capabilityPaths,
      routes: state.routeInventory
    }, endpoint, requireCases ? ROUTES.governanceCases : null);
  }

  function governanceCanRead() {
    const api = governanceApi();
    return Boolean(api && state.authorized && api.routeAvailable(state.routeInventory, "GET", ROUTES.governanceCases));
  }

  function governanceSetFormState(id, message, kind) {
    const node = byId(id);
    node.textContent = message;
    node.dataset.state = kind || "idle";
  }

  function governanceParseObject(raw, label) {
    if (!String(raw || "").trim()) return {};
    let value;
    try { value = JSON.parse(raw); }
    catch (_error) {
      const error = new Error("invalid_json");
      error.userMessage = label + " must be valid JSON.";
      throw error;
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      const error = new Error("json_object_required");
      error.userMessage = label + " must be a JSON object.";
      throw error;
    }
    return value;
  }

  function governanceScope(prefix) {
    const value = {};
    Object.entries(GOVERNANCE_SCOPE_IDS).forEach(([field, suffix]) => {
      value[field] = splitContributionList(contributionValue(prefix + "-" + suffix));
    });
    value.time = governanceParseObject(contributionValue(prefix + "-time"), "Time qualifiers");
    return value;
  }

  function populateGovernanceScope(prefix, scope) {
    const api = governanceApi();
    const normalized = api ? api.scope(scope) : scope || {};
    Object.entries(GOVERNANCE_SCOPE_IDS).forEach(([field, suffix]) => {
      const node = byId(prefix + "-" + suffix);
      if (node) node.value = Array.isArray(normalized[field]) ? normalized[field].join(", ") : "";
    });
    const time = byId(prefix + "-time");
    if (time) time.value = normalized.time && Object.keys(normalized.time).length ? JSON.stringify(normalized.time) : "{}";
  }

  function governanceScopeText(scope) {
    const api = governanceApi();
    const normalized = api ? api.scope(scope) : scope || {};
    const rows = [];
    Object.keys(GOVERNANCE_SCOPE_IDS).forEach((field) => {
      if (Array.isArray(normalized[field]) && normalized[field].length) rows.push(humanize(field) + ": " + normalized[field].join(", "));
    });
    if (normalized.time && Object.keys(normalized.time).length) rows.push("Time: " + JSON.stringify(normalized.time));
    return rows.length ? rows.join(" · ") : "Unspecified scope facets";
  }

  function renderGovernanceScope(root, scope) {
    const api = governanceApi();
    const normalized = api ? api.scope(scope) : scope || {};
    root.replaceChildren();
    Object.keys(GOVERNANCE_SCOPE_IDS).concat("time").forEach((field) => {
      const row = element("div", "review-scope-chip");
      const value = field === "time"
        ? (normalized.time && Object.keys(normalized.time).length ? JSON.stringify(normalized.time) : "Unspecified")
        : (normalized[field] && normalized[field].length ? normalized[field].join(" · ") : "Unspecified");
      row.append(element("strong", "", humanize(field)), element("span", "", value));
      root.append(row);
    });
  }

  function governanceTargetKey(kind, id, version) {
    return [kind, id, version].join("|");
  }

  function governanceTargetInventory() {
    const targets = new Map();
    state.cards.forEach((card) => {
      const payload = state.graphByCard.get(graphKey(card));
      normalizeClaims(payload && payload.claims).forEach((claim, index) => {
        const identity = claim && claim.identity || {};
        const id = typeof identity.global_id === "string" ? identity.global_id : "";
        const version = typeof identity.version === "string" ? identity.version : "";
        if (!id || !version) return;
        const key = governanceTargetKey("claim", id, version);
        targets.set(key, {
          key, kind: "claim", id, version, cardId: cardCode(card),
          label: cardCode(card) + " · Claim " + (index + 1) + " · " + humanize(claim.relation || "scoped claim"),
          scope: claim.scope || {},
          originActorId: claim.author && claim.author.actor_id || "",
          competingClaimIds: Array.isArray(claim.competes_with) ? claim.competes_with.slice() : []
        });
      });
    });
    state.contributions.forEach((contribution) => {
      const id = contributionId(contribution);
      const version = contribution && contribution.version != null ? String(contribution.version) : "";
      if (!id || !version) return;
      const key = governanceTargetKey("contribution", id, version);
      const proposal = contribution.proposal && typeof contribution.proposal === "object" ? contribution.proposal : {};
      targets.set(key, {
        key, kind: "contribution", id, version,
        cardId: contribution.candidate_code || "CARD",
        label: (contribution.candidate_code || "CARD") + " · Contribution · " + humanize(proposal.kind || "candidate"),
        scope: contribution.scope || proposal.scope || {},
        originActorId: contribution.author_id || proposal.author && proposal.author.actor_id || "",
        competingClaimIds: []
      });
    });
    return targets;
  }

  function governanceCaseTargetKey(item) {
    return governanceTargetKey(item.target.kind, item.target.id, item.target.version);
  }

  function renderGovernanceTargets() {
    const select = byId("review-target-select");
    if (!select) return;
    const previous = select.value;
    state.governanceTargets = governanceTargetInventory();
    const existing = new Set(state.governanceCases.map(governanceCaseTargetKey));
    select.replaceChildren();
    const placeholder = element("option", "", state.governanceTargets.size ? "Select an exact immutable target" : "No exact targets available");
    placeholder.value = "";
    select.append(placeholder);
    ["claim", "contribution"].forEach((kind) => {
      const rows = [...state.governanceTargets.values()].filter((target) => target.kind === kind).sort((left, right) => left.label.localeCompare(right.label));
      if (!rows.length) return;
      const group = element("optgroup");
      group.label = kind === "claim" ? "Committed Claims" : "Private contribution candidates";
      rows.forEach((target) => {
        const option = element("option", "", target.label + " · v" + target.version + (existing.has(target.key) ? " · case exists" : ""));
        option.value = target.key;
        option.disabled = existing.has(target.key);
        group.append(option);
      });
      select.append(group);
    });
    if (state.governanceTargets.has(previous) && !existing.has(previous)) select.value = previous;
    else {
      const selectedCard = state.selectedBundle && state.selectedBundle.card ? cardCode(state.selectedBundle.card) : null;
      const first = [...state.governanceTargets.values()].find((target) => !existing.has(target.key) && (!selectedCard || target.cardId === selectedCard)) || [...state.governanceTargets.values()].find((target) => !existing.has(target.key));
      select.value = first ? first.key : "";
    }
    updateGovernanceTargetSummary();
    updateGovernanceOpenState();
    renderGovernanceCuratorCards();
  }

  function updateGovernanceTargetSummary() {
    const target = state.governanceTargets.get(byId("review-target-select").value) || null;
    setText("review-target-summary", target
      ? humanize(target.kind) + " · " + target.id + " · exact version " + target.version + " · origin " + (target.originActorId || "not returned")
      : "No exact target selected. The interface never guesses an ID or version.");
  }

  function renderGovernanceCuratorCards() {
    const select = byId("review-curation-card");
    if (!select) return;
    const previous = select.value;
    select.replaceChildren();
    const placeholder = element("option", "", "Select a Card");
    placeholder.value = "";
    select.append(placeholder);
    const codes = [...new Set(state.cards.map(cardCode).concat(state.governanceCases.map((item) => item.target.cardId)).filter(Boolean))].sort();
    codes.forEach((code) => {
      const option = element("option", "", code + " · immutable Claim overlay");
      option.value = code;
      select.append(option);
    });
    const selected = governanceSelectedCase();
    select.value = codes.includes(previous) ? previous : selected && codes.includes(selected.target.cardId) ? selected.target.cardId : codes[0] || "";
    updateGovernanceCurationState();
  }

  function setGovernanceCaseState(kind, title, copy, retry) {
    const panel = byId("review-case-state");
    panel.hidden = false;
    panel.dataset.state = kind;
    panel.replaceChildren();
    const symbols = { loading: "◌", empty: "○", error: "!", unauthorized: "×", offline: "◇", retry: "↻" };
    const symbol = element("span", "state-symbol", symbols[kind] || "◌");
    symbol.setAttribute("aria-hidden", "true");
    const content = element("div");
    content.append(element("strong", "", title), element("p", "", copy));
    panel.append(symbol, content);
    if (retry) {
      const button = element("button", "hapa-button secondary", "Retry cases");
      button.type = "button";
      button.addEventListener("click", () => refreshGovernanceCases(false));
      panel.append(button);
    }
  }

  function governanceStatusLabel(item) {
    if (item.projection.terminal) return "Terminal · " + humanize(item.projection.status);
    if (item.projection.teachingAccepted) return "Teaching active";
    if (item.projection.teachingScopes.some((scope) => !scope.active)) return "Teaching suspended";
    if (item.projection.unresolved.length) return item.projection.unresolved.length + " unresolved";
    return humanize(item.projection.status);
  }

  function renderGovernanceCases() {
    const root = byId("review-case-list");
    root.replaceChildren();
    root.setAttribute("aria-busy", "false");
    setText("review-case-count", state.governanceCases.length + " case" + (state.governanceCases.length === 1 ? "" : "s"));
    if (state.governanceFailed) {
      const unauthorized = !state.authorized;
      setGovernanceCaseState(unauthorized ? "unauthorized" : navigator.onLine ? "error" : "offline", unauthorized ? "Review ledger unauthorized" : navigator.onLine ? "Review ledger unavailable" : "Offline", unauthorized ? "Reconnect through the local Hapa service. No case authority or state is inferred." : "Retry the protected case route. Existing browser content is not presented as current governance truth.", true);
      state.governanceSelectedId = null;
      renderGovernanceDetail(false);
      renderGovernanceTargets();
      return;
    }
    if (!state.governanceCases.length) {
      setGovernanceCaseState("empty", "No review cases", "The authenticated ledger returned an empty list. Open one deterministic case for an exact Claim or contribution version.", false);
      state.governanceSelectedId = null;
      renderGovernanceDetail(false);
      renderGovernanceTargets();
      return;
    }
    byId("review-case-state").hidden = true;
    state.governanceCases.forEach((item, index) => {
      const button = element("button", "review-case-item");
      button.type = "button";
      button.id = "review-case-option-" + index;
      button.dataset.reviewCaseId = item.id;
      button.dataset.terminal = item.projection.terminal ? "true" : "false";
      button.setAttribute("role", "option");
      button.setAttribute("aria-controls", "review-detail");
      const header = element("header");
      header.append(element("span", "review-case-kind", humanize(item.target.kind) + " · " + item.target.cardId), element("span", "review-case-status", governanceStatusLabel(item)));
      button.append(header, element("strong", "", item.target.id), element("small", "", "v" + item.target.version + " · head " + item.resume.expectedVersion + " · " + item.actions.length + " action" + (item.actions.length === 1 ? "" : "s")));
      root.append(button);
    });
    const exists = state.governanceCases.some((item) => item.id === state.governanceSelectedId);
    selectGovernanceCase(exists ? state.governanceSelectedId : state.governanceCases[0].id, false, false);
    renderGovernanceTargets();
  }

  function appendGovernanceEmpty(root, copy) {
    root.replaceChildren();
    const row = element("div", "review-record");
    row.append(element("p", "", copy));
    root.append(row);
  }

  function appendGovernanceRecord(root, heading, stateLabel, copy, stateName) {
    const row = element("article", "review-record");
    row.setAttribute("role", "listitem");
    if (stateName) row.dataset.state = stateName;
    const header = element("header");
    header.append(element("strong", "", heading), element("span", "", stateLabel));
    row.append(header, element("p", "", copy));
    root.append(row);
    return row;
  }

  function renderGovernanceDetail(resetDraft) {
    const item = governanceSelectedCase();
    const empty = byId("review-detail-empty");
    const content = byId("review-detail-content");
    if (!item) {
      setText("review-detail-title", "No review case selected");
      setText("review-detail-code", "Select a case from the protected queue.");
      byId("review-detail-status").textContent = "○ Empty";
      empty.hidden = false;
      content.hidden = true;
      renderGovernanceActionContext(true);
      return;
    }
    empty.hidden = true;
    content.hidden = false;
    setText("review-detail-title", item.target.cardId + " · " + humanize(item.target.kind));
    setText("review-detail-code", item.target.id + " · exact version " + item.target.version);
    byId("review-detail-status").textContent = (item.projection.terminal ? "× " : item.projection.unresolved.length ? "! " : "◐ ") + governanceStatusLabel(item);
    const facts = byId("review-detail-facts");
    facts.replaceChildren();
    [
      ["Case ID", item.id], ["Projection", humanize(item.projection.status)],
      ["Target commit", humanize(item.target.commitStatus)], ["Origin actor", item.target.originActorId],
      ["Opened by", item.openedBy], ["Opened", contributionDate(item.openedAt)],
      ["Current head", "version " + item.resume.expectedVersion + " · " + (item.resume.previousActionId || "no prior action")],
      ["Custody", humanize(item.custody.privacyClass) + " · export " + item.custody.exportClass],
      ["Teaching", item.projection.teachingAccepted ? "Active in at least one scope" : item.projection.teachingScopes.length ? "Historical acceptance suspended" : "Not accepted"],
      ["Serving", item.projection.servingExcluded ? "Excluded by governed state" : "Not excluded by this projection"]
    ].forEach(([label, value]) => {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value || "Unavailable"));
      facts.append(row);
    });
    renderGovernanceScope(byId("review-scope-readout"), item.projection.effectiveScope);

    const facetRoot = byId("review-facet-list");
    facetRoot.replaceChildren();
    setText("review-facet-count", item.projection.facets.length + " facet" + (item.projection.facets.length === 1 ? "" : "s"));
    if (!item.projection.facets.length) appendGovernanceEmpty(facetRoot, "No validation facet was returned; no review status is inferred.");
    item.projection.facets.forEach((facet) => appendGovernanceRecord(facetRoot, humanize(facet.facet), facet.authorityStatus ? "Declared · not verified" : "Base facet", (facet.actorId || "Actor unavailable") + " · role " + facet.authorityRole + " · " + facet.evidenceIds.length + " evidence reference" + (facet.evidenceIds.length === 1 ? "" : "s") + " · " + governanceScopeText(facet.facetScope)));

    const dissentRoot = byId("review-dissent-list");
    dissentRoot.replaceChildren();
    setText("review-dissent-count", item.projection.dissent.length + " record" + (item.projection.dissent.length === 1 ? "" : "s"));
    if (!item.projection.dissent.length) appendGovernanceEmpty(dissentRoot, "No challenge action was returned. Absence is not consensus.");
    item.projection.dissent.forEach((record) => appendGovernanceRecord(dissentRoot, record.statement, record.resolvedByActionId ? "Resolved · history retained" : "Unresolved challenge", "By " + record.actorId + " · competing " + (record.competingClaimIds.join(", ") || "none returned") + " · needed " + (record.neededEvidence.join(", ") || "not returned"), record.resolvedByActionId ? "resolved" : "unresolved"));

    const unresolvedRoot = byId("review-unresolved-list");
    const resolvedRoot = byId("review-resolved-list");
    unresolvedRoot.replaceChildren();
    resolvedRoot.replaceChildren();
    if (!item.projection.unresolved.length) appendGovernanceEmpty(unresolvedRoot, "No active blocker returned.");
    item.projection.unresolved.forEach((record) => appendGovernanceRecord(unresolvedRoot, humanize(record.action) + " · #" + record.sequence, "Unresolved", record.reason + " · " + governanceScopeText(record.decisionScope), "unresolved"));
    if (!item.projection.resolved.length) appendGovernanceEmpty(resolvedRoot, "No resolved blocker history returned.");
    item.projection.resolved.forEach((record) => appendGovernanceRecord(resolvedRoot, humanize(record.action) + " · #" + record.sequence, "Resolved", record.reason + " · resolver " + record.resolvedByActionId, "resolved"));

    const teachingRoot = byId("review-teaching-list");
    teachingRoot.replaceChildren();
    if (!item.projection.teachingScopes.length) appendGovernanceEmpty(teachingRoot, "No teaching acceptance action returned.");
    item.projection.teachingScopes.forEach((record) => appendGovernanceRecord(teachingRoot, record.active ? "Teaching acceptance active" : "Teaching acceptance suspended", record.active ? "Active" : "Suspended", governanceScopeText(record.acceptanceScope) + (record.suspendedByActionIds.length ? " · suspended by " + record.suspendedByActionIds.join(", ") : " · no suspension actions"), record.active ? "active" : "suspended"));

    const history = byId("review-history");
    history.replaceChildren();
    setText("review-history-count", item.actions.length + " action" + (item.actions.length === 1 ? "" : "s"));
    if (!item.actions.length) {
      const row = element("li");
      row.append(element("strong", "", "Empty case header"), element("span", "", "No governed action has been appended."));
      history.append(row);
    }
    item.actions.forEach((record) => {
      const row = element("li");
      row.append(element("strong", "", humanize(record.action) + (record.facet ? " · " + humanize(record.facet) : "")), element("span", "", "#" + record.sequence + " · " + record.actor.actorId + " · " + contributionDate(record.occurredAt)), element("p", "", record.reason + " · evidence " + (record.evidenceIds.join(", ") || "none") + (record.resolvesActionIds.length ? " · resolves " + record.resolvesActionIds.join(", ") : "")));
      history.append(row);
    });
    renderGovernanceResolutionOptions(item);
    renderGovernanceActionContext(Boolean(resetDraft));
    renderGovernanceCuratorCards();
    if (resetDraft) populateGovernanceScope("review-scope", item.projection.effectiveScope);
    if (resetDraft || !contributionValue("curated-scope-time")) populateGovernanceScope("curated-scope", item.projection.effectiveScope);
  }

  function selectGovernanceCase(id, focusDetail, resetDraft) {
    const previous = state.governanceSelectedId;
    const item = state.governanceCases.find((candidate) => candidate.id === id) || null;
    state.governanceSelectedId = item ? item.id : null;
    all(".review-case-item", byId("review-case-list")).forEach((button) => {
      const selected = button.dataset.reviewCaseId === state.governanceSelectedId;
      button.setAttribute("aria-selected", selected ? "true" : "false");
      button.tabIndex = selected ? 0 : -1;
    });
    renderGovernanceDetail(resetDraft === true || previous !== state.governanceSelectedId);
    if (item && focusDetail && matchMedia("(max-width: 860px)").matches) {
      const detail = byId("review-detail");
      const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
      detail.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
      detail.focus({ preventScroll: true });
    }
  }

  function governanceActionRule(name) {
    const api = governanceApi();
    return api && api.ACTIONS.find((item) => item.key === name) || { key: name, facet: null };
  }

  function renderGovernanceResolutionOptions(item) {
    const root = byId("review-resolution-options");
    root.replaceChildren();
    if (!item || !item.projection.unresolved.length) {
      root.append(element("p", "", "No unresolved decisions are available to cite."));
      return;
    }
    item.projection.unresolved.forEach((record) => {
      const label = element("label", "review-resolution-choice");
      const input = element("input");
      input.type = "checkbox";
      input.value = record.actionId;
      input.dataset.reviewResolution = "true";
      const copy = element("span");
      copy.append(element("strong", "", humanize(record.action) + " · #" + record.sequence), element("small", "", record.actionId + " · " + record.reason));
      label.append(input, copy);
      root.append(label);
    });
  }

  function renderGovernanceEvidenceOptions() {
    const root = byId("review-evidence-options");
    root.replaceChildren();
    if (!state.governanceEvidence.length) {
      root.append(element("p", "", "No browsable source/right shortcuts returned. Typed IDs still require server registry validation."));
      return;
    }
    state.governanceEvidence.forEach((record) => {
      [record.sourceId, record.rightsRecorded ? record.licenseMarker : ""].filter(Boolean).forEach((reference) => {
        const button = element("button", "review-evidence-option", (reference === record.licenseMarker ? "Rights · " : "Source · ") + reference);
        button.type = "button";
        button.title = reference + " · registered locally, not truth verification";
        button.dataset.evidenceReference = reference;
        root.append(button);
      });
    });
  }

  function appendGovernanceEvidenceReference(reference) {
    const control = byId("review-evidence-ids");
    const values = splitContributionList(control.value);
    if (!values.includes(reference)) values.push(reference);
    control.value = values.join("\n");
    updateGovernanceActionState();
    control.focus({ preventScroll: true });
  }

  function governanceFacetFor(actionName) {
    if (actionName === "attest") return contributionValue("review-facet") || "community_attested";
    return governanceActionRule(actionName).facet;
  }

  function governanceActionCommand() {
    const item = governanceSelectedCase();
    if (!item) {
      const error = new Error("case_required");
      error.userMessage = "Select a review case before recording an action.";
      throw error;
    }
    const actionName = contributionValue("review-action") || "attest";
    const decisionScope = governanceScope("review-scope");
    const actorId = contributionValue("review-actor-id");
    const roles = splitContributionList(contributionValue("review-roles"));
    const dissentStatement = contributionValue("review-dissent-statement");
    return {
      review_case_id: item.id,
      expected_version: item.resume.expectedVersion,
      action: {
        action: actionName,
        actor: {
          actor_id: actorId,
          declared_roles: roles,
          declared_authority: {
            status: "declared_not_verified",
            review_domain: contributionValue("review-domain") || "linguistic_cultural",
            scope: JSON.parse(JSON.stringify(decisionScope))
          },
          conflict_disclosures: splitContributionList(contributionValue("review-conflicts"))
        },
        scope: decisionScope,
        facet: governanceFacetFor(actionName),
        reason: contributionValue("review-reason"),
        evidence_ids: splitContributionList(contributionValue("review-evidence-ids")),
        needed_evidence: ["challenge", "defer"].includes(actionName) ? splitContributionList(contributionValue("review-needed-evidence")) : [],
        dissent: actionName === "challenge"
          ? { statement: dissentStatement || null, competing_claim_ids: splitContributionList(contributionValue("review-competing-claims")) }
          : { statement: null, competing_claim_ids: [] },
        resolves_action_ids: actionName === "narrow" ? all('[data-review-resolution="true"]:checked', byId("review-resolution-options")).map((input) => input.value) : [],
        previous_action_id: item.resume.previousActionId,
        extensions: governanceParseObject(contributionValue("review-extensions"), "Action extensions")
      }
    };
  }

  function governanceActionIssue(command) {
    const api = governanceApi();
    const item = governanceSelectedCase();
    if (!api || !item) return "Select a current review case.";
    if (item.projection.terminal || item.resume.terminal) return "This exact target version is terminal. Recovery requires a new committed version or fork.";
    const action = command.action;
    if (!action.actor.actor_id || !action.actor.declared_roles.length) return "Declare an actor ID and at least one role.";
    if (!action.reason) return "State the bounded reason for this decision.";
    if (!byId("review-authority-ack").checked) return "Acknowledge the unverified authority declaration.";
    const evidenceLaneIssue = api.actionEvidenceLaneIssue(action);
    if (evidenceLaneIssue) return evidenceLaneIssue;
    if (!api.scopeSubset(action.scope, item.projection.effectiveScope)) return "Decision scope cannot broaden the current effective scope.";
    if (action.actor.actor_id === item.target.originActorId && action.action !== "retract") return "The target originator may only retract this exact version.";
    if (action.action === "retract" && action.actor.actor_id !== item.target.originActorId) return "Only the target originator may retract this exact version.";
    if (["attest", "challenge", "narrow", "deprecate", "accept_for_teaching"].includes(action.action) && !action.evidence_ids.length) return humanize(action.action) + " requires registered evidence references.";
    if (["challenge", "defer"].includes(action.action) && !action.needed_evidence.length) return humanize(action.action) + " must name the evidence still needed.";
    if (action.action === "challenge" && (!action.dissent.statement || !action.dissent.competing_claim_ids.length)) return "A challenge needs a dissent statement and at least one committed competing Claim ID.";
    if (action.action === "narrow" && !api.scopeStrictSubset(action.scope, item.projection.effectiveScope)) return "Narrow must make the decision scope a strict subset of the current effective scope.";
    if (action.action === "retract" && api.canonical(action.scope) !== api.canonical(item.projection.effectiveScope)) return "Terminal retraction must cover the complete current effective scope.";
    if (action.action === "attest") {
      const roleByFacet = { community_attested: "community_reviewer", expert_reviewed: "domain_expert", corpus_supported: "corpus_reviewer" };
      const required = roleByFacet[action.facet];
      if (!action.actor.declared_roles.includes(required)) return humanize(action.facet) + " requires the " + required + " role declaration.";
    }
    if (action.action === "accept_for_teaching") {
      if (item.target.kind !== "claim") return "A contribution can become a reviewed candidate, never teaching knowledge directly.";
      if (!action.actor.declared_roles.includes("teaching_curator")) return "Teaching acceptance requires the teaching_curator role declaration.";
      if (!action.scope.languages.length || !action.scope.communities.length) return "Teaching acceptance requires concrete language and community scope.";
      const rights = action.evidence_ids.filter((id) => /^(?:rights:|license:|hapa:\/\/hapa\.language\/(?:rights|license)\/)/.test(id));
      if (!rights.length || rights.length === action.evidence_ids.length) return "Teaching acceptance requires qualifying evidence plus a matching rights or license marker.";
      const community = item.projection.facets.some((facet) => facet.facet === "community_attested" && facet.actorId !== action.actor.actor_id);
      if (!community) return "Teaching acceptance requires a prior independently authored, in-scope community attestation.";
      if (item.projection.unresolved.length) return "Resolve every overlapping challenge, deferral, or deprecation through a cited narrowing decision first.";
    }
    return null;
  }

  function updateGovernanceActionFields() {
    const actionName = contributionValue("review-action") || "attest";
    const rule = governanceActionRule(actionName);
    const facetField = byId("review-facet-field");
    facetField.hidden = actionName !== "attest";
    byId("review-facet").required = actionName === "attest";
    const neededField = byId("review-needed-field");
    neededField.hidden = !rule.needed;
    byId("review-needed-evidence").required = Boolean(rule.needed);
    const dissentFields = byId("review-dissent-fields");
    dissentFields.hidden = !rule.dissent;
    byId("review-dissent-statement").required = Boolean(rule.dissent);
    byId("review-competing-claims").required = Boolean(rule.dissent);
    byId("review-resolution-fields").hidden = !rule.resolves;
    const selected = governanceSelectedCase();
    const accept = byId("review-action").querySelector('option[value="accept_for_teaching"]');
    if (accept) accept.disabled = Boolean(selected && selected.target.kind !== "claim");
  }

  function updateGovernanceActionState() {
    updateGovernanceActionFields();
    const button = byId("review-action-submit");
    const fields = byId("review-action-fields");
    if (fields.disabled) {
      button.disabled = true;
      return;
    }
    let issue = null;
    try { issue = governanceActionIssue(governanceActionCommand()); }
    catch (error) { issue = error.userMessage || "Complete the exact action fields."; }
    button.disabled = Boolean(issue) || !byId("review-action-form").checkValidity() || Boolean(state.governanceStale);
    if (state.governanceStale) governanceSetFormState("review-action-state", "Draft is stale. Rebase or discard before appending.", "stale");
    else if (issue) governanceSetFormState("review-action-state", issue, "idle");
    else if (!byId("review-action-form").checkValidity()) governanceSetFormState("review-action-state", "Complete every required decision and authority field.", "idle");
    else governanceSetFormState("review-action-state", "Ready to append one exact action. An identical retry reuses its deterministic key.", "ready");
  }

  function renderGovernanceActionContext(resetDraft) {
    const item = governanceSelectedCase();
    const fields = byId("review-action-fields");
    const canWrite = governanceMutationReady(ROUTES.governanceActions, true);
    const terminal = Boolean(item && (item.projection.terminal || item.resume.terminal));
    fields.disabled = !item || !canWrite || terminal;
    setText("review-expected-version", item && item.resume.expectedVersion);
    setText("review-previous-action", item ? (item.resume.previousActionId || "None · empty case") : "—");
    byId("review-head-status").textContent = !item ? "○ No head" : terminal ? "× Terminal" : "◐ v" + item.resume.expectedVersion;
    const availability = byId("review-action-availability");
    availability.replaceChildren();
    let stateName = "unavailable";
    let symbol = "×";
    let copy = "Select a case before declaring a review action.";
    if (item && terminal) {
      stateName = "terminal";
      copy = "Terminal exact version. Its history remains inspectable; a new committed version or fork needs a new deterministic case.";
    } else if (item && canWrite) {
      stateName = "ready";
      symbol = "◆";
      copy = "Protected action route, CSRF, current expected version, and prior action head are available.";
    } else if (item && governanceCanRead()) {
      stateName = "read-only";
      symbol = "◐";
      copy = state.csrf ? "Read-only case available. The service did not advertise the action mutation route." : "Read-only case available. Relaunch or reconnect for page-scoped CSRF authority.";
    }
    availability.dataset.state = stateName;
    const icon = element("span", "", symbol);
    icon.setAttribute("aria-hidden", "true");
    availability.append(icon, element("span", "", copy));
    if (resetDraft && item) {
      populateGovernanceScope("review-scope", item.projection.effectiveScope);
      byId("review-reason").value = "";
      byId("review-evidence-ids").value = "";
      byId("review-needed-evidence").value = "";
      byId("review-dissent-statement").value = "";
      byId("review-competing-claims").value = item.target.competingClaimIds.join(", ");
      byId("review-extensions").value = "{}";
      byId("review-authority-ack").checked = false;
      all('[data-review-resolution="true"]', byId("review-resolution-options")).forEach((input) => { input.checked = false; });
    }
    renderGovernanceEvidenceOptions();
    updateGovernanceActionState();
  }

  function updateGovernanceAvailability() {
    const node = byId("review-availability");
    if (!node) return;
    const canRead = governanceCanRead();
    const canOpen = governanceMutationReady(ROUTES.governanceOpen, true);
    const canAct = governanceMutationReady(ROUTES.governanceActions, true);
    const canProject = governanceMutationReady(ROUTES.governanceCuratedView, false);
    let stateName = "loading";
    let symbol = "◌";
    let copy = "Checking protected governance routes and page-scoped authority.";
    if (!state.authorized) {
      stateName = "unauthorized";
      symbol = "×";
      copy = "Reconnect through the local Hapa service. No review cases, authority, or consensus are inferred.";
    } else if (!navigator.onLine) {
      stateName = "offline";
      symbol = "◇";
      copy = "Offline. Existing content is not presented as current review truth and no mutation is attempted.";
    } else if (canRead && canOpen && canAct && canProject) {
      stateName = "ready";
      symbol = "◆";
      copy = "Case read, exact open, append action, curated projection, session, and CSRF gates are ready. Authority declarations remain unverified.";
    } else if (canRead) {
      stateName = "read-only";
      symbol = "◐";
      copy = state.csrf ? "Protected cases are readable, but one or more governance actions are not advertised. The workbench remains read-only where authority is missing." : "Protected cases are readable. Relaunch or reconnect for page-scoped mutation authority.";
    } else if (state.governanceLoaded) {
      stateName = "error";
      symbol = "!";
      copy = "The service did not advertise the protected case read route. No governance state is inferred.";
    }
    node.dataset.state = stateName;
    node.replaceChildren();
    const icon = element("span", "", symbol);
    icon.setAttribute("aria-hidden", "true");
    node.append(icon, element("span", "", copy));
    byId("review-refresh").disabled = !canRead;
    updateGovernanceOpenState();
    renderGovernanceActionContext(false);
    updateGovernanceCurationState();
  }

  function updateGovernanceOpenState() {
    const target = state.governanceTargets.get(byId("review-target-select") && byId("review-target-select").value) || null;
    const ready = governanceMutationReady(ROUTES.governanceOpen, true) && target && contributionValue("review-opened-by");
    byId("review-open-submit").disabled = !ready;
    if (!governanceMutationReady(ROUTES.governanceOpen, true)) governanceSetFormState("review-open-state", governanceCanRead() ? "Read-only case ledger. Exact open authority is unavailable." : "Protected case read and open routes are required.", "idle");
    else if (!target) governanceSetFormState("review-open-state", "Choose an exact target version not already under review.", "idle");
    else if (!contributionValue("review-opened-by")) governanceSetFormState("review-open-state", "Declare the case steward ID.", "idle");
    else governanceSetFormState("review-open-state", "Ready to open one deterministic local-private case for this exact version.", "ready");
  }

  async function refreshGovernanceCases(silent, options) {
    const api = governanceApi();
    const preservedId = options && options.reviewCaseId || state.governanceSelectedId;
    const preserveDraft = Boolean(options && options.preserveDraft);
    if (!api || !state.authorized || !governanceCanRead()) {
      state.governanceLoaded = true;
      state.governanceFailed = true;
      renderGovernanceCases();
      updateGovernanceAvailability();
      return;
    }
    byId("review-case-list").setAttribute("aria-busy", "true");
    setGovernanceCaseState("loading", "Loading review cases", "Requesting the authenticated local-private case ledger.", false);
    try {
      const model = api.listing(await requestJson(ROUTES.governanceCases));
      state.governanceCases = model.cases.slice().sort((left, right) => left.id.localeCompare(right.id));
      state.governanceEvidence = model.evidence;
      state.governanceEvidenceAuthority = model.evidenceAuthority;
      state.governanceLoaded = true;
      state.governanceFailed = false;
      state.governanceSelectedId = state.governanceCases.some((item) => item.id === preservedId) ? preservedId : null;
      renderGovernanceCases();
      if (state.governanceSelectedId) selectGovernanceCase(state.governanceSelectedId, false, !preserveDraft);
      if (!silent) toast("Evidence review cases refreshed from the protected local ledger.", true);
    } catch (error) {
      state.governanceLoaded = true;
      state.governanceFailed = true;
      renderGovernanceCases();
      if (!silent) toast("The review ledger is unavailable; no case state was inferred.", false);
    } finally {
      byId("review-case-list").setAttribute("aria-busy", "false");
      updateGovernanceAvailability();
    }
  }

  async function openGovernanceCase() {
    const target = state.governanceTargets.get(byId("review-target-select").value) || null;
    const form = byId("review-open-form");
    if (!target || !governanceMutationReady(ROUTES.governanceOpen, true)) {
      updateGovernanceOpenState();
      return;
    }
    if (!form.checkValidity()) {
      form.reportValidity();
      updateGovernanceOpenState();
      return;
    }
    const command = {
      target_kind: target.kind,
      target_id: target.id,
      target_version: target.version,
      opened_by: contributionValue("review-opened-by")
    };
    const button = byId("review-open-submit");
    button.disabled = true;
    form.setAttribute("aria-busy", "true");
    governanceSetFormState("review-open-state", "Opening the exact immutable target case…", "working");
    try {
      const key = await governanceApi().key("governance-open", command);
      const payload = await mutateJson(ROUTES.governanceOpen, command, key);
      const caseId = payload && payload.review_case && payload.review_case.review_case_id;
      state.governanceReceipt = payload && payload.receipt || null;
      await refreshGovernanceCases(true, { reviewCaseId: caseId, preserveDraft: false });
      if (caseId) selectGovernanceCase(caseId, true, true);
      const replayed = Boolean(payload && payload.receipt && payload.receipt.idempotent);
      governanceSetFormState("review-open-state", replayed ? "Replay confirmed. The deterministic case was not duplicated." : "Exact local-private review case opened.", "success");
      toast(replayed ? "Review case replay confirmed without duplication." : "Exact review case opened.", true);
    } catch (error) {
      if (error.code === "review_case_exists") {
        await refreshGovernanceCases(true);
        const existing = state.governanceCases.find((item) => governanceCaseTargetKey(item) === target.key);
        if (existing) selectGovernanceCase(existing.id, true, false);
        governanceSetFormState("review-open-state", "This exact target already has its one deterministic case; the existing case is selected.", "success");
      } else {
        governanceSetFormState("review-open-state", error.detail || "Case open was not acknowledged. No case is claimed.", "error");
        toast("Review case was not acknowledged; no saved state is claimed.", false);
      }
    } finally {
      form.removeAttribute("aria-busy");
      updateGovernanceOpenState();
    }
  }

  function showGovernanceStale(error) {
    const item = governanceSelectedCase();
    state.governanceStale = {
      reviewCaseId: item && item.id,
      code: error.code || "stale_review_case",
      detail: error.detail || "The review head changed before this action was appended."
    };
    byId("review-stale-gate").hidden = false;
    setText("review-stale-copy", state.governanceStale.detail + " Rebase keeps the visible draft while updating exact head fields; discard restores the server projection.");
    byId("review-stale-gate").focus({ preventScroll: false });
    updateGovernanceActionState();
  }

  async function rebaseGovernanceDraft() {
    if (!state.governanceStale) return;
    const id = state.governanceStale.reviewCaseId;
    governanceSetFormState("review-action-state", "Refreshing the case and rebasing exact head fields…", "working");
    await refreshGovernanceCases(true, { reviewCaseId: id, preserveDraft: true });
    const item = governanceSelectedCase();
    state.governanceStale = null;
    byId("review-stale-gate").hidden = true;
    setText("review-expected-version", item && item.resume.expectedVersion);
    setText("review-previous-action", item ? (item.resume.previousActionId || "None · empty case") : "—");
    governanceSetFormState("review-action-state", item ? "Draft rebased to version " + item.resume.expectedVersion + ". Recheck the action before appending." : "The case is no longer available; discard this draft.", item ? "stale" : "error");
    updateGovernanceActionState();
  }

  function discardGovernanceDraft() {
    state.governanceStale = null;
    byId("review-stale-gate").hidden = true;
    renderGovernanceActionContext(true);
    governanceSetFormState("review-action-state", "Draft discarded. The form now reflects the current server projection.", "success");
  }

  async function submitGovernanceAction() {
    const form = byId("review-action-form");
    if (!governanceMutationReady(ROUTES.governanceActions, true) || state.governanceStale) {
      updateGovernanceActionState();
      return;
    }
    let command;
    try { command = governanceActionCommand(); }
    catch (error) {
      governanceSetFormState("review-action-state", error.userMessage || "The exact action could not be constructed.", "error");
      return;
    }
    const issue = governanceActionIssue(command);
    if (issue || !form.checkValidity()) {
      if (!form.checkValidity()) form.reportValidity();
      governanceSetFormState("review-action-state", issue || "Complete every required action field.", "error");
      return;
    }
    const itemId = command.review_case_id;
    const button = byId("review-action-submit");
    button.disabled = true;
    form.setAttribute("aria-busy", "true");
    governanceSetFormState("review-action-state", "Appending one exact governed action…", "working");
    try {
      const key = await governanceApi().key("governance-action", command);
      const payload = await mutateJson(ROUTES.governanceActions, command, key);
      state.governanceReceipt = payload && payload.receipt || null;
      const replayed = Boolean(payload && payload.receipt && payload.receipt.idempotent);
      await refreshGovernanceCases(true, { reviewCaseId: itemId, preserveDraft: false });
      selectGovernanceCase(itemId, false, true);
      governanceSetFormState("review-action-state", replayed ? "Replay confirmed. The stable key returned the original action receipt without duplication." : "Governed action appended. The dossier now reflects the server projection.", "success");
      toast(replayed ? "Review action replay confirmed without duplication." : "Governed review action appended.", true);
      byId("review-detail").focus({ preventScroll: true });
    } catch (error) {
      if (["stale_version", "stale_review_case"].includes(error.code) || error.status === 409 && error.code === "idempotency_conflict") showGovernanceStale(error);
      else {
        governanceSetFormState("review-action-state", error.detail || (error.status === 409 ? "The service rejected this governed decision against current case truth." : "Action not acknowledged. The visible draft remains available for retry."), "error");
        toast("Review action was not acknowledged; no appended state is claimed.", false);
      }
    } finally {
      form.removeAttribute("aria-busy");
      updateGovernanceActionState();
    }
  }

  function governanceCurationCommand() {
    const scope = governanceScope("curated-scope");
    return {
      card_id: contributionValue("review-curation-card"),
      scope,
      curator: {
        actor_id: contributionValue("review-curator-id"),
        declared_roles: splitContributionList(contributionValue("review-curator-roles")),
        declared_authority: {
          status: "declared_not_verified",
          review_domain: contributionValue("review-curator-domain") || "linguistic_cultural",
          scope: JSON.parse(JSON.stringify(scope))
        },
        conflict_disclosures: []
      }
    };
  }

  function governanceCurationIssue(command) {
    if (!command.card_id) return "Choose a Card for the local projection.";
    if (!command.curator.actor_id || !command.curator.declared_roles.length) return "Declare a curator ID and at least one role.";
    if (!byId("review-curator-ack").checked) return "Acknowledge that this projection is local, private, and not consensus.";
    return null;
  }

  function updateGovernanceCurationState() {
    const button = byId("review-curation-submit");
    if (!button) return;
    const canProject = governanceMutationReady(ROUTES.governanceCuratedView, false);
    let issue = null;
    try { issue = governanceCurationIssue(governanceCurationCommand()); }
    catch (error) { issue = error.userMessage || "Complete the curated scope."; }
    button.disabled = !canProject || Boolean(issue) || !byId("review-curation-form").checkValidity();
    if (!canProject) governanceSetFormState("review-curation-state", governanceCanRead() ? "The case ledger is readable, but the curated projection route or CSRF authority is unavailable." : "Protected governance authority is required.", "idle");
    else if (issue) governanceSetFormState("review-curation-state", issue, "idle");
    else if (!byId("review-curation-form").checkValidity()) governanceSetFormState("review-curation-state", "Complete every required curator field.", "idle");
    else governanceSetFormState("review-curation-state", "Ready to request a server-projected local Claim overlay. No consensus will be inferred.", "ready");
  }

  function appendGovernanceViewEntry(root, entry) {
    const article = element("article", "review-claim-entry");
    article.dataset.selection = entry.selection;
    article.setAttribute("role", "listitem");
    const header = element("header");
    header.append(element("strong", "", entry.claimId), element("span", "", humanize(entry.selection) + " · " + humanize(entry.status)));
    article.append(header, element("p", "", "Exact v" + entry.targetVersion + " · base digest " + (entry.digest || "unavailable") + " · " + governanceScopeText(entry.entryScope)));
    const facets = element("div", "card-facets");
    entry.facets.forEach((item) => facets.append(element("span", "", humanize(item.facet) + (item.authorityStatus ? " · declared" : " · base"))));
    if (!entry.facets.length) facets.append(element("span", "", "No facet returned"));
    article.append(facets);
    const boundaries = [];
    boundaries.push(entry.teachingAccepted ? "Teaching accepted in complete view scope" : "Not teaching accepted in complete view scope");
    if (entry.dissent.length) boundaries.push(entry.dissent.length + " dissent record" + (entry.dissent.length === 1 ? "" : "s"));
    if (entry.unresolved.length) boundaries.push(entry.unresolved.length + " unresolved blocker" + (entry.unresolved.length === 1 ? "" : "s"));
    if (entry.resolved.length) boundaries.push(entry.resolved.length + " resolved blocker" + (entry.resolved.length === 1 ? "" : "s"));
    const suspended = entry.teachingScopes.filter((item) => !item.active).flatMap((item) => item.suspendedByActionIds);
    if (suspended.length) boundaries.push("Teaching suspended by " + suspended.join(", "));
    boundaries.push(entry.reviewCaseId ? "Case " + entry.reviewCaseId + " · " + entry.actionIds.length + " action links" : "No review case overlays this immutable Claim");
    article.append(element("p", "", boundaries.join(" · ")));
    root.append(article);
  }

  function renderGovernanceCuratedView(model) {
    const root = byId("review-curated-result");
    root.replaceChildren();
    if (!model) {
      const empty = element("div", "review-empty");
      const symbol = element("span", "", "◇");
      symbol.setAttribute("aria-hidden", "true");
      empty.append(symbol, element("p", "", "No curated projection requested. No consensus or teaching status is inferred."));
      root.append(empty);
      return;
    }
    const summary = element("dl", "review-view-summary");
    [
      ["Included", model.includedClaimIds.length],
      ["Dissent", model.dissentClaimIds.length],
      ["Excluded", model.excludedClaims.length],
      ["Claim entries", model.entries.length]
    ].forEach(([label, value]) => {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value));
      summary.append(row);
    });
    root.append(summary, element("p", "review-view-truth", model.authority + " · " + model.privacyClass + " · export " + model.exportClass + " · " + model.viewId + " · generated " + contributionDate(model.generatedAt)));
    const entries = element("div", "review-claim-entries");
    entries.setAttribute("role", "list");
    entries.setAttribute("aria-label", "Immutable Claim entries in the local curated projection");
    if (!model.entries.length) appendGovernanceEmpty(entries, "The server returned no Claim entries. No content or consensus is inferred.");
    model.entries.forEach((entry) => appendGovernanceViewEntry(entries, entry));
    root.append(entries);
    if (model.excludedClaims.length) {
      const exclusions = element("section", "review-dossier-section");
      exclusions.append(element("h4", "", "Explicit exclusions"));
      model.excludedClaims.forEach((entry) => appendGovernanceRecord(exclusions, entry.claimId, humanize(entry.reason), (entry.reviewCaseId || "No case") + " · actions " + (entry.actionIds.join(", ") || "none"), "unresolved"));
      root.append(exclusions);
    }
  }

  async function projectGovernanceView() {
    const form = byId("review-curation-form");
    let command;
    try { command = governanceCurationCommand(); }
    catch (error) {
      governanceSetFormState("review-curation-state", error.userMessage || "The curated scope could not be constructed.", "error");
      return;
    }
    const issue = governanceCurationIssue(command);
    if (!governanceMutationReady(ROUTES.governanceCuratedView, false) || issue || !form.checkValidity()) {
      if (!form.checkValidity()) form.reportValidity();
      updateGovernanceCurationState();
      return;
    }
    const button = byId("review-curation-submit");
    button.disabled = true;
    form.setAttribute("aria-busy", "true");
    governanceSetFormState("review-curation-state", "Projecting immutable Claim versions through current local cases…", "working");
    try {
      const payload = await requestJson(ROUTES.governanceCuratedView, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf },
        body: JSON.stringify(command)
      });
      state.governanceCuratedView = governanceApi().viewModel(payload);
      if (!state.governanceCuratedView) throw new Error("curated_view_missing");
      renderGovernanceCuratedView(state.governanceCuratedView);
      governanceSetFormState("review-curation-state", "Local plural projection returned. It remains private, non-exportable, and not consensus.", "success");
      toast("Local plural Card projection returned without rewriting Claims.", true);
      byId("review-curated-result").focus && byId("review-curated-result").focus({ preventScroll: true });
    } catch (error) {
      state.governanceCuratedView = null;
      renderGovernanceCuratedView(null);
      governanceSetFormState("review-curation-state", error.detail || "Curated view unavailable. No selection, consensus, or teaching state is inferred.", "error");
      toast("Curated projection unavailable; no governance state was inferred.", false);
    } finally {
      form.removeAttribute("aria-busy");
      updateGovernanceCurationState();
    }
  }

  function truthFlags(card) {
    const facets = truthFacets(card).map((facet) => facet.toLocaleLowerCase());
    const claims = claimsForCard(card);
    const reviewed = facets.some((facet) => /reviewed|attested|accepted_for_teaching/.test(facet)) || claims.some((claim) => claimFacets(claim).some((facet) => /reviewed|attested|accepted_for_teaching/.test(String(facet).toLocaleLowerCase())));
    const disputed = dissentClaims(claims).length > 0;
    return {
      candidate: facets.includes("candidate"),
      partial: availability(card) === "partial",
      review_needed: !reviewed && (facets.includes("candidate") || facets.includes("inference")),
      disputed,
      reviewed
    };
  }

  function evidenceFlags(card) {
    const sources = sourcesForCard(card);
    const gaps = evidenceGaps(card);
    const media = String(card && card.availability && card.availability.media || "").toLocaleLowerCase();
    return {
      anchored: sources.length > 0,
      gaps: gaps.length > 0,
      missing_media: /missing|unavailable/.test(media) || gaps.some((gap) => /audio|video|media/.test(gap.toLocaleLowerCase())),
      no_anchor: sourceRegistryResolved() && sources.length === 0
    };
  }

  function selectOptions(id, firstLabel, values, formatter) {
    const select = byId(id);
    const current = select.value;
    select.replaceChildren();
    const first = element("option", "", firstLabel);
    first.value = "all";
    select.append(first);
    values.forEach((value) => {
      const option = element("option", "", formatter ? formatter(value) : value);
      option.value = value;
      select.append(option);
    });
    select.value = values.includes(current) || current === "all" ? current : "all";
  }

  function populateCardFilterOptions() {
    const types = [...new Set(state.cards.map((card) => card.card_type).filter(Boolean))].sort();
    const languages = [...new Set(state.cards.flatMap((card) => Array.isArray(card.languages) ? card.languages : []))].sort();
    selectOptions("type-filter", "All types", types, humanize);
    selectOptions("language-filter", "All languages", languages, (value) => value.toLocaleUpperCase());
  }

  function populateFieldFilter() {
    const fields = [...new Set(state.cards.flatMap((card) => graphObjects(card).map((object) => object && object.kind).filter(Boolean)))].sort();
    selectOptions("field-filter", fields.length ? "All returned fields" : "No returned graph fields", fields, humanize);
    byId("field-filter").disabled = fields.length === 0;
  }

  async function indexLibraryGraphs() {
    const cards = [...state.cards];
    state.graphIndexing = true;
    byId("field-filter").disabled = true;
    setText("library-index-status", "Indexing protected Card graphs for meaning-field and relation filters…");
    const results = await Promise.allSettled(cards.map(async (card) => {
      const payload = await requestJson(ROUTES.graph + encodeURIComponent(cardCode(card)));
      state.graphByCard.set(graphKey(card), payload);
      return payload;
    }));
    results.forEach((result, index) => {
      const key = graphKey(cards[index]);
      if (result.status === "rejected") state.graphFailed.add(key);
      else state.graphFailed.delete(key);
    });
    state.graphIndexing = false;
    populateFieldFilter();
    const ready = results.filter((result) => result.status === "fulfilled").length;
    if (ready === cards.length) setText("library-index-status", ready + " protected Card graph" + (ready === 1 ? "" : "s") + " indexed. Fields are returned object kinds, not a universal ontology.");
    else setText("library-index-status", ready + " of " + cards.length + " protected Card graphs indexed; unavailable graphs remain visibly unindexed.");
    renderCards();
    renderGovernanceTargets();
  }

  function showLibraryState(kind, heading, message, retry) {
    const panel = byId("library-state");
    panel.replaceChildren();
    const symbol = element("span", "state-symbol", kind === "error" ? "!" : kind === "unauthorized" ? "×" : kind === "empty" ? "○" : "◌");
    symbol.setAttribute("aria-hidden", "true");
    const copy = element("div");
    copy.append(element("strong", "", heading), element("p", "", message));
    panel.append(symbol, copy);
    if (retry) {
      const button = element("button", "hapa-button secondary", "Retry Cards");
      button.type = "button";
      button.addEventListener("click", load);
      panel.append(button);
    }
    panel.hidden = false;
  }

  function renderCards() {
    const query = byId("card-search").value.trim().toLocaleLowerCase();
    const typeFilter = byId("type-filter").value;
    const languageFilter = byId("language-filter").value;
    const fieldFilter = byId("field-filter").value;
    const truthFilter = byId("truth-filter").value;
    const evidenceFilter = byId("evidence-filter").value;
    state.visibleCards = state.cards.filter((card) => {
      const objects = graphObjects(card);
      const links = graphLinks(card);
      const sources = sourcesForCard(card);
      const text = [cardTitle(card), cardCode(card), cardLanguages(card), availability(card), card.scope, truthFacets(card), objects, links, sources].map(words).join(" ").toLocaleLowerCase();
      const truth = truthFlags(card);
      const evidence = evidenceFlags(card);
      return (!query || text.includes(query)) &&
        (typeFilter === "all" || card.card_type === typeFilter) &&
        (languageFilter === "all" || (Array.isArray(card.languages) && card.languages.includes(languageFilter))) &&
        (fieldFilter === "all" || objects.some((object) => object && object.kind === fieldFilter)) &&
        (truthFilter === "all" || truth[truthFilter] === true) &&
        (evidenceFilter === "all" || evidence[evidenceFilter] === true);
    });
    const grid = byId("card-grid");
    grid.replaceChildren();
    state.visibleCards.forEach((card, index) => {
      const item = element("article", "library-card-item");
      item.setAttribute("role", "listitem");
      const button = element("button", "library-card hapa-card");
      button.type = "button";
      button.dataset.cardIndex = String(index);
      button.dataset.cardType = card.card_type === "construction" ? "skill" : "protocol";
      button.dataset.granularity = "standard";
      button.dataset.state = cardId(card) === cardId(state.cards[state.selectedIndex] || {}) ? "selected" : "idle";
      button.setAttribute("aria-pressed", button.dataset.state === "selected" ? "true" : "false");
      button.setAttribute("aria-controls", "evidence-inspector");
      const sources = sourcesForCard(card);
      const gaps = evidenceGaps(card);
      const fields = [...new Set(graphObjects(card).map((object) => object.kind).filter(Boolean))];
      button.append(element("p", "card-code", cardCode(card) + " · " + cardLanguages(card)), element("h4", "", cardTitle(card)), element("p", "card-summary", availability(card) === "partial" ? "Partial candidate: documented evidence or media gaps remain." : "Candidate hypothesis; not accepted for teaching."));
      const chips = element("div", "card-facets");
      chips.append(element("span", "", humanize(card.card_type || "untyped")), element("span", "", sourceRegistryResolved() ? sources.length + " source" + (sources.length === 1 ? "" : "s") : "Source index unavailable"));
      if (fields.length) chips.append(element("span", "", fields.length + " returned field" + (fields.length === 1 ? "" : "s")));
      else chips.append(element("span", "", state.graphIndexing ? "Graph indexing" : state.graphFailed.has(graphKey(card)) ? "Graph unavailable" : "No graph field returned"));
      button.append(chips);
      const meta = element("div", "card-meta");
      meta.append(element("span", "", "◐ " + availability(card)), element("span", "", gaps.length ? gaps.length + " named gap" + (gaps.length === 1 ? "" : "s") : "No named gaps"));
      button.append(meta);
      button.addEventListener("click", () => selectCard(card));
      item.append(button);
      grid.append(item);
    });
    grid.setAttribute("aria-busy", "false");
    setText("filtered-count", state.visibleCards.length);
    setText("total-count", state.cards.length);
    byId("library-state").hidden = state.visibleCards.length > 0;
    if (!state.visibleCards.length) showLibraryState("empty", "No Cards match", "Clear search or filters to widen this protected local view.", false);
  }

  function addInspectorBlock(root, title, value, values) {
    const block = element("section", "inspector-block");
    block.append(element("h4", "", title));
    if (Array.isArray(values)) {
      if (values.length) {
        const list = element("ul");
        values.forEach((item) => list.append(element("li", "", item)));
        block.append(list);
      } else block.append(element("p", "", value || "None returned"));
    } else block.append(element("p", "", value || "Not supplied"));
    root.append(block);
  }

  function objectLabel(object) {
    if (object && Array.isArray(object.labels) && object.labels[0] && object.labels[0].text) return String(object.labels[0].text);
    if (object && object.identity && object.identity.native_id) return humanize(object.kind) + " · " + String(object.identity.native_id).slice(0, 8);
    return humanize(object && object.kind || "graph object");
  }

  function relationAnalysis(bundle) {
    const graph = bundle && bundle.graph || {};
    const links = Array.isArray(graph.links) ? graph.links : [];
    const objects = Array.isArray(graph.objects) ? graph.objects : [];
    const claims = normalizeClaims(bundle && bundle.claims);
    const references = bundle && bundle.card && bundle.card.graph_refs || {};
    return RELATION_VOCABULARY.map((vocabulary) => {
      const items = [];
      let observable = Boolean(bundle && bundle.graphResolved);
      links.forEach((link) => {
        const relation = String(link && link.relation || "").toLocaleLowerCase();
        if (vocabulary.terms.some((term) => relation.includes(term))) items.push("Edge: " + String(link.relation));
      });
      objects.forEach((object) => {
        const mappings = Array.isArray(object && object.external_mappings) ? object.external_mappings : [];
        mappings.forEach((mapping) => {
          const mappingType = String(mapping && mapping.mapping_type || "").toLocaleLowerCase();
          if (vocabulary.terms.some((term) => mappingType.includes(term))) items.push("External mapping: " + String(mapping.mapping_type));
        });
      });
      if (vocabulary.key === "construal" && Array.isArray(references.construal)) {
        observable = true;
        if (references.construal.length) items.push(references.construal.length + " Card construal reference" + (references.construal.length === 1 ? "" : "s"));
      }
      if (vocabulary.key === "contrast") {
        if (Array.isArray(references.contrast)) observable = true;
        const count = objects.filter((object) => object && object.kind === "contrast_set").length;
        if (count) items.push(count + " scoped contrast-set object" + (count === 1 ? "" : "s"));
      }
      if (vocabulary.key === "disagreement") {
        observable = Boolean(bundle && bundle.claimsResolved);
        dissentClaims(claims).forEach((claim) => items.push("Claim: " + String(claim.relation || "disputed facet")));
      }
      return { key: vocabulary.key, label: vocabulary.label, items: [...new Set(items)], asserted: items.length > 0, observable };
    });
  }

  function updateInspectorFacts(bundle) {
    const root = byId("inspector-facts");
    root.replaceChildren();
    if (!bundle || !bundle.card) {
      ["Truth: no selection", "Evidence: —", "Dissent: —"].forEach((value) => root.append(element("span", "", value)));
      return;
    }
    const facets = truthFacets(bundle.card);
    const sources = sourcesForCard(bundle.card, bundle.sources);
    const dissent = dissentClaims(bundle.claims);
    const dissentState = !bundle.claimsResolved ? "claim response unavailable" : dissent.length ? dissent.length + " asserted" : "none asserted ≠ consensus";
    root.append(
      element("span", "", "Truth: " + (facets.length ? facets.map(humanize).join(" · ") : "No facet returned")),
      element("span", "", "Evidence: " + (bundle.sourcesResolved ? sources.length + " source anchor" + (sources.length === 1 ? "" : "s") : "registry unavailable")),
      element("span", "", "Dissent: " + dissentState)
    );
  }

  function renderInspectableDimensions(bundle, root) {
    const section = element("section", "inspectable-dimensions");
    section.append(
      element("h4", "", "Independent Card dimensions"),
      element("p", "inspectable-dimensions-boundary", "Concept, sense, construction, pronunciation, gesture, and residual stay separate. Missing and unavailable are inspectable results, never invented content.")
    );
    const grid = element("div", "inspectable-dimension-grid");
    inspectableDimensionRows(bundle).forEach((row) => {
      const item = element("article", "inspectable-dimension");
      item.dataset.dimension = row.key;
      item.dataset.status = row.status;
      const header = element("div", "inspectable-dimension-heading");
      header.append(
        element("h5", "", row.label),
        element("span", "", humanize(row.status))
      );
      item.append(header, element("p", "", row.reason));
      const truth = element("p", "inspectable-dimension-truth", "Fixture: " + humanize(row.fixtureTruth) + " · Runtime: " + humanize(row.runtimeTruth) + " · " + humanize(row.teachingTruth));
      item.append(truth);
      if (row.refs.length) {
        const list = element("ul", "inspectable-dimension-refs");
        row.refs.forEach((ref) => list.append(element("li", "", ref)));
        item.append(list);
      } else item.append(element("p", "inspectable-dimension-empty", "No graph reference asserted in this lane."));
      grid.append(item);
    });
    section.append(grid);
    root.append(section);
  }

  function renderOverview(bundle, root) {
    const card = bundle.card;
    renderInspectableDimensions(bundle, root);
    addInspectorBlock(root, "Intended outcome", card.intended_outcome || "Full Card detail has not returned yet.");
    addInspectorBlock(root, "Scope", words(card.scope) || "No scope returned");
    addInspectorBlock(root, "Truth / review facets", "No truth facets returned", truthFacets(card).map(humanize));
    addInspectorBlock(root, "Known evidence gaps", "No named gaps returned", evidenceGaps(card));
    addInspectorBlock(root, "Languages", cardLanguages(card));
    addInspectorBlock(root, "Sync custody", words(card.sync) || "Not returned in summary");
    const identity = element("section", "inspector-block");
    identity.append(element("h4", "", "Stable identity"), element("p", "inspector-id", cardId(card)));
    root.append(identity);
  }

  function renderRelations(bundle, root) {
    const note = element("section", "relation-principle");
    note.append(element("strong", "", "Reading key, not a single authority"), element("p", "", "These six relation types remain explicit whether asserted or absent. Returned edges stay scoped and directional; this interface does not invent equivalence, hierarchy, consensus, or a canonical meaning."));
    root.append(note);
    const board = element("div", "relation-board");
    relationAnalysis(bundle).forEach((relation) => {
      const row = element("section", "relation-row");
      row.dataset.asserted = relation.asserted ? "true" : "false";
      row.dataset.available = relation.observable ? "true" : "false";
      const heading = element("div", "relation-heading");
      heading.append(element("h4", "", relation.label), element("span", "relation-assertion", relation.asserted ? "◆ Asserted in response" : relation.observable ? "○ Not asserted" : "◇ Response unavailable"));
      row.append(heading);
      if (relation.items.length) {
        const list = element("ul");
        relation.items.forEach((item) => list.append(element("li", "", item)));
        row.append(list);
      } else if (!relation.observable) row.append(element("p", "", "The protected response needed to evaluate this relation is unavailable; no assertion is inferred."));
      else row.append(element("p", "", relation.key === "disagreement" ? "No disagreement assertion returned; this is not evidence of consensus." : "Not asserted in this Card response."));
      board.append(row);
    });
    root.append(board);
    const graph = bundle.graph || {};
    const objects = Array.isArray(graph.objects) ? graph.objects : [];
    const links = Array.isArray(graph.links) ? graph.links : [];
    const labels = new Map(objects.map((object) => [object && object.identity && object.identity.global_id, objectLabel(object)]));
    const edgeBlock = element("section", "inspector-block graph-records");
    edgeBlock.append(element("h4", "", "Returned graph edges"));
    if (!bundle.graphResolved) edgeBlock.append(element("p", "", "The protected graph response is unavailable; no edge absence is inferred."));
    else if (!links.length) edgeBlock.append(element("p", "", "No graph edges returned."));
    else {
      const list = element("ul");
      links.forEach((link) => list.append(element("li", "", (labels.get(link.from_id) || "Unlabelled source") + " — " + String(link.relation || "untyped relation") + " → " + (labels.get(link.to_id) || "Unlabelled target") + (Array.isArray(link.residual_ids) && link.residual_ids.length ? " · " + link.residual_ids.length + " residual" + (link.residual_ids.length === 1 ? "" : "s") : ""))));
      edgeBlock.append(list);
    }
    root.append(edgeBlock);
    const objectBlock = element("section", "inspector-block graph-records");
    objectBlock.append(element("h4", "", "Returned graph objects"));
    if (!bundle.graphResolved) objectBlock.append(element("p", "", "The protected graph response is unavailable; no object absence is inferred."));
    else if (!objects.length) objectBlock.append(element("p", "", "No graph objects returned."));
    else {
      const list = element("ul");
      objects.forEach((object) => list.append(element("li", "", humanize(object.kind) + " · " + objectLabel(object) + (object.language ? " · " + String(object.language).toLocaleUpperCase() : ""))));
      objectBlock.append(list);
    }
    root.append(objectBlock);
  }

  function sourceRecord(source) {
    const item = element("article", "source-record");
    item.setAttribute("role", "listitem");
    item.append(element("p", "micro-label", humanize(source.kind || "source")), element("h4", "", source.title || "Untitled source"));
    const facts = element("dl", "source-facts");
    [["Creator", source.creator], ["Publisher", source.publisher], ["Authority", source.authority], ["Year", source.year], ["Modification", source.modification_status], ["Scope", words(source.scope)], ["Supports", words(source.supports)], ["Records", words(source.records)], ["Snapshot observed", source.snapshot_observed], ["License", source.license], ["Permitted use", source.permitted_use], ["Risk / limitation", source.risk], ["URL", source.url], ["Landing URL", source.landing_url], ["Project URL", source.project_url], ["License URL", source.license_url]].forEach(([term, value]) => {
      if (value == null || value === "") return;
      facts.append(element("dt", "", term), element("dd", term.includes("URL") ? "source-url" : "", value));
    });
    item.append(facts);
    return item;
  }

  function renderEvidence(bundle, root) {
    const sources = sourcesForCard(bundle.card, bundle.sources);
    const sourceBlock = element("section", "evidence-group");
    sourceBlock.append(element("h4", "", "Source anchors · " + sources.length));
    if (!bundle.sourcesResolved) sourceBlock.append(element("p", "evidence-absence", "The protected source response is unavailable. No source-anchor absence is inferred."));
    else if (!sources.length) sourceBlock.append(element("p", "evidence-absence", "No source anchor was returned for this Card. That absence remains an evidence gap, not proof of equivalence or consensus."));
    else {
      const list = element("div", "source-card-list");
      list.setAttribute("role", "list");
      sources.forEach((source) => list.append(sourceRecord(source)));
      sourceBlock.append(list);
    }
    root.append(sourceBlock);
    const claims = normalizeClaims(bundle.claims);
    const claimBlock = element("section", "evidence-group");
    claimBlock.append(element("h4", "", "Scoped claims · " + claims.length));
    if (!bundle.claimsResolved) claimBlock.append(element("p", "evidence-absence", "The protected claim response is unavailable. No claim absence is inferred."));
    else if (!claims.length) claimBlock.append(element("p", "evidence-absence", "No claim records returned with the protected graph response."));
    else {
      const list = element("div", "claim-card-list");
      claims.forEach((claim) => {
        const item = element("article", "claim-record");
        item.append(element("p", "micro-label", humanize(claim.relation || "claim")), element("p", "claim-object", words(claim.object) || "No claim object returned"));
        const confidence = claim.confidence || {};
        addInspectorBlock(item, "Confidence & uncertainty", [confidence.value == null ? "Value not supplied" : "Value " + confidence.value, confidence.basis, confidence.uncertainty].filter(Boolean).join(" · "));
        addInspectorBlock(item, "Claim scope", words(claim.scope) || "No scope returned");
        addInspectorBlock(item, "Validation facets", "No facets returned", claimFacets(claim).map(humanize));
        const competing = ["competes_with", "retracts"].flatMap((key) => Array.isArray(claim[key]) ? claim[key].map((value) => humanize(key) + ": " + value) : []);
        if (competing.length) addInspectorBlock(item, "Dissent links", "", competing);
        list.append(item);
      });
      claimBlock.append(list);
    }
    root.append(claimBlock);
    const dissent = dissentClaims(claims);
    const dissentBlock = element("section", "dissent-callout");
    if (!bundle.claimsResolved) dissentBlock.append(element("strong", "", "◇ Dissent response unavailable"), element("p", "", "The protected claim response could not be read, so no agreement or disagreement state is inferred."));
    else dissentBlock.append(element("strong", "", dissent.length ? "! Explicit dissent returned" : "○ No explicit dissent returned"), element("p", "", dissent.length ? dissent.length + " competing, retracting, disputed, or disagreement claim" + (dissent.length === 1 ? " is" : "s are") + " present. No claim is silently promoted over another." : "No disagreement assertion was returned. This is not evidence of consensus, and no source is treated as the single authority."));
    root.append(dissentBlock);
  }

  function conflictApi() {
    return window.HapaConflict && typeof window.HapaConflict.listing === "function" ? window.HapaConflict : null;
  }

  function conflictCanRead(path) {
    const api = conflictApi();
    return Boolean(api && state.authorized && api.routeAvailable(state.routeInventory, "GET", path || ROUTES.lineageConflicts));
  }

  function conflictMutationReady(endpoint) {
    const api = conflictApi();
    return Boolean(api && api.mutationReady({
      authorized: state.authorized,
      csrf: state.csrf,
      capabilityPaths: state.capabilityPaths,
      routes: state.routeInventory
    }, endpoint, ROUTES.lineageConflicts));
  }

  function setConflictWorkbenchState(kind, heading, copy, retry) {
    const panel = byId("conflict-workbench-state");
    const consoleNode = byId("conflict-console");
    if (!panel || !consoleNode) return;
    const hidden = kind === "ready";
    panel.hidden = hidden;
    consoleNode.setAttribute("aria-busy", kind === "loading" ? "true" : "false");
    if (hidden) return;
    panel.dataset.state = kind;
    panel.replaceChildren();
    const symbols = { loading: "◌", empty: "○", error: "!", unauthorized: "×", offline: "◇", partial: "◐", stale: "↻" };
    const symbol = element("span", "state-symbol", symbols[kind] || "◌");
    symbol.setAttribute("aria-hidden", "true");
    const message = element("div");
    message.append(element("strong", "", heading), element("p", "", copy));
    panel.append(symbol, message);
    if (retry) {
      const button = element("button", "hapa-button secondary", "Retry conflict ledger");
      button.type = "button";
      button.addEventListener("click", () => refreshConflictWorkbench(false));
      panel.append(button);
    }
  }

  function conflictRefText(ref) {
    if (!ref) return "Reference unavailable";
    return ref.kind + " · " + ref.id + " · " + (ref.version == null ? "digest-anchored" : "v" + ref.version) + " · " + ref.digest;
  }

  function conflictWireRefText(ref) {
    return ref.kind + " | " + ref.id + " | " + (ref.version == null ? "null" : ref.version) + " | " + ref.digest;
  }

  function appendConflictFormRef(id, ref) {
    const control = byId(id);
    if (!control || !ref) return false;
    const line = conflictWireRefText(ref);
    const lines = String(control.value || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    if (lines.includes(line)) return true;
    const next = lines.concat([line]).join("\n");
    if (lines.length >= 64 || (control.maxLength > 0 && next.length > control.maxLength)) {
      toast("The bounded reference field is full. Remove an exact ref before adding another.", false);
      return false;
    }
    control.value = next;
    control.dispatchEvent(new Event("input", { bubbles: true }));
    return true;
  }

  function renderConflictRefCatalog() {
    const root = byId("conflict-ref-catalog");
    if (!root) return;
    root.replaceChildren();
    if (!state.conflictLoaded) {
      setText("conflict-ref-count", "— refs");
      root.append(element("p", "", "Loading protected committed references…"));
      return;
    }
    const refs = state.conflictListing ? state.conflictListing.availableArtifactRefs : [];
    const query = conflictFormValue("conflict-ref-search").toLocaleLowerCase();
    const visible = refs.filter((ref) => !query || conflictRefText(ref).toLocaleLowerCase().includes(query));
    setText("conflict-ref-count", visible.length + " / " + refs.length + " refs");
    if (!refs.length) {
      root.append(element("p", "", "No committed reference catalog was returned. Exact IDs and digests are not invented."));
      return;
    }
    if (!visible.length) {
      root.append(element("p", "", "No committed exact reference matches this filter."));
      return;
    }
    visible.forEach((ref) => {
      const recordNode = element("article", "conflict-ref-record");
      recordNode.setAttribute("role", "listitem");
      recordNode.append(element("strong", "", humanize(ref.kind)), element("p", "", ref.id), element("code", "", (ref.version == null ? "version null" : "v" + ref.version) + " · " + ref.digest));
      const actions = element("div", "button-row");
      const input = element("button", "hapa-button quiet", ref.kind === "card_manifest" ? "Use Card + input" : "Add input");
      input.type = "button";
      input.addEventListener("click", () => {
        if (ref.kind === "card_manifest") {
          byId("conflict-card-id").value = ref.id;
          byId("conflict-card-version").value = ref.version || "";
        }
        appendConflictFormRef("conflict-input-refs", ref);
        updateConflictActionState();
        byId("conflict-input-refs").focus();
      });
      actions.append(input);
      if (["claim", "source", "evidence"].includes(ref.kind)) {
        const evidence = element("button", "hapa-button quiet", "Add evidence");
        evidence.type = "button";
        evidence.addEventListener("click", () => {
          appendConflictFormRef("conflict-evidence-refs", ref);
          byId("conflict-evidence-refs").focus();
        });
        actions.append(evidence);
      }
      recordNode.append(actions);
      root.append(recordNode);
    });
  }

  function conflictScopeText(value) {
    if (!value) return "No scoped relation returned";
    const parts = [];
    value.languages.forEach((item) => parts.push("language " + item));
    value.communities.forEach((item) => parts.push("community " + item));
    value.regions.forEach((item) => parts.push("region " + item));
    value.registers.forEach((item) => parts.push("register " + item));
    value.interaction_contexts.forEach((item) => parts.push("context " + item));
    if (value.time && (value.time.start || value.time.end)) parts.push("time " + (value.time.start || "open") + " → " + (value.time.end || "open"));
    return parts.length ? parts.join(" · ") : "Explicit empty scope · no broader context inferred";
  }

  function conflictPrimaryArtifact(item) {
    if (!item) return null;
    if (item.activeHeads && item.activeHeads[0]) return item.activeHeads[0].id;
    if (item.artifactRefs && item.artifactRefs[0]) return item.artifactRefs[0].id;
    if (item.action) {
      if (item.action.result) return item.action.result.id;
      if (item.action.inputs[0]) return item.action.inputs[0].id;
    }
    return null;
  }

  function conflictListEntries() {
    const listing = state.conflictListing;
    const conflicts = listing ? listing.conflicts.map((item) => ({ kind: "conflict", key: item.id, artifactId: conflictPrimaryArtifact(item), conflict: item })) : [];
    const actions = state.conflictActions.map((item) => ({ kind: "action", key: item.actionId, artifactId: conflictPrimaryArtifact(item), record: item }));
    const filter = contributionValue("conflict-filter") || "all";
    if (filter === "unsettled") return conflicts.filter((item) => !item.conflict.settled);
    if (filter === "terminal") return actions.filter((item) => item.record.action.action === "retract" || item.record.receipt.tombstone);
    if (["pending_refs", "quarantine"].includes(filter)) return [];
    return conflicts.concat(actions);
  }

  function appendConflictRefChips(root, values, className) {
    const chips = element("div", className || "conflict-ref-chips");
    (values || []).forEach((ref) => chips.append(element("span", "", conflictRefText(ref))));
    if (!values || !values.length) chips.append(element("span", "", "No exact references returned"));
    root.append(chips);
  }

  function renderConflictList() {
    const root = byId("conflict-list");
    if (!root) return;
    root.replaceChildren();
    renderConflictRefCatalog();
    const listing = state.conflictListing;
    if (!state.conflictLoaded) {
      root.append(element("div", "conflict-empty", "Loading protected lineage records…"));
      root.setAttribute("aria-busy", "true");
      setText("conflict-count", "— records");
      return;
    }
    root.setAttribute("aria-busy", "false");
    const entries = conflictListEntries();
    const selectedVisible = entries.some((entry) => entry.artifactId && entry.artifactId === state.conflictSelectedArtifactId);
    const filter = contributionValue("conflict-filter") || "all";
    setText("conflict-count", entries.length + " shown");
    if (!entries.length) {
      let copy = "No lineage conflicts or actions were returned. Empty is not consensus.";
      if (filter === "pending_refs") copy = (listing ? listing.pendingRefCount : 0) + " pending reference fact(s) are reported in aggregate; select All lineage records and inspect exact artifact detail for source closure.";
      if (filter === "quarantine") copy = (listing ? listing.quarantineCount : 0) + " quarantined receipt fact(s) are reported. Unsafe bodies are never rendered; inspect server diagnostics for minimized fingerprints.";
      const empty = element("div", "conflict-empty");
      const symbol = element("span", "", "○");
      symbol.setAttribute("aria-hidden", "true");
      empty.append(symbol, element("p", "", copy));
      root.append(empty);
    }
    entries.forEach((entry) => {
      const button = element("button", "conflict-list-item");
      button.type = "button";
      button.setAttribute("role", "option");
      button.dataset.conflictArtifactId = entry.artifactId || "";
      button.dataset.conflictEntryKey = entry.key;
      const selected = Boolean(entry.artifactId && entry.artifactId === state.conflictSelectedArtifactId);
      button.setAttribute("aria-selected", selected ? "true" : "false");
      button.setAttribute("aria-controls", "conflict-detail");
      button.tabIndex = selected || (!selectedVisible && root.children.length === 0) ? 0 : -1;
      const header = element("header");
      if (entry.kind === "conflict") {
        header.append(element("strong", "", entry.conflict.id), element("span", "status-badge warning", "! " + entry.conflict.activeHeads.length + " source heads"));
        button.append(header, element("small", "", entry.conflict.reasons.map(humanize).join(" · ") || "Reason unavailable"));
        appendConflictRefChips(button, entry.conflict.activeHeads);
      } else {
        header.append(element("strong", "", entry.record.actionId), element("span", "status-badge", humanize(entry.record.custody)));
        button.append(header, element("small", "", humanize(entry.record.action.action) + " · v" + (entry.record.version || "—") + " · " + conflictPrimaryArtifact(entry.record)));
        const chips = element("div", "conflict-action-chips");
        chips.append(element("span", "", entry.record.action.strategy === "presentation_mvr" ? "Presentation only · epistemic none" : "Explicit epistemic lineage"));
        button.append(chips);
      }
      root.append(button);
    });
    const custody = listing ? listing.custody : { localPrivate: 0, localUnacknowledged: 0, acknowledged: 0, peerObserved: 0 };
    byId("conflict-custody-summary").textContent = "◆ " + custody.localPrivate + " private · " + custody.localUnacknowledged + " unacknowledged · " + custody.acknowledged + " acknowledged";
    populateConflictPublishActions();
  }

  function appendConflictFacts(root, values) {
    const facts = element("dl", "conflict-fact-grid");
    values.forEach(([label, value]) => {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value));
      facts.append(row);
    });
    root.append(facts);
  }

  function appendConflictRecord(root, record) {
    const article = element("article", "conflict-record");
    const header = element("header");
    header.append(element("h5", "", record.actionId), element("span", "status-badge", humanize(record.custody)));
    article.append(header, element("p", "", (record.action.strategy === "presentation_mvr" ? "Presentation-compatible merge · display only · epistemic_resolution none" : "Explicit " + humanize(record.action.action) + " lineage · no input erased")));
    const facts = element("dl");
    [
      ["Actor / signing key", (record.action.actorId || "unavailable") + " / " + (record.action.keyId || "unavailable")],
      ["Card", (record.action.cardId || "unavailable") + " · v" + (record.action.cardVersion || "—")],
      ["Occurred", record.action.occurredAt],
      ["Custody", conflictApi().custodyLabel(record.custody)],
      ["Request digest", record.action.requestDigest || "unavailable"],
      ["Receipt", record.receipt.receiptId || "unavailable"],
      ["Receipt digest", record.receipt.digest || "unavailable"],
      ["Origin key", record.receipt.originKey || "unavailable"]
    ].forEach(([label, value]) => {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value));
      facts.append(row);
    });
    article.append(facts);
    const sourceHeading = element("p", "micro-label", "Inputs / exact source heads");
    article.append(sourceHeading);
    appendConflictRefChips(article, record.action.expectedHeads.length ? record.action.expectedHeads : record.action.inputs);
    if (record.action.evidenceRefs.length || record.action.governanceRef || record.action.action === "cite") {
      const citations = element("div", "conflict-section");
      citations.append(element("h4", "", "Citations, evidence & governance"));
      appendConflictRefChips(citations, record.action.evidenceRefs.concat(record.action.governanceRef ? [record.action.governanceRef] : []));
      article.append(citations);
    }
    const inverse = element("p", "", record.action.inverse && record.action.inverse.available
      ? "Inverse available: compensate " + record.action.inverse.compensatesActionId + ". Compensation appends; it never rewrites history."
      : "No inverse advertised. Terminal retraction remains visible and cannot be undone in place.");
    article.append(inverse);
    if (record.receipt.tombstone) article.append(element("p", "", "Tombstone " + humanize(record.receipt.tombstone.state) + " · protected payload retained: " + record.receipt.tombstone.protectedPayloadRetained + " · history remains."));
    if (record.publication.receipt) article.append(element("p", "", "Acknowledgement receipt: feed " + record.publication.receipt.feedKey + " · block " + record.publication.receipt.blockIndex + " / length " + record.publication.receipt.feedLength + " · digest " + record.publication.receipt.digest));
    root.append(article);
  }

  function renderConflictDetail(model) {
    const root = byId("conflict-detail");
    if (!root) return;
    root.replaceChildren();
    if (!model) {
      const empty = element("div", "conflict-detail-empty");
      const symbol = element("span", "", "⫯");
      symbol.setAttribute("aria-hidden", "true");
      const copy = element("div");
      copy.append(element("p", "micro-label", "02 / Exact lineage"), element("h3", "", "Choose a conflict or lineage record"), element("p", "", "No artifact, winner, trust, acknowledgement, or consensus is inferred without an exact protected detail response."));
      empty.append(symbol, copy);
      root.append(empty);
      return;
    }
    const heading = element("header", "conflict-detail-head");
    const copy = element("div");
    copy.append(element("p", "micro-label", "02 / Exact artifact lineage"), element("h3", "", model.artifactId), element("p", "", "Projection " + (model.projectionDigest || "digest unavailable")));
    copy.querySelector("h3").id = "conflict-detail-title";
    heading.append(copy, element("span", "status-badge warning", model.conflicts.length ? "! " + model.conflicts.length + " unresolved conflict(s)" : "○ No conflict returned"));
    root.append(heading);
    const truth = element("div", "conflict-truth-banner");
    const symbol = element("span", "", "⫯");
    symbol.setAttribute("aria-hidden", "true");
    const truthCopy = element("div");
    truthCopy.append(element("strong", "", "Concurrent cultural claims remain co-present"), element("p", "", "Branch position, transport trust, and receipt custody are technical facts. None certifies cultural authority or makes the latest arrival true."));
    truth.append(symbol, truthCopy);
    root.append(truth);
    appendConflictFacts(root, [
      ["Conflicts", model.conflicts.length], ["Artifact states", model.artifacts.length], ["Relations", model.relations.length],
      ["Actions / receipts", model.actions.length], ["Presentation registers", model.presentationRegisters.length], ["Pending refs", model.pendingRefs.length]
    ]);
    if (model.conflicts.length) {
      const section = element("section", "conflict-section");
      section.append(element("h4", "", "Concurrent branches · no winner"));
      const grid = element("div", "conflict-branch-grid");
      model.conflicts.forEach((item) => {
        const recordNode = element("article", "conflict-record");
        recordNode.append(element("h5", "", item.id), element("p", "", item.reasons.map(humanize).join(" · ") + " · settled: " + item.settled));
        recordNode.append(element("p", "micro-label", "Active source heads"));
        appendConflictRefChips(recordNode, item.activeHeads);
        recordNode.append(element("p", "micro-label", "All visible variants"));
        appendConflictRefChips(recordNode, item.artifactRefs);
        grid.append(recordNode);
      });
      section.append(grid);
      root.append(section);
    }
    if (model.artifacts.length) {
      const section = element("section", "conflict-section");
      section.append(element("h4", "", "Lifecycle, retraction & provenance"));
      const grid = element("div", "conflict-branch-grid");
      model.artifacts.forEach((item) => {
        const recordNode = element("article", "conflict-record");
        recordNode.append(element("h5", "", conflictRefText(item.ref)), element("p", "", "Lifecycle: " + humanize(item.lifecycle) + ". Terminal actions: " + (item.terminalActionIds.join(", ") || "none returned") + ". Retraction never deletes lineage history."));
        grid.append(recordNode);
      });
      section.append(grid);
      root.append(section);
    }
    if (model.relations.length) {
      const section = element("section", "conflict-section");
      section.append(element("h4", "", "Forks, citations, synthesis & supersession"));
      const grid = element("div", "conflict-branch-grid");
      model.relations.forEach((item) => {
        const recordNode = element("article", "conflict-record");
        const presentationOnly = item.strategy === "presentation_mvr";
        recordNode.append(element("h5", "", item.actionId || "Action unavailable"), element("p", "", presentationOnly ? "Presentation-compatible multi-value register · epistemic_resolution none" : humanize(item.action) + " · explicit epistemic lineage · inputs remain visible"));
        appendConflictRefChips(recordNode, item.inputs);
        recordNode.append(element("p", "", item.result ? "Result: " + conflictRefText(item.result) : "No result artifact · relationship or presentation operation only"));
        recordNode.append(element("p", "", conflictScopeText(item.relationScope)));
        if (item.compensatedBy.length) recordNode.append(element("p", "", "Compensated by: " + item.compensatedBy.join(", ") + " · history preserved"));
        grid.append(recordNode);
      });
      section.append(grid);
      root.append(section);
    }
    if (model.presentationRegisters.length) {
      const section = element("section", "conflict-section");
      section.append(element("h4", "", "Presentation-compatible values · never epistemic settlement"));
      model.presentationRegisters.forEach((item) => {
        const recordNode = element("article", "conflict-record");
        recordNode.append(element("h5", "", item.field), element("p", "", item.strategy + " · epistemic_resolution " + item.epistemicResolution));
        item.values.forEach((value) => recordNode.append(element("p", "", JSON.stringify(value.value) + " · action " + value.actionId + " · origin " + value.originKey)));
        section.append(recordNode);
      });
      root.append(section);
    }
    if (model.actions.length) {
      const section = element("section", "conflict-section");
      section.append(element("h4", "", "Append-only actions, receipts, citations & inverse"));
      const grid = element("div", "conflict-branch-grid");
      model.actions.forEach((record) => appendConflictRecord(grid, record));
      section.append(grid);
      root.append(section);
    }
    if (model.pendingRefs.length) {
      const section = element("section", "conflict-section");
      section.append(element("h4", "", "Pending source / citation closure"));
      model.pendingRefs.forEach((item) => section.append(element("p", "", conflictRefText(item.ref) + " · roles " + item.roles.join(", "))));
      root.append(section);
    }
  }

  async function selectConflictArtifact(artifactId, focus) {
    const id = String(artifactId || "");
    if (!id) return;
    state.conflictSelectedArtifactId = id;
    renderConflictList();
    const cached = state.conflictDetails.get(id);
    if (cached) renderConflictDetail(cached);
    else {
      const root = byId("conflict-detail");
      root.replaceChildren(element("div", "conflict-empty", "Loading exact artifact lineage…"));
      try {
        const path = ROUTES.lineageConflicts + "/" + encodeURIComponent(id);
        if (!conflictCanRead(path)) throw Object.assign(new Error("detail_route_unavailable"), { code: "capability_unavailable" });
        const model = conflictApi().detail(await requestJson(path));
        if (!model) throw new Error("invalid_lineage_detail");
        state.conflictDetails.set(id, model);
        if (state.conflictSelectedArtifactId === id) renderConflictDetail(model);
      } catch (error) {
        if (state.conflictSelectedArtifactId === id) {
          const unavailable = element("div", "conflict-detail-empty");
          const symbol = element("span", "", error.status === 401 || error.status === 403 ? "×" : "!");
          symbol.setAttribute("aria-hidden", "true");
          const copy = element("div");
          copy.append(element("h3", "", error.status === 404 ? "Artifact lineage not found" : error.status === 401 || error.status === 403 ? "Lineage detail unauthorized" : "Lineage detail unavailable"), element("p", "", "No branch, source head, receipt, or custody is inferred from the failed exact-detail route."));
          unavailable.append(symbol, copy);
          root.replaceChildren(unavailable);
        }
      }
    }
    if (focus) {
      const detailNode = byId("conflict-detail");
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      detailNode.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
      detailNode.focus({ preventScroll: true });
    }
  }

  async function refreshConflictWorkbench(silent) {
    const serial = ++state.conflictRequestSerial;
    const api = conflictApi();
    if (!api || !state.authorized || !conflictCanRead()) {
      state.conflictListing = null;
      state.conflictActions = [];
      state.conflictTrust = null;
      state.conflictLoaded = true;
      state.conflictFailed = true;
      renderConflictList();
      renderConflictDetail(null);
      renderConflictTrustRegistry();
      updateConflictAvailability();
      return false;
    }
    const preserved = state.conflictSelectedArtifactId;
    state.conflictLoaded = false;
    setConflictWorkbenchState("loading", "Loading lineage conflicts", "Reading current protected projection, local actions, receipts, and exact-key trust registry.", false);
    renderConflictList();
    try {
      const results = await Promise.allSettled([
        requestJson(ROUTES.lineageConflicts), requestJson(ROUTES.lineageActions), requestJson(ROUTES.lineageTrust)
      ]);
      if (serial !== state.conflictRequestSerial) return false;
      if (results[0].status !== "fulfilled") throw results[0].reason;
      state.conflictListing = api.listing(results[0].value);
      state.conflictActions = results[1].status === "fulfilled" ? api.actionList(results[1].value).records : [];
      state.conflictTrust = results[2].status === "fulfilled" ? api.trustRegistry(results[2].value) : null;
      state.conflictLoaded = true;
      state.conflictFailed = false;
      state.conflictDetails.clear();
      const candidateIds = state.conflictListing.conflicts.map(conflictPrimaryArtifact).concat(state.conflictActions.map(conflictPrimaryArtifact)).filter(Boolean);
      state.conflictSelectedArtifactId = candidateIds.includes(preserved) ? preserved : null;
      renderConflictList();
      renderConflictDetail(null);
      renderConflictTrustRegistry();
      const partial = results.slice(1).some((item) => item.status === "rejected") || state.conflictListing.status === "partial";
      if (partial) setConflictWorkbenchState("partial", "Partial lineage workbench · degraded", "The conflict projection is readable, but action receipts or technical trust are unavailable. Missing state is not inferred; mutation controls remain capability-gated.", true);
      else if (!candidateIds.length) setConflictWorkbenchState("empty", "No lineage records", "The protected projection returned no conflicts or actions. Empty is not consensus and no cultural winner is inferred.", false);
      else setConflictWorkbenchState("ready", "Lineage ready", "Current exact projection loaded.", false);
      if (state.conflictSelectedArtifactId) await selectConflictArtifact(state.conflictSelectedArtifactId, false);
      if (serial !== state.conflictRequestSerial) return false;
      if (!silent) toast("Lineage conflicts refreshed from the protected local workbench.", true);
      return true;
    } catch (error) {
      if (serial !== state.conflictRequestSerial) return false;
      state.conflictListing = null;
      state.conflictActions = [];
      state.conflictTrust = null;
      state.conflictLoaded = true;
      state.conflictFailed = true;
      state.conflictSelectedArtifactId = null;
      renderConflictList();
      renderConflictDetail(null);
      renderConflictTrustRegistry();
      const unauthorized = error.status === 401 || error.status === 403;
      setConflictWorkbenchState(unauthorized ? "unauthorized" : "error", unauthorized ? "Conflict ledger unauthorized" : "Conflict ledger unavailable", unauthorized ? "Reconnect through the protected local service. No lineage or publication authority is inferred." : "Retry the protected conflict route. Existing browser content is not presented as current lineage truth.", true);
      if (!silent) toast("The conflict ledger is unavailable; no lineage state was inferred.", false);
      return false;
    } finally {
      updateConflictAvailability();
    }
  }

  function conflictFormValue(id) {
    const control = byId(id);
    return control ? String(control.value || "").trim() : "";
  }

  function conflictPublicLabels(id) {
    const rawItems = conflictFormValue(id).split(/[\n,]+/).map((item) => item.trim()).filter(Boolean);
    if (rawItems.length > 64) return null;
    const seen = new Set();
    const result = [];
    for (const item of rawItems) {
      const scalars = Array.from(item);
      const invalidScalar = scalars.some((scalar) => {
        const point = scalar.codePointAt(0);
        return point <= 0x1f || (point >= 0x7f && point <= 0x9f) || (point >= 0xd800 && point <= 0xdfff);
      });
      if (scalars.length > 256 || invalidScalar) return null;
      if (seen.has(item)) continue;
      seen.add(item);
      result.push(item);
    }
    return result;
  }

  function conflictFormScope() {
    const fields = [
      ["languages", "conflict-scope-languages"], ["regions", "conflict-scope-regions"],
      ["communities", "conflict-scope-communities"], ["age_groups", "conflict-scope-age-groups"],
      ["registers", "conflict-scope-registers"], ["interaction_contexts", "conflict-scope-contexts"],
      ["media", "conflict-scope-media"]
    ];
    const value = Object.fromEntries(fields.map(([field, id]) => [field, conflictPublicLabels(id)]));
    if (fields.some(([field]) => value[field] == null)) return false;
    const start = conflictFormValue("conflict-scope-start") || null;
    const end = conflictFormValue("conflict-scope-end") || null;
    const canonicalUtc = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/;
    if ((start && (!canonicalUtc.test(start) || Number.isNaN(Date.parse(start)))) || (end && (!canonicalUtc.test(end) || Number.isNaN(Date.parse(end)))) || (start && end && Date.parse(start) > Date.parse(end))) return false;
    value.time = { start, end };
    return Object.values(value).some((item) => Array.isArray(item) ? item.length : item.start || item.end) ? value : null;
  }

  function conflictPresentationValue() {
    const field = conflictFormValue("conflict-presentation-field");
    const key = field.split(".").pop();
    const raw = conflictFormValue("conflict-presentation-value");
    if (!raw || !["card_form", "density", "collapsed_sections", "media_visibility"].includes(key)) return null;
    if (key === "collapsed_sections") {
      const sections = conflictPublicLabels("conflict-presentation-value");
      if (!sections || !sections.length || sections.some((item) => Array.from(item).length > 128 || !/^[A-Za-z0-9][A-Za-z0-9:._/-]*$/.test(item))) return null;
      return { [key]: sections };
    }
    const choices = {
      card_form: ["chip", "mini", "standard", "detail", "hero"],
      density: ["compact", "comfortable", "expanded"],
      media_visibility: ["auto", "visible", "hidden"]
    };
    return choices[key].includes(raw) ? { [key]: raw } : null;
  }

  function conflictActionCommand() {
    const api = conflictApi();
    if (!api || !state.conflictListing) return null;
    const inputRefs = api.parseReferences(conflictFormValue("conflict-input-refs"));
    const evidenceRefs = api.parseReferences(conflictFormValue("conflict-evidence-refs"));
    const resultText = conflictFormValue("conflict-result-ref");
    const governanceText = conflictFormValue("conflict-governance-ref");
    const resultRef = resultText ? api.parseReference(resultText) : null;
    const governanceRef = governanceText ? api.parseReference(governanceText) : null;
    const action = conflictFormValue("conflict-action-kind");
    const formScope = conflictFormScope();
    const formPresentation = action === "compatible_merge" ? conflictPresentationValue() : null;
    if (inputRefs == null || evidenceRefs == null || (resultText && !resultRef) || (governanceText && !governanceRef) || formScope === false || (action === "compatible_merge" && !formPresentation)) return null;
    return api.actionCommand({
      action,
      actor_id: conflictFormValue("conflict-actor-id"),
      card_id: conflictFormValue("conflict-card-id"),
      card_version: conflictFormValue("conflict-card-version"),
      inputs: inputRefs,
      result: resultRef,
      scope: formScope,
      evidence_refs: evidenceRefs,
      governance_ref: governanceRef,
      presentation: formPresentation,
      expected_projection_digest: state.conflictListing.projectionDigest
    });
  }

  function updateConflictActionFields() {
    const action = conflictFormValue("conflict-action-kind") || "fork";
    const compatible = action === "compatible_merge";
    const retract = action === "retract";
    byId("conflict-presentation-fields").hidden = !compatible;
    byId("conflict-presentation-fields").disabled = !compatible;
    byId("conflict-terminal-fields").hidden = !retract;
    byId("conflict-terminal-fields").disabled = !retract;
    byId("conflict-result-ref").required = ["fork", "supersede"].includes(action);
    byId("conflict-presentation-value").required = compatible;
    setText("conflict-action-boundary", compatible ? "Presentation-compatible · epistemic_resolution none" : action === "cite" ? "Citation relation · no settlement" : action === "retract" ? "Terminal serving state · history remains" : "Epistemic branch · explicit relation only");
  }

  function updateConflictActionState() {
    updateConflictActionFields();
    const button = byId("conflict-action-submit");
    if (!button) return;
    let issue = null;
    if (!conflictMutationReady(ROUTES.lineageActions)) issue = conflictCanRead() ? "Read-only lineage projection. The protected action route or page-scoped CSRF authority is unavailable." : "Protected lineage read and action routes are required.";
    else if (!state.conflictListing || !state.conflictListing.projectionDigest) issue = "Load a current exact projection digest before constructing an action.";
    else if (!conflictActionCommand()) issue = "Complete the exact action shape: canonical refs, required result/scope, bounded IDs, and current projection digest.";
    else if (!byId("conflict-publication-review").checked) issue = "Acknowledge semantic review of every public label and reference.";
    else if (conflictFormValue("conflict-action-kind") === "retract" && !byId("conflict-retract-review").checked) issue = "Confirm terminal retraction while preserving visible history.";
    else if (state.conflictStale) issue = "Projection head changed. Rebase this draft to current source heads or discard it.";
    else if (!byId("conflict-action-form").checkValidity()) issue = "Complete every required bounded field.";
    button.disabled = Boolean(issue);
    const status = byId("conflict-action-state");
    status.dataset.state = issue ? state.conflictStale ? "stale" : "idle" : "ready";
    status.textContent = issue || "Ready to append one exact local-private action. An identical retry uses the same deterministic key.";
    updateConflictPublishState();
    updateConflictTrustState();
  }

  function showConflictStale(error) {
    state.conflictStale = { code: error.code || "stale_projection", detail: error.detail || "The projection head changed before append." };
    byId("conflict-stale-gate").hidden = false;
    setText("conflict-stale-copy", state.conflictStale.detail + " Rebase refreshes the exact projection digest while preserving the visible draft; discard clears unsaved fields.");
    byId("conflict-stale-gate").focus({ preventScroll: false });
    updateConflictActionState();
  }

  async function rebaseConflictDraft() {
    const refreshed = await refreshConflictWorkbench(true);
    if (!refreshed || !state.conflictListing || !state.conflictListing.projectionDigest) {
      updateConflictActionState();
      byId("conflict-action-state").dataset.state = "error";
      byId("conflict-action-state").textContent = "Rebase refresh failed. The stale gate and visible draft remain unchanged; no action was appended.";
      return;
    }
    state.conflictStale = null;
    byId("conflict-stale-gate").hidden = true;
    updateConflictActionState();
    byId("conflict-action-state").textContent = "Draft rebased to the current projection digest. Recheck every source head before appending.";
    byId("conflict-action-state").dataset.state = "stale";
  }

  function discardConflictDraft() {
    byId("conflict-action-form").reset();
    state.conflictStale = null;
    byId("conflict-stale-gate").hidden = true;
    updateConflictActionState();
    byId("conflict-action-state").textContent = "Draft discarded. No local action was appended.";
    byId("conflict-action-state").dataset.state = "success";
  }

  async function submitConflictAction() {
    const command = conflictActionCommand();
    const form = byId("conflict-action-form");
    if (!command || state.conflictStale || !conflictMutationReady(ROUTES.lineageActions)) {
      updateConflictActionState();
      return;
    }
    if (!form.checkValidity()) {
      form.reportValidity();
      updateConflictActionState();
      return;
    }
    const button = byId("conflict-action-submit");
    button.disabled = true;
    form.setAttribute("aria-busy", "true");
    byId("conflict-action-state").dataset.state = "working";
    byId("conflict-action-state").textContent = "Appending one exact local-private lineage action…";
    try {
      const key = await conflictApi().key("lineage-action", command);
      const payload = await mutateJson(ROUTES.lineageActions, command, key);
      await refreshConflictWorkbench(true);
      const artifactId = payload && payload.record ? conflictPrimaryArtifact(conflictApi().record(payload.record)) : null;
      if (artifactId) await selectConflictArtifact(artifactId, false);
      form.reset();
      byId("conflict-action-state").dataset.state = "success";
      byId("conflict-action-state").textContent = "Local-private lineage action appended. It is not queued, acknowledged, consensus, or cultural validation.";
      toast("Exact local-private lineage action appended.", true);
    } catch (error) {
      if (error.code === "stale_projection" || error.code === "stale_version") showConflictStale(error);
      else {
        byId("conflict-action-state").dataset.state = "error";
        byId("conflict-action-state").textContent = error.detail || "Action not acknowledged. The visible draft remains unsaved and available for retry.";
        toast("Lineage action was not acknowledged; no append is claimed.", false);
      }
    } finally {
      form.removeAttribute("aria-busy");
      updateConflictActionState();
    }
  }

  function populateConflictPublishActions() {
    const select = byId("conflict-publish-action");
    if (!select) return;
    const preserved = select.value;
    select.replaceChildren(new Option("No publishable action selected", ""));
    state.conflictActions.forEach((record) => {
      const option = new Option(record.actionId + " · " + humanize(record.custody) + " · v" + (record.version || "—"), record.actionId);
      select.append(option);
    });
    if (state.conflictActions.some((record) => record.actionId === preserved)) select.value = preserved;
    updateConflictPublishState();
  }

  function selectedConflictActionRecord() {
    const id = conflictFormValue("conflict-publish-action");
    return state.conflictActions.find((record) => record.actionId === id) || null;
  }

  function updateConflictPublishState() {
    const button = byId("conflict-publish-submit");
    if (!button) return;
    const record = selectedConflictActionRecord();
    const mode = conflictFormValue("conflict-publish-mode") || "queue";
    const ready = conflictMutationReady(ROUTES.lineagePublish) && record && record.version && byId("conflict-publish-review").checked && (mode !== "push" || state.conflictPushAvailable);
    button.disabled = !ready;
    const status = byId("conflict-publish-state");
    if (!conflictMutationReady(ROUTES.lineagePublish)) status.textContent = conflictCanRead() ? "Read-only actions. Publication capability or CSRF authority is unavailable." : "Protected lineage authority required.";
    else if (!record) status.textContent = "Choose an exact local action receipt.";
    else if (!byId("conflict-publish-review").checked) status.textContent = "Acknowledge that outbox intent is not peer acknowledgement or validation.";
    else if (mode === "push" && !state.conflictPushAvailable) status.textContent = "Push unavailable. The resident did not advertise a live Hypercore acknowledgement path; no acknowledgement can be claimed.";
    else status.textContent = mode === "queue" ? "Ready to queue a receipt-only intent as local_unacknowledged." : "Ready to push; acknowledged is shown only if the service returns an exact immutable receipt.";
  }

  async function submitConflictPublish() {
    const record = selectedConflictActionRecord();
    const command = record && conflictApi().publicationCommand({ action_id: record.actionId, expected_version: record.version, mode: conflictFormValue("conflict-publish-mode") });
    if (!command || !conflictMutationReady(ROUTES.lineagePublish) || !byId("conflict-publish-review").checked || (command.mode === "push" && !state.conflictPushAvailable)) {
      updateConflictPublishState();
      return;
    }
    const button = byId("conflict-publish-submit");
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    byId("conflict-publish-state").textContent = command.mode === "queue" ? "Queueing receipt-only intent…" : "Pushing receipt and verifying acknowledgement…";
    try {
      const key = await conflictApi().key("lineage-publish", command);
      const payload = await mutateJson(ROUTES.lineagePublish, command, key);
      const acknowledged = payload && payload.status === "acknowledged" && payload.publication && payload.publication.acknowledged === true && payload.publication.receipt;
      byId("conflict-publish-state").dataset.state = "success";
      byId("conflict-publish-state").textContent = acknowledged ? "Acknowledged from exact immutable feed receipt. This remains transport custody, not cultural truth." : "Receipt queued as local_unacknowledged. No peer acknowledgement, consensus, or validation is claimed.";
      await refreshConflictWorkbench(true);
      toast(acknowledged ? "Exact feed acknowledgement verified." : "Receipt queued; acknowledgement remains pending.", true);
    } catch (error) {
      byId("conflict-publish-state").dataset.state = "error";
      byId("conflict-publish-state").textContent = error.detail || "Publication operation failed. Custody remains at the last verified state.";
      toast("Publication custody did not advance without a verified response.", false);
    } finally {
      button.removeAttribute("aria-busy");
      updateConflictPublishState();
    }
  }

  function renderConflictTrustRegistry() {
    const root = byId("conflict-trust-registry");
    if (!root) return;
    root.replaceChildren();
    const registry = state.conflictTrust;
    if (!registry) {
      root.append(element("p", "", "Protected exact-key trust registry unavailable. No signing key or authority state is inferred."));
      return;
    }
    const policy = element("p", "conflict-trust-policy", "Policy · " + humanize(registry.policy.basis) + " · unknown keys " + humanize(registry.policy.unknown) + " · aliases " + humanize(registry.policy.aliases) + ". Cultural authority is never inferred.");
    root.append(policy);
    if (!registry.states.length) {
      root.append(element("p", "", "No exact signing-key states returned. Unknown keys remain quarantined."));
      return;
    }
    registry.states.forEach((item) => {
      const row = element("article", "conflict-trust-record");
      row.setAttribute("role", "listitem");
      const heading = element("div");
      heading.append(element("strong", "", item.keyId), element("span", "status-badge", humanize(item.state)));
      const use = element("button", "hapa-button quiet", "Use exact key");
      use.type = "button";
      use.addEventListener("click", () => {
        byId("conflict-trust-key").value = item.keyId;
        byId("conflict-trust-version").value = String(item.version == null ? 0 : item.version);
        updateConflictTrustState();
        byId("conflict-trust-decision").focus();
      });
      row.append(heading, element("p", "", "Reason " + item.reasonCode + " · version " + (item.version == null ? "unavailable" : item.version) + " · " + item.updatedAt), use);
      root.append(row);
    });
  }

  function updateConflictTrustState() {
    const button = byId("conflict-trust-submit");
    if (!button) return;
    const command = conflictApi() && conflictApi().trustCommand({
      key_id: conflictFormValue("conflict-trust-key"),
      state: conflictFormValue("conflict-trust-decision"),
      reason_code: conflictFormValue("conflict-trust-reason"),
      expected_version: conflictFormValue("conflict-trust-version")
    });
    const ready = conflictMutationReady(ROUTES.lineageTrust) && command && byId("conflict-trust-review").checked;
    button.disabled = !ready;
    const status = byId("conflict-trust-state");
    if (!conflictMutationReady(ROUTES.lineageTrust)) status.textContent = conflictCanRead() ? "Read-only trust registry. Exact-key mutation authority is unavailable." : "Protected trust registry required.";
    else if (!command) status.textContent = "Enter an exact opaque key ID, technical state, reason code, and current version.";
    else if (!byId("conflict-trust-review").checked) status.textContent = "Acknowledge that technical key trust is not cultural authority.";
    else status.textContent = "Ready to update exact signing-key trust. Aliases remain non-authoritative.";
  }

  async function submitConflictTrust() {
    const command = conflictApi() && conflictApi().trustCommand({
      key_id: conflictFormValue("conflict-trust-key"),
      state: conflictFormValue("conflict-trust-decision"),
      reason_code: conflictFormValue("conflict-trust-reason"),
      expected_version: conflictFormValue("conflict-trust-version")
    });
    if (!command || !conflictMutationReady(ROUTES.lineageTrust) || !byId("conflict-trust-review").checked) {
      updateConflictTrustState();
      return;
    }
    const button = byId("conflict-trust-submit");
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    byId("conflict-trust-state").textContent = "Updating exact signing-key trust…";
    try {
      const key = await conflictApi().key("lineage-trust", command);
      const payload = await mutateJson(ROUTES.lineageTrust, command, key);
      state.conflictTrust = conflictApi().trustRegistry(payload && payload.registry);
      renderConflictTrustRegistry();
      byId("conflict-trust-state").dataset.state = "success";
      byId("conflict-trust-state").textContent = "Technical key state updated. No cultural authority or claim truth was certified.";
      byId("conflict-trust-version").value = String(payload && payload.trust && payload.trust.version || command.expected_version + 1);
      toast("Exact signing-key trust updated.", true);
    } catch (error) {
      byId("conflict-trust-state").dataset.state = "error";
      byId("conflict-trust-state").textContent = error.detail || "Trust registry update failed. No technical trust state is claimed.";
      toast("Signing-key trust was not updated.", false);
    } finally {
      button.removeAttribute("aria-busy");
      updateConflictTrustState();
    }
  }

  function updateConflictAvailability() {
    const read = conflictCanRead();
    byId("conflict-refresh").disabled = !read;
    if (!state.authorized) setConflictWorkbenchState("unauthorized", "Conflict ledger unauthorized", "Reconnect through the protected local Hapa service. No branch, receipt, trust, or custody is inferred.", true);
    else if (!read && state.conflictLoaded) setConflictWorkbenchState("error", "Conflict route unavailable", "The service did not advertise the protected conflict read route. No lineage state is inferred.", true);
    updateConflictActionState();
  }

  function multimodalApi() {
    return window.HapaMultimodal && typeof window.HapaMultimodal.production === "function" ? window.HapaMultimodal : null;
  }

  function multimodalSegmentLabel(api, segment) {
    return segment.tierLabel + " · " + api.formatTime(segment.start) + "–" + api.formatTime(segment.end) + " · " + segment.value + " · " + segment.provenance;
  }

  function updateMultimodalSelection(api, model, segmentId, focus) {
    const segments = api.allSegments(model);
    const segment = segments.find((item) => item.id === segmentId) || segments[0] || null;
    state.multimodalSegmentId = segment && segment.id || null;
    all("[data-timeline-segment]").forEach((button) => {
      const selected = segment && button.dataset.timelineSegment === segment.id;
      button.setAttribute("aria-pressed", selected ? "true" : "false");
      button.dataset.state = selected ? "selected" : "idle";
      if (selected && focus) button.focus();
    });
    const detail = byId("multimodal-selection-detail");
    const caption = byId("multimodal-caption-copy");
    if (!detail || !caption) return;
    if (!segment) {
      detail.textContent = "No timed segment returned. Every lane remains an explicit no-assertion state.";
      caption.textContent = model.captionState;
      return;
    }
    detail.textContent = multimodalSegmentLabel(api, segment);
    const cue = api.captionAt(model, segment.start);
    caption.textContent = cue
      ? api.formatTime(cue.start) + "–" + api.formatTime(cue.end) + " · " + cue.text + " · Non-evidence"
      : model.captionState;
  }

  function renderMultimodalTimeline(api, model) {
    const section = element("section", "multimodal-timeline");
    section.setAttribute("aria-labelledby", "multimodal-timeline-title");
    const heading = element("div", "multimodal-section-head");
    const headingCopy = element("div");
    headingCopy.append(element("p", "micro-label", "Parallel annotation tiers"), element("h4", "", "Time stays attached to provenance"));
    headingCopy.querySelector("h4").id = "multimodal-timeline-title";
    heading.append(headingCopy, element("span", "count-chip", model.duration == null ? "NO TIME BOUNDS" : api.formatTime(model.duration)));
    section.append(heading);
    const help = element("p", "timeline-keyboard-help", model.duration == null
      ? "No licensed source duration exists, so the annotation skeleton does not draw pretend bars."
      : "Tab to a segment. Use Left/Right to move by time and Home/End to jump to the first/last marker.");
    section.append(help);
    const scale = element("div", "multimodal-time-scale");
    if (model.duration == null) scale.append(element("span", "", "Time bounds unavailable · no timing inferred"));
    else [0, 1000, 2000, 3000, 4000].forEach((time) => scale.append(element("span", "", api.formatTime(time))));
    section.append(scale);
    const lanes = element("div", "multimodal-lanes");
    lanes.setAttribute("role", "list");
    lanes.setAttribute("aria-label", "Speech, embodiment, phase, function, and interpretation annotation tiers");
    const sorted = api.allSegments(model);
    model.tiers.forEach((tier) => {
      const row = element("section", "multimodal-lane");
      row.dataset.tier = tier.key;
      row.setAttribute("role", "listitem");
      const label = element("div", "multimodal-lane-label");
      label.append(element("strong", "", tier.label), element("small", "", tier.provenance));
      const track = element("div", "multimodal-lane-track");
      track.setAttribute("aria-label", tier.label + " tier");
      if (!tier.segments.length) {
        const empty = element("span", "multimodal-empty-tier", model.mode === "synthetic" && ["function", "interpretation"].includes(tier.key)
          ? "Empty on purpose · no synthetic assertion"
          : "No time-bound observation returned");
        track.append(empty);
      } else {
        tier.segments.forEach((segment) => {
          const button = element("button", "multimodal-segment", segment.value);
          button.type = "button";
          button.dataset.timelineSegment = segment.id;
          button.dataset.tier = tier.key;
          button.style.setProperty("--segment-start", (segment.start / model.duration * 100) + "%");
          button.style.setProperty("--segment-width", ((segment.end - segment.start) / model.duration * 100) + "%");
          button.setAttribute("aria-label", multimodalSegmentLabel(api, { ...segment, tierLabel: tier.label }));
          button.setAttribute("aria-pressed", "false");
          button.addEventListener("click", () => updateMultimodalSelection(api, model, segment.id, false));
          button.addEventListener("keydown", (event) => {
            if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
            let index = sorted.findIndex((item) => item.id === segment.id);
            if (event.key === "Home") index = 0;
            else if (event.key === "End") index = sorted.length - 1;
            else index = (index + (event.key === "ArrowRight" ? 1 : -1) + sorted.length) % sorted.length;
            updateMultimodalSelection(api, model, sorted[index].id, true);
            event.preventDefault();
          });
          track.append(button);
        });
      }
      row.append(label, track);
      lanes.append(row);
    });
    section.append(lanes);
    const selected = element("p", "multimodal-selection-detail");
    selected.id = "multimodal-selection-detail";
    selected.setAttribute("role", "status");
    selected.setAttribute("aria-live", "polite");
    section.append(selected);
    return section;
  }

  function renderMultimodal(bundle, root) {
    const api = multimodalApi();
    if (!api) {
      addInspectorBlock(root, "Multimodal timeline unavailable", "The browser model did not load; no media or annotation state is inferred.");
      return;
    }
    if (cardCode(bundle.card) !== "C08") {
      const empty = element("section", "multimodal-not-applicable");
      empty.append(element("div", "empty-sigil", "◫"), element("h4", "", "No multimodal timeline for this Card"), element("p", "", "This detail view is reserved for returned multimodal record sets. No gesture, sign, timing, or media is inferred for the selected Card."));
      root.append(empty);
      return;
    }
    const model = state.multimodalMode === "synthetic" ? api.synthetic() : api.production(bundle.card);
    const shell = element("article", "multimodal-dossier hapa-card");
    shell.dataset.cardType = "media";
    shell.dataset.granularity = "detail";
    shell.dataset.state = model.mode === "synthetic" ? "selected" : "blocked";
    const controls = element("div", "multimodal-mode-switch");
    controls.setAttribute("role", "radiogroup");
    controls.setAttribute("aria-label", "Multimodal record view");
    const modeOptions = [
      { key: "production", label: "Production record" },
      { key: "synthetic", label: "Synthetic protocol fixture" }
    ];
    modeOptions.forEach((option) => {
      const button = element("button", "hapa-button quiet", option.label);
      button.type = "button";
      button.id = "multimodal-mode-" + option.key;
      button.setAttribute("role", "radio");
      button.setAttribute("aria-checked", model.mode === option.key ? "true" : "false");
      button.tabIndex = model.mode === option.key ? 0 : -1;
      button.dataset.state = model.mode === option.key ? "selected" : "idle";
      const selectMode = (mode) => {
        state.multimodalMode = mode;
        state.multimodalSegmentId = null;
        renderSelectedInspector();
        const next = byId("multimodal-mode-" + mode);
        if (next) next.focus();
      };
      button.addEventListener("click", () => selectMode(option.key));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
        const current = modeOptions.findIndex((candidate) => candidate.key === option.key);
        let index = current;
        if (event.key === "Home") index = 0;
        else if (event.key === "End") index = modeOptions.length - 1;
        else index = (current + (["ArrowRight", "ArrowDown"].includes(event.key) ? 1 : -1) + modeOptions.length) % modeOptions.length;
        selectMode(modeOptions[index].key);
        event.preventDefault();
      });
      controls.append(button);
    });
    shell.append(controls);

    const truth = element("section", "multimodal-truth-banner");
    truth.dataset.state = model.mode === "synthetic" ? "synthetic" : "unavailable";
    truth.append(
      element("strong", "", model.mode === "synthetic" ? "◇ Synthetic protocol · non-evidence" : "! Candidate C08 · licensed video unavailable"),
      element("p", "", model.mode === "synthetic"
        ? "This optional fixture demonstrates independent tiers, overlap, captions, and keyboard movement. It contains no media bytes and makes no C08 timing, function, or cultural claim."
        : "Production stays media-unavailable and not accepted for teaching. The interface creates no video element, play control, transcript, timing, pose, or derived cultural assertion.")
    );
    shell.append(truth);

    const stage = element("section", "multimodal-stage");
    stage.dataset.state = model.mode === "synthetic" ? "synthetic" : "unavailable";
    stage.setAttribute("aria-labelledby", "multimodal-stage-title");
    const visual = element("div", "multimodal-stage-visual");
    visual.setAttribute("role", "img");
    visual.setAttribute("aria-label", model.mode === "synthetic" ? "Synthetic empty video canvas; no media bytes" : "Video unavailable; no licensed playable source");
    visual.append(element("span", "multimodal-frame-corner", ""), element("div", "multimodal-stage-sigil", model.mode === "synthetic" ? "◇" : "◫"));
    const stageCopy = element("div", "multimodal-stage-copy");
    stageCopy.append(element("p", "micro-label", "Video-first media record"), element("h4", "", model.title), element("p", "", model.mediaReason));
    stageCopy.querySelector("h4").id = "multimodal-stage-title";
    const chips = element("div", "multimodal-state-chips");
    (model.mode === "synthetic"
      ? ["No media bytes", "Never playable", "Arbitrary timing", "Non-evidence"]
      : ["Video unavailable", "License absent", "No timing inferred", "Text + keyboard path"]
    ).forEach((label) => chips.append(element("span", "", label)));
    stageCopy.append(chips);
    stage.append(visual, stageCopy);
    shell.append(stage);

    shell.append(renderMultimodalTimeline(api, model));

    const caption = element("section", "multimodal-captions");
    caption.setAttribute("aria-labelledby", "multimodal-caption-title");
    caption.append(element("p", "micro-label", "Captions / textual equivalent"), element("h4", "", model.mode === "synthetic" ? "Synthetic marker captions" : "Captions unavailable"));
    caption.querySelector("h4").id = "multimodal-caption-title";
    const captionCopy = element("p", "", model.captionState);
    captionCopy.id = "multimodal-caption-copy";
    captionCopy.setAttribute("aria-live", "polite");
    caption.append(captionCopy);
    shell.append(caption);

    const versions = element("section", "multimodal-versions");
    versions.append(element("p", "micro-label", "Independent version ledger"), element("h4", "", "Media, annotations, pose, and claims do not collapse"));
    const versionList = element("dl", "multimodal-version-list");
    model.records.forEach((record) => {
      const row = element("div", "");
      row.append(element("dt", "", record.kind), element("dd", "", record.version), element("dd", "multimodal-record-state", record.state), element("dd", "multimodal-record-id", record.id));
      versionList.append(row);
    });
    versions.append(versionList, element("p", "multimodal-claim-boundary", model.claimsState));
    shell.append(versions);

    const languageBoundary = element("section", "multimodal-language-boundary");
    languageBoundary.append(element("strong", "", "Signed languages are languages, never gesture tiers"));
    const languageList = element("ul");
    model.languages.forEach((language) => languageList.append(element("li", "", language.label + " · " + language.code + " · " + humanize(language.modality) + " language record · " + language.role)));
    languageBoundary.append(languageList, element("p", "", model.boundary));
    shell.append(languageBoundary);
    root.append(shell);
    updateMultimodalSelection(api, model, state.multimodalSegmentId, false);
  }

  function renderSelectedInspector() {
    const bundle = state.selectedBundle;
    if (!bundle || !bundle.card) return;
    const card = bundle.card;
    byId("evidence-inspector").dataset.tab = state.inspectorTab;
    setText("inspector-title", cardTitle(card));
    byId("inspector-state").textContent = bundle.loading ? "◌ Loading protected detail" : bundle.partial ? "◐ Partial protected detail" : "◐ Scoped candidate detail";
    updateInspectorFacts(bundle);
    const content = byId("inspector-content");
    content.replaceChildren();
    const active = byId("inspector-tab-" + state.inspectorTab);
    content.setAttribute("aria-labelledby", active.id);
    if (state.inspectorTab === "relations") renderRelations(bundle, content);
    else if (state.inspectorTab === "evidence") renderEvidence(bundle, content);
    else if (state.inspectorTab === "multimodal") renderMultimodal(bundle, content);
    else renderOverview(bundle, content);
  }

  function setInspectorTab(name, focus) {
    if (!["overview", "relations", "evidence", "multimodal"].includes(name)) return;
    state.inspectorTab = name;
    byId("inspector-content").setAttribute("aria-labelledby", "inspector-tab-" + name);
    all("[data-inspector-tab]").forEach((button) => {
      const active = button.dataset.inspectorTab === name;
      button.setAttribute("aria-selected", active ? "true" : "false");
      button.tabIndex = active ? 0 : -1;
      if (active && focus) button.focus();
    });
    renderSelectedInspector();
  }

  function resetInspector(stateLabel, message) {
    state.selectedBundle = null;
    state.selectedIndex = -1;
    state.inspectorTab = "overview";
    byId("evidence-inspector").dataset.tab = "overview";
    setText("selected-count", "0");
    setText("inspector-title", "No Card selected");
    byId("inspector-state").textContent = stateLabel;
    updateInspectorFacts(null);
    all("[data-inspector-tab]").forEach((button) => {
      const active = button.dataset.inspectorTab === "overview";
      button.setAttribute("aria-selected", active ? "true" : "false");
      button.tabIndex = active ? 0 : -1;
    });
    const content = byId("inspector-content");
    content.setAttribute("aria-labelledby", "inspector-tab-overview");
    content.replaceChildren();
    const sigil = element("div", "empty-sigil", "⌬");
    sigil.setAttribute("aria-hidden", "true");
    content.append(sigil, element("p", "", message));
  }

  function showSummary(card, loading) {
    const cachedGraph = graphBundleFor(card);
    state.selectedBundle = {
      card,
      graph: cachedGraph && cachedGraph.graph,
      claims: cachedGraph && cachedGraph.claims,
      sources: sourcesForCard(card),
      graphResolved: Boolean(cachedGraph && cachedGraph.graph),
      claimsResolved: Boolean(cachedGraph && cachedGraph.claims),
      sourcesResolved: sourceRegistryResolved(),
      loading,
      partial: true
    };
    renderSelectedInspector();
  }

  function renderDetail(bundle) {
    state.selectedBundle = bundle;
    renderSelectedInspector();
  }

  async function selectCard(card) {
    state.multimodalMode = "production";
    state.multimodalSegmentId = null;
    state.selectedIndex = state.cards.findIndex((candidate) => cardId(candidate) === cardId(card));
    renderCards();
    showSummary(card, true);
    setText("selected-count", "1");
    const inspector = byId("evidence-inspector");
    inspector.scrollTop = 0;
    if (matchMedia("(max-width: 860px)").matches) inspector.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    const cached = state.detailByCard.get(graphKey(card));
    if (cached) {
      renderDetail(cached);
      return;
    }
    const selectedCode = graphKey(card);
    const cachedGraph = graphBundleFor(card);
    const results = await Promise.allSettled([
      requestJson(ROUTES.cards + "/" + encodeURIComponent(cardCode(card))),
      cachedGraph ? Promise.resolve(cachedGraph) : requestJson(ROUTES.graph + encodeURIComponent(cardCode(card)))
    ]);
    if (!state.cards[state.selectedIndex] || graphKey(state.cards[state.selectedIndex]) !== selectedCode) return;
    const detail = results[0].status === "fulfilled" ? results[0].value : null;
    const graphPayload = results[1].status === "fulfilled" ? results[1].value : cachedGraph;
    if (graphPayload) {
      state.graphByCard.set(selectedCode, graphPayload);
      state.graphFailed.delete(selectedCode);
    }
    const fullCard = detail && detail.card || card;
    const bundle = {
      card: fullCard,
      graph: graphPayload && graphPayload.graph || detail && detail.graph,
      claims: graphPayload && graphPayload.claims || detail && detail.claims,
      sources: sourcesForCard(fullCard, detail && detail.sources),
      inspectableDimensions: detail && detail.inspectable_dimensions,
      graphResolved: Boolean(graphPayload && graphPayload.graph || detail && detail.graph),
      claimsResolved: Boolean(graphPayload && graphPayload.claims || detail && detail.claims),
      sourcesResolved: Boolean(detail && Array.isArray(detail.sources)) || sourceRegistryResolved(),
      loading: false,
      partial: !detail || !graphPayload
    };
    state.detailByCard.set(selectedCode, bundle);
    renderDetail(bundle);
    if (!detail) {
      toast("Full evidence details are unavailable. The partial Card summary remains visible.", false);
    }
  }

  function recommendationText(value, maximum) {
    return typeof value === "string" && value.length <= maximum ? value : null;
  }

  function recommendationNumber(value, minimum, maximum) {
    return typeof value === "number" && Number.isFinite(value) && value >= minimum && value <= maximum ? value : null;
  }

  function recommendationDigest(value) {
    return typeof value === "string" && /^[a-f0-9]{64}$/.test(value) ? value : null;
  }

  function normalizeRecommendationPolicy(payload) {
    const body = payload && payload.ok === true && payload.policy && typeof payload.policy === "object" ? payload.policy : payload;
    const expected = RECOMMENDATION_FACTORS.map((factor) => factor.key);
    const factors = body && Array.isArray(body.factors) ? body.factors : [];
    if (
      !body || body.factor_count !== expected.length || factors.length !== expected.length ||
      !factors.every((factor, index) => factor === expected[index]) ||
      recommendationNumber(body.default_weight, 0, 2) == null ||
      !recommendationDigest(body.policy_digest)
    ) return null;
    return {
      policyVersion: recommendationText(body.policy_version, 160),
      policyDigest: body.policy_digest,
      factors: factors.slice(),
      defaultWeight: body.default_weight,
      persistence: recommendationText(body.persistence, 80),
      ordering: recommendationText(body.ordering, 120),
      truthStatus: recommendationText(body.truth_status, 120)
    };
  }

  function normalizeRecommendationFactor(value) {
    if (!value || !RECOMMENDATION_FACTOR_KEYS.has(value.name)) return null;
    const interval = Array.isArray(value.interval) && value.interval.length === 2
      ? value.interval.map((item) => recommendationNumber(item, 0, 1))
      : [null, null];
    const numbers = [value.value, value.uncertainty, value.effective_value].map((item) => recommendationNumber(item, 0, 1));
    const weight = recommendationNumber(value.weight, 0, 2);
    if (numbers.some((item) => item == null) || interval.some((item) => item == null) || weight == null) return null;
    return {
      name: value.name,
      value: numbers[0],
      uncertainty: numbers[1],
      interval,
      weight,
      effectiveValue: numbers[2],
      basis: recommendationText(value.basis, 160),
      reviewStatus: recommendationText(value.review_status, 120),
      evidenceDebt: recommendationText(value.evidence_debt, 120),
      truthStatus: recommendationText(value.truth_status, 120)
    };
  }

  function normalizeRecommendationBridge(value) {
    if (!value || typeof value !== "object") return null;
    const language = recommendationText(value.language, 120);
    const relation = recommendationText(value.relation, 96);
    const explanationCode = recommendationText(value.explanation_code, 96);
    const confidence = recommendationNumber(value.confidence, 0, 1);
    if (!language || !relation || !explanationCode || confidence == null) return null;
    return {
      language,
      relation,
      learnerPosition: recommendationText(value.learner_position, 96),
      confidence,
      evidenceCount: Number.isInteger(value.evidence_count) && value.evidence_count >= 0 ? value.evidence_count : 0,
      counterevidenceCount: Number.isInteger(value.counterevidence_count) && value.counterevidence_count >= 0 ? value.counterevidence_count : 0,
      explanationCode,
      text: value.text == null ? null : recommendationText(value.text, 500),
      truthStatus: recommendationText(value.truth_status, 120)
    };
  }

  function normalizeRecommendationRow(value, allowedCodes) {
    if (!value || typeof value !== "object") return null;
    const code = recommendationText(value.candidate_code, 96);
    const actionName = recommendationText(value.action, 96);
    const obligations = value.obligations && typeof value.obligations === "object" ? value.obligations : {};
    const growth = value.growth && typeof value.growth === "object" ? value.growth : {};
    if (!code || !allowedCodes.has(code) || !RECOMMENDATION_ACTIONS.has(actionName) || !Number.isInteger(value.rank) || value.rank < 1) return null;
    const lanes = ["review", "misconception", "evidence_gap", "total"].map((key) => Number.isInteger(obligations[key]) && obligations[key] >= 0 && obligations[key] <= 3 ? obligations[key] : null);
    const utility = recommendationNumber(growth.utility, 0, 1);
    if (lanes.some((lane) => lane == null) || utility == null) return null;
    const factors = Array.isArray(value.factors) ? value.factors.map(normalizeRecommendationFactor).filter(Boolean) : [];
    if (factors.length !== RECOMMENDATION_FACTORS.length || new Set(factors.map((factor) => factor.name)).size !== RECOMMENDATION_FACTORS.length) return null;
    const selection = value.lesson_selection && typeof value.lesson_selection === "object" ? value.lesson_selection : {};
    return {
      rank: value.rank,
      candidateCode: code,
      title: recommendationText(value.title, 240),
      languages: Array.isArray(value.languages)
        ? value.languages.map((language) => recommendationText(language, 64)).filter(Boolean).slice(0, 12)
        : [],
      intendedOutcome: value.intended_outcome == null ? null : recommendationText(value.intended_outcome, 1200),
      durationMinutes: recommendationNumber(value.duration_minutes, 0, 240),
      action: actionName,
      obligations: {
        review: lanes[0], misconception: lanes[1], evidenceGap: lanes[2], total: lanes[3],
        earliestDueAt: value.obligations.earliest_unsatisfied_due_at == null ? null : recommendationText(value.obligations.earliest_unsatisfied_due_at, 40),
        openErrorOccurrences: Number.isInteger(obligations.open_error_occurrences) && obligations.open_error_occurrences >= 0 ? obligations.open_error_occurrences : 0,
        requiredDimensionGapCount: Array.isArray(obligations.required_dimension_gaps) ? obligations.required_dimension_gaps.length : 0,
        possibleInterferenceCurrent: obligations.possible_interference_current === true
      },
      growthUtility: utility,
      factors,
      bridges: Array.isArray(value.known_language_bridges) ? value.known_language_bridges.map(normalizeRecommendationBridge).filter(Boolean) : [],
      truthStatus: recommendationText(value.truth_status, 120),
      lessonSelection: {
        adaptationLabel: recommendationText(selection.adaptation_label, 96),
        laterLearnersOnly: selection.later_learners_only === true,
        rankEffect: selection.rank_effect === "none" ? "none" : null,
        provenBetter: selection.proven_better === true,
        linguisticTruth: selection.linguistic_truth === true,
        culturalTruth: selection.cultural_truth === true
      }
    };
  }

  function normalizeRecommendationProjection(payload) {
    const allowedCodes = new Set(state.cards.map(cardCode));
    const recommendations = payload && Array.isArray(payload.recommendations)
      ? payload.recommendations.map((row) => normalizeRecommendationRow(row, allowedCodes)).filter(Boolean)
      : [];
    if (
      !payload || payload.ok !== true || payload.dry_run !== true || payload.status !== "computed_not_stored" ||
      payload.live_history_unchanged !== true || payload.persistence !== "none_preview_only" ||
      !recommendationDigest(payload.snapshot_digest) || !recommendationDigest(payload.projection_digest) ||
      typeof payload.as_of !== "string" || recommendations.length !== payload.recommendation_count
    ) return null;
    const weights = {};
    for (const factor of RECOMMENDATION_FACTORS) {
      const weight = payload.weights && recommendationNumber(payload.weights[factor.key], 0, 2);
      if (weight == null) return null;
      weights[factor.key] = weight;
    }
    return {
      status: payload.status,
      asOf: payload.as_of,
      snapshotDigest: payload.snapshot_digest,
      projectionDigest: payload.projection_digest,
      weights,
      recommendations,
      candidateCount: Number.isInteger(payload.candidate_count) ? payload.candidate_count : recommendations.length,
      persistence: payload.persistence,
      liveHistoryUnchanged: true,
      policy: normalizeRecommendationPolicy(payload.policy)
    };
  }

  function recommendationCard(row) {
    if (!row) return null;
    return state.cards.find((card) => cardCode(card) === row.candidateCode) || null;
  }

  function recommendationActionLabel(actionName) {
    return {
      review_due: "Review due",
      resolve_coded_error: "Resolve coded error",
      close_evidence_gap: "Close evidence gap",
      begin_growth_mission: "Growth mission"
    }[actionName] || "Candidate mission";
  }

  function recommendationActionButton(actionName) {
    return {
      review_due: "Open review schedule",
      resolve_coded_error: "Begin repair mission",
      close_evidence_gap: "Begin evidence mission",
      begin_growth_mission: "Begin mission"
    }[actionName] || "Begin mission";
  }

  function recommendationFactorLabel(name) {
    const factor = RECOMMENDATION_FACTORS.find((item) => item.key === name);
    return factor ? factor.label : humanize(name);
  }

  function currentRecommendation() {
    const rows = state.recommendationProjection && state.recommendationProjection.recommendations || [];
    return rows.find((row) => row.candidateCode === state.missionCode) || null;
  }

  function setRecommendationStatus(kind, label) {
    const badge = byId("recommendation-status");
    badge.textContent = label;
    badge.classList.toggle("success", kind === "success");
    badge.classList.toggle("warning", kind === "warning" || kind === "error");
  }

  function renderRecommendationDeck() {
    const root = byId("deck-slots");
    const rows = state.recommendationProjection && state.recommendationProjection.recommendations || [];
    root.replaceChildren();
    setText("deck-count", rows.length + " / 3");
    if (!rows.length) {
      root.append(element("p", "deck-slot", state.recommendationBusy ? "Computing server-ranked missions…" : "No recommendation preview is available."));
      return;
    }
    rows.forEach((row) => {
      const card = recommendationCard(row);
      if (!card) return;
      const button = element("button", "deck-slot deck-card");
      button.type = "button";
      button.setAttribute("aria-pressed", row.candidateCode === state.missionCode ? "true" : "false");
      button.append(
        element("span", "deck-rank", "#" + row.rank + " · " + row.candidateCode),
        element("strong", "", cardTitle(card)),
        element("small", "", recommendationActionLabel(row.action) + " · growth " + row.growthUtility.toFixed(4))
      );
      button.addEventListener("click", () => chooseRecommendedMission(row, true));
      root.append(button);
    });
  }

  function renderRecommendationObligations(row) {
    const root = byId("recommendation-obligations");
    root.replaceChildren();
    const lanes = [
      ["R", "Review", row && row.obligations.review],
      ["M", "Misconception", row && row.obligations.misconception],
      ["E", "Evidence gap", row && row.obligations.evidenceGap],
      ["T", "Fixed total", row && row.obligations.total]
    ];
    lanes.forEach(([code, label, value]) => {
      const cell = element("div");
      if (typeof value === "number" && value > 0) cell.dataset.active = "true";
      cell.append(element("span", "", code), element("strong", "", typeof value === "number" ? value : "—"), element("small", "", label));
      root.append(cell);
    });
  }

  function scheduleRecommendationPreview() {
    if (state.recommendationTimer) window.clearTimeout(state.recommendationTimer);
    state.recommendationTimer = window.setTimeout(() => {
      state.recommendationTimer = null;
      refreshRecommendations(false);
    }, 180);
  }

  function renderRecommendationFactors(row) {
    const root = byId("recommendation-factor-list");
    root.replaceChildren();
    const factorRows = new Map((row && row.factors || []).map((factor) => [factor.name, factor]));
    const order = state.recommendationPolicy && state.recommendationPolicy.factors || [];
    order.forEach((name) => {
      const factor = factorRows.get(name);
      const weight = Object.prototype.hasOwnProperty.call(state.recommendationWeights, name) ? state.recommendationWeights[name] : 1;
      const wrapper = element("label", "factor-control");
      const heading = element("span", "factor-heading");
      heading.append(element("strong", "", recommendationFactorLabel(name)), element("output", "", "Weight " + Number(weight).toFixed(1)));
      const input = document.createElement("input");
      input.type = "range";
      input.min = "0";
      input.max = "2";
      input.step = "0.1";
      input.value = String(weight);
      input.dataset.recommendationWeight = name;
      input.disabled = state.recommendationBusy || !state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.recommendationPreview);
      input.setAttribute("aria-label", recommendationFactorLabel(name) + " weight");
      input.setAttribute("aria-valuemin", "0");
      input.setAttribute("aria-valuemax", "2");
      input.setAttribute("aria-valuenow", String(weight));
      input.setAttribute("aria-valuetext", "Weight " + Number(weight).toFixed(1) + " of 2");
      const readout = element("small", "factor-readout", factor
        ? "Value " + factor.value.toFixed(4) + " · uncertainty " + factor.uncertainty.toFixed(4) + " · " + humanize(factor.evidenceDebt)
        : "Awaiting a computed server projection");
      input.addEventListener("input", () => {
        state.recommendationWeights[name] = Number(input.value);
        heading.querySelector("output").textContent = "Weight " + Number(input.value).toFixed(1);
        input.setAttribute("aria-valuenow", input.value);
        input.setAttribute("aria-valuetext", "Weight " + Number(input.value).toFixed(1) + " of 2");
        setRecommendationStatus("warning", "↻ Recomputing");
        byId("recommendation-disclosure").textContent = "Sending the changed weight to the local service. The browser does not calculate or sort recommendations.";
        scheduleRecommendationPreview();
      });
      wrapper.append(heading, input, readout);
      root.append(wrapper);
    });
  }

  function renderRecommendationBridges(row) {
    const root = byId("recommendation-bridge-list");
    root.replaceChildren();
    const bridges = row && row.bridges || [];
    if (!bridges.length) {
      root.append(element("p", "empty-copy", "No current, supported known-language bridge was returned. Unknown bridge evidence remains unknown."));
    } else {
      bridges.slice(0, 4).forEach((bridge) => {
        const item = element("article", "bridge-record");
        item.append(
          element("strong", "", bridge.language + " · " + humanize(bridge.relation)),
          element("p", "", bridge.text || "A coded bridge exists, but an authored explanation is unavailable."),
          element("small", "", "Revisable hypothesis · confidence " + bridge.confidence.toFixed(4) + " · evidence " + bridge.evidenceCount + " / counterevidence " + bridge.counterevidenceCount)
        );
        root.append(item);
      });
    }
    const selection = row && row.lessonSelection;
    byId("recommendation-selection").textContent = selection && selection.adaptationLabel
      ? humanize(selection.adaptationLabel) + " lesson shape · later learners only: " + (selection.laterLearnersOnly ? "yes" : "no") + " · rank effect: none · not a linguistic or cultural truth claim"
      : "Lesson-shape evidence is display-only and never changes rank.";
  }

  function renderRecommendationMetadata() {
    const projection = state.recommendationProjection;
    const policy = state.recommendationPolicy || projection && projection.policy;
    setText("recommendation-persistence", projection ? "computed, not stored" : "preview only");
    setText("recommendation-as-of", projection && projection.asOf || state.recommendationAsOf);
    const time = byId("recommendation-as-of");
    if (projection && projection.asOf) time.setAttribute("datetime", projection.asOf);
    else time.removeAttribute("datetime");
    setText("recommendation-policy-digest", policy && policy.policyDigest);
    setText("recommendation-projection-digest", projection && projection.projectionDigest);
  }

  function populateMission(card, row) {
    if (!card || !row) return;
    setText("mission-code", row.candidateCode + " · #" + row.rank + " SERVER ORDER");
    setText("mission-title", row.title || cardTitle(card));
    setText("mission-outcome", row.intendedOutcome || card.intended_outcome || "Inspect this candidate Card before beginning a private attempt.");
    setText("mission-duration", row.durationMinutes != null ? row.durationMinutes + " min" : card.lesson && card.lesson.duration_minutes ? card.lesson.duration_minutes + " min" : "Not supplied");
    setText("mission-languages", row.languages.length ? row.languages.join(" · ") : cardLanguages(card));
    setText("mission-evidence", "R" + row.obligations.review + " · M" + row.obligations.misconception + " · E" + row.obligations.evidenceGap);
    setText("mission-provenance", "Candidate curriculum judgment · deterministic preview only · live history unchanged");
    byId("mission-truth").textContent = "◐ " + recommendationActionLabel(row.action);
    byId("mission-truth").classList.toggle("warning", row.obligations.total > 0);
    byId("mission-card").dataset.state = row.obligations.total > 0 ? "attention" : "idle";
    populateLessonLaunch(card);
    populateContributionContext(card);
    updateLessonStartControls();
  }

  function chooseRecommendedMission(row, pinned) {
    const card = recommendationCard(row);
    if (!card) return;
    state.missionCode = row.candidateCode;
    state.missionRecommendation = row;
    state.missionPinned = Boolean(pinned);
    populateMission(card, row);
    renderRecommendationDeck();
    renderRecommendationObligations(row);
    renderRecommendationFactors(row);
    renderRecommendationBridges(row);
  }

  function renderRecommendationProjection() {
    const focusedWeight = document.activeElement && document.activeElement.dataset
      ? document.activeElement.dataset.recommendationWeight
      : null;
    const rows = state.recommendationProjection && state.recommendationProjection.recommendations || [];
    let row = rows.find((item) => item.candidateCode === state.missionCode) || null;
    if (state.recommendationProjection) setRecommendationStatus("success", "◆ Computed, not stored");
    if (!row && rows.length) {
      row = rows[0];
      state.missionPinned = false;
    }
    if (row) {
      state.missionCode = row.candidateCode;
      state.missionRecommendation = row;
      populateMission(recommendationCard(row), row);
      byId("recommendation-disclosure").textContent = "Server order is shown unchanged. Fixed evidence obligations precede the twelve adjustable growth factors; changing a slider creates another non-storing preview.";
    } else {
      state.missionCode = null;
      state.missionRecommendation = null;
      setText("mission-code", "NO ELIGIBLE MISSION");
      setText("mission-title", "No recommendation was returned");
      setText("mission-outcome", "The interface does not substitute the first library Card when the deterministic preview is empty.");
      setText("mission-duration", "—");
      setText("mission-languages", "—");
      setText("mission-evidence", "No projection");
      setText("mission-provenance", "No teaching or ranking claim is inferred.");
      byId("mission-truth").textContent = "○ Empty preview";
      byId("mission-card").dataset.state = "blocked";
      updateLessonStartControls();
    }
    renderRecommendationDeck();
    renderRecommendationObligations(row);
    renderRecommendationFactors(row);
    renderRecommendationBridges(row);
    renderRecommendationMetadata();
    byId("why-next").setAttribute("aria-busy", "false");
    byId("recommendation-refresh").disabled = !state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.recommendationPreview);
    byId("recommendation-reset").disabled = !state.recommendationPolicy || !state.recommendationProjection;
    if (focusedWeight && RECOMMENDATION_FACTOR_KEYS.has(focusedWeight)) {
      const restored = byId("recommendation-factor-list").querySelector('[data-recommendation-weight="' + focusedWeight + '"]');
      if (restored) restored.focus({ preventScroll: true });
    }
  }

  function showRecommendationFailure(message) {
    state.recommendationProjection = null;
    state.missionCode = null;
    state.missionRecommendation = null;
    state.missionPinned = false;
    state.dataFoundation = null;
    state.dataFoundationLoaded = true;
    state.dataFoundationFailed = true;
    state.dataFoundationRequestSerial += 1;
    state.currentRefresh = null;
    state.currentRefreshLoaded = true;
    state.currentRefreshFailed = true;
    state.currentRefreshRequestSerial += 1;
    state.opportunityListing = null;
    state.opportunities = [];
    state.visibleOpportunities = [];
    state.opportunitySelectedId = null;
    state.opportunityDetails.clear();
    state.opportunityLoaded = true;
    state.opportunityFailed = true;
    state.opportunityRequestSerial += 1;
    state.opportunityDetailSerial += 1;
    state.opportunityBusy = false;
    state.opportunityReceipt = null;
    setRecommendationStatus("error", "! Preview unavailable");
    byId("recommendation-disclosure").textContent = message;
    setText("mission-code", "PREVIEW UNAVAILABLE");
    setText("mission-title", "Today’s mission is not inferred");
    setText("mission-outcome", "Retry the protected deterministic preview. The library remains available for inspection, but no first-Card fallback becomes the mission.");
    setText("mission-duration", "—");
    setText("mission-languages", "—");
    setText("mission-evidence", "Unavailable");
    setText("mission-provenance", "No ranking claim is shown while the preview contract is unavailable.");
    byId("mission-truth").textContent = "! No projection";
    byId("mission-card").dataset.state = "blocked";
    renderRecommendationDeck();
    renderRecommendationObligations(null);
    renderRecommendationFactors(null);
    renderRecommendationBridges(null);
    renderRecommendationMetadata();
    updateLessonStartControls();
    byId("why-next").setAttribute("aria-busy", "false");
    byId("recommendation-refresh").disabled = !state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.recommendationPreview);
    byId("recommendation-reset").disabled = !state.recommendationPolicy;
  }

  function recommendationRequest() {
    const weights = {};
    RECOMMENDATION_FACTORS.forEach((factor) => { weights[factor.key] = state.recommendationWeights[factor.key]; });
    return {
      schema_version: RECOMMENDATION_REQUEST_SCHEMA,
      learner_id: state.profile && typeof state.profile.learner_id === "string" ? state.profile.learner_id : "learner:local",
      as_of: state.recommendationAsOf,
      limit: 3,
      weights,
      dry_run: true
    };
  }

  async function refreshRecommendations(newAsOf) {
    if (!state.profile || state.profile.onboarding_complete !== true) {
      showRecommendationFailure("Finish the private profile before requesting a recommendation preview.");
      return;
    }
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.recommendationPreview)) {
      showRecommendationFailure("A fresh same-origin session with the advertised preview route is required. No mission is inferred.");
      return;
    }
    if (newAsOf || !state.recommendationAsOf) state.recommendationAsOf = new Date().toISOString();
    if (!state.recommendationPolicy) {
      try { state.recommendationPolicy = normalizeRecommendationPolicy(await requestJson(ROUTES.recommendationPolicy)); }
      catch (_error) { state.recommendationPolicy = null; }
    }
    if (!state.recommendationPolicy) {
      showRecommendationFailure("The protected recommendation policy could not be verified. No mission is inferred.");
      return;
    }
    RECOMMENDATION_FACTORS.forEach((factor) => {
      if (!Object.prototype.hasOwnProperty.call(state.recommendationWeights, factor.key)) state.recommendationWeights[factor.key] = state.recommendationPolicy.defaultWeight;
    });
    const serial = ++state.recommendationRequestSerial;
    state.recommendationBusy = true;
    byId("why-next").setAttribute("aria-busy", "true");
    byId("recommendation-refresh").disabled = true;
    byId("recommendation-reset").disabled = true;
    setRecommendationStatus("warning", "◌ Computing");
    try {
      const payload = await requestJson(ROUTES.recommendationPreview, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf },
        body: JSON.stringify(recommendationRequest())
      });
      if (serial !== state.recommendationRequestSerial) return;
      const projection = normalizeRecommendationProjection(payload);
      if (!projection) throw new Error("invalid_recommendation_projection");
      state.recommendationProjection = projection;
      state.recommendationWeights = Object.assign({}, projection.weights);
      if (!state.missionPinned || !projection.recommendations.some((row) => row.candidateCode === state.missionCode)) {
        state.missionCode = projection.recommendations[0] ? projection.recommendations[0].candidateCode : null;
        state.missionPinned = false;
      }
      state.recommendationBusy = false;
      renderRecommendationProjection();
    } catch (error) {
      if (serial !== state.recommendationRequestSerial) return;
      state.recommendationBusy = false;
      const detail = error && error.detail ? String(error.detail) : "The deterministic preview response was unavailable or invalid.";
      showRecommendationFailure(detail + " No local history was changed.");
    }
  }

  function handleMissionAction() {
    if (state.lesson && !state.lesson.completed) {
      beginLesson();
      return;
    }
    const row = currentRecommendation();
    if (!row) {
      toast("No computed mission is available yet.", false);
      return;
    }
    if (row.action === "review_due") {
      navigateToView("character", true);
      refreshLearningStatus(true);
      return;
    }
    beginLesson();
  }

  function navigateToView(name, focusMain) {
    if (location.hash !== "#" + name) history.pushState(null, "", "#" + name);
    activateView(name, Boolean(focusMain));
  }

  function advertisedRoute(method, path) {
    return state.routeInventory.some((route) => {
      if (!route || route.method !== method || !String(route.status || "").startsWith("available")) return false;
      if (route.path === path) return true;
      return method === "GET" && path.startsWith(ROUTES.lessons) && ["/v1/lessons/{lesson}", "/v1/lessons/{lesson_id}"].includes(route.path);
    });
  }

  async function mutateJson(endpoint, body, key) {
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(endpoint)) {
      const error = new Error("capability_unavailable");
      error.code = "capability_unavailable";
      throw error;
    }
    return requestJson(endpoint, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-Hapa-CSRF": state.csrf,
        "Idempotency-Key": key
      },
      body: JSON.stringify(body)
    });
  }

  function selectedLessonCard() {
    const row = currentRecommendation();
    return recommendationCard(row);
  }

  async function resolvedLessonBundle(card) {
    const key = graphKey(card);
    const cached = state.detailByCard.get(key);
    if (cached && cached.card && cached.card.mechanics && cached.card.lesson) return cached;
    const detail = await requestJson(ROUTES.cards + "/" + encodeURIComponent(cardCode(card)));
    const graphPayload = graphBundleFor(card) || await requestJson(ROUTES.graph + encodeURIComponent(cardCode(card)));
    state.graphByCard.set(key, graphPayload);
    const bundle = {
      card: detail.card,
      graph: graphPayload && graphPayload.graph || detail.graph,
      claims: graphPayload && graphPayload.claims || detail.claims,
      sources: sourcesForCard(detail.card, detail.sources),
      inspectableDimensions: detail.inspectable_dimensions,
      graphResolved: Boolean(graphPayload && graphPayload.graph || detail.graph),
      claimsResolved: Boolean(graphPayload && graphPayload.claims || detail.claims),
      sourcesResolved: Array.isArray(detail.sources) || sourceRegistryResolved(),
      loading: false,
      partial: !graphPayload
    };
    state.detailByCard.set(key, bundle);
    return bundle;
  }

  function blankLessonAnswers() {
    return {
      scene: "",
      transfer: "",
      interpretation: "",
      production: "",
      teachBack: "",
      ratings: {
        recognition: null,
        production: null,
        interpretation: null,
        confidence: null,
        pronunciation: null,
        pronunciationConfidence: null
      },
      productionMode: null,
      pronunciationMode: null,
      pronunciationStrength: null,
      pronunciationReceipt: null,
      teachBackMode: null,
      contributionChoice: null
    };
  }

  function lessonPhaseForServerStep(step) {
    if (LESSON_PHASES.some((phase) => phase.key === step)) return step;
    return LEGACY_LESSON_PHASE[step] || null;
  }

  function lessonPhaseIndexFromServer(lesson) {
    const sequence = Array.isArray(lesson && lesson.sequence) ? lesson.sequence : [];
    const stepIndex = Number.isInteger(lesson && lesson.step_index) ? lesson.step_index : 0;
    if (stepIndex >= sequence.length) return LESSON_PHASES.length - 1;
    const phase = lessonPhaseForServerStep(sequence[Math.max(0, stepIndex)]);
    const index = LESSON_PHASES.findIndex((item) => item.key === phase);
    return index < 0 ? 0 : index;
  }

  function lessonSequenceSupported(lesson) {
    const sequence = Array.isArray(lesson && lesson.sequence) ? lesson.sequence : [];
    return sequence.length > 0 && sequence.every((step) => Boolean(lessonPhaseForServerStep(step)));
  }

  function lessonServingModel(serverLesson) {
    const lesson = serverLesson && typeof serverLesson === "object" ? serverLesson : {};
    const selection = lesson.lesson_selection && typeof lesson.lesson_selection === "object"
      ? lesson.lesson_selection
      : {};
    const truth = selection.truth_labels && typeof selection.truth_labels === "object"
      ? selection.truth_labels
      : {};
    const boundedText = (value, fallback, limit) => {
      const result = typeof value === "string" ? value.trim() : "";
      return result ? result.slice(0, limit || 512) : fallback;
    };
    const adaptationLabel = ["baseline", "adapted_from_aggregate_evidence"].includes(selection.adaptation_label)
      ? selection.adaptation_label
      : "selection_unavailable";
    const stageAdaptations = (Array.isArray(lesson.stages) ? lesson.stages : []).flatMap((stage) => {
      const adaptation = stage && stage.adaptation;
      if (!adaptation || typeof adaptation !== "object") return [];
      const stageId = boundedText(stage.stage_id, "", 64);
      const strategy = boundedText(adaptation.teaching_strategy_code, "", 64);
      const expectedEffect = boundedText(adaptation.expected_effect_code, "", 64);
      if (!LESSON_PHASES.some((phase) => phase.key === stageId) || !/^[a-z][a-z0-9._:-]{0,63}$/.test(strategy) || !/^[a-z][a-z0-9._:-]{0,63}$/.test(expectedEffect)) return [];
      return [{
        stageId,
        strategy,
        expectedEffect,
        proposalId: boundedText(adaptation.proposal_id, "unavailable", 512),
        aggregateId: boundedText(adaptation.aggregate_id, "unavailable", 512),
        truthState: adaptation.truth_state === "reviewed_candidate_strategy_not_proven_better"
          ? adaptation.truth_state
          : "truth_label_unavailable"
      }];
    });
    return {
      version: boundedText(lesson.lesson_version, "unavailable", 128),
      baselineVersion: boundedText(lesson.baseline_lesson_version || selection.baseline_available, "unavailable", 128),
      adaptationLabel,
      proposalId: selection.proposal_id == null ? null : boundedText(selection.proposal_id, "unavailable", 512),
      aggregateId: selection.aggregate_id == null ? null : boundedText(selection.aggregate_id, "unavailable", 512),
      aggregateVersion: Number.isInteger(selection.aggregate_version) && selection.aggregate_version > 0 ? selection.aggregate_version : null,
      laterLearnersOnly: selection.later_learners_only === true,
      provenBetter: truth.proven_better === true,
      truthLabelsComplete: truth.proven_better === false && truth.linguistic_truth === false && truth.cultural_truth === false,
      stageAdaptations
    };
  }

  function createLessonSession(serverLesson, bundle, resume) {
    const phaseIndex = lessonPhaseIndexFromServer(serverLesson);
    return {
      server: serverLesson,
      resume: resume || null,
      bundle,
      phaseIndex,
      maxPhaseSeen: phaseIndex,
      answers: blankLessonAnswers(),
      keys: new Map(),
      practiceKey: null,
      completeKey: null,
      practiceSaved: false,
      busy: false,
      completed: serverLesson.status === "completed",
      recovered: Boolean(resume),
      protocolError: !lessonSequenceSupported(serverLesson)
    };
  }

  function lessonMutationRoutesAdvertised() {
    return LESSON_MUTATION_ROUTES.every((path) => state.capabilityPaths.has(path));
  }

  function lessonMutationBundleReady() {
    return Boolean(state.authorized && state.csrf && lessonMutationRoutesAdvertised());
  }

  function lessonCapabilityBlockMessage() {
    if (!state.authorized) return "Reconnect to the protected local service before beginning or continuing a lesson.";
    if (!state.csrf) return "This recovered session is read-only. Reconnect through the automatic local session handshake before continuing.";
    if (!lessonMutationRoutesAdvertised()) return "Lesson launch is paused because the local service did not advertise the complete protected start, checkpoint, practice, and completion route bundle.";
    return "Lesson mutations are unavailable in the current local session.";
  }

  function lessonRating(key) {
    return RATING_OPTIONS.find((option) => option.key === key) || null;
  }

  function lessonRatingLabel(key) {
    const rating = lessonRating(key);
    return rating ? rating.label : "Not recorded";
  }

  function updateLessonEvidenceReadouts() {
    const answers = state.lesson ? state.lesson.answers : blankLessonAnswers();
    ["recognition", "production", "interpretation", "confidence", "pronunciation"].forEach((dimension) => {
      const node = byId("lesson-evidence-" + dimension);
      if (!node) return;
      let ratingKey = answers.ratings[dimension];
      if (dimension === "pronunciation" && !ratingKey && answers.pronunciationReceipt && answers.pronunciationReceipt.observed) {
        const value = Number(answers.pronunciationReceipt.value);
        ratingKey = value <= 0.25 ? "not_yet" : value < 0.75 ? "with_support" : "independent";
      }
      node.textContent = lessonRatingLabel(ratingKey);
      node.classList.toggle("is-recorded", Boolean(ratingKey));
    });
  }

  function updateLessonStartControls() {
    const active = state.lesson && !state.lesson.completed;
    all("[data-lesson-start]").forEach((button) => {
      const mission = button.id === "mission-start-button";
      const row = mission ? currentRecommendation() : null;
      if (active) {
        button.textContent = "Return to active lesson";
        button.disabled = !state.authorized;
        button.removeAttribute("title");
        return;
      }
      if (mission) {
        button.textContent = row ? recommendationActionButton(row.action) : "No computed mission";
        button.disabled = !row || (row.action === "review_due" ? !state.authorized : !lessonMutationBundleReady());
        if (!row) button.title = "A valid deterministic preview must select the mission.";
        else if (row.action !== "review_due" && !lessonMutationBundleReady()) button.title = lessonCapabilityBlockMessage();
        else button.removeAttribute("title");
        return;
      }
      button.textContent = "Begin private lesson";
      button.disabled = !lessonMutationBundleReady();
      if (!lessonMutationBundleReady()) button.title = lessonCapabilityBlockMessage();
      else button.removeAttribute("title");
    });
  }

  function populateLessonLaunch(card) {
    if (!card || state.lesson && !state.lesson.completed) {
      updateLessonStartControls();
      return;
    }
    setText("lesson-context-title", cardTitle(card));
    setText("lesson-context-code", cardCode(card) + " · selected candidate");
    setText("lesson-context-language", cardLanguages(card));
    setText("lesson-context-learner-languages", state.profile && Array.isArray(state.profile.known_languages) ? state.profile.known_languages.join(" · ") : "Not supplied");
    setText("lesson-context-duration", card.lesson && card.lesson.duration_minutes ? card.lesson.duration_minutes + " min" : "3–10 min");
    setText("lesson-context-version", card.identity && card.identity.version ? "Baseline available · " + card.identity.version : "Selected at lesson start");
    setText("lesson-context-adaptation", "Selected per learner at start · not proven better");
    setText("lesson-launch-title", cardTitle(card));
    setText("lesson-launch-copy", card.intended_outcome || "Inspect this candidate Card before beginning a private lesson.");
    byId("lesson-progress").value = 0;
    byId("lesson-progress").textContent = "0 of " + LESSON_PHASES.length;
    byId("lesson-progress").setAttribute("aria-label", "0 of " + LESSON_PHASES.length + " lesson phases complete");
    setText("lesson-progress-text", "0 of " + LESSON_PHASES.length);
    all("[data-lesson-phase]").forEach((item) => {
      item.classList.remove("is-complete");
      item.removeAttribute("aria-current");
    });
    updateLessonEvidenceReadouts();
    updateLessonStartControls();
  }

  function lessonObjectId(object) {
    return object && object.identity && object.identity.global_id ? String(object.identity.global_id) : "";
  }

  function lessonObjectsForRoles(bundle, roles) {
    const card = bundle && bundle.card || {};
    const graph = bundle && bundle.graph || {};
    const objects = Array.isArray(graph.objects) ? graph.objects : [];
    const refs = new Set(roles.flatMap((role) => card.graph_refs && Array.isArray(card.graph_refs[role]) ? card.graph_refs[role] : []));
    return objects.filter((object) => refs.has(lessonObjectId(object)) || roles.includes(object && object.kind));
  }

  function lessonCopyBlock(title, copy, kind) {
    const block = element("section", "candidate-block");
    if (kind) block.dataset.kind = kind;
    block.append(element("h4", "", title), element("p", "", copy || "No content was returned for this candidate boundary."));
    return block;
  }

  function lessonPrompt(title, copy) {
    const block = element("section", "lesson-prompt");
    block.append(element("h4", "", title), element("p", "", copy));
    return block;
  }

  function lessonTextarea(key, label, helper, rows) {
    const wrapper = element("label", "lesson-input");
    wrapper.append(element("span", "", label), element("small", "", helper));
    const textarea = element("textarea");
    textarea.rows = rows || 4;
    textarea.dataset.lessonAnswer = key;
    textarea.value = state.lesson && state.lesson.answers[key] || "";
    textarea.setAttribute("autocomplete", "off");
    textarea.setAttribute("spellcheck", "true");
    wrapper.append(textarea);
    return wrapper;
  }

  function lessonRatingField(dimension, title, copy) {
    const fieldset = element("fieldset", "lesson-rating");
    fieldset.append(element("legend", "", title), element("p", "", copy));
    const options = element("div", "lesson-rating-options");
    RATING_OPTIONS.forEach((option) => {
      const label = element("label");
      const input = element("input");
      input.type = "radio";
      input.name = "lesson-rating-" + dimension;
      input.value = option.key;
      input.dataset.lessonRating = dimension;
      input.checked = state.lesson && state.lesson.answers.ratings[dimension] === option.key;
      const copyNode = element("span");
      copyNode.append(element("strong", "", option.label), element("small", "", option.copy));
      label.append(input, copyNode);
      options.append(label);
    });
    fieldset.append(options);
    return fieldset;
  }

  function lessonModeChoice(group, value, title, copy, checked) {
    const label = element("label", "lesson-choice");
    const input = element("input");
    input.type = "radio";
    input.name = "lesson-" + group + "-mode";
    input.value = value;
    input.dataset.lessonMode = group;
    input.checked = checked;
    const textNode = element("span");
    textNode.append(element("strong", "", title), document.createTextNode(" · " + copy));
    label.append(input, textNode);
    return label;
  }

  function blankVoiceRuntime(lessonId) {
    return {
      lessonId,
      state: "idle",
      code: "not_requested",
      consent: false,
      recorder: null,
      stream: null,
      chunks: [],
      blob: null,
      objectUrl: null,
      startedAt: 0,
      elapsedMs: 0,
      timerId: null,
      discardOnStop: false,
      captureCompleted: false,
      replayed: false,
      stopReason: null
    };
  }

  function clearVoiceTimer(runtime) {
    const target = runtime || voiceRuntime;
    if (target.timerId != null) window.clearInterval(target.timerId);
    target.timerId = null;
  }

  function stopVoiceTracks(stream) {
    if (!stream || typeof stream.getTracks !== "function") return;
    stream.getTracks().forEach((track) => {
      try { track.stop(); } catch (_error) { /* a stopped local track is already safe */ }
    });
  }

  function ensureVoiceRuntime(lesson) {
    const lessonId = lesson && lesson.server && lesson.server.lesson_id || null;
    if (voiceRuntime.lessonId !== lessonId) {
      if (voiceRuntime.lessonId) disposeVoiceMedia("lesson_changed", true);
      voiceRuntime = blankVoiceRuntime(lessonId);
    }
    return voiceRuntime;
  }

  function staticMediaPolicyAllowsBlob() {
    const meta = document.querySelector('meta[http-equiv="Content-Security-Policy"]');
    if (!meta) return null;
    const directives = new Map();
    String(meta.content || "").split(";").map((part) => part.trim()).filter(Boolean).forEach((part) => {
      const tokens = part.split(/\s+/);
      directives.set(tokens.shift(), tokens);
    });
    const sources = directives.get("media-src") || directives.get("default-src") || [];
    return sources.includes("blob:") || sources.includes("*");
  }

  function microphonePolicyState() {
    const policy = document.permissionsPolicy || document.featurePolicy;
    if (!policy || typeof policy.allowsFeature !== "function") return null;
    try { return policy.allowsFeature("microphone"); }
    catch (_error) { return null; }
  }

  function hostVoiceCapabilityState() {
    const capability = state.voiceCapability;
    const host = capability && capability.host || {};
    const rawAudio = capability && capability.raw_audio || {};
    const processing = capability && capability.processing || {};
    const available = Boolean(
      state.authorized && capability && capability.available === true &&
      capability.status === "available_browser_ui_only" && capability.surface === "browser_ui_only" &&
      host.microphone_policy === "available_same_origin" && host.session_blob_playback === "available" &&
      capability.consent === "explicit_per_attempt" && capability.capture_api_route === "none" &&
      rawAudio.custody === "browser_page_memory_only" && rawAudio.upload === "unavailable" && rawAudio.storage === "unavailable" &&
      processing.cloud === "none" && processing.transcription === "none" && processing.speech_scoring === "none"
    );
    return {
      available,
      label: available ? "UI-only · same-origin request and session playback advertised" : "Host voice boundary unavailable"
    };
  }

  function voiceEnvironment() {
    const secure = window.isSecureContext === true;
    const media = Boolean(navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function");
    const recorder = typeof window.MediaRecorder === "function";
    const hostCapability = hostVoiceCapabilityState();
    const microphonePolicy = microphonePolicyState();
    const playbackPolicy = staticMediaPolicyAllowsBlob();
    let browserPermission = "permission unknown until Start";
    if (voiceRuntime.state === "requesting") browserPermission = "permission decision pending";
    else if (["recording", "stopping", "ready"].includes(voiceRuntime.state)) browserPermission = "permission granted for this attempt";
    else if (voiceRuntime.code === VOICE_DEGRADED_CODES.permission) browserPermission = "permission denied for this attempt";
    let code = "ready";
    if (!navigator.onLine) code = VOICE_DEGRADED_CODES.offline;
    else if (!hostCapability.available) code = VOICE_DEGRADED_CODES.host;
    else if (!secure) code = VOICE_DEGRADED_CODES.insecure;
    else if (!media || !recorder) code = VOICE_DEGRADED_CODES.unsupported;
    else if (microphonePolicy === false) code = VOICE_DEGRADED_CODES.policy;
    else if (playbackPolicy !== true) code = VOICE_DEGRADED_CODES.playback;
    return {
      code,
      browser: secure && media && recorder ? "MediaRecorder available · " + browserPermission : !secure ? "Secure context required" : "MediaRecorder unavailable",
      hostCapability: hostCapability.label,
      microphonePolicy: microphonePolicy === true ? "Browser feature policy permits a request" : microphonePolicy === false ? "Browser feature policy blocks microphone access" : "Browser feature policy cannot be confirmed",
      playbackPolicy: playbackPolicy === true ? "Session blob playback permitted" : playbackPolicy === false ? "Session blob playback blocked" : "Playback policy cannot be confirmed",
      service: state.authorized && state.capabilityPaths.has(ROUTES.practice) ? "Coded row route advertised · no audio API" : "Coded practice route unavailable"
    };
  }

  function voiceEnvironmentMessage(code) {
    const messages = {
      ready: "Host policy and browser APIs are ready for one explicitly consented attempt. Device permission remains unknown until Start; capture is UI-only.",
      offline: "Offline: microphone capture is paused. Spoken-without-transcript and text/sign paths remain available; the coded checkpoint waits for the local service.",
      host_capability_unavailable: "The protected service does not advertise the complete UI-only voice boundary. Capture stays disabled without inventing host support.",
      insecure_context: "This browser requires a secure or loopback context before it can request a microphone. No permission was requested.",
      unsupported: "This browser does not expose both getUserMedia and MediaRecorder. Use the no-transcript or text/sign path.",
      permission_policy_blocked: "The browser feature policy currently blocks microphone access. MediaRecorder support does not override that document boundary.",
      playback_policy_blocked: "The current static media policy does not permit session blob playback. Capture stays disabled before any bytes are created.",
      permission_denied: "Microphone permission was denied for this attempt. Nothing was recorded; consent reset for any retry.",
      no_device: "No microphone device is available. Nothing was recorded; use a complete no-transcript or text/sign path.",
      device_unavailable: "The microphone is busy or unreadable. Nothing was retained; you may retry with fresh consent.",
      capture_error: "The browser could not complete this local recording. Nothing was retained or submitted."
    };
    return messages[code] || "No microphone request has been made. Choose a complete path below.";
  }

  function voiceErrorCode(error) {
    const name = error && error.name || "";
    if (name === "NotAllowedError" || name === "SecurityError") return microphonePolicyState() === false ? VOICE_DEGRADED_CODES.policy : VOICE_DEGRADED_CODES.permission;
    if (name === "NotFoundError" || name === "DevicesNotFoundError") return VOICE_DEGRADED_CODES.device;
    if (name === "NotReadableError" || name === "TrackStartError") return VOICE_DEGRADED_CODES.busy;
    return VOICE_DEGRADED_CODES.error;
  }

  function preferredVoiceMimeType() {
    if (typeof window.MediaRecorder !== "function" || typeof window.MediaRecorder.isTypeSupported !== "function") return "";
    return ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((type) => window.MediaRecorder.isTypeSupported(type)) || "";
  }

  function formatVoiceTimer(milliseconds) {
    const total = Math.max(0, Math.min(VOICE_MAX_MS, Math.floor(Number(milliseconds || 0))));
    const seconds = Math.floor(total / 1000);
    return String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0");
  }

  function clearPronunciationAttemptState(clearReceipt) {
    if (!state.lesson || state.lesson.server.lesson_id !== voiceRuntime.lessonId) return;
    const answers = state.lesson.answers;
    answers.pronunciationMode = null;
    answers.pronunciationStrength = null;
    answers.ratings.pronunciation = null;
    answers.ratings.pronunciationConfidence = null;
    if (clearReceipt) answers.pronunciationReceipt = null;
    all("[data-voice-evidence-group] input", byId("lesson-stage-content")).forEach((input) => { input.checked = false; });
    updateLessonEvidenceReadouts();
  }

  function disposeVoiceMedia(reason, resetConsent) {
    const runtime = voiceRuntime;
    runtime.discardOnStop = true;
    clearVoiceTimer(runtime);
    if (runtime.recorder && runtime.recorder.state !== "inactive") {
      try { runtime.recorder.stop(); } catch (_error) { /* tracks are stopped below */ }
    }
    stopVoiceTracks(runtime.stream);
    runtime.stream = null;
    runtime.recorder = null;
    runtime.chunks = [];
    runtime.blob = null;
    if (runtime.objectUrl) {
      URL.revokeObjectURL(runtime.objectUrl);
      runtime.objectUrl = null;
    }
    runtime.elapsedMs = 0;
    runtime.startedAt = 0;
    runtime.captureCompleted = false;
    runtime.replayed = false;
    runtime.state = reason === "explicit_delete" ? "deleted" : "cleared";
    runtime.code = reason;
    runtime.stopReason = reason;
    if (resetConsent) runtime.consent = false;
    clearPronunciationAttemptState(["explicit_delete", "new_attempt", "lesson_changed", "unauthorized"].includes(reason));
    syncVoiceUi();
  }

  function finalizeVoiceRecording(runtime) {
    clearVoiceTimer(runtime);
    stopVoiceTracks(runtime.stream);
    runtime.stream = null;
    runtime.recorder = null;
    if (runtime.discardOnStop) {
      runtime.chunks = [];
      return;
    }
    let blob = null;
    try {
      const mime = runtime.chunks.find((chunk) => chunk && chunk.type) || null;
      blob = new Blob(runtime.chunks, mime && mime.type ? { type: mime.type } : undefined);
    } catch (_error) { blob = null; }
    runtime.chunks = [];
    if (!blob || blob.size === 0) {
      runtime.state = "error";
      runtime.code = VOICE_DEGRADED_CODES.error;
      runtime.consent = false;
      syncVoiceUi();
      return;
    }
    runtime.blob = blob;
    try { runtime.objectUrl = URL.createObjectURL(blob); }
    catch (_error) {
      runtime.blob = null;
      runtime.state = "error";
      runtime.code = VOICE_DEGRADED_CODES.playback;
      runtime.consent = false;
      syncVoiceUi();
      return;
    }
    runtime.state = "ready";
    runtime.code = "captured_session_only";
    runtime.captureCompleted = true;
    runtime.consent = false;
    if (state.lesson && state.lesson.server.lesson_id === runtime.lessonId) state.lesson.answers.pronunciationMode = "session_audio";
    syncVoiceUi();
  }

  async function startVoiceRecording() {
    if (!state.lesson) return;
    const runtime = ensureVoiceRuntime(state.lesson);
    if (["requesting", "recording", "stopping"].includes(runtime.state)) return;
    const environment = voiceEnvironment();
    if (environment.code !== "ready") {
      runtime.state = "blocked";
      runtime.code = environment.code;
      syncVoiceUi();
      return;
    }
    if (!runtime.consent) {
      addLessonValidation("Consent to this one microphone attempt before requesting browser permission. No broad voice preference is used here.");
      const consent = byId("voice-attempt-consent");
      if (consent) consent.focus();
      return;
    }
    if (runtime.blob || runtime.objectUrl) {
      addLessonValidation("Delete the current session-only audio before starting another attempt.");
      return;
    }
    clearPronunciationAttemptState(true);
    runtime.state = "requesting";
    runtime.code = "permission_request_pending";
    runtime.captureCompleted = false;
    runtime.replayed = false;
    runtime.discardOnStop = false;
    syncVoiceUi();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      if (runtime !== voiceRuntime || runtime.discardOnStop || runtime.state !== "requesting" || !state.lesson || state.lesson.server.lesson_id !== runtime.lessonId) {
        stopVoiceTracks(stream);
        return;
      }
      const mimeType = preferredVoiceMimeType();
      const recorder = new window.MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      runtime.stream = stream;
      runtime.recorder = recorder;
      runtime.chunks = [];
      runtime.elapsedMs = 0;
      recorder.addEventListener("dataavailable", (event) => {
        if (!runtime.discardOnStop && event.data && event.data.size > 0) runtime.chunks.push(event.data);
      });
      recorder.addEventListener("error", (event) => {
        runtime.code = voiceErrorCode(event.error || event);
        runtime.discardOnStop = true;
        disposeVoiceMedia(runtime.code, true);
      });
      recorder.addEventListener("stop", () => finalizeVoiceRecording(runtime), { once: true });
      recorder.start(250);
      runtime.state = "recording";
      runtime.code = "recording_session_only";
      runtime.startedAt = performance.now();
      runtime.timerId = window.setInterval(() => {
        runtime.elapsedMs = performance.now() - runtime.startedAt;
        if (runtime.elapsedMs >= VOICE_MAX_MS) stopVoiceRecording("time_limit");
        else syncVoiceUi();
      }, 250);
      syncVoiceUi();
    } catch (error) {
      stopVoiceTracks(runtime.stream);
      runtime.stream = null;
      runtime.recorder = null;
      runtime.chunks = [];
      if (runtime.discardOnStop) return;
      runtime.state = "error";
      runtime.code = voiceErrorCode(error);
      runtime.consent = false;
      syncVoiceUi();
    }
  }

  function stopVoiceRecording(reason) {
    const runtime = voiceRuntime;
    if (!runtime.recorder || runtime.recorder.state === "inactive") return;
    runtime.stopReason = reason || "user_stop";
    runtime.elapsedMs = Math.min(VOICE_MAX_MS, performance.now() - runtime.startedAt);
    runtime.state = "stopping";
    runtime.code = runtime.stopReason === "time_limit" ? "time_limit_reached" : "stop_requested";
    clearVoiceTimer(runtime);
    try { runtime.recorder.stop(); }
    catch (_error) {
      runtime.discardOnStop = true;
      disposeVoiceMedia(VOICE_DEGRADED_CODES.error, true);
      return;
    }
    stopVoiceTracks(runtime.stream);
    syncVoiceUi();
  }

  function deleteVoiceAudio() {
    const runtime = voiceRuntime;
    disposeVoiceMedia("explicit_delete", true);
  }

  function voiceCapabilityRow(label, value) {
    const row = element("div", "voice-capability-row");
    row.append(element("span", "", label), element("strong", "", value));
    return row;
  }

  function voicePathChoice(value, title, copy, checked, disabled) {
    const label = lessonModeChoice("pronunciation", value, title, copy, checked);
    label.classList.add("voice-path-choice");
    const input = label.querySelector("input");
    input.disabled = Boolean(disabled);
    if (value === "session_audio") input.id = "voice-session-path";
    return label;
  }

  function voiceStrengthField(lesson) {
    const fieldset = element("fieldset", "lesson-rating voice-strength");
    fieldset.dataset.voiceEvidenceGroup = "strength";
    fieldset.append(
      element("legend", "", "Pronunciation evidence strength"),
      element("p", "", "How much self-observation informed this one row? This never upgrades self-report to independent evidence.")
    );
    const options = element("div", "lesson-rating-options");
    VOICE_STRENGTH_OPTIONS.forEach((option) => {
      const label = element("label");
      const input = element("input");
      input.type = "radio";
      input.name = "voice-evidence-strength";
      input.value = String(option.value);
      input.dataset.voiceStrength = "true";
      input.checked = Number(lesson.answers.pronunciationStrength) === option.value;
      const copy = element("span");
      copy.append(element("strong", "", option.label), element("small", "", option.copy));
      label.append(input, copy);
      options.append(label);
    });
    fieldset.append(options);
    return fieldset;
  }

  function voiceStatusMessage() {
    const runtime = voiceRuntime;
    if (runtime.state === "requesting") return "Waiting for this attempt’s browser permission decision. The recording has not started.";
    if (runtime.state === "recording") return "Recording now in page memory only. No network request, transcription, speech scoring, or cloud processing is running.";
    if (runtime.state === "stopping") return "Stopping the local recorder and preparing session-only playback.";
    if (runtime.state === "ready") return "Session-only playback is ready. Delete it explicitly, or it will be cleared when you leave this phase or page.";
    if (runtime.state === "deleted") return "Raw audio deleted. No session-audio mode or pronunciation row remains; consent reset before another attempt.";
    if (runtime.state === "cleared") return "Raw audio was cleared when the practice surface changed. No audio was submitted or retained.";
    if (runtime.state === "error" || runtime.state === "blocked") return voiceEnvironmentMessage(runtime.code);
    return voiceEnvironmentMessage(voiceEnvironment().code);
  }

  function updateVoiceReceiptPreview() {
    const root = byId("voice-coded-receipt");
    if (!root || !state.lesson) return;
    root.replaceChildren();
    const row = codedPronunciationMastery();
    if (!row) {
      root.append(element("p", "voice-receipt-empty", "No pronunciation row will be added. Text, sign, gesture, and omitted paths remain complete without inventing evidence."));
      return;
    }
    const list = element("dl", "voice-receipt-list");
    const rows = [
      ["Self-observation", lessonRatingLabel(state.lesson.answers.ratings.pronunciation)],
      ["Pronunciation confidence", lessonRatingLabel(state.lesson.answers.ratings.pronunciationConfidence)],
      ["Evidence strength", row.evidence_strength.toFixed(2)],
      ["Evidence source", "Self-report · zero-credit source"],
      ["Uncertainty", row.uncertainty.toFixed(2)],
      ["Raw audio / transcript", "Excluded from request"]
    ];
    rows.forEach(([label, value]) => {
      const item = element("div");
      item.append(element("dt", "", label), element("dd", "", value));
      list.append(item);
    });
    root.append(list, element("p", "voice-receipt-truth", "Deterministic coded row only · self-observation, not pronunciation assessment, independent verification, or mastery."));
  }

  function syncVoiceObservationControls() {
    if (!state.lesson) return;
    const observedPath = ["session_audio", "no_transcript"].includes(state.lesson.answers.pronunciationMode);
    all("[data-voice-evidence-group]", byId("lesson-stage-content")).forEach((fieldset) => {
      fieldset.setAttribute("aria-disabled", observedPath ? "false" : "true");
      all("input", fieldset).forEach((input) => { input.disabled = !observedPath; });
    });
    const sessionPath = byId("voice-session-path");
    if (sessionPath) {
      sessionPath.disabled = !voiceRuntime.captureCompleted;
      sessionPath.checked = state.lesson.answers.pronunciationMode === "session_audio";
    }
    updateVoiceReceiptPreview();
  }

  function syncVoiceUi() {
    const consent = byId("voice-attempt-consent");
    if (!consent) return;
    const runtime = voiceRuntime;
    const environment = voiceEnvironment();
    const active = ["requesting", "recording", "stopping"].includes(runtime.state);
    consent.checked = runtime.consent;
    consent.disabled = environment.code !== "ready" || active || Boolean(runtime.blob);
    const start = byId("voice-start-button");
    const stop = byId("voice-stop-button");
    const remove = byId("voice-delete-button");
    start.disabled = environment.code !== "ready" || !runtime.consent || active || Boolean(runtime.blob);
    start.textContent = runtime.captureCompleted && !runtime.blob ? "Record another attempt" : "Start local recording";
    stop.disabled = runtime.state !== "recording";
    remove.disabled = !runtime.blob && !active;
    const timer = byId("voice-timer");
    timer.value = formatVoiceTimer(runtime.elapsedMs);
    timer.textContent = formatVoiceTimer(runtime.elapsedMs) + " / 00:30";
    const status = byId("voice-live-state");
    status.textContent = voiceStatusMessage();
    status.dataset.state = runtime.state;
    const badge = byId("voice-state-badge");
    const badgeStates = {
      requesting: ["◐ Permission", "warning"],
      recording: ["● Recording", "warning"],
      stopping: ["◐ Stopping", "warning"],
      ready: ["◆ Session playback", "success"],
      deleted: ["◇ Audio deleted", "success"],
      cleared: ["◇ Audio cleared", "success"],
      error: ["× Degraded", "warning"],
      blocked: ["× Degraded", "warning"]
    };
    const badgeState = badgeStates[runtime.state] || (environment.code === "ready" ? ["○ Not requested", ""] : ["× Degraded", "warning"]);
    badge.textContent = badgeState[0];
    badge.className = "status-badge " + badgeState[1];
    const audio = byId("voice-playback");
    if (runtime.objectUrl) {
      audio.hidden = false;
      if (audio.src !== runtime.objectUrl) audio.src = runtime.objectUrl;
    } else {
      audio.pause();
      audio.removeAttribute("src");
      audio.hidden = true;
    }
    const environmentCopy = byId("voice-environment-copy");
    if (environmentCopy) environmentCopy.textContent = voiceEnvironmentMessage(environment.code);
    const browser = byId("voice-browser-capability");
    const host = byId("voice-host-capability");
    const policy = byId("voice-host-policy");
    const playback = byId("voice-playback-policy");
    const service = byId("voice-service-capability");
    if (browser) browser.textContent = environment.browser;
    if (host) host.textContent = environment.hostCapability;
    if (policy) policy.textContent = environment.microphonePolicy;
    if (playback) playback.textContent = environment.playbackPolicy;
    if (service) service.textContent = environment.service;
    syncVoiceObservationControls();
  }

  function voicePronunciationLab(lesson) {
    ensureVoiceRuntime(lesson);
    const environment = voiceEnvironment();
    const lab = element("section", "voice-lab");
    lab.setAttribute("aria-labelledby", "voice-lab-title");
    const header = element("header", "voice-lab-header");
    const heading = element("div");
    heading.append(element("p", "micro-label", "Optional private dimension / session audio"));
    const title = element("h4", "", "Voice Pronunciation Lab");
    title.id = "voice-lab-title";
    heading.append(title);
    const badge = element("span", "status-badge warning", environment.code === "ready" ? "○ Not requested" : "× Degraded");
    badge.id = "voice-state-badge";
    header.append(heading, badge);

    const boundary = element("p", "voice-boundary", "Listen to yourself if useful. Hapa does not transcribe, score, compare, infer a language, send audio to a cloud, or treat a browser recording as proof. Code-switch naturally; no pivot language or language label is required.");
    const capabilities = element("div", "voice-capability-grid");
    const browserRow = voiceCapabilityRow("Browser capture", environment.browser);
    browserRow.querySelector("strong").id = "voice-browser-capability";
    const hostRow = voiceCapabilityRow("Host voice capability", environment.hostCapability);
    hostRow.querySelector("strong").id = "voice-host-capability";
    const policyRow = voiceCapabilityRow("Browser permission policy", environment.microphonePolicy);
    policyRow.querySelector("strong").id = "voice-host-policy";
    const playbackRow = voiceCapabilityRow("Session playback policy", environment.playbackPolicy);
    playbackRow.querySelector("strong").id = "voice-playback-policy";
    const serviceRow = voiceCapabilityRow("Coded receipt service", environment.service);
    serviceRow.querySelector("strong").id = "voice-service-capability";
    capabilities.append(browserRow, hostRow, policyRow, playbackRow, serviceRow);
    const degraded = element("p", "voice-environment-copy", voiceEnvironmentMessage(environment.code));
    degraded.id = "voice-environment-copy";

    const consentLabel = element("label", "voice-consent");
    const consent = element("input");
    consent.type = "checkbox";
    consent.id = "voice-attempt-consent";
    consent.dataset.voiceConsent = "attempt";
    consent.checked = voiceRuntime.consent;
    const consentCopy = element("span");
    consentCopy.append(
      element("strong", "", "Consent to this one microphone attempt"),
      element("small", "", "Unchecked by default. Permission is requested only after Start; consent expires when recording stops or is deleted.")
    );
    consentLabel.append(consent, consentCopy);

    const recorder = element("div", "voice-recorder");
    const controls = element("div", "voice-recorder-controls");
    const start = element("button", "hapa-button primary", "Start local recording");
    start.type = "button";
    start.id = "voice-start-button";
    start.dataset.voiceAction = "start";
    const stop = element("button", "hapa-button secondary", "Stop");
    stop.type = "button";
    stop.id = "voice-stop-button";
    stop.dataset.voiceAction = "stop";
    const remove = element("button", "hapa-button quiet", "Delete audio");
    remove.type = "button";
    remove.id = "voice-delete-button";
    remove.dataset.voiceAction = "delete";
    const timer = element("output", "voice-timer", "00:00 / 00:30");
    timer.id = "voice-timer";
    timer.value = "00:00";
    timer.setAttribute("aria-label", "Recording timer, maximum thirty seconds");
    controls.append(start, stop, remove, timer);
    const liveState = element("p", "voice-live-state", "No microphone request has been made.");
    liveState.id = "voice-live-state";
    liveState.setAttribute("role", "status");
    liveState.setAttribute("aria-live", "polite");
    const audio = element("audio", "voice-playback");
    audio.id = "voice-playback";
    audio.controls = true;
    audio.preload = "metadata";
    audio.disableRemotePlayback = true;
    audio.hidden = true;
    audio.setAttribute("controlslist", "nodownload noremoteplayback");
    audio.setAttribute("aria-label", "Session-only pronunciation playback");
    audio.addEventListener("play", () => {
      voiceRuntime.replayed = true;
      const stateNode = byId("voice-live-state");
      if (stateNode) stateNode.textContent = "Playing session-only audio locally. Playback does not score, transcribe, upload, or persist it.";
    });
    audio.addEventListener("error", () => {
      voiceRuntime.state = "error";
      voiceRuntime.code = VOICE_DEGRADED_CODES.playback;
      syncVoiceUi();
    });
    recorder.append(controls, liveState, audio);

    const paths = element("fieldset", "voice-paths");
    paths.append(
      element("legend", "", "Choose a complete pronunciation path"),
      element("p", "", "Mic availability never blocks the lesson. Only the first two paths can create a coded pronunciation self-observation.")
    );
    paths.append(
      voicePathChoice("session_audio", "Session audio used", "Recording completed locally; raw audio still never enters the request", lesson.answers.pronunciationMode === "session_audio", !voiceRuntime.captureCompleted),
      voicePathChoice("no_transcript", "Spoken without transcript", "Attempt aloud with no browser recording, transcript, or language requirement", lesson.answers.pronunciationMode === "no_transcript", false),
      voicePathChoice("text_or_visual", "Text, sign, or visual path", "Continue production without creating a pronunciation observation", lesson.answers.pronunciationMode === "text_or_visual", false),
      voicePathChoice("omitted", "Not today", "Record no pronunciation dimension; this is a valid evidence gap", lesson.answers.pronunciationMode === "omitted", false)
    );

    const observation = lessonRatingField("pronunciation", "Pronunciation self-observation", "What did you notice in this attempt? This is not automated correctness or accent scoring.");
    observation.dataset.voiceEvidenceGroup = "observation";
    const confidence = lessonRatingField("pronunciationConfidence", "Pronunciation confidence", "How confident are you in that self-observation? Confidence maps to uncertainty; it does not change the pronunciation value.");
    confidence.dataset.voiceEvidenceGroup = "confidence";
    const strength = voiceStrengthField(lesson);
    const receipt = element("section", "voice-coded-receipt");
    receipt.setAttribute("aria-labelledby", "voice-receipt-title");
    receipt.append(element("p", "micro-label", "Request preview"));
    const receiptTitle = element("h5", "", "Coded pronunciation row only");
    receiptTitle.id = "voice-receipt-title";
    receipt.append(receiptTitle);
    const receiptBody = element("div");
    receiptBody.id = "voice-coded-receipt";
    receipt.append(receiptBody);

    lab.append(header, boundary, capabilities, degraded, consentLabel, recorder, paths, observation, confidence, strength, receipt);
    window.setTimeout(syncVoiceUi, 0);
    return lab;
  }

  function lessonFormPanel(title, copy, objects) {
    const panel = element("section", "lesson-form-panel");
    panel.append(element("h4", "", title), element("p", "", copy));
    if (objects.length) {
      const chips = element("div", "lesson-form-chips");
      objects.forEach((object) => {
        const chip = element("span", "", objectLabel(object));
        if (object && object.language) chip.lang = object.language;
        chips.append(chip);
      });
      panel.append(chips);
    } else panel.append(element("p", "evidence-absence", "No matching graph object was returned; the player does not invent a form or equivalence."));
    return panel;
  }

  function renderScenePhase(root, lesson) {
    const card = lesson.bundle.card;
    const mechanics = card.mechanics || {};
    const scene = element("section", "lesson-scene");
    scene.append(element("p", "micro-label", card.availability && card.availability.media === "unavailable" ? "Text-only degraded scene" : "Card scene cue"));
    const quote = element("blockquote", "", mechanics.cue || "No grounded scene cue was returned for this Card.");
    scene.append(quote);
    root.append(
      scene,
      element("p", "lesson-source-note", "This cue comes from the selected candidate Card. It is not a translation exercise, proof of a universal model, or copied source media."),
      lessonPrompt("Observe before labels", "Notice focus, roles, movement, relationship, or grouping. You may respond silently, nonverbally, or in any language you know."),
      lessonTextarea("scene", "What do you notice? (optional)", "Any language or a description of a sign, gesture, or sketch is welcome. This page does not require English.", 4)
    );
  }

  function renderTransferPhase(root, lesson) {
    const mechanics = lesson.bundle.card.mechanics || {};
    root.append(
      lessonCopyBlock("Preserve your existing map", mechanics.preserve_note || "Keep your own language-specific distinctions visible; difference is not deficiency.", "residual"),
      lessonCopyBlock("Candidate transfer hypothesis — not a fact about you", mechanics.misconception || "No candidate misconception was returned.", "boundary"),
      lessonPrompt("Name your current model", "Group, explain, sign, or sketch the scene using any language already in your life. Similarity may be useful evidence; it is not automatic equivalence."),
      lessonTextarea("transfer", "Your existing meaning map (optional)", "Use any language, transliteration, sign description, or private shorthand. Omission advances with an explicit evidence gap.", 5)
    );
  }

  function renderContrastPhase(root, lesson) {
    const card = lesson.bundle.card;
    const mechanics = card.mechanics || {};
    const objects = lessonObjectsForRoles(lesson.bundle, ["contrast", "construal"]);
    root.append(
      lessonCopyBlock("Scoped candidate contrast", mechanics.effect || "No candidate contrast effect was returned."),
      lessonFormPanel("Returned contrast and construal objects", "These labels come from this Card’s protected graph references; they are not a universal ontology.", objects),
      lessonRatingField("recognition", "Recognition in this contrast", "How readily could you notice the relevant distinction in this scene? This is a self-observation, not a grade.")
    );
  }

  function renderFormsPhase(root, lesson) {
    const mechanics = lesson.bundle.card.mechanics || {};
    const objects = lessonObjectsForRoles(lesson.bundle, ["form", "construction"]);
    root.append(
      lessonFormPanel("Returned forms and constructions", "Expose the form only after the scene and contrast. Pronunciation, prosody, script, or embodiment appear only if the Card graph actually returns them.", objects),
      lessonCopyBlock("Guardrails carried by this Card", Array.isArray(mechanics.guardrails) && mechanics.guardrails.length ? mechanics.guardrails.join(" · ") : "No form guardrail was returned.", "boundary"),
      lessonPrompt("Connect form to construal", "Notice what the form makes easier to express in this scoped scene. Do not collapse it into a one-word translation rule.")
    );
  }

  function renderResidualPhase(root, lesson) {
    const mechanics = lesson.bundle.card.mechanics || {};
    const residuals = lessonObjectsForRoles(lesson.bundle, ["residual"]);
    root.append(
      lessonFormPanel("Semantic residual", "Keep what does not fit the compact mapping. A missing equivalent never means a meaning is inexpressible.", residuals),
      lessonCopyBlock("What this model must preserve", mechanics.preserve_note || "No preserve note was returned for this Card.", "residual"),
      lessonTextarea("interpretation", "How do you interpret the remaining difference? (optional)", "Answer in any language or nonverbal description. You are interpreting a candidate model, not proving it.", 4),
      lessonRatingField("interpretation", "Conceptual interpretation", "How well could you explain the distinction and its limits in this attempt?")
    );
  }

  function renderProductionPhase(root, lesson) {
    const mechanics = lesson.bundle.card.mechanics || {};
    root.append(
      lessonCopyBlock("Novel context protocol", mechanics.practice_protocol || mechanics.effect || "No production protocol was returned."),
      lessonPrompt("Produce without a pivot language", "Respond to the changed scene using a relevant form, construction, sign, gesture, or description. English is not required. Optional session audio appears only when browser and host policies both allow it."),
      lessonTextarea("production", "Private production (optional when another mode is chosen)", "Type only if useful. A spoken, signed, gestured, or skipped attempt can be recorded without a transcript.", 5),
      lessonModeChoice("production", "private_text", "Private text entered", "Use the text above as this attempt", lesson.answers.productionMode === "private_text"),
      lessonModeChoice("production", "without_transcript", "Attempted without transcript", "Record the attempt mode without storing raw content", lesson.answers.productionMode === "without_transcript"),
      lessonModeChoice("production", "omitted", "Not today", "Record a transparent production evidence gap", lesson.answers.productionMode === "omitted"),
      lessonRatingField("production", "Production", "How independently could you produce a defensible response in this attempt?"),
      lessonRatingField("confidence", "Confidence", "Confidence is recorded separately from recognition, production, and interpretation; it is not correctness."),
      voicePronunciationLab(lesson)
    );
  }

  function renderTeachBackPhase(root, lesson) {
    const card = lesson.bundle.card;
    const residuals = lessonObjectsForRoles(lesson.bundle, ["residual"]);
    root.append(
      lessonCopyBlock("Teach-back target", card.intended_outcome || "Explain the candidate distinction and one limit.")
    );
    if (residuals.length) root.append(lessonFormPanel("Keep one residual visible", "A strong teach-back includes what the compact model does not settle.", residuals));
    root.append(
      lessonTextarea("teachBack", "Teach it back to an imagined partner", "Any language, sign description, or private shorthand works. Include one contrast and one limitation if you type.", 5),
      lessonModeChoice("teach-back", "private_text", "Private text entered", "Use the teach-back above", lesson.answers.teachBackMode === "private_text"),
      lessonModeChoice("teach-back", "without_transcript", "Taught back without transcript", "Spoken, signed, gestured, or mental explanation", lesson.answers.teachBackMode === "without_transcript"),
      lessonModeChoice("teach-back", "omitted", "Not today", "Record a transparent teach-back evidence gap", lesson.answers.teachBackMode === "omitted")
    );
  }

  function renderContributionPhase(root, lesson) {
    const invitation = lesson.bundle.card.lesson && lesson.bundle.card.lesson.contribution_invitation;
    root.append(
      lessonCopyBlock("Separate invitation", invitation || "No contribution invitation was returned.", "residual"),
      lessonCopyBlock("Governance boundary", "Nothing in this lesson becomes public content. Opening the Studio creates no proposal; any later proposal remains a candidate and requires independent review.", "boundary"),
      lessonPrompt("Choose the next path", "This choice records intent only. It does not copy private lesson text, publish a claim, or promote teaching knowledge."),
      lessonModeChoice("contribution", "declined", "Keep this learning private", "Do not open a contribution path", lesson.answers.contributionChoice === "declined"),
      lessonModeChoice("contribution", "considering", "Consider a contribution later", "Offer a Studio link after completion", lesson.answers.contributionChoice === "considering"),
      lessonModeChoice("contribution", "draft_requested", "Open a separate draft path", "Offer the proposal-only Studio after completion", lesson.answers.contributionChoice === "draft_requested")
    );
  }

  function formatReviewDate(value) {
    if (!value) return "Not scheduled yet";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
  }

  function renderReviewPhase(root, lesson) {
    const server = lesson.server;
    const policy = server.review_policy || lesson.bundle.card.lesson && lesson.bundle.card.lesson.delayed_review || {};
    const due = server.review_due_at || server.delayed_review && server.delayed_review.due_at;
    const handoff = element("section", "lesson-handoff");
    handoff.append(element("p", "micro-label", lesson.completed ? "Private receipt returned" : "Delayed review preview"));
    handoff.append(element("h4", "", lesson.completed ? "Lesson complete; review scheduled" : "Finish before a due time is claimed"));
    if (lesson.completed && due) {
      const time = element("time", "", formatReviewDate(due));
      time.dateTime = due;
      handoff.append(time, element("p", "", "Recognition, production, interpretation, confidence, and any optional pronunciation self-report remain separate. Completion does not claim mastery."));
    } else {
      handoff.append(element("p", "", "This Card requests delayed review after " + (policy.after_days == null ? "a returned interval" : policy.after_days + " day" + (Number(policy.after_days) === 1 ? "" : "s")) + ". The exact due time appears only after the protected completion receipt."));
    }
    if (lesson.completed) {
      const summary = server.completion_summary || {};
      const grid = element("div", "lesson-summary-grid");
      const summaryRows = [
        ["Completion quality", humanize(server.completion_quality || "completed")],
        ["Observed dimensions", Array.isArray(summary.observed_dimensions) ? summary.observed_dimensions.map(humanize).join(" · ") : "Returned in private lesson state"],
        ["Evidence gaps", Array.isArray(summary.missing_dimensions) && summary.missing_dimensions.length ? summary.missing_dimensions.map(humanize).join(" · ") : "None returned"],
        ["Mastery claim", summary.mastery_claimed === false ? "No" : "Not asserted"]
      ];
      summaryRows.forEach(([label, value]) => {
        const row = element("div");
        row.append(element("span", "", label), element("strong", "", value));
        grid.append(row);
      });
      root.append(handoff, grid);
      const actions = element("div", "lesson-handoff-actions");
      const reviewButton = element("button", "hapa-button secondary", "Open review queue");
      reviewButton.type = "button";
      reviewButton.addEventListener("click", () => navigateToView("character", true));
      actions.append(reviewButton);
      if (["considering", "draft_requested"].includes(lesson.answers.contributionChoice)) {
        const contributionButton = element("button", "hapa-button secondary", "Open proposal-only Studio");
        contributionButton.type = "button";
        contributionButton.addEventListener("click", () => navigateToView("contribute", true));
        actions.append(contributionButton);
      }
      const atlasButton = element("button", "hapa-button quiet", "Inspect evidence");
      atlasButton.type = "button";
      atlasButton.addEventListener("click", () => navigateToView("atlas", true));
      actions.append(atlasButton);
      root.append(actions);
    } else root.append(handoff, lessonPrompt("One final private checkpoint", "Finishing records the coded handoff, saves four core self-observations plus any optional coded pronunciation row, and requests the exact review schedule. It does not publish or claim learning effectiveness."));
  }

  function renderLessonStage(focus) {
    const lesson = state.lesson;
    if (!lesson) return;
    const serving = lessonServingModel(lesson.server);
    byId("lesson-launch-state").hidden = true;
    byId("lesson-stage").hidden = false;
    const phase = LESSON_PHASES[lesson.phaseIndex];
    if (phase.key !== "production" && voiceRuntime.lessonId === lesson.server.lesson_id && (lesson.answers.pronunciationMode || voiceRuntime.captureCompleted || voiceRuntime.stream || voiceRuntime.blob || voiceRuntime.objectUrl || ["requesting", "recording", "stopping"].includes(voiceRuntime.state))) {
      disposeVoiceMedia("phase_exit", true);
    }
    setText("lesson-stage-kicker", "Phase " + (lesson.phaseIndex + 1) + " / " + LESSON_PHASES.length);
    setText("lesson-stage-title", phase.label);
    setText("lesson-context-title", cardTitle(lesson.bundle.card));
    setText("lesson-context-code", cardCode(lesson.bundle.card) + " · " + lesson.server.lesson_id);
    setText("lesson-context-language", cardLanguages(lesson.bundle.card));
    setText("lesson-context-learner-languages", state.profile && Array.isArray(state.profile.known_languages) ? state.profile.known_languages.join(" · ") : "Not supplied");
    setText("lesson-context-duration", lesson.server.duration_minutes ? lesson.server.duration_minutes + " min" : "3–10 min");
    setText("lesson-context-version", serving.version + " · baseline " + serving.baselineVersion);
    setText("lesson-context-adaptation", serving.adaptationLabel === "adapted_from_aggregate_evidence"
      ? "Reviewed aggregate candidate · later learners only · not proven better"
      : serving.adaptationLabel === "baseline"
        ? "Baseline candidate · no reviewed strategy served"
        : "Selection truth unavailable · no efficacy inferred");
    const progress = lesson.completed ? LESSON_PHASES.length : lesson.maxPhaseSeen;
    byId("lesson-progress").value = progress;
    byId("lesson-progress").textContent = progress + " of " + LESSON_PHASES.length;
    byId("lesson-progress").setAttribute("aria-label", progress + " of " + LESSON_PHASES.length + " lesson phases complete");
    setText("lesson-progress-text", progress + " of " + LESSON_PHASES.length);
    all("[data-lesson-phase]").forEach((item, index) => {
      item.classList.toggle("is-complete", lesson.completed || index < lesson.maxPhaseSeen);
      if (!lesson.completed && index === lesson.phaseIndex) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    });
    byId("lesson-state-badge").textContent = lesson.completed ? "◆ Private receipt · v" + serving.version : "◐ Candidate v" + serving.version + " · " + (lesson.server.evidence_status ? humanize(lesson.server.evidence_status) : "in progress");
    byId("lesson-state-badge").className = "status-badge " + (lesson.completed ? "success" : "warning");
    updateLessonEvidenceReadouts();
    const root = byId("lesson-stage-content");
    root.replaceChildren();
    if (serving.adaptationLabel === "adapted_from_aggregate_evidence") {
      const currentAdaptation = serving.stageAdaptations.find((item) => item.stageId === phase.key);
      const banner = element("section", "lesson-adaptation-banner");
      banner.append(
        element("strong", "", "Reviewed aggregate lesson candidate · v" + serving.version),
        element("p", "", currentAdaptation
          ? "This declared stage carries strategy " + currentAdaptation.strategy + " with expected-effect code " + currentAdaptation.expectedEffect + ". It remains a reviewed candidate and is not proven better."
          : "This stage carries no teaching-strategy change. The reviewed candidate version remains visible without implying efficacy."),
        element("small", "", "Proposal " + (serving.proposalId || "unavailable") + " · aggregate " + (serving.aggregateId || "unavailable") + " v" + (serving.aggregateVersion || "unavailable") + (serving.truthLabelsComplete ? " · linguistic/cultural truth: false" : " · truth labels unavailable; no truth inferred"))
      );
      banner.dataset.targeted = currentAdaptation ? "true" : "false";
      root.append(banner);
    }
    if (lesson.protocolError) {
      root.append(lessonCopyBlock("Unsupported lesson sequence", "The saved lesson contains a stage this player does not recognize. It remains private and unchanged; refresh after updating the local application.", "boundary"));
    } else if (phase.key === "scene_elicitation") renderScenePhase(root, lesson);
    else if (phase.key === "transfer_detection") renderTransferPhase(root, lesson);
    else if (phase.key === "contrast_construal") renderContrastPhase(root, lesson);
    else if (phase.key === "forms") renderFormsPhase(root, lesson);
    else if (phase.key === "residual") renderResidualPhase(root, lesson);
    else if (phase.key === "production") renderProductionPhase(root, lesson);
    else if (phase.key === "teach_back") renderTeachBackPhase(root, lesson);
    else if (phase.key === "contribution_invitation") renderContributionPhase(root, lesson);
    else renderReviewPhase(root, lesson);
    byId("lesson-error").hidden = true;
    byId("lesson-retry-button").hidden = false;
    byId("lesson-back-button").hidden = lesson.completed;
    byId("lesson-next-button").hidden = lesson.completed;
    byId("lesson-back-button").disabled = lesson.phaseIndex === 0 || lesson.busy || lesson.protocolError;
    byId("lesson-next-button").disabled = lesson.busy || lesson.protocolError || !lessonMutationBundleReady();
    byId("lesson-next-button").textContent = phase.key === "delayed_review_handoff" ? "Finish & schedule review" : "Continue";
    const save = byId("lesson-save-state");
    save.dataset.state = lesson.completed ? "saved" : lesson.busy ? "working" : "";
    if (lesson.completed) save.textContent = "Private completion receipt returned";
    else if (!lessonMutationBundleReady()) save.textContent = "Read-only checkpoint · relaunch or reconnect before continuing";
    else if (lesson.recovered) save.textContent = "Recovered at server checkpoint · page-only entries and session audio were not recovered";
    else if (!lesson.busy) save.textContent = "Page-only entries are not saved until a protected checkpoint";
    updateLessonStartControls();
    if (focus) byId("lesson-stage").focus({ preventScroll: true });
  }

  function addLessonValidation(message) {
    const existing = byId("lesson-validation");
    if (existing) existing.remove();
    const warning = element("p", "lesson-validation", message);
    warning.id = "lesson-validation";
    warning.setAttribute("role", "alert");
    warning.tabIndex = -1;
    byId("lesson-stage-content").append(warning);
    warning.focus();
  }

  function lessonPhaseValid() {
    const lesson = state.lesson;
    const phase = LESSON_PHASES[lesson.phaseIndex].key;
    const answers = lesson.answers;
    if (phase === "contrast_construal" && !answers.ratings.recognition) {
      addLessonValidation("Choose one recognition observation. ‘Not yet’ is a valid, non-punitive record.");
      return false;
    }
    if (phase === "residual" && !answers.ratings.interpretation) {
      addLessonValidation("Choose one interpretation observation. Confidence is recorded later and remains separate.");
      return false;
    }
    if (phase === "production") {
      if (!answers.productionMode) {
        addLessonValidation("Choose how this production attempt happened, including ‘Not today’ when appropriate.");
        return false;
      }
      if (answers.productionMode === "private_text" && !answers.production.trim()) {
        addLessonValidation("Enter the private production or choose a no-transcript / not-today mode.");
        return false;
      }
      if (!answers.ratings.production || !answers.ratings.confidence) {
        addLessonValidation("Record production and confidence separately. ‘Not yet’ is valid for either dimension.");
        return false;
      }
      if (!answers.pronunciationMode) {
        addLessonValidation("Choose a pronunciation path. Session audio, spoken without transcript, text/sign, and ‘Not today’ are all complete choices.");
        return false;
      }
      if (["requesting", "recording", "stopping"].includes(voiceRuntime.state)) {
        addLessonValidation("Stop or delete the session-only recording before continuing. Raw audio never crosses the checkpoint.");
        return false;
      }
      if (answers.pronunciationMode === "session_audio" && !voiceRuntime.captureCompleted) {
        addLessonValidation("Complete one explicitly consented local recording, or choose the no-transcript, text/sign, or not-today pronunciation path.");
        return false;
      }
      if (["session_audio", "no_transcript"].includes(answers.pronunciationMode) && (!answers.ratings.pronunciation || !answers.ratings.pronunciationConfidence || !answers.pronunciationStrength)) {
        addLessonValidation("Record pronunciation self-observation, pronunciation confidence, and evidence strength separately. These remain self-report only.");
        return false;
      }
    }
    if (phase === "teach_back") {
      if (!answers.teachBackMode) {
        addLessonValidation("Choose a teach-back mode, including the transparent ‘Not today’ option.");
        return false;
      }
      if (answers.teachBackMode === "private_text" && !answers.teachBack.trim()) {
        addLessonValidation("Enter the private teach-back or choose a no-transcript / not-today mode.");
        return false;
      }
    }
    if (phase === "contribution_invitation" && !answers.contributionChoice) {
      addLessonValidation("Choose whether to keep this private or receive a separate Studio link. No choice publishes anything.");
      return false;
    }
    return true;
  }

  function codedDimension(dimension) {
    const key = state.lesson.answers.ratings[dimension];
    const rating = lessonRating(key);
    if (!rating) return null;
    return { value: rating.value, evidence_strength: 0.25, source: "self_report" };
  }

  function codedLessonObservation(stageId) {
    const answers = state.lesson.answers;
    const observation = { outcome: "observed" };
    if (stageId === "scene_elicitation") {
      if (answers.scene.trim()) observation.response_language = "und";
      else observation.outcome = "skipped";
    } else if (stageId === "transfer_detection") {
      if (answers.transfer.trim()) observation.response_language = "und";
      else observation.outcome = "skipped";
    } else if (stageId === "contrast_construal") {
      observation.dimensions = { recognition: codedDimension("recognition") };
    } else if (stageId === "residual") {
      observation.dimensions = { interpretation: codedDimension("interpretation") };
      if (answers.interpretation.trim()) observation.response_language = "und";
    } else if (stageId === "production") {
      observation.dimensions = {
        production: codedDimension("production"),
        confidence: codedDimension("confidence")
      };
      if (answers.productionMode === "private_text") observation.response_language = "und";
    } else if (stageId === "teach_back") {
      observation.outcome = answers.teachBackMode === "omitted" ? "skipped" : "observed";
      if (answers.teachBackMode === "private_text") observation.response_language = "und";
    } else if (stageId === "contribution_invitation") {
      observation.contribution_intent = answers.contributionChoice;
    }
    Object.keys(observation.dimensions || {}).forEach((dimension) => {
      if (!observation.dimensions[dimension]) delete observation.dimensions[dimension];
    });
    return observation;
  }

  function currentPronunciationMastery() {
    const lesson = state.lesson;
    if (!lesson || !["session_audio", "no_transcript"].includes(lesson.answers.pronunciationMode)) return null;
    const observation = lessonRating(lesson.answers.ratings.pronunciation);
    const confidence = lessonRating(lesson.answers.ratings.pronunciationConfidence);
    const strength = Number(lesson.answers.pronunciationStrength);
    if (!observation || !confidence || !Number.isFinite(strength) || strength <= 0 || strength > 1) return null;
    return {
      value: observation.value,
      evidence_strength: strength,
      evidence_source: "self_report",
      uncertainty: Number((1 - confidence.value).toFixed(4)),
      source_stage: "attempt",
      observed: true,
      mastery_claimed: false
    };
  }

  function codedPronunciationMastery() {
    const current = currentPronunciationMastery();
    if (current) return current;
    const sealed = state.lesson && state.lesson.answers.pronunciationReceipt;
    if (!sealed) return null;
    return {
      value: sealed.value,
      evidence_strength: sealed.evidence_strength,
      evidence_source: sealed.evidence_source,
      uncertainty: sealed.uncertainty,
      source_stage: sealed.source_stage,
      observed: sealed.observed,
      mastery_claimed: false
    };
  }

  function sealPronunciationObservation() {
    if (!state.lesson) return;
    const row = currentPronunciationMastery();
    state.lesson.answers.pronunciationReceipt = row ? Object.freeze({ ...row }) : null;
  }

  function setLessonBusy(busy, message) {
    if (!state.lesson) return;
    state.lesson.busy = busy;
    byId("lesson-stage").setAttribute("aria-busy", busy ? "true" : "false");
    byId("lesson-back-button").disabled = busy || state.lesson.phaseIndex === 0;
    byId("lesson-next-button").disabled = busy || state.lesson.protocolError || !lessonMutationBundleReady();
    const save = byId("lesson-save-state");
    save.dataset.state = busy ? "working" : "";
    if (message) save.textContent = message;
  }

  function lessonErrorMessage(error) {
    if (!navigator.onLine) return "Connection is offline. Your visible entries remain only in this open page; retry after the local service returns.";
    if (error && ["stale_version", "lesson_step_mismatch", "lesson_not_active"].includes(error.code)) return "The stored lesson changed. Recover its protected checkpoint before continuing; page-only entries are not overwritten automatically and session audio is cleared.";
    if (error && error.code === "capability_unavailable") return "The local service has not advertised every mutation required for this lesson. No unsupported action was attempted.";
    if (error && error.code === "invalid_lesson_observation") return "The local service rejected the coded observation boundary. Raw lesson text was not sent with this checkpoint.";
    return error && error.detail ? String(error.detail) : "The action was not acknowledged. Your visible entries remain in this open page for retry.";
  }

  function showLessonError(error) {
    if (!state.lesson) return;
    state.lesson.lastError = error || {};
    const conflict = error && ["stale_version", "lesson_step_mismatch", "lesson_not_active"].includes(error.code);
    setText("lesson-error-title", conflict ? "Stored checkpoint changed" : "Lesson action not recorded");
    setText("lesson-error-copy", lessonErrorMessage(error));
    byId("lesson-retry-button").textContent = conflict && advertisedRoute("GET", ROUTES.lessons + "{lesson}") ? "Recover checkpoint" : "Retry";
    byId("lesson-retry-button").hidden = false;
    byId("lesson-error").hidden = false;
    byId("lesson-error").focus();
  }

  function showLessonReadOnlyRecovery() {
    setText("lesson-error-title", "Read-only checkpoint recovered");
    setText("lesson-error-copy", lessonCapabilityBlockMessage() + " Page-only text was intentionally not persisted and cannot be reconstructed from the receipt.");
    byId("lesson-retry-button").hidden = true;
    byId("lesson-error").hidden = false;
    byId("lesson-error").focus();
  }

  async function recordLessonCheckpoint() {
    const lesson = state.lesson;
    const server = lesson.server;
    const sequence = Array.isArray(server.sequence) ? server.sequence : [];
    const stepIndex = Number.isInteger(server.step_index) ? server.step_index : 0;
    const nextStep = sequence[stepIndex];
    if (!nextStep) return;
    const phase = LESSON_PHASES[lesson.phaseIndex].key;
    if (lessonPhaseForServerStep(nextStep) !== phase) return;
    if (!lessonMutationBundleReady()) {
      const error = new Error("capability_unavailable");
      error.code = "capability_unavailable";
      throw error;
    }
    const keyName = "step:" + stepIndex + ":" + nextStep;
    if (!lesson.keys.has(keyName)) lesson.keys.set(keyName, newIdempotencyKey("lesson-step"));
    setLessonBusy(true, "Saving coded " + humanize(nextStep) + " checkpoint…");
    const result = await mutateJson(ROUTES.lessonStep, {
      lesson_id: server.lesson_id,
      step: nextStep,
      expected_version: server.version,
      observation: codedLessonObservation(nextStep)
    }, lesson.keys.get(keyName));
    lesson.server = result.lesson;
    lesson.resume = null;
    lesson.recovered = false;
    byId("lesson-save-state").dataset.state = "saved";
    byId("lesson-save-state").textContent = humanize(nextStep) + " coded checkpoint saved privately";
  }

  function practiceMastery() {
    const dimensions = state.lesson.server && state.lesson.server.dimensions || {};
    const mastery = {};
    ["recognition", "production", "interpretation", "confidence"].forEach((dimension) => {
      const row = dimensions[dimension] || {};
      const value = row.latest_value == null ? null : Number(row.latest_value);
      const rating = value == null || !Number.isFinite(value) ? null : value <= 0.25 ? "not_yet" : value < 0.75 ? "with_support" : "independent";
      mastery[dimension] = {
        value: value == null || !Number.isFinite(value) ? null : value,
        rating: rating || "not_recorded",
        evidence_strength: row.latest_evidence_strength == null ? 0 : Number(row.latest_evidence_strength),
        evidence_kind: row.latest_source || "unobserved",
        source_stage: row.latest_stage_id || null,
        mastery_claimed: false
      };
    });
    const pronunciation = codedPronunciationMastery();
    if (pronunciation) mastery.pronunciation = pronunciation;
    return mastery;
  }

  function privatePracticeEvidence() {
    const trace = Array.isArray(state.lesson.server && state.lesson.server.stage_trace) ? state.lesson.server.stage_trace : [];
    return {
      raw_content_stored: false,
      stage_count: trace.length,
      coded_stage_trace: trace.map((row) => ({
        stage_id: row.stage_id,
        outcome: row.outcome,
        response_mode: row.response_language ? "page_text_not_retained" : "no_transcript_or_not_applicable"
      })),
      response_language_requirement: "none",
      custody_notice: "private_learner_non_exportable"
    };
  }

  async function completeLesson() {
    const lesson = state.lesson;
    if (lesson.server.step_index !== lesson.server.sequence.length) {
      const error = new Error("lesson_sequence_incomplete");
      error.detail = "The protected lesson still has an untraversed stage. Recover the stored checkpoint before completion.";
      throw error;
    }
    if (!lesson.practiceKey) lesson.practiceKey = await deterministicLessonKey("lesson-practice", lesson.server.lesson_id);
    if (!lesson.completeKey) lesson.completeKey = await deterministicLessonKey("lesson-complete", lesson.server.lesson_id);
    if (!lesson.practiceSaved) {
      setLessonBusy(true, "Saving separate coded private observations…");
      await mutateJson(ROUTES.practice, {
        card_id: cardCode(lesson.bundle.card),
        learner_id: "learner:local",
        lesson_id: lesson.server.lesson_id,
        stage: "lesson_player_completion",
        mastery: practiceMastery(),
        form_errors: [],
        concept_errors: [],
        private_evidence: privatePracticeEvidence()
      }, lesson.practiceKey);
      lesson.practiceSaved = true;
    }
    setLessonBusy(true, "Requesting private completion and review schedule…");
    const result = await mutateJson(ROUTES.lessonComplete, {
      lesson_id: lesson.server.lesson_id,
      expected_version: lesson.server.version
    }, lesson.completeKey);
    lesson.server = result.lesson;
    lesson.completed = true;
    lesson.maxPhaseSeen = LESSON_PHASES.length;
    lesson.recovered = false;
    if (voiceRuntime.lessonId === lesson.server.lesson_id) disposeVoiceMedia("completion", true);
    setLessonBusy(false, "Private completion receipt returned");
    renderLessonStage(false);
    await refreshLearningStatus(true);
  }

  async function advanceLesson() {
    const lesson = state.lesson;
    if (!lesson || lesson.busy || lesson.completed || lesson.protocolError) return;
    if (!lessonMutationBundleReady()) {
      showLessonReadOnlyRecovery();
      return;
    }
    if (!lessonPhaseValid()) return;
    byId("lesson-error").hidden = true;
    try {
      const leavingPhase = LESSON_PHASES[lesson.phaseIndex].key;
      await recordLessonCheckpoint();
      if (leavingPhase === "production") {
        sealPronunciationObservation();
        disposeVoiceMedia("phase_exit", true);
      }
      if (lesson.phaseIndex === LESSON_PHASES.length - 1) {
        await completeLesson();
        toast("Lesson completed privately; delayed review is scheduled.", true);
        return;
      }
      lesson.phaseIndex += 1;
      lesson.maxPhaseSeen = Math.max(lesson.maxPhaseSeen, lesson.phaseIndex);
      setLessonBusy(false, "Checkpoint ready");
      renderLessonStage(true);
    } catch (error) {
      setLessonBusy(false, "Checkpoint not saved");
      showLessonError(error);
    }
  }

  function previousLessonPhase() {
    if (!state.lesson || state.lesson.busy || state.lesson.phaseIndex === 0 || state.lesson.completed) return;
    state.lesson.phaseIndex -= 1;
    renderLessonStage(true);
  }

  function ratingsFromServer(lesson, answers) {
    const dimensions = lesson && lesson.dimensions || {};
    Object.entries(dimensions).forEach(([dimension, row]) => {
      if (!Object.prototype.hasOwnProperty.call(answers.ratings, dimension) || !row || row.latest_value == null) return;
      const value = Number(row.latest_value);
      answers.ratings[dimension] = value <= 0.25 ? "not_yet" : value < 0.75 ? "with_support" : "independent";
    });
    if (lesson && lesson.contribution_intent && lesson.contribution_intent.intent) answers.contributionChoice = lesson.contribution_intent.intent;
    return answers;
  }

  async function beginLesson() {
    if (state.lesson && !state.lesson.completed) {
      navigateToView("practice", true);
      renderLessonStage(true);
      return;
    }
    if (!lessonMutationBundleReady()) {
      navigateToView("practice", false);
      setText("lesson-launch-copy", lessonCapabilityBlockMessage());
      updateLessonStartControls();
      toast("A writable protected lesson session is not available yet.", false);
      return;
    }
    const card = selectedLessonCard();
    if (!card) {
      toast("Select a candidate Card before beginning a lesson.", false);
      navigateToView("atlas", true);
      return;
    }
    navigateToView("practice", false);
    const buttons = all("[data-lesson-start]");
    buttons.forEach((button) => { button.disabled = true; button.setAttribute("aria-busy", "true"); });
    try {
      const bundle = await resolvedLessonBundle(card);
      const code = cardCode(bundle.card);
      if (!state.lessonStartKey || state.lessonStartKey.card !== code) state.lessonStartKey = { card: code, key: newIdempotencyKey("lesson-start") };
      const result = await mutateJson(ROUTES.lessonStart, { card_id: code, learner_id: "learner:local" }, state.lessonStartKey.key);
      if (voiceRuntime.lessonId) disposeVoiceMedia("lesson_changed", true);
      state.lesson = createLessonSession(result.lesson, bundle, null);
      state.lessonStartKey = null;
      renderLessonStage(true);
    } catch (error) {
      setText("lesson-launch-copy", lessonErrorMessage(error));
      byId("lesson-resume-note").textContent = "! Lesson start was not acknowledged; no active lesson is shown. Retry when the protected local service is ready.";
      toast("Lesson did not start; visible Card selection is unchanged.", false);
    } finally {
      buttons.forEach((button) => button.removeAttribute("aria-busy"));
      updateLessonStartControls();
    }
  }

  async function resumeLessonById(identifier, preserveAnswers) {
    const value = String(identifier || "").trim();
    if (!/^[A-Za-z0-9._:-]{1,160}$/.test(value)) {
      byId("lesson-resume-id").setCustomValidity("Use the private lesson ID shown by the local service.");
      byId("lesson-resume-id").reportValidity();
      return;
    }
    byId("lesson-resume-id").setCustomValidity("");
    if (!advertisedRoute("GET", ROUTES.lessons + "{lesson}")) {
      toast("The local service has not advertised active-lesson recovery.", false);
      return;
    }
    const payload = await requestJson(ROUTES.lessons + value);
    const serverLesson = payload.lesson;
    const card = state.cards.find((item) => cardCode(item) === serverLesson.candidate_code) || { candidate_code: serverLesson.candidate_code };
    const bundle = await resolvedLessonBundle(card);
    if (voiceRuntime.lessonId) disposeVoiceMedia("recovery", true);
    const priorAnswers = preserveAnswers && state.lesson ? state.lesson.answers : blankLessonAnswers();
    state.lesson = createLessonSession(serverLesson, bundle, payload.resume);
    state.lesson.answers = ratingsFromServer(serverLesson, priorAnswers);
    state.lesson.completed = serverLesson.status === "completed";
    if (state.lesson.completed) state.lesson.maxPhaseSeen = LESSON_PHASES.length;
    navigateToView("practice", false);
    renderLessonStage(true);
    if (!state.lesson.completed && !lessonMutationBundleReady()) showLessonReadOnlyRecovery();
  }

  async function recoverLessonCheckpoint() {
    if (!state.lesson) return;
    try {
      await resumeLessonById(state.lesson.server.lesson_id, true);
      toast("Protected checkpoint recovered; coded page-only entries were preserved and session audio was cleared.", true);
    } catch (error) {
      showLessonError(error);
    }
  }

  function portfolioApi() {
    return window.HapaPortfolio && typeof window.HapaPortfolio.build === "function" ? window.HapaPortfolio : null;
  }

  function setPortfolioCollectionState(kind, heading, copy) {
    const panel = byId("portfolio-list-state");
    panel.replaceChildren();
    const symbols = { loading: "◌", empty: "○", unavailable: "!" };
    const symbol = element("span", "state-symbol", symbols[kind] || "◇");
    symbol.setAttribute("aria-hidden", "true");
    const body = element("div");
    body.append(element("strong", "", heading), element("p", "", copy));
    panel.append(symbol, body);
    panel.hidden = false;
  }

  function portfolioConceptsForLanguage(model) {
    if (!model || !state.portfolioLanguage) return [];
    return model.concepts.filter((concept) => concept.languages.includes(state.portfolioLanguage));
  }

  function syncPortfolioSelection(model) {
    const availableLanguages = new Set(model.languages.map((item) => item.code));
    if (!availableLanguages.has(state.portfolioLanguage)) {
      const firstObserved = model.languages.find((item) => item.observedConceptCount > 0);
      state.portfolioLanguage = firstObserved ? firstObserved.code : model.languages[0] && model.languages[0].code || null;
    }
    const scoped = portfolioConceptsForLanguage(model);
    if (!scoped.some((concept) => concept.code === state.portfolioCardCode)) {
      const firstObserved = scoped.find((concept) => concept.observationCount > 0);
      state.portfolioCardCode = firstObserved ? firstObserved.code : scoped[0] && scoped[0].code || null;
    }
  }

  function renderPortfolioLanguageOptions(model) {
    const select = byId("portfolio-language-filter");
    select.replaceChildren();
    if (!model.languages.length) {
      const option = element("option", "", "No Card language scopes returned");
      option.value = "";
      select.append(option);
      select.disabled = true;
      return;
    }
    model.languages.forEach((language) => {
      const option = element("option", "", language.label + " · " + language.observedConceptCount + "/" + language.conceptCount + " with observations");
      option.value = language.code;
      option.selected = language.code === state.portfolioLanguage;
      select.append(option);
    });
    select.disabled = false;
  }

  function renderPortfolioTelemetry(model) {
    setText("portfolio-language-count", model.available ? model.languages.length : "Unavailable");
    setText("portfolio-concept-count", model.available ? model.concepts.length : "Unavailable");
    const observations = model.concepts.reduce((total, concept) => total + concept.observationCount, 0);
    setText("portfolio-observation-count", model.available ? observations : "Unavailable");
    setText("portfolio-review-due-count", state.reviewsFailed ? "Unavailable" : model.reviews.length);
    const truth = byId("progress-truth");
    truth.replaceChildren();
    const symbol = element("span", "", model.available ? "◆" : "!");
    symbol.setAttribute("aria-hidden", "true");
    truth.append(
      symbol,
      document.createTextNode(model.available
        ? " Private learner projection · observations and uncertainty are shown without a mastery claim. Multilingual Cards remain shared Card evidence, not isolated language scores."
        : " Progress is unavailable. No concept ability, evidence strength, retention, or credit is inferred.")
    );
    truth.dataset.state = model.available ? "ready" : "unavailable";
  }

  function setPortfolioBadge(node, symbolValue, label, stateValue) {
    node.replaceChildren();
    const symbol = element("span", "", symbolValue);
    symbol.setAttribute("aria-hidden", "true");
    node.append(symbol, document.createTextNode(" " + label));
    node.dataset.state = stateValue;
  }

  function renderPortfolioConceptList(model) {
    const root = byId("portfolio-concept-list");
    const panel = byId("portfolio-list-state");
    const concepts = portfolioConceptsForLanguage(model);
    root.replaceChildren();
    setText("portfolio-filter-count", concepts.length + " Card" + (concepts.length === 1 ? "" : "s"));
    if (!model.available) {
      setPortfolioCollectionState("unavailable", "Portfolio unavailable", "Retry the protected progress projection. Card metadata alone is not presented as learner progress.");
      return;
    }
    if (!concepts.length) {
      setPortfolioCollectionState("empty", "No Cards in this scope", "The protected Card library returned no concept in the selected language scope.");
      return;
    }
    panel.hidden = true;
    concepts.forEach((concept) => {
      const item = element("article", "portfolio-concept-item");
      item.setAttribute("role", "listitem");
      const button = element("button", "portfolio-concept-card hapa-card");
      button.type = "button";
      button.dataset.portfolioCard = concept.code;
      button.dataset.cardType = "skill";
      button.dataset.granularity = "mini";
      button.dataset.state = concept.code === state.portfolioCardCode ? "selected" : "idle";
      button.setAttribute("aria-pressed", button.dataset.state === "selected" ? "true" : "false");
      button.setAttribute("aria-controls", "portfolio-dossier");
      button.append(element("span", "portfolio-concept-code", concept.code), element("strong", "", concept.title));
      const meta = element("span", "portfolio-concept-meta");
      meta.append(
        element("span", "", concept.observedDimensionCount + " observed dimension" + (concept.observedDimensionCount === 1 ? "" : "s")),
        element("span", "", concept.observationCount + " linked observation" + (concept.observationCount === 1 ? "" : "s"))
      );
      button.append(meta);
      const footer = element("span", "portfolio-concept-footer");
      const retention = concept.dimensions.retention;
      footer.append(
        element("span", "", retention.observed ? "◆ Retention observed" : "○ Retention unobserved"),
        element("span", "", model.reviews.some((review) => review.candidateCode === concept.code) ? "◷ Review scheduled" : "No review returned")
      );
      button.append(footer);
      item.append(button);
      root.append(item);
    });
  }

  function dimensionMeter(spec, summary) {
    const row = element("div", "portfolio-summary-meter");
    row.dataset.state = summary.observed ? "observed" : "unobserved";
    row.append(element("span", "portfolio-summary-label", spec.label), element("strong", "", portfolioApi().percent(summary.value)));
    const track = element("span", "portfolio-meter-track");
    const fill = element("i");
    fill.style.width = summary.observed ? Math.round(summary.value * 100) + "%" : "0%";
    track.append(fill);
    const meta = element("small", "", summary.observed
      ? summary.observationCount + " obs · strength " + Math.round(summary.meanEvidenceStrength * 100) + "% · uncertainty " + Math.round(summary.meanUncertainty * 100) + "%"
      : "No linked observation · uncertainty remains 100%");
    row.append(track, meta);
    return row;
  }

  function renderPortfolioLanguageSummary(model) {
    const api = portfolioApi();
    const concepts = portfolioConceptsForLanguage(model);
    const language = model.languages.find((item) => item.code === state.portfolioLanguage);
    const dimensions = api.aggregate(concepts);
    const observationCount = Object.values(dimensions).reduce((total, row) => total + row.observationCount, 0);
    setText("portfolio-language-summary-title", language ? language.label : "No language selected");
    setText("portfolio-language-observed-count", observationCount + " observation" + (observationCount === 1 ? "" : "s"));
    const root = byId("portfolio-language-meters");
    root.replaceChildren();
    api.DIMENSIONS.forEach((spec) => root.append(dimensionMeter(spec, dimensions[spec.key])));
  }

  function portfolioDimensionCard(spec, summary) {
    const api = portfolioApi();
    const card = element("article", "portfolio-dimension-card");
    card.dataset.state = summary.observed ? "observed" : "unobserved";
    const head = element("header");
    head.append(element("h5", "", spec.label), element("strong", "", api.percent(summary.value)));
    card.append(head, element("p", "portfolio-dimension-copy", spec.copy));
    const facts = element("dl", "portfolio-dimension-facts");
    const values = summary.observed ? [
      ["Evidence strength", Math.round(summary.meanEvidenceStrength * 100) + "% mean"],
      ["Uncertainty", Math.round(summary.meanUncertainty * 100) + "% mean · " + Math.round(summary.uncertaintyRange[0] * 100) + "–" + Math.round(summary.uncertaintyRange[1] * 100) + "% range"],
      ["Observations", summary.observationCount],
      ["Latest source", summary.latest ? humanize(summary.latest.evidenceSource) + (summary.latest.sourceStage ? " · " + humanize(summary.latest.sourceStage) : "") : "Not returned"]
    ] : [
      ["Evidence strength", "0% · unobserved"],
      ["Uncertainty", "100% · no inference"],
      ["Observations", 0],
      ["Latest source", "Unobserved"]
    ];
    values.forEach(([label, value]) => {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value));
      facts.append(row);
    });
    card.append(facts, element("p", "portfolio-evidence-truth", api.evidenceTruth(summary)));
    return card;
  }

  function renderPortfolioRetention(model, concept) {
    const api = portfolioApi();
    const panel = byId("portfolio-retention-panel");
    const retention = concept && concept.dimensions.retention;
    const review = concept && model.reviews.find((item) => item.candidateCode === concept.code);
    if (retention && retention.observed && retention.latest) {
      setText("portfolio-retention-title", "Latest coded retention observation · " + humanize(retention.latest.sourceStage || "stage unavailable"));
      setText("portfolio-retention-copy", api.evidenceTruth(retention) + ". Latest strength " + Math.round(retention.latest.evidenceStrength * 100) + "% and uncertainty " + Math.round(retention.latest.uncertainty * 100) + "%. This row remains an observation, not a mastery claim.");
      setText("portfolio-retention-value", api.percent(retention.latest.value));
      panel.dataset.state = "observed";
      return;
    }
    if (review) {
      const reason = api.reviewReason(review, Date.now());
      setText("portfolio-retention-title", "Retention not observed yet · " + reason.timing);
      setText("portfolio-retention-copy", reason.reason);
      setText("portfolio-retention-value", "Pending");
      panel.dataset.state = reason.state;
      return;
    }
    setText("portfolio-retention-title", "No delayed retention observation yet");
    setText("portfolio-retention-copy", "The protected progress and review projections returned neither a retention row nor a review schedule for this Card. No due date or retained ability is inferred.");
    setText("portfolio-retention-value", "—");
    panel.dataset.state = "unobserved";
  }

  function renderPortfolioDossier(model) {
    const api = portfolioApi();
    const concept = model.concepts.find((item) => item.code === state.portfolioCardCode);
    const matrix = byId("portfolio-evidence-matrix");
    matrix.replaceChildren();
    if (!concept) {
      setText("portfolio-dossier-code", "No Card selected");
      setText("portfolio-dossier-title", "Choose a concept to inspect its evidence");
      setText("portfolio-dossier-languages", "Language scope will appear here.");
      setText("portfolio-selection-status", "The detail dossier updates when you choose a Card.");
      setPortfolioBadge(byId("portfolio-dossier-status"), "○", "Unobserved", "unobserved");
      setText("portfolio-dimension-count", "0 observed");
      renderPortfolioRetention(model, null);
      return;
    }
    setText("portfolio-dossier-code", concept.code + " · concept evidence dossier");
    setText("portfolio-dossier-title", concept.title);
    setText("portfolio-dossier-languages", concept.languages.map(api.languageLabel).join(" · "));
    setText("portfolio-selection-status", concept.title + " selected. " + concept.observedDimensionCount + " of " + api.DIMENSIONS.length + " supported dimensions have linked observations; no mastery is claimed.");
    setPortfolioBadge(
      byId("portfolio-dossier-status"),
      concept.observedDimensionCount ? "◐" : "○",
      concept.observedDimensionCount ? concept.observedDimensionCount + " observed" : "Unobserved",
      concept.observedDimensionCount ? "partial" : "unobserved"
    );
    setText("portfolio-dimension-count", concept.observedDimensionCount + " observed");
    api.DIMENSIONS.forEach((spec) => matrix.append(portfolioDimensionCard(spec, concept.dimensions[spec.key])));
    renderPortfolioRetention(model, concept);
  }

  function renderPortfolioLedger(model) {
    if (!model.available) {
      ["portfolio-credit-total", "portfolio-credit-accepted", "portfolio-credit-ignored", "portfolio-credit-reversals", "portfolio-trajectory-coverage"].forEach((id) => setText(id, "Unavailable"));
      setText("portfolio-credit-truth", "The protected progress projection is unavailable. No learning credit, reversal, or trajectory coverage is inferred.");
      return;
    }
    setText("portfolio-credit-total", Math.round(model.credit.total * 100) / 100 + " evidence units");
    setText("portfolio-credit-accepted", model.credit.acceptedReceipts);
    setText("portfolio-credit-ignored", model.credit.ignoredReceipts);
    setText("portfolio-credit-reversals", model.credit.reversals);
    setText("portfolio-trajectory-coverage", Math.round(model.trajectory.coverage * 100) + "% · " + model.trajectory.observedStages.length + "/9 stages");
    setText("portfolio-credit-truth", "Evidence-derived and reversible · schema-validated local attestations only · no independent verification or pedagogical proof. Self-report and incomplete work remain visible without silently earning credit.");
  }

  function renderReviewItems(model) {
    const api = portfolioApi();
    const root = byId("review-queue-list");
    const panel = byId("review-queue-state");
    root.replaceChildren();
    setText("review-count", state.reviewsFailed ? "Unavailable" : model.reviews.length + " scheduled");
    if (state.reviewsFailed || !model.reviews.length) {
      panel.hidden = false;
      panel.replaceChildren();
      const symbol = element("span", "state-symbol", state.reviewsFailed ? "!" : "○");
      symbol.setAttribute("aria-hidden", "true");
      const copy = element("div");
      copy.append(
        element("strong", "", state.reviewsFailed ? "Review queue unavailable" : "Review queue clear"),
        element("p", "", state.reviewsFailed ? "Retry the authenticated private schedule; no due date is inferred." : "No authenticated delayed-review schedule was returned. Nothing is presented as overdue.")
      );
      panel.append(symbol, copy);
      return;
    }
    panel.hidden = true;
    model.reviews.forEach((review) => {
      const concept = model.concepts.find((item) => item.code === review.candidateCode);
      const explanation = api.reviewReason(review, Date.now());
      const item = element("article", "review-queue-item");
      item.setAttribute("role", "listitem");
      item.dataset.state = explanation.state;
      const head = element("header");
      const copy = element("div");
      copy.append(element("span", "portfolio-concept-code", review.candidateCode), element("strong", "", concept ? concept.title : review.candidateCode + " concept Card"));
      const timing = element("span", "count-chip", explanation.timing);
      timing.dataset.state = explanation.state;
      head.append(copy, timing);
      const due = element("time", "review-due-time", review.dueAt ? formatReviewDate(review.dueAt) : "Schedule unavailable");
      if (review.dueAt) due.dateTime = review.dueAt;
      const reason = element("p", "review-reason", explanation.reason);
      const chips = element("div", "review-dimension-chips");
      review.dimensions.forEach((dimension) => chips.append(element("span", "", humanize(dimension))));
      const inspect = element("button", "hapa-button quiet", "Inspect evidence");
      inspect.type = "button";
      inspect.dataset.reviewCard = review.candidateCode;
      inspect.disabled = !concept;
      item.append(head, due, reason, chips, inspect);
      root.append(item);
    });
  }

  function renderPortfolio() {
    const api = portfolioApi();
    if (!api) {
      setPortfolioCollectionState("unavailable", "Portfolio module unavailable", "The static evidence renderer did not load. No progress is inferred.");
      return;
    }
    const model = api.build(state.progress, state.cards, { reviews: state.reviews });
    state.portfolioModel = model;
    syncPortfolioSelection(model);
    renderPortfolioTelemetry(model);
    renderPortfolioLanguageOptions(model);
    renderPortfolioConceptList(model);
    renderPortfolioLanguageSummary(model);
    renderPortfolioDossier(model);
    renderPortfolioLedger(model);
    renderReviewItems(model);
  }

  function selectPortfolioConcept(code, reveal) {
    const model = state.portfolioModel;
    if (!model) return;
    const concept = model.concepts.find((item) => item.code === code);
    if (!concept) return;
    if (!concept.languages.includes(state.portfolioLanguage)) state.portfolioLanguage = concept.languages[0] || null;
    state.portfolioCardCode = concept.code;
    renderPortfolioLanguageOptions(model);
    renderPortfolioConceptList(model);
    renderPortfolioLanguageSummary(model);
    renderPortfolioDossier(model);
    const dossier = byId("portfolio-dossier");
    dossier.scrollTop = 0;
    if (reveal && window.matchMedia("(max-width: 1100px)").matches) {
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      dossier.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
      dossier.focus({ preventScroll: true });
    }
  }

  function renderLearningProgress(payload) {
    state.progress = payload && payload.progress ? payload : null;
    renderPortfolio();
  }

  function renderReviewQueue(payload, failed) {
    state.reviews = payload && Array.isArray(payload.reviews) ? payload.reviews : [];
    state.reviewsFailed = Boolean(failed);
    renderPortfolio();
  }

  async function refreshLearningStatus(silent) {
    const button = byId("review-refresh-button");
    if (!silent) {
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      button.textContent = "Refreshing private schedule…";
    }
    try {
      const results = await Promise.allSettled([requestJson(ROUTES.progress), requestJson(ROUTES.reviews)]);
      if (results[0].status === "fulfilled") renderLearningProgress(results[0].value);
      else renderLearningProgress(null);
      if (results[1].status === "fulfilled") renderReviewQueue(results[1].value, false);
      else renderReviewQueue(null, true);
      if (!silent && results.some((result) => result.status === "rejected")) toast("Some private learning readouts are unavailable; no progress was inferred.", false);
      else if (!silent) toast("Private portfolio and review schedule refreshed.", true);
    } finally {
      if (!silent) {
        button.disabled = false;
        button.removeAttribute("aria-busy");
        button.textContent = "Refresh private schedule";
      }
    }
  }

  function renderSourceRegistry() {
    const root = byId("source-registry-list");
    const panel = byId("source-registry-state");
    root.replaceChildren();
    setText("source-count", sourceRegistryResolved() ? state.sources.length + " loaded" : "Unavailable");
    if (!state.sources.length) {
      panel.hidden = false;
      panel.replaceChildren();
      const resolved = sourceRegistryResolved();
      const symbol = element("span", "state-symbol", resolved ? "○" : "◇");
      symbol.setAttribute("aria-hidden", "true");
      const copy = element("div");
      copy.append(
        element("strong", "", resolved ? "No source records returned" : "Source registry unavailable"),
        element("p", "", resolved ? "The protected registry returned no source anchors; the interface does not invent evidence." : "Source-anchor absence is not inferred while the protected registry cannot be read.")
      );
      panel.append(symbol, copy);
      return;
    }
    panel.hidden = true;
    [...state.sources].sort((left, right) => String(left.title || "").localeCompare(String(right.title || ""))).forEach((source) => root.append(sourceRecord(source)));
    root.setAttribute("aria-label", state.sources.length + " source records · registry status " + humanize(state.sourceStatus));
  }

  function capabilityPaths(payload) {
    state.capabilityPaths.clear();
    const capabilities = payload && payload.capabilities;
    state.voiceCapability = capabilities && capabilities.voice_pronunciation || null;
    state.conflictPushAvailable = Boolean(capabilities && capabilities.lineage_workbench && capabilities.lineage_workbench.push_available === true);
    if (capabilities && typeof capabilities === "object") Object.values(capabilities).forEach((item) => {
      if (item && item.status === "available" && item.method === "POST" && typeof item.path === "string") state.capabilityPaths.add(item.path);
    });
    const routes = payload && Array.isArray(payload.routes) ? payload.routes : [];
    state.routeInventory = routes.slice();
    routes.forEach((item) => {
      if (item && item.status === "available" && item.method === "POST" && typeof item.path === "string") state.capabilityPaths.add(item.path);
    });
    all("[data-endpoint]").forEach((control) => { control.disabled = !state.authorized || !state.csrf || !state.capabilityPaths.has(control.dataset.endpoint); });
    updateContributionAvailability();
    updateGovernanceAvailability();
    updateConflictAvailability();
    updateRecoveryActions();
    byId("data-foundation-refresh").disabled = !state.authorized;
    byId("current-refresh-refresh").disabled = !state.authorized;
    updateCurrentRefreshJobControls();
    byId("wiktionary-acquisition-refresh").disabled = !state.authorized;
    updateWiktionaryAcquisitionJobControls();
    byId("opportunity-refresh").disabled = !state.authorized;
    updateOpportunityActions();
    const conflictPushOption = byId("conflict-publish-mode").querySelector('option[value="push"]');
    conflictPushOption.disabled = !state.conflictPushAvailable;
    conflictPushOption.textContent = state.conflictPushAvailable ? "Push and verify · acknowledge only from receipt" : "Push unavailable · resident has no Hypercore acknowledgement path";
    const resumable = advertisedRoute("GET", ROUTES.lessons + "{lesson}");
    byId("lesson-resume-form").hidden = !resumable;
    let recoveryNote = "Active-lesson recovery is unavailable because the local service did not advertise a protected read route.";
    if (resumable && lessonMutationBundleReady()) recoveryNote = "Active recovery is available by private lesson ID. The browser does not persist that ID, page-only entries, or session audio.";
    else if (resumable && !state.csrf) recoveryNote = "Private checkpoints can be recovered read-only. Reconnect through the automatic local session handshake before continuing; the browser does not persist the lesson ID, page-only entries, or session audio.";
    else if (resumable) recoveryNote = "Private checkpoints can be inspected read-only, but lesson launch and continuation are paused because the complete protected mutation bundle is unavailable.";
    setText("lesson-resume-note", recoveryNote);
    byId("review-refresh-button").disabled = !state.authorized;
    byId("recommendation-refresh").disabled = !state.authorized || !state.csrf || !state.capabilityPaths.has(ROUTES.recommendationPreview);
    byId("recommendation-reset").disabled = !state.recommendationPolicy || !state.recommendationProjection;
    updateLessonStartControls();
  }

  function updateProfileControls(profile) {
    const consents = profile && profile.consents ? profile.consents : {};
    const voice = consents.voice_capture || {};
    const sync = consents.peer_sync || {};
    setText("voice-consent-status", voice.allowed ? "Standing grant recorded · independently revocable" : (voice.status === "revoked" ? "Standing grant revoked · Voice Lab remains per-attempt" : "No standing grant · Voice Lab is per-attempt only"));
    setText("sync-consent-status", sync.allowed ? "Granted · independently revocable" : (sync.status === "revoked" ? "Revoked · capability unavailable" : "Not granted · capability unavailable"));
    byId("revoke-voice").disabled = !voice.allowed || !state.csrf || !state.capabilityPaths.has(ROUTES.consent);
    byId("revoke-sync").disabled = !sync.allowed || !state.csrf || !state.capabilityPaths.has(ROUTES.consent);
    if (profile && Array.isArray(profile.known_languages)) {
      setText("dossier-title", profile.known_languages.join(" · "));
      setText("lesson-context-learner-languages", profile.known_languages.join(" · "));
    }
  }

  function updateStatus(payload) {
    const degraded = payload.status && payload.status !== "ready";
    runtime(degraded ? "loading" : "ready", degraded ? "Local service degraded" : "Local service ready");
    setText("source-count", payload.content && payload.content.sources != null ? payload.content.sources + " loaded" : "— loaded");
    setText("private-ledger-state", payload.custody && payload.custody.private_learner_history || "Unavailable");
    setText("outbox-state", payload.custody && payload.custody.public_history || "Unavailable");
    const replica = payload.replication && payload.replication.status || "unavailable";
    setText("hypercore-state", replica);
    byId("sync-summary").textContent = replica === "unavailable" ? "◇ Replication unavailable" : "◐ " + replica;
  }

  function recoveryApi() {
    return window.HapaRecovery && typeof window.HapaRecovery.status === "function" ? window.HapaRecovery : null;
  }

  function recoveryCanRead(path) {
    const api = recoveryApi();
    return Boolean(api && state.authorized && api.routeAvailable(state.routeInventory, "GET", path || ROUTES.recovery));
  }

  function recoveryMutationReady(endpoint) {
    return Boolean(
      recoveryCanRead()
      && state.csrf
      && state.capabilityPaths.has(endpoint)
      && !state.recoveryBusy
      && !state.recoveryStale
    );
  }

  function recoveryEndpoint(operation) {
    return {
      verify: ROUTES.recoveryVerify,
      materialize: ROUTES.recoveryMaterialize,
      retry: ROUTES.recoveryRetry,
      rebase: ROUTES.recoveryRebase,
      discard: ROUTES.recoveryDiscard
    }[operation];
  }

  function setRecoveryEmpty(kind, heading, copy, hidden) {
    const panel = byId("recovery-empty");
    panel.hidden = Boolean(hidden);
    if (hidden) return;
    panel.dataset.state = kind;
    panel.replaceChildren();
    const symbols = { loading: "◌", empty: "○", error: "!", unauthorized: "×" };
    const symbol = element("span", "state-symbol", symbols[kind] || "◌");
    symbol.setAttribute("aria-hidden", "true");
    const message = element("div");
    message.append(element("strong", "", heading), element("p", "", copy));
    panel.append(symbol, message);
  }

  function renderRecoveryFacts(model) {
    const context = model && model.context || {
      network: "unknown", resident: "unknown", peer: "unknown",
      publicationIntent: "unknown", peerAcknowledgement: "unknown"
    };
    setText("recovery-network-state", context.network);
    setText("recovery-resident-state", context.resident);
    setText("recovery-peer-state", context.peer);
    setText("recovery-publication-intent-state", context.publicationIntent);
    setText("recovery-acknowledgement-state", context.peerAcknowledgement);
  }

  function renderRecoveryList() {
    const model = state.recoveryStatus;
    const root = byId("recovery-list");
    root.replaceChildren();
    renderRecoveryFacts(model);
    if (!model) {
      byId("recovery-summary").textContent = "! Unavailable";
      setRecoveryEmpty("error", "Recovery projection unavailable", "No retained bytes, verification, publication, or acknowledgement state is inferred.", false);
      return;
    }
    const total = model.records.length;
    const activeCounts = window.HapaRecovery.STATES.filter((name) => model.counts[name]).map((name) => model.counts[name] + " " + name);
    byId("recovery-summary").textContent = total ? "◐ " + total + " retained" : "○ Empty";
    byId("sync-summary").textContent = total ? "◐ " + activeCounts.join(" · ") : "○ No retained snapshots";
    if (!total) {
      setRecoveryEmpty("empty", "No retained peer snapshots", "The local peer cache returned all eight state counts as zero. Empty does not imply synced, acknowledged, or unavailable peers.", false);
      return;
    }
    setRecoveryEmpty("ready", "", "", true);
    model.records.forEach((record, index) => {
      const button = element("button", "recovery-list-item");
      button.type = "button";
      button.id = "recovery-option-" + index;
      button.dataset.recoveryDigest = record.snapshotDigest;
      const selected = record.snapshotDigest === state.recoverySelectedDigest && record.replicaVersion === state.recoverySelectedVersion;
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", selected ? "true" : "false");
      button.setAttribute("aria-controls", "recovery-detail");
      button.tabIndex = selected ? 0 : -1;
      button.append(
        element("strong", "", record.state + " · replica v" + record.replicaVersion + " / current v" + record.replicaCurrentVersion),
        element("span", "", record.replicaId),
        element("code", "", record.snapshotDigest)
      );
      root.append(button);
    });
  }

  function appendRecoveryTruth(root, label, value) {
    const row = element("div");
    row.append(element("dt", "", label), element("dd", "", value));
    root.append(row);
  }

  function renderRecoveryDetail(record) {
    byId("recovery-detail").scrollTop = 0;
    const truth = byId("recovery-truth");
    const conditions = byId("recovery-conditions");
    const labels = byId("recovery-labels");
    truth.replaceChildren();
    conditions.replaceChildren();
    labels.replaceChildren();
    state.recoveryDetail = record || null;
    if (!record) {
      setText("recovery-detail-title", "Choose a retained snapshot");
      setText("recovery-detail-copy", "No bytes, verification, materialization, publication, or acknowledgement are inferred without an exact detail response.");
      conditions.append(element("li", "", "No snapshot selected."));
      labels.append(element("li", "", "No exact digest labels returned."));
      updateRecoveryActions();
      return;
    }
    setText("recovery-detail-title", record.state + " · " + record.replicaId);
    setText("recovery-detail-copy", "Snapshot " + record.snapshotDigest + " · snapshot version " + record.replicaVersion + " · current replica CAS version " + record.replicaCurrentVersion + ".");
    [
      ["Committed bytes", record.truth.localCommittedBytes],
      ["Byte integrity", record.truth.byteIntegrity],
      ["Custody verification", record.truth.custodyVerification],
      ["Local verification", record.truth.localVerification],
      ["Materialized", record.truth.materializedReconstruction],
      ["Publication intent", record.truth.publicationIntent],
      ["Peer acknowledgement", record.truth.peerAcknowledgement]
    ].forEach(([label, value]) => appendRecoveryTruth(truth, label, value));
    (record.conditions.length ? record.conditions : ["ready"]).forEach((value) => conditions.append(element("li", "", humanize(value))));
    const exact = record.labels.gaps.concat(record.labels.missingMedia, record.labels.heads);
    (exact.length ? exact : [{ label: "No gap, missing-media, or competing-head labels returned." }]).forEach((value) => labels.append(element("li", "", value.label)));
    const select = byId("recovery-rebase-target");
    const preserved = select.value;
    select.replaceChildren(new Option("No target returned", ""));
    record.actions.rebase.targets.forEach((target) => select.append(new Option(target.label + " · v" + target.replicaVersion, target.snapshotDigest)));
    select.value = record.actions.rebase.targets.some((target) => target.snapshotDigest === preserved) ? preserved : "";
    updateRecoveryActions();
  }

  function recoveryCommand(operation) {
    const record = state.recoveryDetail;
    const prior = record && state.recoveryPriorOperations.get(record.replicaId);
    return recoveryApi() && recoveryApi().command(record, operation, {
      stale: Boolean(state.recoveryStale),
      targetSnapshotDigest: byId("recovery-rebase-target").value,
      priorOperationId: prior
    });
  }

  function updateRecoveryActions() {
    const operations = ["verify", "materialize", "retry", "rebase", "discard"];
    operations.forEach((operation) => {
      const control = byId("recovery-" + operation);
      const command = recoveryCommand(operation);
      const confirmed = operation !== "discard" || byId("recovery-discard-review").checked;
      control.disabled = !command || !confirmed || !recoveryMutationReady(recoveryEndpoint(operation));
    });
    const hasDetail = Boolean(state.recoveryDetail);
    byId("recovery-rebase-target").disabled = !hasDetail || state.recoveryBusy || Boolean(state.recoveryStale) || !state.recoveryDetail.actions.rebase.eligible;
    byId("recovery-discard-review").disabled = !hasDetail || state.recoveryBusy || Boolean(state.recoveryStale) || !state.recoveryDetail.actions.discard.eligible;
    byId("recovery-refresh").disabled = !recoveryCanRead() || state.recoveryBusy;
  }

  async function selectRecoverySnapshot(digest, focus) {
    const summary = state.recoveryStatus && state.recoveryStatus.records.find((item) => item.snapshotDigest === digest);
    if (!summary) return false;
    state.recoverySelectedDigest = summary.snapshotDigest;
    state.recoverySelectedVersion = summary.replicaVersion;
    renderRecoveryList();
    renderRecoveryDetail(null);
    const detail = byId("recovery-detail");
    detail.setAttribute("aria-busy", "true");
    setText("recovery-detail-title", "Loading exact retained snapshot");
    setText("recovery-detail-copy", "Reading the selected content-addressed record. No custody, materialization, publication, or acknowledgement state is inferred while this read is pending.");
    const revealDetail = () => {
      if (!focus) return;
      const stacked = window.matchMedia("(max-width: 1120px)").matches;
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (stacked) detail.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
      detail.focus({ preventScroll: !stacked });
    };
    const serial = ++state.recoveryDetailSerial;
    try {
      const path = ROUTES.recoverySnapshots + "/" + encodeURIComponent(digest);
      if (!recoveryCanRead(path)) throw Object.assign(new Error("recovery_detail_unavailable"), { code: "capability_unavailable" });
      const payload = await requestJson(path);
      const record = recoveryApi().record(payload && payload.record);
      if (serial !== state.recoveryDetailSerial || state.recoverySelectedDigest !== digest) return false;
      if (!record || record.snapshotDigest !== digest || record.replicaVersion !== summary.replicaVersion) throw new Error("invalid_recovery_detail");
      renderRecoveryDetail(record);
      detail.setAttribute("aria-busy", "false");
      revealDetail();
      return true;
    } catch (error) {
      if (serial === state.recoveryDetailSerial && state.recoverySelectedDigest === digest) {
        detail.setAttribute("aria-busy", "false");
        renderRecoveryDetail(null);
        setText("recovery-detail-title", error.status === 404 ? "Retained snapshot not found" : "Snapshot detail unavailable");
        setText("recovery-detail-copy", "The exact detail read failed. No recovery action, custody, publication, or acknowledgement state is inferred.");
        revealDetail();
      }
      return false;
    }
  }

  async function refreshRecovery(silent, acknowledgeStale) {
    const serial = ++state.recoveryRequestSerial;
    const preservedDigest = state.recoverySelectedDigest;
    const preservedVersion = state.recoverySelectedVersion;
    if (!recoveryCanRead()) {
      state.recoveryStatus = null;
      renderRecoveryList();
      renderRecoveryDetail(null);
      updateRecoveryActions();
      return false;
    }
    setRecoveryEmpty("loading", "Loading retained snapshots", "Reading only the isolated peer cache; no sync or publication mutation is running.", false);
    try {
      const payload = await requestJson(ROUTES.recovery);
      if (serial !== state.recoveryRequestSerial) return false;
      const model = recoveryApi().status(payload);
      if (!model.offlineClaimsValid || model.navigatorOnlineUsed || !model.projectionDigest) throw new Error("invalid_recovery_projection");
      state.recoveryStatus = model;
      const preserved = model.records.find((item) => item.snapshotDigest === preservedDigest && item.replicaVersion === preservedVersion);
      const selected = preserved || model.records[0] || null;
      state.recoverySelectedDigest = selected && selected.snapshotDigest || null;
      state.recoverySelectedVersion = selected && selected.replicaVersion || null;
      renderRecoveryList();
      const detailReady = selected ? await selectRecoverySnapshot(selected.snapshotDigest, false) : (renderRecoveryDetail(null), true);
      if (serial !== state.recoveryRequestSerial || !detailReady) return false;
      if (acknowledgeStale) {
        state.recoveryStale = null;
        byId("recovery-stale-gate").hidden = true;
        setText("recovery-action-state", "Exact recovery state refreshed. Review the current replica version and targets before acting.");
      }
      updateRecoveryActions();
      if (!silent) toast("Recovery state refreshed from retained local bytes.", true);
      return true;
    } catch (error) {
      if (serial !== state.recoveryRequestSerial) return false;
      state.recoveryStatus = null;
      state.recoverySelectedDigest = null;
      state.recoverySelectedVersion = null;
      renderRecoveryList();
      renderRecoveryDetail(null);
      if (!silent) toast("Recovery state is unavailable; no stored fact was inferred.", false);
      return false;
    }
  }

  function showRecoveryStale(error) {
    state.recoveryStale = { code: error.code || "replica_version_conflict", detail: error.detail || "The local replica changed before this command was recorded." };
    byId("recovery-stale-gate").hidden = false;
    setText("recovery-stale-copy", state.recoveryStale.detail + " All mutations remain disabled until the refreshed exact version and rebase targets are reviewed.");
    byId("recovery-stale-gate").focus({ preventScroll: false });
    updateRecoveryActions();
  }

  async function submitRecoveryOperation(operation) {
    const command = recoveryCommand(operation);
    const endpoint = recoveryEndpoint(operation);
    if (!command || !recoveryMutationReady(endpoint)) {
      updateRecoveryActions();
      return;
    }
    state.recoveryBusy = true;
    updateRecoveryActions();
    setText("recovery-action-state", "Recording " + operation + " inside the local peer cache only…");
    try {
      const stableKey = await recoveryApi().key(operation, command);
      const payload = await mutateJson(endpoint, command, stableKey);
      const dispatch = payload && payload.dispatch;
      const result = dispatch && dispatch.result;
      if (result && typeof result.operation_id === "string") state.recoveryPriorOperations.set(command.replica_id, result.operation_id);
      byId("recovery-discard-review").checked = false;
      await refreshRecovery(true, true);
      setText("recovery-action-state", operation + " recorded. Sync, network, learner, recommendation, publication-intent, and acknowledgement effects remain false.");
      toast("Local peer-cache " + operation + " recorded.", true);
    } catch (error) {
      if (error.code === "replica_version_conflict") {
        showRecoveryStale(error);
        await refreshRecovery(true, false);
      } else {
        setText("recovery-action-state", error.detail || "Recovery command failed without an external effect.");
        toast("Recovery command was not recorded.", false);
      }
    } finally {
      state.recoveryBusy = false;
      updateRecoveryActions();
    }
  }

  function unauthorized() {
    if (voiceRuntime.lessonId) disposeVoiceMedia("unauthorized", true);
    state.authorized = false;
    state.csrf = null;
    state.cards = [];
    state.sources = [];
    state.sourceStatus = "unauthorized";
    state.graphByCard.clear();
    state.graphFailed.clear();
    state.detailByCard.clear();
    state.selectedBundle = null;
    state.lesson = null;
    state.routeInventory = [];
    state.contributions = [];
    state.contributionSelectedId = null;
    state.contributionReceipt = null;
    state.governanceCases = [];
    state.governanceEvidence = [];
    state.governanceSelectedId = null;
    state.governanceLoaded = true;
    state.governanceFailed = true;
    state.governanceTargets.clear();
    state.governanceCuratedView = null;
    state.governanceStale = null;
    state.conflictListing = null;
    state.conflictDetails.clear();
    state.conflictActions = [];
    state.conflictTrust = null;
    state.conflictSelectedArtifactId = null;
    state.conflictLoaded = true;
    state.conflictFailed = true;
    state.conflictStale = null;
    state.conflictPushAvailable = false;
    state.recoveryStatus = null;
    state.recoverySelectedDigest = null;
    state.recoverySelectedVersion = null;
    state.recoveryDetail = null;
    state.recoveryStale = null;
    state.recoveryRequestSerial += 1;
    state.recoveryDetailSerial += 1;
    state.recoveryPriorOperations.clear();
    if (state.recommendationTimer) window.clearTimeout(state.recommendationTimer);
    state.recommendationTimer = null;
    state.recommendationRequestSerial += 1;
    state.recommendationPolicy = null;
    state.recommendationProjection = null;
    state.recommendationWeights = {};
    state.recommendationAsOf = null;
    state.recommendationBusy = false;
    state.missionCode = null;
    state.missionRecommendation = null;
    state.missionPinned = false;
    runtime("unauthorized", "Session required");
    showLibraryState("unauthorized", "Unauthorized", "Reconnect through the automatic first-party loopback session.", true);
    byId("card-grid").replaceChildren();
    byId("card-grid").setAttribute("aria-busy", "false");
    setText("mission-code", "SESSION REQUIRED");
    setText("mission-title", "Connect to reveal today’s mission");
    setText("mission-outcome", "This deterministic shell shows no invented Card, progress, or capability while authority is absent.");
    setText("mission-evidence", "Unauthorized");
    byId("mission-truth").textContent = "× Unauthorized";
    byId("mission-card").dataset.state = "blocked";
    resetInspector("× Unauthorized", "Reconnect to the protected local service before inspecting Card truth, evidence, relations, or dissent.");
    renderSourceRegistry();
    renderLearningProgress(null);
    renderReviewQueue(null, true);
    capabilityPaths({});
    renderRecoveryList();
    renderRecoveryDetail(null);
    setRecoveryEmpty("unauthorized", "Recovery center unauthorized", "Reconnect through the protected local service. No retained bytes or capability fact is inferred.", false);
    byId("recovery-stale-gate").hidden = true;
    showRecommendationFailure("Reconnect to the protected local service before requesting a private preview. No mission is inferred.");
    populateContributionContext(null);
    renderContributionLedger(null, { status: 401 });
    renderGovernanceCases();
    renderGovernanceCuratedView(null);
    updateGovernanceAvailability();
    renderConflictList();
    renderConflictDetail(null);
    renderConflictTrustRegistry();
    updateConflictAvailability();
    renderCardPlane(null, true);
    renderCardPlaneDeliveryEligibility(null, true);
    renderDataFoundation(null);
    dataFoundationState("unauthorized", "Data foundation unauthorized", "Reconnect through the automatic same-origin session. No corpus, snapshot, disk, backup, or job state is inferred.", false);
    renderCurrentRefresh(null, "unauthorized", "Unauthorized");
    if (state.currentRefreshJobPoll) window.clearTimeout(state.currentRefreshJobPoll);
    state.currentRefreshJobPoll = null;
    state.currentRefreshJobsLoaded = false;
    renderCurrentRefreshJob(null, "unauthorized", "Reconnect through the automatic same-origin session. No durable job state is inferred.");
    renderWiktionaryAcquisition(null, "unauthorized", "Unauthorized");
    if (state.wiktionaryAcquisitionJobPoll) window.clearTimeout(state.wiktionaryAcquisitionJobPoll);
    state.wiktionaryAcquisitionJobPoll = null;
    state.wiktionaryAcquisitionJobsLoaded = false;
    renderWiktionaryAcquisitionJob(null, "unauthorized", "Reconnect through the automatic same-origin session. No durable acquisition job state is inferred.");
    resetOpportunityWorkbench("unauthorized", "Reconnect through the automatic same-origin session. No opportunity detail is inferred.");
    opportunityCollectionState("unauthorized", "Opportunity Lab unauthorized", "Reconnect through the automatic same-origin session. No candidate or resource-gap state is inferred.", false);
    showSessionConnection(
      "× No active browser session. Retry the automatic same-origin connection; there is no code to paste.",
      true,
      false
    );
  }

  async function load(recoverAuth = true) {
    runtime("loading", "Checking local session");
    showLibraryState("loading", "Loading library", "Requesting Cards from the authenticated local service.", false);
    byId("card-grid").setAttribute("aria-busy", "true");
    try {
      const results = await Promise.all([
        requestJson(ROUTES.status),
        requestJson(ROUTES.cards),
        requestJson(ROUTES.capabilities).catch(() => ({})),
        requestJson(ROUTES.profile),
        requestJson(ROUTES.sources).catch(() => ({ status: "unavailable", sources: [] })),
        requestJson(ROUTES.progress).catch(() => null),
        requestJson(ROUTES.reviews).catch(() => null),
        requestJson(ROUTES.contributions).then((payload) => ({ payload })).catch((error) => ({ error })),
        requestJson(ROUTES.governanceCases).then((payload) => ({ payload })).catch((error) => ({ error })),
        requestJson(ROUTES.recommendationPolicy).catch(() => null)
      ]);
      state.authorized = true;
      hideSessionConnection();
      state.dataFoundationLoaded = false;
      state.dataFoundationFailed = false;
      state.currentRefreshLoaded = false;
      state.currentRefreshFailed = false;
      state.opportunityLoaded = false;
      state.opportunityFailed = false;
      updateStatus(results[0]);
      state.cards = normalizeCards(results[1]);
      state.sources = normalizeSources(results[4]);
      state.sourceStatus = results[4] && results[4].status || "unavailable";
      state.graphByCard.clear();
      state.graphFailed.clear();
      state.detailByCard.clear();
      state.selectedBundle = null;
      state.selectedIndex = -1;
      if (state.recommendationTimer) window.clearTimeout(state.recommendationTimer);
      state.recommendationTimer = null;
      state.recommendationRequestSerial += 1;
      state.recommendationProjection = null;
      state.recommendationAsOf = null;
      state.missionCode = null;
      state.missionRecommendation = null;
      state.missionPinned = false;
      capabilityPaths(results[2]);
      await refreshCardPlane(true);
      state.profile = results[3] && results[3].profile ? results[3].profile : null;
      state.recommendationPolicy = normalizeRecommendationPolicy(results[9]);
      if (state.recommendationPolicy) RECOMMENDATION_FACTORS.forEach((factor) => {
        if (!Object.prototype.hasOwnProperty.call(state.recommendationWeights, factor.key)) state.recommendationWeights[factor.key] = state.recommendationPolicy.defaultWeight;
      });
      renderLearningProgress(results[5]);
      renderReviewQueue(results[6], !results[6]);
      renderContributionLedger(results[7].payload || null, results[7].error || null);
      if (results[8].payload && governanceApi()) {
        const governance = governanceApi().listing(results[8].payload);
        state.governanceCases = governance.cases.slice().sort((left, right) => left.id.localeCompare(right.id));
        state.governanceEvidence = governance.evidence;
        state.governanceEvidenceAuthority = governance.evidenceAuthority;
        state.governanceLoaded = true;
        state.governanceFailed = false;
      } else {
        state.governanceCases = [];
        state.governanceEvidence = [];
        state.governanceLoaded = true;
        state.governanceFailed = true;
      }
      renderGovernanceCases();
      renderGovernanceCuratedView(state.governanceCuratedView);
      updateGovernanceAvailability();
      await refreshConflictWorkbench(true);
      await refreshRecovery(true, false);
      populateCardFilterOptions();
      renderSourceRegistry();
      renderCards();
      await indexLibraryGraphs();
      if (!state.profile || state.profile.onboarding_complete !== true) {
        beginOnboarding();
      } else {
        showApplication(state.profile);
        if (state.cards.length) {
          await refreshRecommendations(true);
          if (state.lesson) renderLessonStage(false);
        } else {
          showLibraryState("empty", "Empty library", "The authorized service returned no Cards.", false);
          resetInspector("○ Empty", "The authorized service returned no Card to inspect.");
          showRecommendationFailure("The authorized service returned no eligible Card catalog. No mission is inferred.");
        }
      }
    } catch (error) {
      if (error.status === 401 && error.stage === "auth" && recoverAuth) {
        try {
          await establishLocalSession("recovery");
          await load(false);
        } catch (_bootstrapError) {
          unauthorized();
        }
      } else if (error.status === 401 || error.status === 403) unauthorized();
      else {
        runtime(navigator.onLine ? "error" : "offline", navigator.onLine ? "Local service unavailable" : "Offline");
        showLibraryState("error", navigator.onLine ? "Service unavailable" : "Offline", "The local Card response could not be loaded. Existing browser content is not presented as current truth.", true);
        showOnboardingState(navigator.onLine ? "error" : "offline", navigator.onLine ? "Profile unavailable" : "Offline", "Onboarding choices remain unsaved. Reconnect to the protected local service and retry.", true);
      }
    }
  }

  async function performAction(endpoint, body, control) {
    if (!state.authorized || !state.csrf || !state.capabilityPaths.has(endpoint)) {
      toast("The local service has not advertised this action.", false);
      return;
    }
    control.setAttribute("aria-busy", "true");
    if (!idempotencyKeys.has(control)) idempotencyKeys.set(control, newIdempotencyKey("ui-action"));
    try {
      await requestJson(endpoint, { method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json", "X-Hapa-CSRF": state.csrf, "Idempotency-Key": idempotencyKeys.get(control) }, body: JSON.stringify(body || {}) });
      toast("Action acknowledged by the local service.", true);
      idempotencyKeys.delete(control);
      await load();
    } catch (_error) { toast("Action failed without changing the visible local truth.", false); }
    finally { control.removeAttribute("aria-busy"); }
  }

  function bindOnboarding() {
    byId("add-language").addEventListener("click", addCustomLanguage);
    byId("custom-language").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        addCustomLanguage();
      }
    });
    all('input[name="known_language"]').forEach((input) => input.addEventListener("change", () => { byId("languages-error").hidden = true; state.onboardingKey = null; }));
    all('input[name="goal"]').forEach((input) => input.addEventListener("change", () => { byId("goals-error").hidden = true; state.onboardingKey = null; }));
    byId("privacy-acknowledged").addEventListener("change", () => { byId("privacy-error").hidden = true; state.onboardingKey = null; });
    all('input[name="voice_preference"], input[name="sync_preference"]').forEach((input) => input.addEventListener("change", () => { state.onboardingKey = null; }));
    byId("onboarding-back").addEventListener("click", () => setOnboardingStep(state.onboardingStep - 1, true));
    byId("onboarding-next").addEventListener("click", () => {
      if (validateOnboardingStep(state.onboardingStep)) setOnboardingStep(state.onboardingStep + 1, true);
    });
    byId("onboarding-form").addEventListener("submit", (event) => {
      event.preventDefault();
      finishOnboarding();
    });
  }

  function bindActions() {
    byId("data-foundation-refresh").addEventListener("click", () => refreshDataFoundation(false));
    byId("current-refresh-refresh").addEventListener("click", () => refreshCurrentRefresh(false));
    byId("current-refresh-job-operation").addEventListener("change", updateCurrentRefreshJobControls);
    byId("current-refresh-job-submit").addEventListener("click", submitCurrentRefreshJob);
    byId("current-refresh-job-cancel").addEventListener("click", () => controlCurrentRefreshJob("cancel"));
    byId("current-refresh-job-resume").addEventListener("click", () => controlCurrentRefreshJob("resume"));
    byId("current-refresh-job-recover").addEventListener("click", () => controlCurrentRefreshJob("recover"));
    byId("wiktionary-acquisition-refresh").addEventListener("click", () => refreshWiktionaryAcquisition(false));
    byId("wiktionary-acquisition-job-operation").addEventListener("change", updateWiktionaryAcquisitionJobControls);
    byId("wiktionary-acquisition-job-submit").addEventListener("click", submitWiktionaryAcquisitionJob);
    byId("wiktionary-acquisition-job-cancel").addEventListener("click", () => controlWiktionaryAcquisitionJob("cancel"));
    byId("wiktionary-acquisition-job-resume").addEventListener("click", () => controlWiktionaryAcquisitionJob("resume"));
    byId("wiktionary-acquisition-job-recover").addEventListener("click", () => controlWiktionaryAcquisitionJob("recover"));
    byId("opportunity-refresh").addEventListener("click", () => refreshOpportunities(false, true));
    ["opportunity-source-filter", "opportunity-target-filter", "opportunity-method-filter", "opportunity-domain-filter", "opportunity-status-filter"].forEach((id) => byId(id).addEventListener("change", renderOpportunityList));
    byId("opportunity-clear-filters").addEventListener("click", () => {
      ["opportunity-source-filter", "opportunity-target-filter", "opportunity-method-filter", "opportunity-domain-filter", "opportunity-status-filter"].forEach((id) => { byId(id).value = "all"; });
      renderOpportunityList();
      byId("opportunity-source-filter").focus();
    });
    byId("opportunity-list").addEventListener("click", (event) => {
      const button = event.target.closest("[data-opportunity-id]");
      if (button) selectOpportunity(button.dataset.opportunityId, true, false, false);
    });
    byId("opportunity-list").addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End", "Enter"].includes(event.key)) return;
      const buttons = all("[data-opportunity-id]", event.currentTarget);
      if (!buttons.length) return;
      const current = event.target.closest("[data-opportunity-id]");
      let index = Math.max(0, buttons.indexOf(current));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = buttons.length - 1;
      else if (event.key !== "Enter") index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      const button = buttons[index];
      button.focus();
      if (event.key === "Enter") selectOpportunity(button.dataset.opportunityId, true, true, false);
      event.preventDefault();
    });
    byId("opportunity-action-form").addEventListener("input", () => { resetOpportunityAttempts(); updateOpportunityActions(); });
    byId("opportunity-action-form").addEventListener("change", () => { resetOpportunityAttempts(); updateOpportunityActions(); });
    byId("opportunity-triage-submit").addEventListener("click", () => submitOpportunityMutation("triage"));
    byId("opportunity-mark-submit").addEventListener("click", () => submitOpportunityMutation("mark"));
    byId("opportunity-draft-submit").addEventListener("click", () => submitOpportunityMutation("draft"));
    all("button[data-endpoint]:not([data-lesson-start])").forEach((button) => button.addEventListener("click", () => performAction(button.dataset.endpoint, { card_id: state.cards[state.selectedIndex] ? cardId(state.cards[state.selectedIndex]) : null }, button)));
    byId("card-plane-refresh").addEventListener("click", () => refreshCardPlane(false));
    byId("card-plane-stage").addEventListener("click", stageCardPlane);
    byId("card-plane-download").addEventListener("click", downloadCardPlane);
    byId("recovery-refresh").addEventListener("click", () => refreshRecovery(false, true));
    byId("recovery-list").addEventListener("click", (event) => {
      const button = event.target.closest("[data-recovery-digest]");
      if (button) selectRecoverySnapshot(button.dataset.recoveryDigest, true);
    });
    byId("recovery-list").addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const buttons = all("[data-recovery-digest]", event.currentTarget);
      if (!buttons.length) return;
      const current = event.target.closest("[data-recovery-digest]");
      let index = Math.max(0, buttons.indexOf(current));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = buttons.length - 1;
      else index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      buttons[index].focus();
      selectRecoverySnapshot(buttons[index].dataset.recoveryDigest, true);
      event.preventDefault();
    });
    ["verify", "materialize", "retry", "rebase", "discard"].forEach((operation) => byId("recovery-" + operation).addEventListener("click", () => submitRecoveryOperation(operation)));
    byId("recovery-rebase-target").addEventListener("change", updateRecoveryActions);
    byId("recovery-discard-review").addEventListener("change", updateRecoveryActions);
    all("[data-lesson-start]").forEach((button) => button.addEventListener("click", button.id === "mission-start-button" ? handleMissionAction : beginLesson));
    byId("recommendation-refresh").addEventListener("click", () => {
      state.missionPinned = false;
      refreshRecommendations(true);
    });
    byId("recommendation-reset").addEventListener("click", () => {
      if (!state.recommendationPolicy) return;
      state.recommendationPolicy.factors.forEach((name) => { state.recommendationWeights[name] = state.recommendationPolicy.defaultWeight; });
      state.missionPinned = false;
      refreshRecommendations(false);
    });
    byId("lesson-back-button").addEventListener("click", previousLessonPhase);
    byId("lesson-next-button").addEventListener("click", advanceLesson);
    byId("lesson-retry-button").addEventListener("click", () => {
      const error = state.lesson && state.lesson.lastError;
      if (error && ["stale_version", "lesson_step_mismatch", "lesson_not_active"].includes(error.code) && advertisedRoute("GET", ROUTES.lessons + "{lesson}")) recoverLessonCheckpoint();
      else advanceLesson();
    });
    byId("lesson-resume-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const control = event.currentTarget.querySelector("button");
      control.disabled = true;
      event.currentTarget.setAttribute("aria-busy", "true");
      try { await resumeLessonById(byId("lesson-resume-id").value, false); }
      catch (error) {
        setText("lesson-launch-copy", lessonErrorMessage(error));
        toast("Private lesson could not be recovered; no state was invented.", false);
      } finally {
        control.disabled = false;
        event.currentTarget.removeAttribute("aria-busy");
      }
    });
    byId("lesson-stage-content").addEventListener("click", (event) => {
      const control = event.target.closest("[data-voice-action]");
      if (!control) return;
      event.preventDefault();
      if (control.dataset.voiceAction === "start") startVoiceRecording();
      else if (control.dataset.voiceAction === "stop") stopVoiceRecording("user_stop");
      else if (control.dataset.voiceAction === "delete") deleteVoiceAudio();
    });
    byId("lesson-stage-content").addEventListener("input", (event) => {
      if (!state.lesson) return;
      const control = event.target;
      if (control.dataset.lessonAnswer) state.lesson.answers[control.dataset.lessonAnswer] = control.value;
      if (control.dataset.lessonRating) {
        state.lesson.answers.ratings[control.dataset.lessonRating] = control.value;
        if (["pronunciation", "pronunciationConfidence"].includes(control.dataset.lessonRating)) {
          state.lesson.answers.pronunciationReceipt = null;
          updateVoiceReceiptPreview();
        }
        updateLessonEvidenceReadouts();
      }
      if (control.dataset.lessonMode === "production") state.lesson.answers.productionMode = control.value;
      if (control.dataset.lessonMode === "pronunciation") {
        state.lesson.answers.pronunciationMode = control.value;
        state.lesson.answers.pronunciationReceipt = null;
        if (!["session_audio", "no_transcript"].includes(control.value)) {
          state.lesson.answers.ratings.pronunciation = null;
          state.lesson.answers.ratings.pronunciationConfidence = null;
          state.lesson.answers.pronunciationStrength = null;
          updateLessonEvidenceReadouts();
        }
        syncVoiceObservationControls();
      }
      if (control.dataset.voiceStrength) {
        state.lesson.answers.pronunciationStrength = Number(control.value);
        state.lesson.answers.pronunciationReceipt = null;
        updateVoiceReceiptPreview();
      }
      if (control.dataset.voiceConsent) {
        voiceRuntime.consent = control.checked;
        voiceRuntime.code = control.checked ? "attempt_consent_granted" : "not_requested";
        syncVoiceUi();
      }
      if (control.dataset.lessonMode === "teach-back") state.lesson.answers.teachBackMode = control.value;
      if (control.dataset.lessonMode === "contribution") state.lesson.answers.contributionChoice = control.value;
      const validation = byId("lesson-validation");
      if (validation) validation.remove();
    });
    byId("portfolio-language-filter").addEventListener("change", (event) => {
      if (!state.portfolioModel) return;
      state.portfolioLanguage = event.target.value || null;
      state.portfolioCardCode = null;
      syncPortfolioSelection(state.portfolioModel);
      renderPortfolioLanguageOptions(state.portfolioModel);
      renderPortfolioConceptList(state.portfolioModel);
      renderPortfolioLanguageSummary(state.portfolioModel);
      renderPortfolioDossier(state.portfolioModel);
    });
    byId("portfolio-concept-list").addEventListener("click", (event) => {
      const button = event.target.closest("[data-portfolio-card]");
      if (button) selectPortfolioConcept(button.dataset.portfolioCard, true);
    });
    byId("portfolio-concept-list").addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const buttons = all("[data-portfolio-card]", event.currentTarget);
      if (!buttons.length) return;
      const current = event.target.closest("[data-portfolio-card]");
      let index = Math.max(0, buttons.indexOf(current));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = buttons.length - 1;
      else index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      buttons[index].focus();
      selectPortfolioConcept(buttons[index].dataset.portfolioCard, false);
      event.preventDefault();
    });
    byId("review-queue-list").addEventListener("click", (event) => {
      const button = event.target.closest("[data-review-card]");
      if (button) selectPortfolioConcept(button.dataset.reviewCard, true);
    });
    byId("review-refresh-button").addEventListener("click", () => refreshLearningStatus(false));
    byId("contribution-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submitContribution();
    });
    byId("contribution-form").addEventListener("input", () => {
      setText("contribution-confidence-output", Number(contributionValue("contribution-confidence") || 0).toFixed(2));
      updateContributionFormState();
    });
    byId("contribution-form").addEventListener("change", updateContributionFormState);
    byId("contribution-refresh").addEventListener("click", () => refreshContributions(false));
    byId("contribution-list").addEventListener("click", (event) => {
      const button = event.target.closest(".contribution-list-item");
      if (button) selectContribution(button.dataset.contributionId, true);
    });
    byId("contribution-list").addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const buttons = all(".contribution-list-item", event.currentTarget);
      if (!buttons.length) return;
      const current = event.target.closest(".contribution-list-item");
      let index = Math.max(0, buttons.indexOf(current));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = buttons.length - 1;
      else index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      selectContribution(buttons[index].dataset.contributionId, false);
      buttons[index].focus();
      event.preventDefault();
    });
    byId("review-refresh").addEventListener("click", () => refreshGovernanceCases(false));
    byId("review-target-select").addEventListener("change", () => { updateGovernanceTargetSummary(); updateGovernanceOpenState(); });
    byId("review-opened-by").addEventListener("input", updateGovernanceOpenState);
    byId("review-open-form").addEventListener("submit", (event) => { event.preventDefault(); openGovernanceCase(); });
    byId("review-case-list").addEventListener("click", (event) => {
      const button = event.target.closest(".review-case-item");
      if (button) selectGovernanceCase(button.dataset.reviewCaseId, true, false);
    });
    byId("review-case-list").addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const buttons = all(".review-case-item", event.currentTarget);
      if (!buttons.length) return;
      const current = event.target.closest(".review-case-item");
      let index = Math.max(0, buttons.indexOf(current));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = buttons.length - 1;
      else index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      selectGovernanceCase(buttons[index].dataset.reviewCaseId, false, false);
      buttons[index].focus();
      event.preventDefault();
    });
    byId("review-evidence-options").addEventListener("click", (event) => {
      const button = event.target.closest("[data-evidence-reference]");
      if (button) appendGovernanceEvidenceReference(button.dataset.evidenceReference);
    });
    byId("review-action-form").addEventListener("submit", (event) => { event.preventDefault(); submitGovernanceAction(); });
    byId("review-action-form").addEventListener("input", updateGovernanceActionState);
    byId("review-action-form").addEventListener("change", updateGovernanceActionState);
    byId("review-rebase").addEventListener("click", rebaseGovernanceDraft);
    byId("review-discard").addEventListener("click", discardGovernanceDraft);
    byId("review-curation-form").addEventListener("submit", (event) => { event.preventDefault(); projectGovernanceView(); });
    byId("review-curation-form").addEventListener("input", updateGovernanceCurationState);
    byId("review-curation-form").addEventListener("change", updateGovernanceCurationState);
    byId("conflict-refresh").addEventListener("click", () => refreshConflictWorkbench(false));
    byId("conflict-state-retry").addEventListener("click", () => refreshConflictWorkbench(false));
    byId("conflict-filter").addEventListener("change", renderConflictList);
    byId("conflict-ref-search").addEventListener("input", renderConflictRefCatalog);
    byId("conflict-list").addEventListener("click", (event) => {
      const button = event.target.closest(".conflict-list-item");
      if (button && button.dataset.conflictArtifactId) selectConflictArtifact(button.dataset.conflictArtifactId, true);
    });
    byId("conflict-list").addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const buttons = all(".conflict-list-item", event.currentTarget);
      if (!buttons.length) return;
      const current = event.target.closest(".conflict-list-item");
      let index = Math.max(0, buttons.indexOf(current));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = buttons.length - 1;
      else index = (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      const artifactId = buttons[index].dataset.conflictArtifactId;
      if (artifactId) selectConflictArtifact(artifactId, false);
      const selected = all(".conflict-list-item", event.currentTarget)
        .find((button) => button.dataset.conflictArtifactId === artifactId);
      if (selected) selected.focus();
      event.preventDefault();
    });
    byId("conflict-action-form").addEventListener("submit", (event) => { event.preventDefault(); submitConflictAction(); });
    byId("conflict-action-form").addEventListener("input", updateConflictActionState);
    byId("conflict-action-form").addEventListener("change", updateConflictActionState);
    byId("conflict-rebase").addEventListener("click", rebaseConflictDraft);
    byId("conflict-discard").addEventListener("click", discardConflictDraft);
    byId("conflict-publish-action").addEventListener("change", updateConflictPublishState);
    byId("conflict-publish-mode").addEventListener("change", updateConflictPublishState);
    byId("conflict-publish-review").addEventListener("change", updateConflictPublishState);
    byId("conflict-publish-submit").addEventListener("click", submitConflictPublish);
    ["conflict-trust-key", "conflict-trust-reason", "conflict-trust-version"].forEach((id) => byId(id).addEventListener("input", updateConflictTrustState));
    byId("conflict-trust-decision").addEventListener("change", updateConflictTrustState);
    byId("conflict-trust-review").addEventListener("change", updateConflictTrustState);
    byId("conflict-trust-submit").addEventListener("click", submitConflictTrust);
    byId("refresh-button").addEventListener("click", load);
    byId("session-connect-retry").addEventListener("click", reconnectLocalSession);
    byId("reconnect-button").addEventListener("click", reconnectLocalSession);
    byId("card-search").addEventListener("input", renderCards);
    ["type-filter", "language-filter", "field-filter", "truth-filter", "evidence-filter"].forEach((id) => byId(id).addEventListener("change", renderCards));
    byId("clear-filters").addEventListener("click", () => {
      byId("card-search").value = "";
      ["type-filter", "language-filter", "field-filter", "truth-filter", "evidence-filter"].forEach((id) => { byId(id).value = "all"; });
      renderCards();
      byId("card-search").focus();
    });
    all("[data-inspector-tab]").forEach((button) => {
      button.addEventListener("click", () => setInspectorTab(button.dataset.inspectorTab, false));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        const tabs = all("[data-inspector-tab]");
        let index = tabs.indexOf(button);
        if (event.key === "Home") index = 0;
        else if (event.key === "End") index = tabs.length - 1;
        else index = (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        setInspectorTab(tabs[index].dataset.inspectorTab, true);
        event.preventDefault();
      });
    });
    all("[data-consent-purpose]").forEach((button) => button.addEventListener("click", () => performAction(ROUTES.consent, { learner_id: "learner:local", purpose: button.dataset.consentPurpose, allowed: false }, button)));
    document.addEventListener("keydown", (event) => {
      const editable = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement && document.activeElement.tagName);
      const lessonVisible = !byId("practice").hidden && state.lesson && !state.lesson.completed;
      const contributionVisible = !byId("contribute").hidden;
      const governanceVisible = !byId("review").hidden;
      const conflictVisible = !byId("conflicts").hidden;
      const opportunityVisible = !byId("opportunities").hidden;
      if (conflictVisible && (event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); byId("conflict-action-form").requestSubmit(); return; }
      if (governanceVisible && (event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); byId("review-action-form").requestSubmit(); return; }
      if (contributionVisible && (event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); byId("contribution-form").requestSubmit(); return; }
      if (lessonVisible && event.altKey && event.key === "ArrowLeft") { event.preventDefault(); previousLessonPhase(); return; }
      if (lessonVisible && event.altKey && event.key === "ArrowRight") { event.preventDefault(); advanceLesson(); return; }
      if (lessonVisible && (event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); advanceLesson(); return; }
      if (event.key === "/" && !editable && byId("onboarding").hidden) { event.preventDefault(); activateView("atlas", false); byId("card-search").focus(); }
      if (event.key === "Escape" && !byId("onboarding").hidden && !byId("onboarding-form").hidden) {
        const legend = document.querySelector('[data-onboarding-step="' + state.onboardingStep + '"] legend');
        if (legend) legend.focus();
        event.preventDefault();
        return;
      }
      if (event.key === "Escape" && !byId("practice").hidden && state.lesson) {
        byId("lesson-stage").focus();
        event.preventDefault();
        return;
      }
      if (event.key === "Escape" && contributionVisible) {
        byId("contribution-context").focus();
        event.preventDefault();
        return;
      }
      if (event.key === "Escape" && governanceVisible) {
        const selected = document.querySelector('.review-case-item[aria-selected="true"]');
        if (selected) selected.focus();
        else byId("review-detail").focus();
        event.preventDefault();
        return;
      }
      if (event.key === "Escape" && conflictVisible) {
        const selected = document.querySelector('.conflict-list-item[aria-selected="true"]');
        if (selected) selected.focus();
        else byId("conflict-detail").focus();
        event.preventDefault();
        return;
      }
      if (event.key === "Escape" && opportunityVisible) {
        const selected = document.querySelector('[data-opportunity-id][aria-selected="true"]');
        if (selected) selected.focus();
        else byId("opportunity-list").focus();
        event.preventDefault();
        return;
      }
      if (event.key === "Escape" && state.selectedIndex >= 0) {
        const selected = document.querySelector('.library-card[aria-pressed="true"]');
        if (selected) selected.focus();
      }
      if (["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp"].includes(event.key) && document.activeElement.classList.contains("library-card")) {
        const cards = all(".library-card");
        const delta = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : -1;
        cards[(cards.indexOf(document.activeElement) + delta + cards.length) % cards.length].focus();
        event.preventDefault();
      }
    });
  }

  function bindNetwork() {
    const update = () => {
      byId("network-banner").hidden = navigator.onLine;
      document.body.classList.toggle("is-offline", !navigator.onLine);
      if (!navigator.onLine) {
        runtime("offline", "Offline · local only");
        if (voiceRuntime.stream || voiceRuntime.blob || voiceRuntime.objectUrl || ["requesting", "recording", "stopping"].includes(voiceRuntime.state)) disposeVoiceMedia("offline", true);
        dataFoundationState("offline", "Data foundation offline", "Previously rendered values, if any, are not presented as a current protected read. Retry when the local service is reachable.", false);
        renderCurrentRefresh(null, "offline", "Offline");
        renderWiktionaryAcquisition(null, "offline", "Offline");
        renderWiktionaryAcquisitionJob(null, "offline", "Local service is offline; prior job state is not presented as current.");
        opportunityCollectionState("offline", "Opportunity Lab offline", "Previously rendered candidates, if any, are not presented as a current protected projection. Mutations are paused.", false);
      } else syncVoiceUi();
      updateGovernanceAvailability();
      updateConflictAvailability();
      updateOpportunityActions();
    };
    window.addEventListener("online", () => { update(); load(); });
    window.addEventListener("offline", update);
    window.addEventListener("pagehide", () => {
      if (voiceRuntime.lessonId) disposeVoiceMedia("page_exit", true);
      if (state.currentRefreshJobPoll) window.clearTimeout(state.currentRefreshJobPoll);
      if (state.wiktionaryAcquisitionJobPoll) window.clearTimeout(state.wiktionaryAcquisitionJobPoll);
    });
    update();
  }

  bindNavigation();
  bindOnboarding();
  bindActions();
  bindDocumentation();
  bindNetwork();
  const initial = location.hash.slice(1);
  activateView(VIEWS.has(initial) ? initial : "today", false);
  loadDocumentation();
  reconnectLocalSession();
}());
