(function () {
  "use strict";

  const ROUTES = Object.freeze({
    exchange: "/session/exchange",
    cards: "/v1/cards",
    status: "/v1/status",
    capabilities: "/capabilities",
    profile: "/v1/profile",
    onboard: "/v1/profile/onboarding",
    consent: "/v1/profile/consent"
  });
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
    onboardingKey: null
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

  function cardTitle(card) {
    if (typeof card.title === "string") return card.title;
    if (Array.isArray(card.labels) && card.labels[0] && typeof card.labels[0].text === "string") return card.labels[0].text;
    return "Untitled versioned Card";
  }

  function cardCode(card) {
    return typeof card.candidate_code === "string" ? card.candidate_code : "CARD";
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
    const filter = byId("truth-filter").value;
    state.visibleCards = state.cards.filter((card) => {
      const text = [cardTitle(card), cardCode(card), cardLanguages(card), availability(card), ...(card.truth_facets || [])].join(" ").toLocaleLowerCase();
      return (!query || text.includes(query)) && (filter === "all" || text.includes(filter));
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
      button.append(element("p", "card-code", cardCode(card) + " · " + cardLanguages(card)), element("h4", "", cardTitle(card)), element("p", "card-summary", availability(card) === "partial" ? "Usable with documented evidence or media gaps." : "Candidate hypothesis; not accepted for teaching."));
      const meta = element("div", "card-meta");
      meta.append(element("span", "", availability(card)), element("span", "", card.version ? "v" + card.version : "versioned"));
      button.append(meta);
      button.addEventListener("click", () => selectCard(card));
      item.append(button);
      grid.append(item);
    });
    grid.setAttribute("aria-busy", "false");
    setText("filtered-count", state.visibleCards.length);
    setText("total-count", state.cards.length);
    byId("library-state").hidden = state.visibleCards.length > 0;
    if (!state.visibleCards.length) showLibraryState("empty", "No Cards match", "Clear the search or truth-state filter to widen this local view.", false);
  }

  function addInspectorBlock(root, title, value, values) {
    const block = element("section", "inspector-block");
    block.append(element("h4", "", title));
    if (Array.isArray(values)) {
      const list = element("ul");
      values.forEach((item) => list.append(element("li", "", item)));
      block.append(list);
    } else block.append(element("p", "", value || "Not supplied"));
    root.append(block);
  }

  function showSummary(card, loading) {
    setText("inspector-title", cardTitle(card));
    const badge = byId("inspector-state");
    badge.textContent = loading ? "◌ Loading details" : "◐ Partial summary";
    const content = byId("inspector-content");
    content.replaceChildren();
    addInspectorBlock(content, "Truth state", "Candidate / not accepted for teaching");
    addInspectorBlock(content, "Availability", availability(card));
    addInspectorBlock(content, "Languages", cardLanguages(card));
    const identifier = element("p", "inspector-id", cardId(card));
    const identity = element("section", "inspector-block");
    identity.append(element("h4", "", "Stable identity"), identifier);
    content.append(identity);
  }

  function renderDetail(payload) {
    const card = payload.card || payload;
    setText("inspector-title", cardTitle(card));
    byId("inspector-state").textContent = "◐ Candidate evidence";
    const content = byId("inspector-content");
    content.replaceChildren();
    addInspectorBlock(content, "Intended outcome", card.intended_outcome);
    addInspectorBlock(content, "Scope", card.scope && card.scope.description);
    addInspectorBlock(content, "Validation facets", "", Array.isArray(card.validation_facets) ? card.validation_facets : []);
    const gaps = card.availability && card.availability.gaps ? Object.values(card.availability.gaps).map(String) : [];
    addInspectorBlock(content, "Known evidence gaps", "No gaps supplied", gaps);
    addInspectorBlock(content, "Evidence custody", (payload.sources || []).length + " source record(s) returned with this Card bundle.");
    addInspectorBlock(content, "Sync state", card.sync && card.sync.state);
    addInspectorBlock(content, "Stable identity", cardId(card));
  }

  async function selectCard(card) {
    state.selectedIndex = state.cards.findIndex((candidate) => cardId(candidate) === cardId(card));
    renderCards();
    showSummary(card, true);
    setText("selected-count", "1");
    const inspector = byId("evidence-inspector");
    inspector.scrollTop = 0;
    if (matchMedia("(max-width: 860px)").matches) inspector.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    try {
      const payload = await requestJson(ROUTES.cards + "/" + encodeURIComponent(cardCode(card)));
      renderDetail(payload);
      populateMission(payload.card || card);
    } catch (_error) {
      showSummary(card, false);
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
        requestJson(ROUTES.profile)
      ]);
      state.authorized = true;
      updateStatus(results[0]);
      state.cards = normalizeCards(results[1]);
      capabilityPaths(results[2]);
      state.profile = results[3] && results[3].profile ? results[3].profile : null;
      renderCards();
      if (!state.profile || state.profile.onboarding_complete !== true) {
        beginOnboarding();
      } else {
        showApplication(state.profile);
        if (state.cards.length) {
          populateMission(state.cards[0]);
          selectCard(state.cards[0]);
        } else showLibraryState("empty", "Empty library", "The authorized service returned no Cards.", false);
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
    byId("truth-filter").addEventListener("change", renderCards);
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
