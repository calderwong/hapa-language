"use strict";
// Read-only content. Feedback stays in page memory until an explicit download.
(() => {
  const $ = (id) => document.getElementById(id);
  const notes = new Map();
  let edition = null;
  let selected = null;
  const text = (tag, value, className) => {
    const el = document.createElement(tag);
    el.textContent = value;
    if (className) el.className = className;
    return el;
  };
  function list(values) {
    const ul = document.createElement("ul");
    values.forEach((value) => ul.append(text("li", value)));
    return ul;
  }
  function disclosure(title) {
    const el = document.createElement("details");
    el.append(text("summary", title));
    return el;
  }
  function sourceLink(source) {
    const a = text("a", source.title);
    const url = new URL(source.url);
    if (url.protocol !== "https:" || url.username || url.password) throw new Error("unsafe_source");
    a.href = url.href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }
  function select(card, userInitiated) {
    selected = card;
    for (const button of $("cards").children) {
      const active = button.dataset.code === card.code;
      button.setAttribute("aria-pressed", String(active));
      button.dataset.state = active ? "selected" : "idle";
    }
    const detail = $("detail");
    detail.replaceChildren();
    detail.dataset.state = "selected";
    detail.append(text("p", `${card.code} / ${card.kind.replaceAll("_", " ")} / ${card.minutes} min`, "eyebrow"),
      text("h2", card.title), text("p", "◇ Draft • Human review pending • No audio", "meta"),
      text("p", card.hook, "hook"), text("p", card.takeaway), text("p", card.scope, "muted"),
      text("p", `${card.author} · ${card.created_on} · ${card.sources.length} linked sources below`, "meta"));
    detail.append(text("h3", "Try the proposed lesson"), text("p", "Think through each prompt before revealing the proposed answer. Nothing you do here is scored or recorded as learner evidence.", "muted"));
    card.lesson.forEach((step, i) => {
      const section = text("section", "", "lesson-step");
      section.append(text("h3", `${i + 1}. ${step.stage}`), text("p", step.prompt));
      const reveal = disclosure("Reveal proposed answer");
      reveal.append(text("p", step.reveal, "reveal"), text("p", `Evidence: ${step.source_ids.join(", ")}`, "meta"));
      section.append(reveal); detail.append(section);
    });
    const evidence = disclosure("Evidence, counterevidence & unresolved questions");
    card.claims.forEach((claim) => evidence.append(text("p", claim.text), text("p", `${claim.status} · ${claim.source_ids.join(", ")}`, "meta")));
    evidence.append(text("h3", "What might make this wrong?"), list(card.counterevidence), text("h3", "Still required before release"), list(card.gaps), text("h3", "Inspect the sources"));
    card.sources.forEach((source) => {
      const p = document.createElement("p"); p.append(sourceLink(source));
      evidence.append(p, text("p", `${source.role} · Consulted ${source.accessed_on}. ${source.rights} Source bytes are not locked.`, "meta"));
    });
    detail.append(evidence);
    const design = disclosure("Assessment, translation & priority rationale");
    design.append(text("h3", `Proposed assessment: ${card.assessment.target_language}`), list(card.assessment.rubric), text("p", card.assessment.delayed_prompt), text("p", card.assessment.measurement_status, "muted"));
    const preview = card.translation_preview;
    design.append(text("h3", "Illustrative translation only"), text("p", `${preview.input} → ${preview.proposed}`), text("p", `Unsafe default: ${preview.unsafe_literal}`), text("p", `Abstain: ${preview.abstain_when}`));
    const interval = card.priority_interval;
    design.append(text("h3", `Editorial teaching-priority interval: ${interval.minimum}–${interval.maximum}/100`), text("p", card.rank.scale), list(Object.entries(card.rank.factors).map(([k,v]) => `${k.replaceAll("_", " ")}: ${v === null ? "unknown" : v + "/4"}`)), text("p", card.rank.reason), text("p", "Cost is inverted; unknown factors stay an interval. Priority is not quality or eligibility.", "muted"));
    detail.append(design);
    const identity = disclosure("Identity & draft history");
    identity.append(text("p", `${card.draft_id} · revision ${card.revision}`, "meta"), text("p", `SHA-256: ${card.revision_sha256}`, "meta"), text("p", card.parent_relation), text("p", `Parent Card: ${card.parent_card_id || "none"}`, "meta"), text("p", `${card.author} · ${card.created_on}`, "meta"), list(card.history.map(e => `${e.on} — ${e.action}: ${e.note}`)), text("p", "This file-backed draft is not a per-Card Hypercore. A future governed forge must retain this lineage; no public identity or receipt is fabricated.", "muted"));
    detail.append(identity);
    const feedback = text("section", "", "feedback");
    feedback.append(text("h3", "Your review"), list(card.review_questions));
    const noteKey = `${card.draft_id}:${card.revision_sha256}`;
    const saved = notes.get(noteKey) || {decision:"undecided", note:""};
    const decisionLabel = text("label", "Editorial direction (not teaching approval)");
    const decision = document.createElement("select");
    ["undecided", "keep", "revise", "drop"].forEach(value => {
      const option = text("option", value); option.value = value; decision.append(option);
    });
    decision.value = saved.decision; decisionLabel.append(decision);
    const noteLabel = text("label", "Notes / corrections / preferred examples");
    const note = document.createElement("textarea"); note.maxLength = 8000; note.value = saved.note; noteLabel.append(note);
    const saveMemory = () => notes.set(noteKey, {decision:decision.value,note:note.value});
    decision.addEventListener("change",saveMemory); note.addEventListener("input",saveMemory);
    const download = text("button", "Download this review note"); download.type="button";
    download.addEventListener("click", () => {
      saveMemory();
      const value = {schema_version:"hapa.language.editorial-feedback.v1", draft_id:card.draft_id, revision:card.revision, revision_sha256:card.revision_sha256, recorded_at:new Date().toISOString(), privacy:"local_user_export", authority:"unverified_editorial_feedback_not_teaching_approval", ...notes.get(noteKey)};
      const url = URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:"application/json"}));
      const a = document.createElement("a"); a.href=url; a.download=`${card.code}-r${card.revision}-review.json`; a.click();
      setTimeout(() => URL.revokeObjectURL(url),1000);
      $("status").textContent="Review download requested. The app has not saved, imported, or published your feedback.";
    });
    feedback.append(decisionLabel, noteLabel, text("p", "Notes live only in this page's memory and are lost when you reload or close it. Download to keep them, or send P01/P02 feedback in our conversation. Downloaded files may contain private notes; share deliberately.", "muted"), download);
    detail.append(feedback); detail.scrollTop=0;
    if(userInitiated) { detail.focus({preventScroll:true}); if(matchMedia("(max-width:760px)").matches) detail.scrollIntoView({behavior:"auto",block:"start"}); }
  }
  async function load() {
    $("status").textContent="Loading review edition…"; $("retry").disabled=true;
    try {
      const session=await fetch("/session/bootstrap", {method:"POST",credentials:"same-origin",headers:{"X-Hapa-Bootstrap":"first-party-ui-v1"}});
      if(!session.ok) throw new Error(`session_${session.status}`);
      const response=await fetch("/v1/review-edition", {credentials:"same-origin",cache:"no-store"});
      if(!response.ok) throw new Error(`edition_${response.status}`);
      edition=await response.json();
      if(edition.schema_version!=="hapa.language.review-edition.v1" || !Array.isArray(edition.cards)) throw new Error("edition_contract");
      $("cards").replaceChildren();
      $("counts").textContent=`${edition.count} drafts / ${edition.coverage.target_reviewed_cards} target / ${edition.coverage.independently_reviewed_cards} reviewed`;
      edition.cards.forEach(card => {
        const button=text("button", "", "hapa-card pilot"); button.type="button"; button.dataset.code=card.code; button.dataset.cardType="lore"; button.dataset.granularity="mini"; button.setAttribute("aria-controls","detail");
        button.append(text("strong", `${card.code} · ${card.title}`),text("span",`${card.languages.join(" / ")} · ${card.minutes} min · Draft`));
        button.addEventListener("click",()=>select(card,true)); $("cards").append(button);
      });
      if(edition.cards.length) select(edition.cards.find(c=>c.draft_id===selected?.draft_id)||edition.cards[0],false);
      else $("detail").replaceChildren(text("p","No review drafts are available."));
      $("status").textContent="Ready for editorial review. No learner data, XP, source downloads or publication writes.";
    } catch(error) {
      $("cards").replaceChildren(); $("counts").textContent="Unavailable";
      $("detail").replaceChildren(text("p","Review edition unavailable. Retry after the local service is available. Previously loaded content is not shown as current."));
      $("status").textContent=`Unable to load (${error.message}). Use Reload edition to retry.`;
    } finally { $("retry").disabled=false; }
  }
  $("retry").addEventListener("click",load);
  window.addEventListener("beforeunload",event=>{if([...notes.values()].some(n=>n.note || n.decision!=="undecided")){event.preventDefault();event.returnValue="";}});
  load();
})();
