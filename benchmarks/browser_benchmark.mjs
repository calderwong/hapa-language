#!/usr/bin/env node

import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import process from "node:process";
import vm from "node:vm";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { performance } from "node:perf_hooks";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");

function integerFlag(name, fallback) {
  const index = process.argv.indexOf(name);
  const raw = index >= 0 ? process.argv[index + 1] : fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1) throw new Error(name + " must be a positive integer");
  return value;
}

function percentile(values, ratio) {
  const sorted = [...values].sort((left, right) => left - right);
  return sorted[Math.max(0, Math.ceil(sorted.length * ratio) - 1)];
}

function summary(values) {
  return {
    sample_count: values.length,
    minimum_ms: Math.min(...values),
    p50_ms: percentile(values, 0.5),
    p95_ms: percentile(values, 0.95),
    maximum_ms: Math.max(...values)
  };
}

function digest(value) {
  return crypto.createHash("sha256").update(JSON.stringify(value)).digest("hex");
}

class FakeNode {
  constructor(tagName = "div") {
    this.tagName = String(tagName).toUpperCase();
    this.children = [];
    this.attributes = new Map();
    this.dataset = {};
    this.className = "";
    this.hidden = false;
    this.value = "";
    this.textContent = "";
    this.classList = {
      contains: (name) => this.className.split(/\s+/).includes(name),
      toggle: () => false
    };
  }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = [...children]; }
  setAttribute(name, value) { this.attributes.set(String(name), String(value)); }
  getAttribute(name) { return this.attributes.get(String(name)) || null; }
  addEventListener() {}
  querySelectorAll() { return []; }
  focus() {}
  remove() {}
}

class FakeDocument {
  constructor() {
    this.nodes = new Map();
    this.body = new FakeNode("body");
    this.activeElement = new FakeNode("body");
  }
  getElementById(id) {
    if (!this.nodes.has(id)) this.nodes.set(id, new FakeNode("div"));
    return this.nodes.get(id);
  }
  createElement(tagName) { return new FakeNode(tagName); }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  addEventListener() {}
}

function nodeCount(node) {
  if (!(node instanceof FakeNode)) return 0;
  return 1 + node.children.reduce((total, child) => total + nodeCount(child), 0);
}

function modelFixtures(cardCount) {
  const codes = Array.from({ length: cardCount }, (_, index) => "P" + String(index + 1).padStart(4, "0"));
  const cards = [...codes].reverse().map((code, index) => ({
    candidate_code: code,
    card_id: "hapa://hapa.language/card_manifest/performance-" + code.toLowerCase(),
    title: code + " synthetic browser Card",
    languages: index % 3 === 0 ? ["ja"] : index % 3 === 1 ? ["it"] : ["ko", "und"],
    card_type: index % 2 === 0 ? "contrast" : "concept",
    availability: { state: "partial", gaps: { community_review: "synthetic fixture gap" } },
    validation_facets: ["candidate", "inference"]
  }));
  const cardRows = {};
  const reviews = [];
  cards.forEach((card, index) => {
    cardRows[card.candidate_code] = {
      recognition: {
        observation_count: 1,
        evidence_weighted_value: (index % 10) / 10,
        mean_evidence_strength: 0.5,
        mean_uncertainty: 0.5,
        uncertainty_range: [0.4, 0.6],
        evidence_sources: ["learner_action"],
        latest: {
          value: (index % 10) / 10,
          evidence_strength: 0.5,
          uncertainty: 0.5,
          evidence_source: "learner_action",
          source_stage: "attempt"
        }
      }
    };
    reviews.push({
      candidate_code: card.candidate_code,
      due_at: "2026-07-" + String((index % 28) + 1).padStart(2, "0") + "T12:00:00Z",
      completion_quality: "completed_with_evidence",
      dimensions: ["recognition"]
    });
  });
  return {
    codes,
    cards,
    progress: {
      progress: {
        truth_state: "private_observation_not_pedagogical_proof",
        practice_events: cardCount,
        character_sheet: {
          cards: cardRows,
          dimensions: {},
          learning_credit: {},
          trajectory: { observed_stages: ["attempt"], coverage: 0.1 }
        }
      }
    },
    reviews: { reviews }
  };
}

function chromeExecutable() {
  const candidates = [
    process.env.HAPA_CHROME_PATH,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser"
  ].filter(Boolean);
  return candidates.find((candidate) => fs.existsSync(candidate)) || null;
}

function chromeBenchmark({ appSource, instrumented, fixture, modelIterations, renderIterations }) {
  const executable = chromeExecutable();
  if (!executable) {
    return {
      status: "unavailable",
      ok: false,
      reason: "supported Chrome or Chromium executable was not found",
      boundary: "no real-browser timing was produced"
    };
  }
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "hapa-language-chrome-performance-"));
  try {
    const indexSource = fs.readFileSync(path.join(ROOT, "web", "index.html"), "utf8");
    const cssSource = fs.readFileSync(path.join(ROOT, "web", "styles.css"), "utf8");
    const runner = `
(() => {
  "use strict";
  const fixture = ${JSON.stringify(fixture)};
  const percentile = (values, ratio) => [...values].sort((a, b) => a - b)[Math.max(0, Math.ceil(values.length * ratio) - 1)];
  const summarize = (values) => ({sample_count: values.length, minimum_ms: Math.min(...values), p50_ms: percentile(values, .5), p95_ms: percentile(values, .95), maximum_ms: Math.max(...values)});
  try {
    const modelTimes = [];
    let model = null;
    for (let index = 0; index < ${modelIterations + 1}; index += 1) {
      const started = performance.now();
      model = HapaPortfolio.build(fixture.progress, fixture.cards, fixture.reviews);
      const elapsed = performance.now() - started;
      if (index > 0) modelTimes.push(elapsed);
    }
    ["card-search", "type-filter", "language-filter", "field-filter", "truth-filter", "evidence-filter"].forEach((id) => {
      document.getElementById(id).value = id === "card-search" ? "" : "all";
    });
    document.getElementById("onboarding").hidden = true;
    document.getElementById("app-shell").hidden = false;
    document.getElementById("atlas").hidden = false;
    __hapaPerformanceWeb.setCards(fixture.cards);
    const renderTimes = [];
    for (let index = 0; index < ${renderIterations + 1}; index += 1) {
      const started = performance.now();
      __hapaPerformanceWeb.renderCards();
      const grid = document.getElementById("card-grid");
      void grid.offsetHeight;
      void grid.scrollHeight;
      const elapsed = performance.now() - started;
      if (index > 0) renderTimes.push(elapsed);
    }
    const grid = document.getElementById("card-grid");
    const modelCodes = model.concepts.map((concept) => concept.code);
    const visibleCodes = __hapaPerformanceWeb.visibleCodes();
    const layoutStarted = performance.now();
    const rectangle = grid.getBoundingClientRect();
    const computedDisplay = getComputedStyle(grid).display;
    void document.body.offsetHeight;
    const forcedLayoutMs = performance.now() - layoutStarted;
    const result = {
      status: "measured",
      ok: JSON.stringify(modelCodes) === JSON.stringify(fixture.codes) && JSON.stringify(visibleCodes) === JSON.stringify(fixture.cards.map((card) => card.candidate_code)) && grid.children.length === fixture.cards.length && rectangle.width > 0 && rectangle.height > 0,
      model: {...summarize(modelTimes), ordering_correct: JSON.stringify(modelCodes) === JSON.stringify(fixture.codes)},
      render: {...summarize(renderTimes), ordering_correct: JSON.stringify(visibleCodes) === JSON.stringify(fixture.cards.map((card) => card.candidate_code)), rendered_card_count: grid.children.length, dom_descendant_count: grid.querySelectorAll("*").length},
      layout_probe: {forced_layout_ms: forcedLayoutMs, grid_width_css_px: rectangle.width, grid_height_css_px: rectangle.height, computed_display: computedDisplay},
      user_agent: navigator.userAgent,
      boundary: "headless Chrome actual DOM, CSS style, and forced layout; local synthetic page with no network, API, authentication, paint-frame capture, GPU trace, interaction, or assistive-technology timing"
    };
    const output = document.createElement("pre");
    output.id = "performance-result";
    output.textContent = btoa(JSON.stringify(result));
    document.body.append(output);
  } catch (error) {
    const output = document.createElement("pre");
    output.id = "performance-result";
    output.textContent = btoa(JSON.stringify({status: "error", ok: false, reason: String(error && error.stack || error)}));
    document.body.append(output);
  }
})();
`;
    const html = indexSource
      .replace(
        '<script src="app.js" defer></script>',
        '<script src="app.js" defer></script>\n  <script src="runner.js" defer></script>'
      );
    const page = path.join(temporary, "benchmark.html");
    fs.writeFileSync(page, html);
    fs.writeFileSync(path.join(temporary, "styles.css"), cssSource);
    fs.writeFileSync(path.join(temporary, "app.js"), instrumented);
    fs.writeFileSync(path.join(temporary, "runner.js"), runner);
    const profile = path.join(temporary, "profile");
    const completed = spawnSync(executable, [
      "--headless=new",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-background-networking",
      "--disable-component-update",
      "--disable-default-apps",
      "--disable-extensions",
      "--disable-gpu",
      "--disable-sync",
      "--metrics-recording-only",
      "--user-data-dir=" + profile,
      "--dump-dom",
      "file://" + page
    ], { encoding: "utf8", maxBuffer: 32 * 1024 * 1024, timeout: 4000 });
    if (completed.status !== 0) {
      return {
        status: "error",
        ok: false,
        reason: "headless Chrome exited with status " + String(completed.status),
        stderr_tail: String(completed.stderr || "").slice(-1000)
      };
    }
    const match = String(completed.stdout).match(/<pre id="performance-result">([^<]+)<\/pre>/);
    if (!match) {
      return {
        status: "error",
        ok: false,
        reason: "headless Chrome did not return the benchmark marker",
        stdout_tail: String(completed.stdout || "").slice(-3000),
        stderr_tail: String(completed.stderr || "").slice(-1000)
      };
    }
    const parsed = JSON.parse(Buffer.from(match[1], "base64").toString("utf8"));
    parsed.executable = executable;
    parsed.shell = {
      timeout_ms: 4000,
      forced_timeout: Boolean(completed.error && completed.error.code === "ETIMEDOUT"),
      boundary: "browser timing is recorded in-page; the shell has a hard cap and the result is accepted only when the DOM marker is complete"
    };
    return parsed;
  } finally {
    fs.rmSync(temporary, { recursive: true, force: true });
  }
}

const cardCount = integerFlag("--cards", 1000);
const modelIterations = integerFlag("--model-iterations", 21);
const renderIterations = integerFlag("--render-iterations", 9);
const document = new FakeDocument();
globalThis.document = document;

const appSource = fs.readFileSync(path.join(ROOT, "web", "app.js"), "utf8");
const boot = appSource.lastIndexOf("\n  bindNavigation();");
if (boot < 0) throw new Error("web benchmark could not locate the application boot boundary");
const instrumented = appSource.slice(0, boot) + `
  globalThis.__hapaPerformanceWeb = Object.freeze({
    setCards: (cards) => {
      state.cards = cards;
      state.visibleCards = [];
      state.selectedIndex = -1;
      state.sources = [];
      state.sourceStatus = "available";
      state.graphByCard = new Map();
      state.graphFailed = new Set();
    },
    renderCards,
    visibleCodes: () => state.visibleCards.map((card) => cardCode(card))
  });
}());
`;
vm.runInThisContext(instrumented, { filename: path.join(ROOT, "web", "app.js") });

const fixture = modelFixtures(cardCount);
const modelTimes = [];
let model = null;
for (let index = 0; index < modelIterations + 1; index += 1) {
  const started = performance.now();
  model = globalThis.HapaPortfolio.build(fixture.progress, fixture.cards, fixture.reviews);
  const elapsed = performance.now() - started;
  if (index > 0) modelTimes.push(elapsed);
}
const modelCodes = model.concepts.map((concept) => concept.code);
const modelOrderCorrect = JSON.stringify(modelCodes) === JSON.stringify(fixture.codes);

for (const id of ["card-search", "type-filter", "language-filter", "field-filter", "truth-filter", "evidence-filter"]) {
  document.getElementById(id).value = id === "card-search" ? "" : "all";
}
globalThis.__hapaPerformanceWeb.setCards(fixture.cards);
const renderTimes = [];
for (let index = 0; index < renderIterations + 1; index += 1) {
  const started = performance.now();
  globalThis.__hapaPerformanceWeb.renderCards();
  const elapsed = performance.now() - started;
  if (index > 0) renderTimes.push(elapsed);
}
const visibleCodes = globalThis.__hapaPerformanceWeb.visibleCodes();
const renderOrderPreserved = JSON.stringify(visibleCodes) === JSON.stringify(fixture.cards.map((card) => card.candidate_code));
const grid = document.getElementById("card-grid");
const chrome = chromeBenchmark({ appSource, instrumented, fixture, modelIterations, renderIterations });

const result = {
  schema_version: "hapa.language.browser-performance.v1",
  ok: modelOrderCorrect && renderOrderPreserved && grid.children.length === cardCount && chrome.status === "measured" && chrome.ok,
  truth_status: "synthetic_engineering_fixture_not_user_experience_study",
  dataset: {
    card_count: cardCount,
    review_count: cardCount,
    observed_dimension_rows: cardCount,
    input_order: "reverse_lexicographic"
  },
  model: {
    ...summary(modelTimes),
    output_count: modelCodes.length,
    ordering: "lexicographic_candidate_code",
    ordering_correct: modelOrderCorrect,
    output_order_digest: digest(modelCodes)
  },
  render: {
    ...summary(renderTimes),
    rendered_card_count: grid.children.length,
    fake_dom_node_count: nodeCount(grid),
    ordering: "server_input_order_preserved",
    ordering_correct: renderOrderPreserved,
    output_order_digest: digest(visibleCodes),
    boundary: "application render function with an in-memory fake DOM; no style, layout, paint, GPU, network, or assistive-technology timing"
  },
  chrome,
  environment: {
    node: process.version,
    platform: process.platform,
    architecture: process.arch
  }
};
process.stdout.write(JSON.stringify(result));
