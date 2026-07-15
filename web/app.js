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
    graph: "/v1/graph/"
  });
  const RELATION_VOCABULARY = Object.freeze([
    { key: "overlap", label: "Overlap", terms: ["overlap"] },
    { key: "broader", label: "Broader", terms: ["broader", "superordinate"] },
    { key: "narrower", label: "Narrower", terms: ["narrower", "subordinate"] },
    { key: "construal", label: "Construal", terms: ["construal", "perspective", "viewpoint"] },
    { key: "contrast", label: "Contrast", terms: ["contrast", "opposition"] },
    { key: "disagreement", label: "Disagreement", terms: ["disagree", "dispute", "compete", "retract"] }
  ]);
  const VIEWS = new Set(["today", "atlas", "practice", "character", "contribute", "sources", "sync", "privacy", "docs", "settings"]);
  const state = {
    csrf: null,
    cards: [],
    visibleCards: [],
    selectedIndex: -1,
    capabilityPaths: new Set(),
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
    graphIndexing: false
  };
  const idempotencyKeys = new WeakMap();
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

  function renderSelectedInspector() {
    const bundle = state.selectedBundle;
    if (!bundle || !bundle.card) return;
    const card = bundle.card;
    setText("inspector-title", cardTitle(card));
    byId("inspector-state").textContent = bundle.loading ? "◌ Loading protected detail" : bundle.partial ? "◐ Partial protected detail" : "◐ Scoped candidate detail";
    updateInspectorFacts(bundle);
    const content = byId("inspector-content");
    content.replaceChildren();
    const active = byId("inspector-tab-" + state.inspectorTab);
    content.setAttribute("aria-labelledby", active.id);
    if (state.inspectorTab === "relations") renderRelations(bundle, content);
    else if (state.inspectorTab === "evidence") renderEvidence(bundle, content);
    else renderOverview(bundle, content);
  }

  function setInspectorTab(name, focus) {
    if (!["overview", "relations", "evidence"].includes(name)) return;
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
    if (capabilities && typeof capabilities === "object") Object.values(capabilities).forEach((item) => {
      if (item && item.status === "available" && item.method === "POST" && typeof item.path === "string") state.capabilityPaths.add(item.path);
    });
    const routes = payload && Array.isArray(payload.routes) ? payload.routes : [];
    routes.forEach((item) => {
      if (item && item.status === "available" && item.method === "POST" && typeof item.path === "string") state.capabilityPaths.add(item.path);
    });
    all("[data-endpoint]").forEach((control) => { control.disabled = !state.authorized || !state.csrf || !state.capabilityPaths.has(control.dataset.endpoint); });
    const form = byId("contribution-form");
    byId("contribution-fields").disabled = !state.authorized || !state.csrf || !state.capabilityPaths.has(form.dataset.endpoint);
  }

  function updateProfileControls(profile) {
    const consents = profile && profile.consents ? profile.consents : {};
    const voice = consents.voice_capture || {};
    const sync = consents.peer_sync || {};
    setText("voice-consent-status", voice.allowed ? "Granted · independently revocable" : (voice.status === "revoked" ? "Revoked · capability unavailable" : "Not granted · capability unavailable"));
    setText("sync-consent-status", sync.allowed ? "Granted · independently revocable" : (sync.status === "revoked" ? "Revoked · capability unavailable" : "Not granted · capability unavailable"));
    byId("revoke-voice").disabled = !voice.allowed || !state.csrf || !state.capabilityPaths.has(ROUTES.consent);
    byId("revoke-sync").disabled = !sync.allowed || !state.csrf || !state.capabilityPaths.has(ROUTES.consent);
    if (profile && Array.isArray(profile.known_languages)) {
      setText("dossier-title", profile.known_languages.join(" · "));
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
    state.authorized = false;
    state.cards = [];
    state.sources = [];
    state.sourceStatus = "unauthorized";
    state.graphByCard.clear();
    state.graphFailed.clear();
    state.detailByCard.clear();
    state.selectedBundle = null;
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
    capabilityPaths({});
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
        requestJson(ROUTES.sources).catch(() => ({ status: "unavailable", sources: [] }))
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
          selectCard(state.cards[0]);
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
    all("button[data-endpoint]").forEach((button) => button.addEventListener("click", () => performAction(button.dataset.endpoint, { card_id: state.cards[state.selectedIndex] ? cardId(state.cards[state.selectedIndex]) : null }, button)));
    byId("contribution-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.currentTarget).entries());
      performAction(event.currentTarget.dataset.endpoint, values, event.currentTarget);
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
      if (event.key === "/" && !editable && byId("onboarding").hidden) { event.preventDefault(); activateView("atlas", false); byId("card-search").focus(); }
      if (event.key === "Escape" && !byId("onboarding").hidden && !byId("onboarding-form").hidden) {
        const legend = document.querySelector('[data-onboarding-step="' + state.onboardingStep + '"] legend');
        if (legend) legend.focus();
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
      if (!navigator.onLine) runtime("offline", "Offline · local only");
    };
    window.addEventListener("online", () => { update(); load(); });
    window.addEventListener("offline", update);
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
