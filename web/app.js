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

(function () {
  "use strict";

  const ROUTES = Object.freeze({
    exchange: "/session/exchange",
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
    contributionPropose: "/v1/contributions/propose"
  });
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
  const VIEWS = new Set(["today", "atlas", "practice", "character", "contribute", "sources", "sync", "privacy", "docs", "settings"]);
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
    contributionAttempt: null
  };
  const idempotencyKeys = new WeakMap();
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

  function runtime(kind, message) {
    const node = byId("runtime-status");
    node.dataset.state = kind;
    setText("runtime-status-text", message);
  }

  function toast(message, success) {
    const node = element("div", success ? "toast success" : "toast", message);
    node.setAttribute("role", success ? "status" : "alert");
    byId("toast-region").replaceChildren(node);
    window.setTimeout(() => node.remove(), 6500);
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
    if (focusMain) byId("main-content").focus({ preventScroll: true });
  }

  function bindNavigation() {
    all("[data-view-link]").forEach((link) => link.addEventListener("click", (event) => {
      event.preventDefault();
      const name = link.dataset.viewLink;
      history.pushState(null, "", "#" + name);
      activateView(name, false);
    }));
    window.addEventListener("popstate", () => activateView(location.hash.slice(1), false));
  }

  function takeBootstrap() {
    if (!location.hash.startsWith("#")) return null;
    const values = new URLSearchParams(location.hash.slice(1));
    const secret = values.get("bootstrap");
    if (secret) history.replaceState(null, "", location.pathname + location.search);
    return secret;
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
      throw error;
    }
    return payload || {};
  }

  async function exchange(secret) {
    if (!secret) return;
    const payload = await requestJson(ROUTES.exchange, {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ bootstrap: secret })
    });
    state.csrf = typeof payload.csrf_token === "string" ? payload.csrf_token : null;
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
      if (state.cards.length) {
        populateMission(state.cards[0]);
        selectCard(state.cards[0]);
      }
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
      return;
    }
    state.contributions = normalizeContributions(payload).slice().sort((left, right) => String(right.created_at || "").localeCompare(String(left.created_at || "")));
    if (!state.contributions.length) {
      setContributionLedgerState("empty", "No candidate proposals", "The protected ledger returned an empty list. Saving a candidate will create a private, review-pending record.");
      state.contributionSelectedId = null;
      renderContributionReceipt(null);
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
      button.append(
        element("span", "proposal-kind", humanize(proposal.kind || "candidate")),
        element("strong", "", proposal.statement || contribution.candidate_code || "Candidate proposal"),
        element("span", "proposal-meta", (contribution.candidate_code || "Card") + " · " + humanize(contribution.status || "proposed") + " · " + contributionDate(contribution.created_at))
      );
      root.append(button);
    });
    const selectedExists = state.contributions.some((item) => contributionId(item) === state.contributionSelectedId);
    selectContribution(selectedExists ? state.contributionSelectedId : contributionId(state.contributions[0]), false);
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

  function renderOverview(bundle, root) {
    const card = bundle.card;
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
      populateMission(cached.card);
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
      graphResolved: Boolean(graphPayload && graphPayload.graph || detail && detail.graph),
      claimsResolved: Boolean(graphPayload && graphPayload.claims || detail && detail.claims),
      sourcesResolved: Boolean(detail && Array.isArray(detail.sources)) || sourceRegistryResolved(),
      loading: false,
      partial: !detail || !graphPayload
    };
    state.detailByCard.set(selectedCode, bundle);
    renderDetail(bundle);
    populateMission(fullCard);
    if (!detail) {
      toast("Full evidence details are unavailable. The partial Card summary remains visible.", false);
    }
  }

  function populateMission(card) {
    if (!card) return;
    setText("mission-code", cardCode(card) + " · CURRENT MISSION");
    setText("mission-title", cardTitle(card));
    setText("mission-outcome", card.intended_outcome || "Inspect this candidate Card before beginning a private attempt.");
    setText("mission-duration", card.lesson && card.lesson.duration_minutes ? card.lesson.duration_minutes + " min" : "Not supplied");
    setText("mission-languages", cardLanguages(card));
    setText("mission-evidence", availability(card));
    setText("mission-provenance", "Candidate hypothesis · evidence and community review gaps remain visible");
    byId("mission-truth").textContent = "◐ Candidate only";
    byId("mission-card").dataset.state = "idle";
    populateLessonLaunch(card);
    populateContributionContext(card);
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
    if (state.selectedBundle && state.selectedBundle.card) return state.selectedBundle.card;
    if (state.cards[state.selectedIndex]) return state.cards[state.selectedIndex];
    return state.cards[0] || null;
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
    if (!state.csrf) return "This recovered session is read-only. Relaunch or reconnect with a fresh one-time local session before continuing.";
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
      button.textContent = active ? "Return to active lesson" : (button.id === "mission-start-button" ? "Begin mission" : "Begin private lesson");
      button.disabled = active ? !state.authorized : !lessonMutationBundleReady();
      if (!active && !lessonMutationBundleReady()) button.title = lessonCapabilityBlockMessage();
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
    byId("lesson-state-badge").textContent = lesson.completed ? "◆ Private receipt" : "◐ Candidate · " + (lesson.server.evidence_status ? humanize(lesson.server.evidence_status) : "in progress");
    byId("lesson-state-badge").className = "status-badge " + (lesson.completed ? "success" : "warning");
    updateLessonEvidenceReadouts();
    const root = byId("lesson-stage-content");
    root.replaceChildren();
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
    if (reveal && window.matchMedia("(max-width: 1100px)").matches) {
      const dossier = byId("portfolio-dossier");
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
    const resumable = advertisedRoute("GET", ROUTES.lessons + "{lesson}");
    byId("lesson-resume-form").hidden = !resumable;
    let recoveryNote = "Active-lesson recovery is unavailable because the local service did not advertise a protected read route.";
    if (resumable && lessonMutationBundleReady()) recoveryNote = "Active recovery is available by private lesson ID. The browser does not persist that ID, page-only entries, or session audio.";
    else if (resumable && !state.csrf) recoveryNote = "Private checkpoints can be recovered read-only. Relaunch or reconnect with a fresh one-time local session before continuing; the browser does not persist the lesson ID, page-only entries, or session audio.";
    else if (resumable) recoveryNote = "Private checkpoints can be inspected read-only, but lesson launch and continuation are paused because the complete protected mutation bundle is unavailable.";
    setText("lesson-resume-note", recoveryNote);
    byId("review-refresh-button").disabled = !state.authorized;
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

  function unauthorized() {
    if (voiceRuntime.lessonId) disposeVoiceMedia("unauthorized", true);
    state.authorized = false;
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
    runtime("unauthorized", "Session required");
    showLibraryState("unauthorized", "Unauthorized", "Launch from the local Hapa Language service or reconnect with a fresh one-time session.", true);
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
    populateContributionContext(null);
    renderContributionLedger(null, { status: 401 });
    showOnboardingState("unauthorized", "Unauthorized", "Launch from the local Hapa Language service or reconnect with a fresh one-time session. No profile choices can be saved without authority.", true);
  }

  async function load() {
    runtime("loading", "Checking local session");
    showLibraryState("loading", "Loading library", "Requesting Cards from the authenticated local service.", false);
    byId("card-grid").setAttribute("aria-busy", "true");
    try {
      const secret = takeBootstrap();
      if (secret) await exchange(secret);
      const results = await Promise.all([
        requestJson(ROUTES.status),
        requestJson(ROUTES.cards),
        requestJson(ROUTES.capabilities).catch(() => ({})),
        requestJson(ROUTES.profile),
        requestJson(ROUTES.sources).catch(() => ({ status: "unavailable", sources: [] })),
        requestJson(ROUTES.progress).catch(() => null),
        requestJson(ROUTES.reviews).catch(() => null),
        requestJson(ROUTES.contributions).then((payload) => ({ payload })).catch((error) => ({ error }))
      ]);
      state.authorized = true;
      updateStatus(results[0]);
      state.cards = normalizeCards(results[1]);
      state.sources = normalizeSources(results[4]);
      state.sourceStatus = results[4] && results[4].status || "unavailable";
      state.graphByCard.clear();
      state.graphFailed.clear();
      state.detailByCard.clear();
      state.selectedBundle = null;
      state.selectedIndex = -1;
      capabilityPaths(results[2]);
      state.profile = results[3] && results[3].profile ? results[3].profile : null;
      renderLearningProgress(results[5]);
      renderReviewQueue(results[6], !results[6]);
      renderContributionLedger(results[7].payload || null, results[7].error || null);
      populateCardFilterOptions();
      renderSourceRegistry();
      renderCards();
      await indexLibraryGraphs();
      if (!state.profile || state.profile.onboarding_complete !== true) {
        beginOnboarding();
      } else {
        showApplication(state.profile);
        if (state.cards.length) {
          populateMission(state.cards[0]);
          await selectCard(state.cards[0]);
          if (state.lesson) renderLessonStage(false);
        } else {
          showLibraryState("empty", "Empty library", "The authorized service returned no Cards.", false);
          resetInspector("○ Empty", "The authorized service returned no Card to inspect.");
        }
      }
    } catch (error) {
      if (error.status === 401 || error.status === 403) unauthorized();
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
    all("button[data-endpoint]:not([data-lesson-start])").forEach((button) => button.addEventListener("click", () => performAction(button.dataset.endpoint, { card_id: state.cards[state.selectedIndex] ? cardId(state.cards[state.selectedIndex]) : null }, button)));
    all("[data-lesson-start]").forEach((button) => button.addEventListener("click", beginLesson));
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
    byId("refresh-button").addEventListener("click", load);
    byId("reconnect-button").addEventListener("click", () => location.reload());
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
      } else syncVoiceUi();
    };
    window.addEventListener("online", () => { update(); load(); });
    window.addEventListener("offline", update);
    window.addEventListener("pagehide", () => {
      if (voiceRuntime.lessonId) disposeVoiceMedia("page_exit", true);
    });
    update();
  }

  bindNavigation();
  bindOnboarding();
  bindActions();
  bindNetwork();
  const initial = location.hash.slice(1);
  activateView(VIEWS.has(initial) ? initial : "today", false);
  load();
}());
