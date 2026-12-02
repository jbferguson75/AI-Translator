(async function prototypeApp() {
  "use strict";

  const sample = { id: "sample", title: "Book of Mormon sample", locale: "en", books: [
    { number: 1, title: "1 Nephi", chapters: [{ ...window.sampleChapter, number: 1 }] },
  ] };
  const sampleTarget = "en-grade-4";
  const libraryKey = "scripture-studio-source-library-v1";
  let sources = [sample];
  let chapter = sample.books[0].chapters[0];
  let importMessage = "";
  const main = document.querySelector("#main");
  const notice = document.querySelector("#announcement");
  let translationOptions;
  try {
    const response = await fetch("translation-options.json", { cache: "no-store" });
    if (!response.ok) throw new Error("Translation options file was unavailable.");
    translationOptions = await response.json();
    if (!Array.isArray(translationOptions) || !translationOptions.length ||
        translationOptions.some((option) => !option ||
          typeof option.id !== "string" || !/^[a-z0-9-]+$/i.test(option.id) ||
          typeof option.label !== "string" || !option.label.trim() ||
          typeof option.locale !== "string" || !option.locale.trim() ||
          (option.readingLevel != null && typeof option.readingLevel !== "string")) ||
        new Set(translationOptions.map((option) => option.id)).size !== translationOptions.length) {
      throw new Error("Invalid translation options.");
    }
  } catch (error) {
    console.error(error);
    main.innerHTML = '<section class="card" role="alert"><h1>Translation options unavailable</h1>' +
      '<p>Check translation-options.json and reload Translation Studio through its local preview.</p></section>';
    return;
  }
  if (new URLSearchParams(location.search).get("demo") !== "1") {
    try {
      const catalog = await window.studioApi("catalog");
      if (catalog) {
        window.startLiveStudio(catalog, translationOptions);
        return;
      }
    } catch (error) {
      main.textContent = error.message;
      return;
    }
  }
  const storageKey = "scripture-studio-prototype-v1";
  const plans = {
    standard: [
      ["Chapter prepass", "Qwen is mapping speakers and references.", 14],
      ["Initial drafts", "Ministral and Gemma are drafting the chapter.", 26],
      ["Refinement", "Each model is refining its draft.", 27],
      ["Synthesis", "The models are combining the refined drafts.", 19],
      ["Verse checks", "Qwen is checking meaning, actors, and viewpoint.", 9],
      ["Chapter checks", "Qwen is checking how the chapter reads as a whole.", 5],
    ],
    comparison: [
      ["Chapter prepass", "Qwen is mapping speakers and references.", 8],
      ["Initial drafts", "Ministral and Gemma are drafting the chapter.", 14],
      ["Refinement", "Both models are refining both drafts.", 33],
      ["Synthesis", "The models are comparing four refinements.", 27],
      ["Verse checks", "Qwen is checking the verses in both candidates.", 12],
      ["Chapter checks", "Qwen is checking chapter flow in both candidates.", 6],
    ],
  };
  const focusNotes = {
    7: "Check that Lehi is the person returning home.",
    8: "Lehi sees the vision. Keep Nephi’s narration in third person and check both uses of God.",
    11: "Check who gives the book, who receives it, and whose voice says “my father.”",
    13: "Check who reads aloud and where the quoted words end.",
    14: "Check that Nephi’s narration and Lehi’s prayer keep their original points of view.",
    19: "Check that Lehi is the person being mocked.",
    20: "Check that Lehi is the person threatened and Nephi speaks the closing testimony.",
  };

  let storageAvailable = true;
  let state = { profile: "standard", run: null, sourceId: "sample", book: 1, first: 1, last: 1,
    reviewBook: 1, reviewChapter: 1, reviewData: {}, manuscriptChecks: {}, glossary: {}, targetId: sampleTarget };
  try {
    const stored = localStorage.getItem(storageKey);
    if (stored) state = { ...state, ...JSON.parse(stored) };
    const library = localStorage.getItem(libraryKey);
    if (library) sources = [sample, ...JSON.parse(library)];
    if (state.decisions || state.finalized) {
      state.reviewData["sample/1/1"] = { decisions: state.decisions || {}, finalized: state.finalized || null };
      delete state.decisions;
      delete state.finalized;
    }
    for (const [key, data] of Object.entries(state.reviewData)) {
      if (key.split("/").length === 3) {
        state.reviewData[`${key}/${sampleTarget}`] ||= data;
        delete state.reviewData[key];
      }
    }
  } catch {
    storageAvailable = false;
  }

  let screen = "translate";
  let selected = units(chapter)[0].number;
  let filter = "all";
  let feedback = "";
  let manuscriptBookNumber;
  let glossarySelection;

  function currentSource() {
    return sources.find((source) => source.id === state.sourceId) || sample;
  }

  function findBook(number) {
    const books = currentSource().books;
    return books.find((book) => book.number === number) || books[0];
  }

  function chooseReview(bookNumber, chapterNumber) {
    const book = findBook(bookNumber);
    chapter = book.chapters.find((entry) => entry.number === chapterNumber) || book.chapters[0];
    state.reviewBook = book.number;
    state.reviewChapter = chapter.number;
    selected = units(chapter)[0].number;
    if (filter === "flagged") filter = "all";
  }

  function currentTarget() {
    return translationOptions.find((option) => option.id === state.targetId) || translationOptions[0];
  }

  function hasSampleDraft(sourceId = currentSource().id, targetId = currentTarget().id) {
    return sourceId === sample.id && targetId === sampleTarget;
  }

  function chapterKey(bookNumber = state.reviewBook, chapterNumber = state.reviewChapter) {
    return [currentSource().id, bookNumber, chapterNumber, currentTarget().id].join("/");
  }

  function reviewData() {
    return state.reviewData[chapterKey()] ||= { decisions: {}, finalized: null };
  }

  function isTextSource(source = currentSource()) {
    return source?.kind === "text";
  }

  function units(section) {
    return section.units || section.verses;
  }

  function unitLabel(unit) {
    if (!isTextSource()) return `Verse ${unit.number}`;
    return unit.heading ? "Chapter heading" : `Paragraph ${unit.paragraph}`;
  }

  function selectedUnit() {
    return units(chapter).find((unit) => unit.number === selected);
  }

  function selectOptions(values, current) {
    return values.map(([value, label]) =>
      `<option value="${escape(value)}"${value === current ? " selected" : ""}>${escape(label)}</option>`).join("");
  }

  function targetOptions() {
    return selectOptions(translationOptions.map((option) => [option.id, option.label]), currentTarget().id);
  }

  function sourceOptions() {
    return selectOptions(sources.map((source) => [source.id, source.title]), currentSource().id);
  }

  function bookOptions(number) {
    return selectOptions(currentSource().books.map((book) => [book.number, book.title]), number);
  }

  function chapterOptions(book, number, minimum = 0) {
    return selectOptions(book.chapters.filter((entry) => entry.number >= minimum)
      .map((entry) => [entry.number, isTextSource() ? entry.title : `Chapter ${entry.number}`]), number);
  }

  function selectedChapters() {
    return findBook(state.book).chapters.filter((entry) => entry.number >= state.first && entry.number <= state.last);
  }

  function resetSource(id) {
    state.sourceId = id;
    const book = currentSource().books[0];
    state.book = book.number;
    state.first = state.last = book.chapters[0].number;
    chooseReview(book.number, state.first);
  }

  async function importSource(file) {
    if (!file) return;
    if (importSource.busy) return;
    importSource.busy = true;
    try {
      const fileText = await file.text();
      const parsed = /\.txt$/i.test(file.name)
        ? window.parseBookText(fileText, file.name)
        : window.parseScriptureJson(fileText, file.name);
      let source = sources.slice(1).find(({ id, ...existing }) => JSON.stringify(existing) === JSON.stringify(parsed));
      if (!source) {
        source = { id: crypto.randomUUID(), ...parsed };
        const next = [...sources, source];
        localStorage.setItem(libraryKey, JSON.stringify(next.slice(1)));
        sources = next;
      }
      resetSource(source.id);
      save();
      const count = source.books.reduce((total, book) => total + book.chapters.length, 0);
      importMessage = isTextSource(source)
        ? `Loaded ${source.title} · ${count} section(s).`
        : `Loaded ${source.title} · ${source.books.length} book(s), ${count} chapter(s).`;
    } catch (error) {
      importMessage = error.name === "QuotaExceededError"
        ? "This file exceeds the space available in browser storage."
        : `Could not import ${file.name}. ${error.message}`;
    } finally {
      importSource.busy = false;
    }
    if (screen === "translate") render();
  }

  function save() {
    try {
      localStorage.setItem(storageKey, JSON.stringify(state));
    } catch {
      storageAvailable = false;
    }
  }

  function escape(value) {
    return String(value).replace(/[&<>"']/g, (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }

  function heading(title, description, label = "Book of Mormon") {
    return `<header class="page-heading"><div class="eyebrow">${escape(label)}</div>
      <h1 tabindex="-1">${escape(title)}</h1><p>${escape(description)}</p></header>`;
  }

  function action(label, name, { secondary = false, disabled = false } = {}) {
    return `<button type="button" class="button${secondary ? " secondary" : ""}" data-action="${name}"${disabled ? " disabled" : ""}>${label}</button>`;
  }

  function runProgress() {
    const run = state.run;
    if (!run) return 0;
    const elapsed = (run.elapsed || 0) + (run.startedAt ? Math.max(0, Date.now() - run.startedAt) : 0);
    return Math.min(100, Math.floor(elapsed / run.duration * 100));
  }

  function updateRun() {
    if (screen !== "translate") return;
    const progress = runProgress();
    const run = state.run;
    const plan = plans[run?.profile || state.profile];
    const chapters = run?.chapters || [];
    const textRun = run ? sources.some((source) => source.id === run.sourceId && isTextSource(source)) : isTextSource();
    const chapterIndex = Math.min(Math.max(0, chapters.length - 1), Math.floor(progress * chapters.length / 100));
    const stageProgress = chapters.length && progress < 100
      ? progress * chapters.length - chapterIndex * 100 : progress;
    let end = 0;
    let active = "";
    const items = plan.map(([name, detail, share]) => {
      const start = end;
      end += share;
      let stage = "Waiting";
      if (stageProgress >= end) stage = "Complete";
      else if (run && stageProgress >= start) {
        stage = run.startedAt ? "In progress" : "Paused";
        active = textRun ? detail.replace("verses", "paragraphs").replace(/chapter/g, "section") : detail;
      }
      return `<li data-state="${stage === "Complete" ? "complete" : stage === "Waiting" ? "waiting" : "active"}">
        <span>${textRun ? name.replace("Chapter prepass", "Context prepass").replace("Verse", "Paragraph").replace("Chapter", "Section") : name}</span><span>${stage}</span></li>`;
    });
    main.querySelector("#percent").textContent = `${progress}%`;
    main.querySelector("#progress").value = progress;
    main.querySelector("#run-target").textContent = run?.targetLabel || currentTarget().label;
    const current = chapters[chapterIndex];
    const status = progress === 100
      ? (hasSampleDraft(run.sourceId || sample.id, run.targetId || sampleTarget)
        ? "Simulation complete. The sample drafts are ready for review."
        : "Simulation complete. Open Review to enter a draft manually.")
      : active ? `${current ? `${current.title} · ${textRun ? "section" : "chapter"} ${chapterIndex + 1} of ${chapters.length}. ` : ""}${active}`
        : "Start a simulated run to see the chapter workflow here.";
    const statusField = main.querySelector("#status");
    if (statusField.textContent !== status) statusField.textContent = status;
    const milestones = items.join("");
    const list = main.querySelector("#steps");
    if (list.innerHTML !== milestones) list.innerHTML = milestones;
    const controls = main.querySelector("#run-controls");
    const lifecycle = !run ? "idle" : progress === 100 ? "complete" : run.startedAt ? "running" : "paused";
    if (controls.dataset.lifecycle !== lifecycle) {
      controls.dataset.lifecycle = lifecycle;
      controls.innerHTML = lifecycle === "running"
        ? action("Pause simulation", "pause", { secondary: true })
        : lifecycle === "paused" ? action("Resume simulation", "resume")
          : lifecycle === "complete" ? action("Open review", "review-run") : "";
    }
    main.querySelector("#start").disabled = lifecycle === "running" || lifecycle === "paused";
    for (const field of main.querySelectorAll("#profile, #translate-source, #book, #chapter, #end-chapter, #source-file, #translate-target")) {
      field.disabled = lifecycle === "running" || lifecycle === "paused";
    }
  }

  function translate() {
    const source = currentSource();
    const book = findBook(state.book);
    const chapters = selectedChapters();
    const unitCount = chapters.reduce((total, entry) => total + units(entry).length, 0);
    const prose = isTextSource(source);
    const scope = prose ? "section" : "chapter";
    return heading("Translate", `Select a ${scope} range and follow the run through ${prose ? "paragraph and section" : "verse and chapter"} checks.`, source.title) +
      `<div class="split">
        <section class="card">
          <h2>${prose ? "Section selection" : "Chapter selection"}</h2>
          <label class="form-field">Upload source<input type="file" id="source-file" accept=".json,.txt,application/json,text/plain"></label>
          <p class="small" role="status">${escape(importMessage || "Choose scripture JSON or a plain-text book (.txt).")}</p>
          <label class="form-field">Source<select id="translate-source">${sourceOptions()}</select></label>
          ${prose ? "" : `<label class="form-field">Book<select id="book">${bookOptions(book.number)}</select></label>`}
          <div class="fields form-field">
            <label>From ${scope}<select id="chapter">${chapterOptions(book, state.first)}</select></label>
            <label>Through ${scope}<select id="end-chapter">${chapterOptions(book, state.last, state.first)}</select></label>
          </div>
          <label class="form-field">Translate to<select id="translate-target">${targetOptions()}</select></label>
          <label class="form-field">Workflow<select id="profile">
            <option value="standard">Standard</option><option value="comparison">Full comparison</option>
          </select></label>
          <div class="chapter-info">${chapters.length} ${scope}(s) · ${unitCount} ${prose ? "review items" : "verses"} · ${escape(source.locale)} source</div>
          ${!hasSampleDraft() ? '<p class="small">This target opens with a blank editor. The simulation shows progress without generating draft text.</p>' : ""}
          <div class="actions">
            <button type="button" id="start" class="button" data-action="start">Start simulation</button>
            ${action("Open review", "review-selection", { secondary: true })}
          </div>
        </section>
        <section class="card" aria-label="Run progress">
          <div class="section-heading"><h2>Workflow progress</h2><strong id="percent" class="percent">0%</strong></div>
          <p class="small" id="run-target"></p>
          <progress id="progress" aria-label="Simulated workflow progress" value="0" max="100"></progress>
          <p id="status" class="small" role="status"></p>
          <ol id="steps" class="steps"></ol><div id="run-controls" class="actions"></div>
        </section>
      </div>`;
  }

  function decision(verse) {
    const primary = hasSampleDraft() ? verse.primary : "";
    return reviewData().decisions[verse.number] ||
      { text: primary || "", status: "pending", basis: primary ? "Ministral" : "Manual draft" };
  }

  function protectedCounts(text) {
    const words = text.match(/\b(?:Lord\s+God\s+Almighty|Lord|God)\b/gi) || [];
    const counts = new Map();
    for (const word of words) {
      const phrase = word.replace(/\s+/g, " ");
      counts.set(phrase, (counts.get(phrase) || 0) + 1);
    }
    return counts;
  }

  function termFlags(source, draft) {
    const expected = protectedCounts(source);
    const found = protectedCounts(draft);
    const phrases = new Set([...expected.keys(), ...found.keys()]);
    return [...phrases].map((phrase) => ({
      phrase, source: expected.get(phrase) || 0, draft: found.get(phrase) || 0,
    })).filter((flag) => flag.source !== flag.draft);
  }

  function glossaryEntries() {
    return state.glossary[[currentSource().id, currentTarget().id].join("/")] || [];
  }

  function normalizedPhrase(text) {
    return text.normalize("NFC").trim().replace(/\s+/g, " ");
  }

  function containsPhrase(text, phrase, matchCase = false) {
    const literal = normalizedPhrase(phrase).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`(?<![\\p{L}\\p{N}_])${literal}(?![\\p{L}\\p{N}_])`, matchCase ? "u" : "iu")
      .test(normalizedPhrase(text));
  }

  function glossaryFlags(source, draft) {
    if (!draft.trim()) return [];
    return glossaryEntries().filter((entry) => entry.status === "approved" &&
      containsPhrase(source, entry.source) && !containsPhrase(draft, entry.preferred, entry.kind === "required"));
  }

  function glossaryPanel() {
    const entries = glossaryEntries().filter((entry) => entry.status === "pending" || entry.status === "approved");
    return `<section id="review-glossary" class="card glossary-panel" aria-label="Review glossary">
      <h2>Glossary</h2>
      <p class="small">${escape(currentSource().title)} · ${escape(currentTarget().label)}. Approved entries flag wording in Review.</p>
      <form id="glossary-form" hidden>
        <div class="fields">
          <label>Source phrase<input id="glossary-source" name="source" type="text" maxlength="250" required></label>
          <label>Preferred wording<input id="glossary-preferred" name="preferred" type="text" maxlength="250" required></label>
        </div>
        <label class="form-field">Wording rule<select name="kind">
          <option value="preferred">Preferred</option><option value="required">Required</option>
        </select></label>
        <div class="actions">
          <button type="submit" class="button">Save suggestion</button>
          ${action("Cancel", "cancel-glossary", { secondary: true })}
        </div>
        <p id="glossary-error" class="small" role="status"></p>
      </form>
      ${entries.length ? `<ul class="glossary-entries">${entries.map((entry) => `<li>
        <div><strong>${escape(entry.source)} → ${escape(entry.preferred)}</strong>
          <p class="small">${entry.kind === "required" ? "Required" : "Preferred"} · ${entry.status === "approved" ? "Approved" : "Suggestion"}</p></div>
        ${entry.status === "pending" ? `<div class="actions">
          <button type="button" class="button" data-action="approve-glossary" data-entry="${entry.id}">Approve rule</button>
          <button type="button" class="button secondary" data-action="dismiss-glossary" data-entry="${entry.id}">Dismiss</button>
        </div>` : ""}</li>`).join("")}</ul>` : '<p class="small">Use Suggest glossary entry to save wording for review.</p>'}
    </section>`;
  }

  function glossaryTextSelection() {
    const range = window.getSelection();
    const source = main.querySelector(".source");
    const draft = main.querySelector("#draft");
    return {
      source: source?.contains(range?.anchorNode) && source.contains(range.focusNode) ? range.toString().trim() : "",
      preferred: draft?.value.slice(draft.selectionStart, draft.selectionEnd).trim() || "",
    };
  }

  function showGlossaryForm() {
    const { source, preferred } = glossarySelection || glossaryTextSelection();
    glossarySelection = undefined;
    const form = main.querySelector("#glossary-form");
    form.hidden = false;
    form.elements.source.value = source.slice(0, 250);
    form.elements.preferred.value = preferred.slice(0, 250);
    form.elements[source ? "preferred" : "source"].focus();
  }

  function focusNote(verse) {
    return currentSource().id === sample.id ? focusNotes[verse.number] : "";
  }

  function matchFilter(verse) {
    const item = decision(verse);
    if (filter === "pending") return item.status !== "approved";
    if (filter === "flagged") return Boolean(glossaryFlags(verse.source, item.text).length ||
      (!isTextSource() && (focusNote(verse) || termFlags(verse.source, item.text).length)));
    return true;
  }

  function approvalCount() {
    return units(chapter).filter((verse) => decision(verse).status === "approved").length;
  }

  function review() {
    const visible = units(chapter).filter(matchFilter);
    const verse = visible.find((entry) => entry.number === selected) || visible[0];
    if (verse) selected = verse.number;
    const approved = approvalCount();
    const prose = isTextSource();
    const list = visible.map((entry) => {
      const status = decision(entry).status;
      const label = status === "needs_revision" ? "Revise" : status === "approved" ? "Approved" : status === "edited" ? "Edited" : "Pending";
      return `<button type="button" data-verse="${entry.number}" data-status="${status}"${entry === verse ? ' aria-current="true"' : ""}>
        ${unitLabel(entry)} <span>${label}</span></button>`;
    }).join("");

    const book = findBook(state.reviewBook);
    const finalized = reviewData().finalized;
    const scope = prose ? "section" : "chapter";
    const reviewTitle = prose ? `${currentSource().title} · ${chapter.title}` : chapter.title;
    return heading("Review", "Compare the source and the draft, then record your decision.", reviewTitle) +
      `<div class="card fields review-selection">
        <label>Source<select id="review-source">${sourceOptions()}</select></label>
        ${prose ? "" : `<label>Book<select id="review-book">${bookOptions(book.number)}</select></label>`}
        <label>${prose ? "Section" : "Chapter"}<select id="review-chapter">${chapterOptions(book, chapter.number)}</select></label>
        <label>Translate to<select id="review-target">${targetOptions()}</select></label>
      </div>
      <div class="review-grid">
        <aside class="card queue" aria-label="${prose ? "Paragraph" : "Verse"} queue"><h2>${prose ? "Text review" : "Verses"}</h2>
          <p id="approval-count" class="small">${approved} of ${units(chapter).length} approved</p>
          <label>Show<select id="filter">
            <option value="all">${prose ? "All review items" : "All verses"}</option>
            <option value="flagged">Review flags</option>
            <option value="pending">Needs approval</option>
          </select></label>
          <div class="verse-list">${list || '<p class="small">No items match.</p>'}</div>
        </aside>
        <div>
          ${verse ? reviewUnit(verse, visible) : '<section class="card"><h2>No items match</h2><p>Choose another filter to see more.</p></section>'}
          <div class="review-bottom">
            <span class="small">${finalized ? "The manuscript contains a finalized snapshot." : `Approve every ${prose ? "item" : "verse"} before finalizing.`}</span>
            ${action(`${finalized ? "Update finalized" : "Finalize"} ${scope}`, "finalize",
              { disabled: approved !== units(chapter).length })}
          </div>
          ${glossaryPanel()}
        </div>
      </div>`;
  }

  function reviewUnit(verse, visible) {
    const prose = isTextSource();
    const item = decision(verse);
    const index = visible.indexOf(verse);
    const position = units(chapter).indexOf(verse);
    const previous = units(chapter)[position - 1];
    const next = units(chapter)[position + 1];
    return `<section class="card">
      <div class="section-heading"><h2>${prose ? unitLabel(verse) : `${escape(chapter.title)}:${verse.number}`}</h2>
        <div>${action("←", "previous", { secondary: true, disabled: index === 0 })}
          ${action("→", "next", { secondary: true, disabled: index === visible.length - 1 })}</div>
      </div>
      <div class="divider"></div>
      <div class="reading-columns">
        <div><h3>Source</h3><p class="source">${escape(verse.source)}</p></div>
        <div><label for="draft"><strong>Editable draft</strong> · ${escape(item.basis || (hasSampleDraft() && verse.primary ? "Ministral" : "Manual draft"))}</label>
          <textarea id="draft" spellcheck="true">${escape(item.text)}</textarea>
          <div id="save-status" class="small">${storageAvailable ? "Edits are saved in this browser." : "Browser storage is unavailable. Edits last until this page closes."}</div>
        </div>
      </div>
      ${focusNote(verse) ? `<p class="flag">${escape(focusNote(verse))}</p>` : ""}
      <div id="term-flags"></div>
      <div id="glossary-flags"></div>
      ${hasSampleDraft() && verse.alternate ? `<details><summary>Alternate draft · Gemma</summary>
        <p>${escape(verse.alternate)}</p>${action("Use alternate text", "alternate", { secondary: true })}</details>` : ""}
      ${previous || next ? `<details><summary>${prose ? "Neighboring source text" : "Neighboring source verses"}</summary>
        ${[previous, next].filter(Boolean).map((entry) => `<p><strong>${entry.number}</strong> ${escape(entry.source)}</p>`).join("")}</details>` : ""}
      <div class="actions">
        ${action(prose ? (verse.heading ? "Approve heading" : "Approve paragraph") : "Approve verse", "approve")}
        ${action("Needs revision", "revise", { secondary: true })}
        ${action("Suggest glossary entry", "suggest-glossary", { secondary: true })}
      </div>
      <p id="review-feedback" class="small" role="status">${escape(feedback)}</p>
    </section>`;
  }

  function updateFlags() {
    const verse = selectedUnit();
    const box = main.querySelector("#term-flags");
    if (!box) return;
    const item = decision(verse);
    main.querySelector('[data-action="approve"]').disabled = !item.text.trim();
    const glossary = glossaryFlags(verse.source, item.text);
    main.querySelector("#glossary-flags").innerHTML = glossary.length ? `<div class="flag">
      <strong>Glossary wording</strong><ul>${glossary.map((entry) => `<li>
        ${entry.kind === "required" ? "Required" : "Preferred"} · ${escape(entry.source)} → ${escape(entry.preferred)}</li>`).join("")}</ul>
      <p>You can edit the draft or approve it as written.</p></div>` : "";
    if (isTextSource()) return;
    const flags = item.text.trim() ? termFlags(verse.source, item.text) : [];
    const guidance = item.status === "approved"
      ? "You approved this wording as written."
      : "You can edit the draft or approve it as written.";
    box.innerHTML = flags.length
      ? `<div class="flag"><strong>Protected wording</strong><ul>${flags.map((flag) =>
        `<li>${escape(flag.phrase)} · source ${flag.source}, draft ${flag.draft}</li>`).join("")}</ul><p>${guidance}</p></div>`
      : item.text.trim() ? '<p class="small clean">Protected wording counts match. Check each occurrence in context.</p>' : "";
  }

  function finalizedChapters() {
    return currentSource().books.flatMap((book) => book.chapters.flatMap((entry) => {
      const snapshot = state.reviewData[chapterKey(book.number, entry.number)]?.finalized;
      return snapshot ? [{ book, chapter: entry, snapshot }] : [];
    }));
  }

  function checkScope(kind, chapters = finalizedChapters()) {
    const book = findBook(manuscriptBookNumber ?? state.reviewBook);
    const source = currentSource();
    const scopedBooks = kind === "book" ? [book] : source.books;
    const coverage = chapters.filter((entry) => scopedBooks.includes(entry.book));
    const signature = coverage.map(({ book: entryBook, chapter: entry, snapshot }) =>
      [entryBook.number, entry.number, snapshot.revision].join("/")).join(",");
    return {
      key: [source.id, currentTarget().id, kind, kind === "book" ? book.number : "all"].join("/"),
      coverage,
      signature,
      total: scopedBooks.reduce((count, entry) => count + entry.chapters.length, 0),
      label: kind === "book" ? book.title : "Manuscript",
    };
  }

  function findingExcerpt(book, entry, unit, approved) {
    const label = isTextSource() ? `${entry.title} · ${unitLabel(unit)}` : `${book.title} ${entry.number}:${unit.number}`;
    return { book: book.number, chapter: entry.number, unit: unit.number, label, source: unit.source, text: approved.text };
  }

  function manuscriptFindings(coverage) {
    const findings = [];
    const repeated = new Map();
    const checkTerms = !isTextSource() && currentSource().locale.toLowerCase().split("-")[0] === "en" &&
      currentTarget().locale.toLowerCase().split("-")[0] === "en";
    for (const { book, chapter: entry, snapshot } of coverage) {
      const approvedByNumber = new Map(units(snapshot).map((unit) => [unit.number, unit]));
      for (const unit of units(entry)) {
        const approved = approvedByNumber.get(unit.number);
        if (!approved) continue;
        if (checkTerms) {
          const flags = termFlags(unit.source, approved.text);
          if (flags.length) {
            findings.push({ title: "Protected wording differs", detail: flags.map((flag) =>
              `${flag.phrase} appears ${flag.source} time(s) in the source and ${flag.draft} in the approved text.`).join(" "),
              examples: [findingExcerpt(book, entry, unit, approved)] });
          }
        }
        if (unit.heading) continue;
        const phrase = unit.source.trim().replace(/\s+/g, " ").toLowerCase();
        if (phrase.length < 12) continue;
        const group = repeated.get(phrase) || [];
        group.push(findingExcerpt(book, entry, unit, approved));
        repeated.set(phrase, group);
      }
    }
    for (const examples of repeated.values()) {
      const variants = new Map();
      for (const example of examples) {
        const wording = example.text.trim().replace(/\s+/g, " ");
        if (!variants.has(wording)) variants.set(wording, example);
      }
      const sections = new Set(examples.map((example) => `${example.book}/${example.chapter}`));
      if (variants.size > 1 && sections.size > 1) {
        findings.push({ title: "Repeated source wording varies", detail: "Compare the approved wording for the same source text across sections.",
          examples: [...variants.values()] });
      }
    }
    return findings;
  }

  function checkResults(kind, scope) {
    const result = state.manuscriptChecks[scope.key];
    if (!result) return "";
    const open = result.findings.filter((finding) => !finding.decision || finding.decision === "follow-up").length;
    return `<section class="check-results">
      <h3>${kind === "book" ? "Book" : "Global"} findings · ${escape(scope.label)}</h3>
      <p class="small">${result.count} of ${result.total} finalized ${isTextSource() ? "sections" : "chapters"} checked · ${open} to review</p>
      ${result.signature !== scope.signature ? '<p class="flag">The finalized text has changed. Run this check again for current findings.</p>' : ""}
      ${result.findings.length ? result.findings.map((finding, index) => `<details class="finding">
        <summary>${escape(finding.title)} · ${escape(finding.examples[0].label)} ·
          ${finding.decision === "keep" ? "Kept as written" : finding.decision === "follow-up" ? "Needs follow-up" : "Pending"}</summary>
        <p>${escape(finding.detail)}</p>
        ${finding.examples.map((example, exampleIndex) => `<div class="finding-example">
          <strong>${escape(example.label)}</strong>
          <p><strong>Source</strong><br>${escape(example.source)}</p>
          <p><strong>Approved snapshot</strong><br>${escape(example.text)}</p>
          <button type="button" class="button secondary" data-action="open-finding" data-kind="${kind}"
            data-finding="${index}" data-example="${exampleIndex}">Open in Review</button></div>`).join("")}
        <div class="actions">
          <button type="button" class="button secondary" data-action="keep-finding" data-kind="${kind}" data-finding="${index}">Keep as written</button>
          <button type="button" class="button secondary" data-action="follow-finding" data-kind="${kind}" data-finding="${index}">Needs follow-up</button>
        </div>
      </details>`).join("") : '<p class="small">No findings from the checks run on this selection.</p>'}
    </section>`;
  }

  function manuscriptReview(chapters) {
    const book = checkScope("book", chapters);
    const global = checkScope("global", chapters);
    const scopeName = isTextSource() ? "section" : "chapter";
    return `<section class="card project-card manuscript-checks" aria-label="Book and global checks">
      <h2>Book and global checks</h2>
      <p class="small">Checks use finalized ${scopeName}s for the selected source and translation target. The prototype compares repeated wording${isTextSource() ? "" : " and checks protected wording for English-to-English scripture"}.</p>
      <label class="form-field">Book to check<select id="manuscript-review-book">${bookOptions(findBook(manuscriptBookNumber ?? state.reviewBook).number)}</select></label>
      <div class="actions">
        <div>${action("Run book check", "run-book-check", { disabled: !book.coverage.length })}
          <p class="small">${book.coverage.length} / ${book.total} finalized</p></div>
        <div>${action("Run global check", "run-global-check", { disabled: !global.coverage.length })}
          <p class="small">${global.coverage.length} / ${global.total} finalized</p></div>
      </div>
      ${checkResults("book", book)}
      ${checkResults("global", global)}
    </section>`;
  }

  function runManuscriptCheck(kind) {
    const scope = checkScope(kind);
    if (!scope.coverage.length) return;
    if (state.manuscriptChecks[scope.key]?.signature !== scope.signature) {
      state.manuscriptChecks[scope.key] = {
        signature: scope.signature, count: scope.coverage.length, total: scope.total,
        findings: manuscriptFindings(scope.coverage),
      };
      save();
    }
    const count = state.manuscriptChecks[scope.key].findings.length;
    notice.textContent = `${kind === "book" ? "Book" : "Global"} check complete. ${count} finding(s).`;
    render();
    main.querySelector(`[data-action="run-${kind}-check"]`)?.focus();
  }

  function reviewFinding(button) {
    const scope = checkScope(button.dataset.kind);
    const finding = state.manuscriptChecks[scope.key]?.findings[Number(button.dataset.finding)];
    if (!finding) return;
    if (button.dataset.action === "open-finding") {
      const example = finding.examples[Number(button.dataset.example)];
      if (!example) return;
      chooseReview(example.book, example.chapter);
      selected = example.unit;
      filter = "all";
      save();
      navigate("review");
      return;
    }
    finding.decision = button.dataset.action === "keep-finding" ? "keep" : "follow-up";
    save();
    notice.textContent = finding.decision === "keep" ? "Finding marked keep as written." : "Finding marked needs follow-up.";
    render();
    const updated = main.querySelector(`[data-action="${button.dataset.action}"][data-kind="${button.dataset.kind}"][data-finding="${button.dataset.finding}"]`);
    if (updated) {
      updated.closest("details").open = true;
      updated.focus();
    }
  }

  function manuscript() {
    const source = currentSource();
    const chapters = finalizedChapters();
    const total = source.books.reduce((count, book) => count + book.chapters.length, 0);
    const prose = isTextSource(source);
    return heading("Manuscript", `Preview and export the saved, human-approved ${prose ? "sections" : "chapters"}.`, source.title) +
      `<section class="card project-card">
        <div class="section-heading"><h2>Approved ${prose ? "sections" : "chapters"}</h2>
          <span class="small">${chapters.length} of ${total} finalized</span></div>
        <div class="fields form-field">
          <label>Source<select id="manuscript-source">${sourceOptions()}</select></label>
          <label>Translate to<select id="manuscript-target">${targetOptions()}</select></label>
        </div>
        ${chapters.length ? `<div class="actions">${action("Export Markdown", "export")}</div>
          ${chapters.map(({ chapter: entry, snapshot }) => `<details ${chapters.length === 1 || entry === chapter ? "open" : ""}>
            <summary>${escape(entry.title)} · snapshot ${snapshot.revision}</summary>
            <article class="manuscript-copy">
              ${units(snapshot).map((unit, index) => {
                const content = escape(unit.text);
                if (!prose) return `<p><sup>${unit.number}</sup>${content}</p>`;
                return entry.units[index].heading ? `<h3>${content}</h3>` : `<p>${content}</p>`;
              }).join("")}
            </article></details>`).join("")}`
          : `<p class="muted">Finalize a ${prose ? "section" : "chapter"} in Review to add it to the manuscript.</p>`}
        <div class="actions">${action("Open review", "sample", { secondary: Boolean(chapters.length) })}</div>
      </section> ${manuscriptReview(chapters)}`;
  }

  function render({ focus = false } = {}) {
    for (const button of document.querySelectorAll("nav [data-screen]")) {
      if (button.dataset.screen === screen) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    main.innerHTML = { translate, review, manuscript }[screen]();
    if (screen === "translate") {
      main.querySelector("#profile").value = state.profile;
      updateRun();
    } else if (screen === "review") {
      main.querySelector("#filter").value = filter;
      const arrows = main.querySelectorAll('[data-action="previous"], [data-action="next"]');
      for (const button of arrows) button.setAttribute("aria-label", `${button.dataset.action} ${isTextSource() ? "review item" : "verse"}`);
      updateFlags();
    }
    if (focus) main.querySelector("h1")?.focus();
  }

  function navigate(target) {
    screen = target;
    feedback = "";
    if (location.hash !== `#${target}`) location.hash = target;
    render({ focus: true });
  }

  function record(text, status, basis) {
    reviewData().decisions[selected] = { text, status, basis };
    save();
  }

  function report(message) {
    feedback = message;
    notice.textContent = message;
  }

  document.querySelector("nav").addEventListener("click", (event) => {
    const button = event.target.closest("[data-screen]");
    if (button) navigate(button.dataset.screen);
  });

  window.addEventListener("hashchange", () => {
    const target = location.hash.slice(1);
    if (["translate", "review", "manuscript"].includes(target) && target !== screen) navigate(target);
  });

  main.addEventListener("change", (event) => {
    const field = event.target;
    if (field.id === "source-file") {
      void importSource(field.files[0]);
      return;
    }
    if (["translate-source", "review-source", "manuscript-source"].includes(field.id)) {
      resetSource(field.value);
    } else if (field.id === "book") {
      const book = findBook(Number(field.value));
      state.book = book.number;
      state.first = state.last = book.chapters[0].number;
    } else if (field.id === "chapter") {
      state.first = Number(field.value);
      state.last = Math.max(state.last, state.first);
    } else if (field.id === "end-chapter") {
      state.last = Number(field.value);
    } else if (field.id === "review-book") {
      chooseReview(Number(field.value));
    } else if (field.id === "review-chapter") {
      chooseReview(state.reviewBook, Number(field.value));
    } else if (["translate-target", "review-target", "manuscript-target"].includes(field.id)) {
      state.targetId = field.value;
    } else if (field.id === "manuscript-review-book") {
      manuscriptBookNumber = Number(field.value);
    } else if (field.id === "profile") {
      state.profile = event.target.value;
      save();
      updateRun();
      return;
    } else if (field.id === "filter") {
      filter = field.value;
    } else {
      return;
    }
    feedback = "";
    save();
    render();
    main.querySelector(`#${field.id}`)?.focus();
  });

  main.addEventListener("input", (event) => {
    if (event.target.id !== "draft") return;
    const verse = selectedUnit();
    record(event.target.value, "edited", decision(verse).basis);
    main.querySelector("#approval-count").textContent = `${approvalCount()} of ${units(chapter).length} approved`;
    main.querySelector('[data-action="finalize"]').disabled = true;
    main.querySelector("#review-feedback").textContent = "";
    feedback = "";
    const queueItem = main.querySelector(`[data-verse="${selected}"]`);
    if (queueItem) {
      queueItem.dataset.status = "edited";
      queueItem.querySelector("span").textContent = "Edited";
    }
    updateFlags();
  });

  function moveVerse(direction) {
    const visible = units(chapter).filter(matchFilter);
    const index = visible.findIndex((verse) => verse.number === selected);
    selected = visible[index + direction]?.number ?? selected;
    feedback = "";
    render();
    focusVerse();
  }

  function focusVerse() {
    main.querySelector(`[data-verse="${selected}"]`)?.focus();
  }

  function exportMarkdown() {
    const chapters = finalizedChapters();
    const prose = isTextSource();
    const content = chapters.flatMap(({ chapter: entry, snapshot }) => {
      if (!prose) return [`## ${entry.title}`, ...units(snapshot).map((unit) => `**${unit.number}.** ${unit.text}`)];
      return units(snapshot).map((unit, index) =>
        entry.units[index].heading ? `## ${unit.text.trim()}` : unit.text);
    });
    const body = [`# ${currentSource().title} · ${currentTarget().label}`, ...content].join("\n\n") + "\n";
    const url = URL.createObjectURL(new Blob([body], { type: "text/markdown;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `translation-studio-${currentTarget().id}-approved.md`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 500);
  }

  main.addEventListener("pointerdown", (event) => {
    if (event.target.closest('[data-action="suggest-glossary"]')) glossarySelection = glossaryTextSelection();
  });

  main.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.id !== "glossary-form") return;
    event.preventDefault();
    const source = form.elements.source.value.trim();
    const preferred = form.elements.preferred.value.trim();
    const kind = form.elements.kind.value;
    const entries = glossaryEntries();
    const duplicate = entries.some((entry) => ["pending", "approved"].includes(entry.status) &&
      normalizedPhrase(entry.source).toLowerCase() === normalizedPhrase(source).toLowerCase() &&
      entry.preferred === preferred && entry.kind === kind);
    if (!source || !preferred || duplicate) {
      main.querySelector("#glossary-error").textContent = duplicate
        ? "This glossary entry already exists." : "Enter both a source phrase and preferred wording.";
      return;
    }
    const key = [currentSource().id, currentTarget().id].join("/");
    state.glossary[key] = [...entries, { id: crypto.randomUUID(), source, preferred, kind, status: "pending" }];
    save();
    report("Glossary suggestion saved. Approve the rule to use it in Review.");
    render();
    main.querySelector('#review-glossary [data-action="approve-glossary"]')?.focus();
  });

  function decideGlossaryEntry(button) {
    const entries = glossaryEntries();
    const entry = entries.find((candidate) => candidate.id === button.dataset.entry && candidate.status === "pending");
    if (!entry) return;
    if (button.dataset.action === "approve-glossary") {
      const source = normalizedPhrase(entry.source).toLowerCase();
      for (const prior of entries) {
        if (prior.status === "approved" && normalizedPhrase(prior.source).toLowerCase() === source) {
          prior.status = "superseded";
        }
      }
      entry.status = "approved";
      report("Glossary rule approved for this source and translation target.");
    } else {
      entry.status = "dismissed";
      report("Glossary suggestion dismissed.");
    }
    save();
    render();
    main.querySelector("#review-glossary h2").setAttribute("tabindex", "-1");
    main.querySelector("#review-glossary h2").focus();
  }

  main.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.verse) {
      selected = Number(button.dataset.verse);
      feedback = "";
      render();
      focusVerse();
      return;
    }

    const verse = selectedUnit();
    const item = verse ? decision(verse) : null;
    switch (button.dataset.action) {
      case "start": {
        const chapters = selectedChapters().map(({ number, title }) => ({ number, title }));
        if (!chapters.length) return;
        const target = currentTarget();
        state.run = { profile: state.profile, sourceId: currentSource().id, book: state.book,
          targetId: target.id, targetLabel: target.label, targetLocale: target.locale, readingLevel: target.readingLevel ?? null,
          chapters, startedAt: Date.now(), elapsed: 0,
          duration: chapters.length * (state.profile === "standard" ? 22000 : 36000) };
        save();
        break;
      }
      case "pause":
        state.run.elapsed += Date.now() - state.run.startedAt;
        state.run.startedAt = null;
        save();
        break;
      case "resume":
        state.run.startedAt = Date.now();
        save();
        break;
      case "review-run":
        if (state.run.sourceId && state.run.sourceId !== state.sourceId) resetSource(state.run.sourceId);
        state.targetId = state.run.targetId || sampleTarget;
        chooseReview(state.run.book, state.run.chapters?.[0]?.number);
        save();
        navigate("review");
        return;
      case "review-selection":
        chooseReview(state.book, state.first);
        save();
        navigate("review");
        return;
      case "sample":
        navigate("review");
        return;
      case "previous":
        moveVerse(-1);
        return;
      case "next":
        moveVerse(1);
        return;
      case "suggest-glossary":
        showGlossaryForm();
        return;
      case "cancel-glossary":
        main.querySelector("#glossary-form").reset();
        main.querySelector("#glossary-error").textContent = "";
        main.querySelector("#glossary-form").hidden = true;
        main.querySelector('[data-action="suggest-glossary"]')?.focus();
        return;
      case "approve-glossary":
      case "dismiss-glossary":
        decideGlossaryEntry(button);
        return;
      case "alternate":
        record(verse.alternate, "edited", "Gemma");
        report("Gemma’s draft is now in the editor.");
        render();
        main.querySelector("#draft").focus();
        return;
      case "approve": {
        if (!item.text.trim()) return;
        const queue = units(chapter).filter(matchFilter);
        const index = queue.indexOf(verse);
        const next = index === -1 ? undefined : queue[index + 1];
        record(item.text, "approved", item.basis);
        report(`${unitLabel(verse)} approved.`);
        if (next) selected = next.number;
        render();
        if (main.querySelector(`[data-verse="${selected}"]`)) focusVerse();
        else main.querySelector('[data-action="finalize"]:enabled')?.focus();
        return;
      }
      case "revise":
        record(item.text, "needs_revision", item.basis);
        report(`${unitLabel(verse)} marked for revision.`);
        render();
        focusVerse();
        return;
      case "finalize":
        if (approvalCount() !== units(chapter).length) return;
        reviewData().finalized = { revision: (reviewData().finalized?.revision || 0) + 1,
          units: units(chapter).map((entry) => ({ number: entry.number, text: decision(entry).text })) };
        save();
        navigate("manuscript");
        return;
      case "run-book-check":
        runManuscriptCheck("book");
        return;
      case "run-global-check":
        runManuscriptCheck("global");
        return;
      case "open-finding":
      case "keep-finding":
      case "follow-finding":
        reviewFinding(button);
        return;
      case "export":
        if (finalizedChapters().length) exportMarkdown();
        return;
      default:
        return;
    }
    updateRun();
  });

  chooseReview(state.reviewBook, state.reviewChapter);
  const initial = location.hash.slice(1);
  if (["translate", "review", "manuscript"].includes(initial)) screen = initial;
  render();
  setInterval(updateRun, 250);
})();
