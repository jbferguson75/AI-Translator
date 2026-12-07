(function liveView() {
  "use strict";
  window.studioApi = async (action, data = {}) => {
    const response = await fetch(`/api/${action}`, { method: "POST",
      headers: {"Content-Type":"application/json"}, body: JSON.stringify(data) });
    if (action === "catalog" && [404,501].includes(response.status)) return null;
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    return result;
  };
  window.startLiveStudio = (catalog, targets) => {
    const main = document.querySelector("#main");
    const api = window.studioApi;
    const key = "translation-studio-live-v1";
    let saved = { versions: {}, edits: {}, suggestions: {}, findings: {} };
    try { saved = {...saved,...JSON.parse(localStorage.getItem(key) || "{}")}; } catch {}
    function save() {
      try { localStorage.setItem(key,JSON.stringify(saved)); }
      catch { message = "Could not save local drafts in browser storage."; }
    }
    const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
    const button = (text, action, disabled=false, secondary=false) =>
      `<button type="button" class="button${secondary?" secondary":""}" data-live="${action}"${disabled?" disabled":""}>${text}</button>`;
    const field = (label,id,choices,value,disabled=false) => `<label>${label}<select id="${id}"${disabled?" disabled":""}>
      ${choices.map(([id,label])=>`<option value="${esc(id)}"${id===value?" selected":""}>${esc(label)}</option>`).join("")}</select></label>`;
    const nav = document.querySelector("nav");
    nav.insertAdjacentHTML("beforeend", '<button type="button" data-screen="settings"><span aria-hidden="true">⚙</span> Settings</button>');
    const pages = ["translate","review","manuscript","settings"];
    let screen = pages.includes(location.hash.slice(1)) ? location.hash.slice(1) : "translate";
    let documentId = catalog.documents.find(d=>d.id===saved.document)?.id || catalog.documents[0]?.id;
    let targetId = targets.find(t=>t.id===saved.target)?.id || targets[0].id;
    let sections=[], book="", first, last, sectionId, review, versions, versionId, alternateId, cursor=0, manuscript=[];
    let profile="standard", job=catalog.job, message="", busy=false, generation=0, bookCheck="", reviewFilter="all";
    let selectedGlossaryText="";
    let studioSettings, modelSelection;
    const source = () => catalog.documents.find(d=>d.id===documentId);
    const target = () => targets.find(t=>t.id===targetId);
    const scope = () => ({document:documentId,target:targetId,section:sectionId});
    const storageScope = () => `${documentId}/${targetId}`;
    const versionKey = () => `${storageScope()}/${sectionId}`;
    const current = () => review?.items[cursor];
    const draftKey = (entry) => `${versionId}/${entry.id}`;
    const draft = (entry) => saved.edits[draftKey(entry)] ?? entry.proposal ?? entry.text;
    const bookSections = () => sections.filter(s=>(s.book || "")===book);
    const books = () => [...new Set(sections.map(s=>s.book).filter(Boolean))];
    const targetOptions = () => targets.map(t=>[t.id,t.label]);
    const versionOptions = () => (versions?.versions || []).map(v=>[v.id,`v${v.number} · ${v.model} · ${v.kind.replace(/_/g," ").toLowerCase()}`]);
    const active = () => ["running","cancelling"].includes(job?.status);
    const suggestions = () => saved.suggestions[storageScope()] || [];
    document.querySelector(".sidebar-foot").innerHTML =
      '<span></span> Connected to database<p><a class="studio-demo-link" href="?demo=1">Open demo workspace</a></p>';

    function selectors(disabled=false) {
      return `<div class="fields">${field("Source","live-document",catalog.documents.map(d=>[d.id,d.title]),documentId,disabled)}
        ${field("Translate to","live-target",targetOptions(),targetId,disabled)}</div>`;
    }
    const modelLabel = model => model.id===model.tag ? model.tag : `${model.id} · ${model.tag}`;
    const selectedTag = (provider, alias) => provider.models.find(model=>model.id===alias)?.tag ?? alias;

    function settingsScreen() {
      if (!studioSettings) return `<section class="card"><p>Studio could not load the model configuration.</p></section>`;
      const modelField = (label, role, provider) => field(label, `live-model-${role}`,
        [["","Choose a model"],...provider.models.map(model=>[model.id,
          `${modelLabel(model)}${model.installed===false?" (missing from Ollama)":""}`])], modelSelection[role]);
      const connection = (label, provider) => `<li>
        <strong>${label}</strong><code>${esc(provider.endpoint)}</code>
        <span>${provider.reachable==null?"Not checked":provider.reachable?"Connected":"Unreachable"}</span>
      </li>`;
      const complete = Object.values(modelSelection).every(Boolean);
      return `<div class="split"><section class="card"><h2>Workflow models</h2>
        <form id="live-model-settings">
          <div class="fields form-field">${modelField("Primary writer","primary",studioSettings.writers)}
          ${modelField("Alternate writer","alternate",studioSettings.writers)}</div>
          <div class="form-field">${modelField("Judge","judge",studioSettings.judge)}</div>
          <div class="actions"><button type="submit" class="button"${complete?"":" disabled"}>Save models</button></div>
        </form></section>
        <section class="card"><h2>Ollama connections</h2>
          <ul class="connection-list">${connection("Writers",studioSettings.writers)}${connection("Judge",studioSettings.judge)}</ul>
          <div class="actions">${button("Check connections","check-models",false,true)}</div>
          <p class="small">Checking lists installed models on the configured endpoints.</p>
        </section></div>`;
    }

    function modelSummary() {
      if (!studioSettings) return "";
      const {selection,writers,judge} = studioSettings;
      if (!Object.values(selection).every(Boolean)) return "";
      return `<p class="small">Primary ${esc(selectedTag(writers,selection.primary))} ·
        Alternate ${esc(selectedTag(writers,selection.alternate))} · Judge ${esc(selectedTag(judge,selection.judge))}</p>`;
    }
    function translate() {
      const available = bookSections();
      const start = available.findIndex(s=>s.id===first);
      const end = available.findIndex(s=>s.id===last);
      const scopeSize = available.slice(start,end+1).reduce((count,s)=>count+s.count,0);
      return `<div class="split"><section class="card"><h2>Translation selection</h2>
        ${source()?selectors(active()):'<p>Import a source to get started.</p>'}
        ${books().length?`<div class="form-field">${field("Book","live-book",books().map(b=>[b,b]),book,active())}</div>
          <div class="fields form-field">${field("From chapter","live-first",available.map(s=>[s.id,s.title]),first,active())}
          ${field("Through chapter","live-last",available.slice(Math.max(0,start)).map(s=>[s.id,s.title]),last,active())}</div>`:""}
        ${source()?`${modelSummary()}<div class="form-field">${field("Workflow","live-profile",[["standard","Standard"],["comparison","Full comparison"]],profile,active())}</div>
          <p class="small">${scopeSize} ${books().length?"verses":"paragraph chunks"}</p><div class="actions">${button("Start translation","start",active()||!scopeSize)}</div>`:""}
        <details><summary>Import a source</summary><form id="live-import" class="form-field">
          ${field("Project","live-project", [["","New project"],...catalog.projects.map(p=>[p.id,p.name])],catalog.projects[0]?.id || "")}
          <label class="form-field">New project name<input type="text" name="projectName" maxlength="200"></label>
          <label class="form-field">Source locale (optional)<input type="text" name="locale" maxlength="35" placeholder="en"></label>
          <label class="form-field">Scripture JSON or plain text<input type="file" name="file" accept=".json,.txt" required></label>
          <div class="actions"><button type="submit" class="button">Import into database</button></div></form></details></section>
        <section class="card" id="live-progress" aria-label="Workflow progress"></section></div>`;
    }
    function formatDuration(seconds) {
      const total = Math.floor(seconds);
      const hours = Math.floor(total / 3600);
      const minutes = Math.floor(total / 60) % 60;
      const short = total % 60;
      return [hours && `${hours}h`, (hours || minutes) && `${minutes}m`, `${short}s`]
        .filter(Boolean).join(" ");
    }
    function renderProgress() {
      const box = main.querySelector("#live-progress");
      if (!box) return;
      if (!job) { box.innerHTML = "<h2>Workflow progress</h2><p class='small'>No Studio job has been started.</p>"; return; }
      const percent = Math.min(100, Math.round(job.completed / job.total * 100));
      const steps = job.steps || [];
      const models = job.request.models;
      const currentStep = steps.find(step=>step.status==="running");
      const timingLabel = active() ? "Elapsed" : job.status==="interrupted" ? "Recorded time" : "Total time";
      const timingsOpen = box.querySelector("#live-step-times")?.open ?? true;
      const logOpen = box.querySelector("#live-log")?.open;
      const listScroll = box.querySelector(".step-times")?.scrollTop ?? 0;
      box.innerHTML = `<div class="section-heading"><h2>Workflow progress</h2><strong class="percent">${percent}%</strong></div>
        <progress value="${percent}" max="100" aria-label="Completed stage progress"></progress>
        <p class="small" role="status">${esc(job.status)} · ${esc(job.message)}</p>
        <p class="small">${job.completed} of ${job.total} stages completed · ${esc(job.request.target.label)}</p>
        ${models?`<p class="small">Primary ${esc(models.primary.tag)} · Alternate ${esc(models.alternate.tag)} · Judge ${esc(models.judge.tag)}</p>`:""}
        ${job.elapsed_seconds!=null?`<p class="workflow-time"><strong>${timingLabel}</strong> ${formatDuration(job.elapsed_seconds)}
          ${currentStep?`<span>Current step ${formatDuration(currentStep.elapsed_seconds)}</span>`:""}</p>`:""}
        <div class="actions">${active()?button("Stop job","cancel",job.status==="cancelling",true):""}${job.selected.length?button("Open results in Review","results"):""}</div>
        ${steps.length?`<details id="live-step-times"${timingsOpen?" open":""}><summary>Step timings</summary>
          <ul class="step-times">${steps.map(step=>`<li><span>${esc(step.label)}</span>
            <span class="step-duration">${formatDuration(step.elapsed_seconds)}${step.status==="completed"?"":` · ${esc(step.status)}`}</span></li>`).join("")}</ul>
          </details>`:""}
        <details id="live-log"${logOpen?" open":""}><summary>Latest log output</summary>
          <pre class="job-log">${esc(job.tail.join("\n"))}</pre><p class="small">${esc(job.log)}</p></details>`;
      const list = box.querySelector(".step-times");
      if (list) list.scrollTop = listScroll;
    }

    function glossaryPanel() {
      return `<section class="card glossary-panel"><h2>Glossary</h2><p class="small">Approved entries go to the project glossary for these languages.</p>
        <form id="live-glossary" hidden><div class="fields"><label>Source phrase<input name="source" type="text" maxlength="250" required></label>
          <label>Preferred wording<input name="preferred" type="text" maxlength="250" required></label></div>
          ${field("Wording rule","live-rule-kind",[["preferred","Preferred"],["required","Required"]],"preferred")}
          <div class="actions"><button class="button" type="submit">Save suggestion</button>${button("Cancel","cancel-suggestion",false,true)}</div></form>
        <ul class="glossary-entries">${suggestions().map((e,i)=>`<li><div><strong>${esc(e.source)} → ${esc(e.preferred)}</strong><p class="small">Suggestion · ${esc(e.kind)}</p></div>
          <button class="button" type="button" data-glossary="${i}">Approve rule</button></li>`).join("")}
          ${(review?.glossary || []).map(e=>`<li><div><strong>${esc(e.source)} → ${esc(e.preferred)}</strong><p class="small">Approved · ${esc(e.kind)}</p></div></li>`).join("")}</ul></section>`;
    }
    const clean = (text) => text.normalize("NFC").trim().replace(/\s+/g," ");
    function glossaryWarnings(item) {
      const rules=[...review.glossary];
      if(source().kind==="scripture" && source().locale==="en" && target().locale==="en") {
        for(const word of ["Lord God Almighty","Lord","God"]) if (!rules.some(e=>e.source===word))
          rules.push({source:word,preferred:word,kind:"required"});
      }
      const count=(text,phrase,exact=false)=>{
        const literal=clean(phrase).replace(/[.*+?^${}()|[\]\\]/g,"\\$&");
        return (clean(text).match(new RegExp(`(?<![\\p{L}\\p{N}_])${literal}(?![\\p{L}\\p{N}_])`,exact?"gu":"giu")) || []).length;
      };
      return rules.filter(e=>{
        const occurrences=count(item.source,e.source);
        if(!occurrences)return false;
        const found=count(draft(item),e.preferred,e.kind==="required");
        return e.source===e.preferred ? found!==occurrences : !found;
      });
    }
    function isFlagged(item) {
      return Boolean(item.findings?.length || glossaryWarnings(item).length);
    }
    function matchesReviewFilter(item) {
      if (reviewFilter==="flagged") return isFlagged(item);
      if (reviewFilter==="pending") return item.status!=="approved";
      return true;
    }
    function renderGlossaryFlags() {
      const box=main.querySelector("#live-glossary-flags"), item=current();
      if (!box || !item) return;
      const flags=glossaryWarnings(item);
      box.innerHTML=flags.length?`<div class="flag"><strong>Glossary wording</strong><ul>${flags.map(e=>`<li>${esc(e.source)} → ${esc(e.preferred)}</li>`).join("")}</ul>You can approve the draft as written.</div>`:"";
    }
    function reviewScreen() {
      const visible=(review?.items || []).filter(matchesReviewFilter);
      if(visible.length && !visible.includes(current())) cursor=review.items.indexOf(visible[0]);
      const item=visible.length ? current() : null;
      const complete=review?.items.length && review.items.every(e=>e.status==="approved" && saved.edits[draftKey(e)]==null);
      const emptyMessage=reviewFilter==="flagged" ? "No flagged items in this version." : "No items need approval.";
      return (source()?`<section class="card">${selectors()}<div class="fields form-field">
        ${field("Chapter or section","live-section",sections.map(s=>[s.id,s.title]),sectionId)}
        ${field("Show","live-filter",[["all","All items"],["flagged","Flagged only"],["pending","Needs approval"]],reviewFilter)}</div>
        <div class="fields form-field">${field("Version to review","live-version",versionOptions(),versionId)}
        ${field("Compare with","live-alternate",[["","No alternate"],...versionOptions().filter(([id])=>id!==versionId)],alternateId || "")}</div>
        ${review?.pass?'<p class="small">Review is pinned to the selected version.</p>':""}</section>`:"") +
        (review?.items.length?`<div class="review-grid form-field"><aside class="card queue"><h2>${source().kind==="text"?"Paragraphs":"Verses"}</h2>
          <p class="small">${review.items.filter(e=>e.status==="approved").length} of ${review.items.length} approved</p>
          <div class="verse-list">${visible.map(e=>`<button type="button" data-unit="${review.items.indexOf(e)}"${e===item?' aria-current="true"':""}>${esc(e.label)} <span>${esc(e.status.replace("_"," "))}</span></button>`).join("")}</div></aside>
          <div>${item?`<section class="card"><h2>${esc(item.label)}</h2><div class="divider"></div><div class="reading-columns">
            <div><h3>Source</h3><p class="source">${esc(item.source)}</p></div>
            <div><label for="live-draft">Editable draft</label><textarea id="live-draft">${esc(draft(item))}</textarea></div></div>
            ${item.findings?.length?`<div class="flag"><strong>Saved review findings</strong><ul>${item.findings.map(f=>`<li>${esc(f)}</li>`).join("")}</ul></div>`:""}
            <div id="live-glossary-flags"></div>
            ${item.speakerNotes?.length?`<details><summary>Speaker voice notes</summary>
              ${item.speakerNotes.map(note=>`<p><strong>${esc(note.speaker)}</strong> · ${esc(note.voice_note)}<br>
                <q>${esc(note.source_span)}</q></p>`).join("")}</details>`:""}
            ${item.alternate!=null?`<details><summary>Alternate wording</summary><p>${esc(item.alternate)}</p>${button("Use alternate text","use-alternate",false,true)}</details>`:""}
            <div class="actions">${button(source().kind==="text"?"Approve paragraph":"Approve verse","approve",!draft(item).trim())}
            ${button("Needs revision","revise",false,true)}${button("Suggest glossary entry","suggest",false,true)}</div></section>`:
            `<section class="card"><p role="status">${emptyMessage}</p></section>`}
            <div class="review-bottom"><span class="small">Finalize saves the approved section to the manuscript.</span>${button("Finalize section","finalize",!complete)}</div>
            ${glossaryPanel()}</div></div>`:'<section class="card form-field"><p>No complete draft covers this source and target. Start a translation from Translate.</p></section>');
    }

    function finalizedFor(kind) {
      return kind==="global" ? manuscript : manuscript.filter(s=>(s.book || "")===bookCheck);
    }
    const findingsKey=(kind)=>`${storageScope()}/${kind}/${kind==="book"?bookCheck:"all"}`;
    function runCheck(kind) {
      const entries=finalizedFor(kind), bySource=new Map();
      for(const section of entries) for(const item of section.items) {
        const key=clean(item.source).toLowerCase();
        if(key.length<12) continue;
        if(!bySource.has(key)) bySource.set(key,[]);
        bySource.get(key).push({...item,section:section.id});
      }
      const findings=[...bySource.values()].filter(items=>new Set(items.map(e=>e.section)).size>1 &&
        new Set(items.map(e=>clean(e.text))).size>1).map(items=>({items,status:"Pending"}));
      saved.findings[findingsKey(kind)]={snapshot:entries.map(e=>e.published).join(","),count:entries.length,findings};
      save();
    }
    function manuscriptScreen() {
      const checks=["book","global"].map(kind=>{
        const result=saved.findings[findingsKey(kind)];
        if(!result)return "";
        const stale=result.snapshot!==finalizedFor(kind).map(e=>e.published).join(",");
        return `<section class="check-results"><h3>${kind==="global"?"Global":"Book"} findings</h3>
          <p class="small">${result.count} finalized sections checked.</p>${stale?'<p class="flag">Finalized text changed. Run this check again.</p>':""}
          ${result.findings.map((finding,index)=>`<details class="finding"><summary>Repeated wording varies · ${finding.status}</summary>
            <p>${esc(finding.items[0].source)}</p>${finding.items.map(e=>`<p><strong>${esc(e.label)}</strong><br>${esc(e.text)}</p>`).join("")}
            <div class="actions"><button type="button" class="button secondary" data-check="${kind}" data-finding="${index}" data-decision="Kept as written">Keep as written</button>
            <button type="button" class="button secondary" data-check="${kind}" data-finding="${index}" data-decision="Needs follow-up">Needs follow-up</button></div></details>`).join("")
            || '<p class="small">No repeated wording differences found.</p>'}</section>`;
      }).join("");
      return `<section class="card project-card">${selectors()}<p>${manuscript.length} of ${sections.length} sections finalized.</p>
        ${manuscript.length?`<div class="actions">
          ${button("Export Markdown","export")}
          ${catalog.staticReaderExport?button("Export HTML reader","export-html",false,true):""}
        </div>`:""}
        ${manuscript.map(s=>`<details><summary>${esc(s.title)}</summary><article class="manuscript-copy">${s.items.map(e=>
          `<p>${e.verse!=null?`<sup>${esc(e.verse)}</sup>`:""}${esc(e.text)}</p>`).join("")}</article></details>`).join("")}</section>
        <section class="card project-card manuscript-checks"><h2>Book and global checks</h2><p class="small">Compare repeated wording in finalized text.</p>
        ${books().length?field("Book to check","live-check-book",books().map(b=>[b,b]),bookCheck):""}
        <div class="actions">${button("Run book check","book-check",!finalizedFor("book").length)}${button("Run global check","global-check",!manuscript.length)}</div>${checks}</section>`;
    }
    const content={translate,review:reviewScreen,manuscript:manuscriptScreen,settings:settingsScreen};
    const descriptions={
      translate:["Translate","Choose a source and target, then run the CLI workflow."],
      review:["Review","Choose a saved database version and compare it with the source."],
      manuscript:["Manuscript","Preview and export the finalized sections for this target."],
      settings:["Settings","Choose the models Studio uses for new translation runs."],
    };
    function render() {
      for(const nav of document.querySelectorAll("nav [data-screen]")) {
        if(nav.dataset.screen===screen) nav.setAttribute("aria-current","page");
        else nav.removeAttribute("aria-current");
      }
      const [name,description]=descriptions[screen];
      main.innerHTML=`<header class="page-heading"><div class="eyebrow">Database workspace</div><h1>${name}</h1><p>${description}</p></header>
        ${message?`<p class="flag" role="status">${esc(message)}</p>`:""}${content[screen]()}`;
      if(screen==="translate")renderProgress();
      if(screen==="review")renderGlossaryFlags();
    }
    async function perform(work) {
      if(busy)return;
      busy=true; generation+=1;
      try { await work(); } catch(error){ message=error.message; }
      finally { busy=false; render(); }
    }
    async function loadSections() {
      sections=documentId?await api("sections",{document:documentId}):[];
      const section=sections.find(s=>s.id===sectionId) || sections[0];
      sectionId=first=last=section?.id;
      book=bookCheck=section?.book || "";
    }
    async function loadItems() {
      review=versionId?await api("review",{...scope(),version:versionId,alternate:alternateId}):null;
      if(review?.pass){ saved.versions[versionKey()]=versionId; save(); }
    }
    async function loadReview() {
      versions=sectionId?await api("versions",scope()):null;
      const pinned=saved.versions[versionKey()];
      versionId=versions?.versions.some(v=>v.id===pinned)?pinned:versions?.primary;
      alternateId=versions?.alternate!==versionId?versions?.alternate:"";
      cursor=0; review=null;
      await loadItems();
    }
    async function go(page) {
      screen=page; message="";
      if(location.hash!==`#${page}`) history.pushState(null,"",`#${page}`);
      if(page==="settings" || page==="translate") {
        studioSettings=await api("settings");
        modelSelection={...studioSettings.selection};
      }
      if(page==="review")await loadReview();
      if(page==="manuscript")manuscript=documentId?await api("manuscript",scope()):[];
    }
    function remember() {
      saved.document=documentId; saved.target=targetId; saved.section=sectionId; save();
    }
    nav.addEventListener("click",event=>{
      const nav=event.target.closest("[data-screen]");
      if(nav)void perform(()=>go(nav.dataset.screen));
    });
    window.addEventListener("hashchange",()=>{
      const page=location.hash.slice(1)||"translate";
      if(page!==screen && pages.includes(page))void perform(()=>go(page));
    });
    main.addEventListener("change",event=>{
      const {id,value}=event.target;
      const role = id.startsWith("live-model-") ? id.slice("live-model-".length) : "";
      if (["primary","alternate","judge"].includes(role)) {
        modelSelection[role]=value;
        const submit=main.querySelector("#live-model-settings button[type=submit]");
        submit.disabled=!Object.values(modelSelection).every(Boolean);
        return;
      }
      if(!["live-document","live-target","live-section","live-book","live-first","live-last","live-profile","live-version",
        "live-alternate","live-filter","live-check-book"].includes(id))return;
      void perform(async()=>{
        message="";
        if(id==="live-document"){documentId=value;sectionId=undefined;await loadSections();}
        if(id==="live-target")targetId=value;
        if(id==="live-section"){sectionId=value;book=sections.find(s=>s.id===value).book||"";first=last=value;}
        if(id==="live-book"){book=value;first=last=bookSections()[0].id;}
        if(id==="live-last")last=value;
        if(id==="live-first"){first=value;const range=bookSections();if(range.findIndex(s=>s.id===first)>range.findIndex(s=>s.id===last))last=first;}
        if(id==="live-profile")profile=value;
        if(id==="live-filter")reviewFilter=value;
        if(id==="live-check-book")bookCheck=value;
        if(id==="live-version"){versionId=value;if(alternateId===value)alternateId="";saved.versions[versionKey()]=value;cursor=0;await loadItems();}
        if(id==="live-alternate"){alternateId=value;await loadItems();}
        remember();
        if(["live-document","live-target","live-section"].includes(id))await go(screen);
      });
    });
    main.addEventListener("input",event=>{
      if(event.target.id!=="live-draft" || !current())return;
      saved.edits[draftKey(current())]=event.target.value;
      save();
      main.querySelector('[data-live="approve"]').disabled=!event.target.value.trim();
      main.querySelector('[data-live="finalize"]').disabled=true;
      renderGlossaryFlags();
    });
    main.addEventListener("submit",event=>{
      const form=event.target; event.preventDefault();
      if(form.id==="live-model-settings")void perform(async()=>{
        studioSettings=await api("settings-save",modelSelection);
        modelSelection={...studioSettings.selection};
        message="Models saved for new runs.";
      });
      if(form.id==="live-import")void perform(async()=>{
        const file=form.elements.file.files[0];
        if(!file)return;
        if(file.size>12*1024*1024)throw Error("Choose a source file smaller than 12 MB.");
        const result=await api("import",{filename:file.name,text:await file.text(),project:form.querySelector("#live-project").value,
          projectName:form.elements.projectName.value,locale:form.elements.locale.value});
        catalog=await api("catalog");documentId=result.id;sectionId=undefined;
        await loadSections();remember();message=`Imported ${result.title} into the database.`;
      });
      if(form.id==="live-glossary")void perform(async()=>{
        const source=form.elements.source.value.trim(), preferred=form.elements.preferred.value.trim();
        if(!source||!preferred)throw Error("Enter both glossary phrases.");
        saved.suggestions[storageScope()]=[...suggestions(),{source,preferred,kind:form.querySelector("#live-rule-kind").value}];
        save(); message="Glossary suggestion saved.";
      });
    });
    main.addEventListener("pointerdown",event=>{
      if(!event.target.closest('[data-live="suggest"]'))return;
      const range=getSelection(), source=main.querySelector(".source");
      selectedGlossaryText=range && source?.contains(range.anchorNode) && source.contains(range.focusNode)?range.toString().trim():"";
    });
    function exportManuscript() {
      const body=[`# ${source().title} · ${target().label}`, ...manuscript.flatMap(part=>
        [...(part.book?[`## ${part.title}`]:[]),...part.items.map(e=>e.verse!=null?`**${e.verse}.** ${e.text}`:e.text)])].join("\n\n")+"\n";
      downloadFile(new Blob([body],{type:"text/markdown;charset=utf-8"}),`translation-studio-${targetId}.md`);
    }
    async function exportReader() {
      const response=await fetch("/api/export-html",{method:"POST",
        headers:{"Content-Type":"application/json"},body:JSON.stringify(scope())});
      if(!response.ok)throw Error((await response.json()).error);
      downloadFile(await response.blob(),`translation-reader-${targetId}.zip`);
      message="HTML reader downloaded. Extract the ZIP and open index.html.";
    }
    function downloadFile(blob,name) {
      const url=URL.createObjectURL(blob);
      const link=document.createElement("a");link.href=url;link.download=name;
      link.click();setTimeout(()=>URL.revokeObjectURL(url),500);
    }
    main.addEventListener("click",event=>{
      const clicked=event.target.closest("button");
      if(!clicked || busy)return;
      if(clicked.hasAttribute("data-unit")){cursor=Number(clicked.dataset.unit);render();return;}
      if(clicked.dataset.live==="suggest"){
        const form=main.querySelector("#live-glossary");
        form.hidden=false;form.elements.source.value=selectedGlossaryText.slice(0,250);
        form.elements[selectedGlossaryText?"preferred":"source"].focus();selectedGlossaryText="";return;
      }
      if(clicked.dataset.live==="cancel-suggestion"){main.querySelector("#live-glossary").hidden=true;return;}
      if(clicked.dataset.check){
        saved.findings[findingsKey(clicked.dataset.check)].findings[Number(clicked.dataset.finding)].status=clicked.dataset.decision;
        save();render();return;
      }
      if(clicked.hasAttribute("data-glossary")){void perform(async()=>{
        const index=Number(clicked.dataset.glossary);
        review.glossary=await api("glossary",{...scope(),...suggestions()[index]});
        suggestions().splice(index,1);save();message="Glossary rule saved to the database.";
      });return;}
      if(!clicked.dataset.live)return;
      void perform(async()=>{
        message="";
        const entry=current();
        switch(clicked.dataset.live){
          case "start":job=await api("start",{...scope(),first,last,profile});break;
          case "cancel":job=await api("cancel");break;
          case "check-models":studioSettings=await api("settings-check");break;
          case "results":
            documentId=job.request.document;targetId=job.request.target.id;sectionId=job.selected[0].section;
            await loadSections();remember();await go("review");break;
          case "use-alternate":saved.edits[draftKey(entry)]=entry.alternate;save();break;
          case "approve":
          case "revise":{
            const approved=clicked.dataset.live==="approve";
            await api("decide",{...scope(),version:versionId,chunk:entry.id,event:entry.event,
              status:approved?"approved":"needs_revision",text:draft(entry)});
            delete saved.edits[draftKey(entry)];saved.versions[versionKey()]=versionId;save();
            await loadItems();
            const next=review.items.findIndex((e,index)=>index>cursor&&matchesReviewFilter(e));
            if(approved&&next!==-1)cursor=next;
            message=approved?`${entry.label} approved in the database.`:`${entry.label} marked for revision.`;
            break;
          }
          case "finalize":await api("finalize",{...scope(),version:versionId});await go("manuscript");break;
          case "book-check":runCheck("book");break;
          case "global-check":runCheck("global");break;
          case "export":exportManuscript();break;
          case "export-html":await exportReader();break;
        }
      });
    });
    sectionId=saved.section;
    void perform(async()=>{await loadSections();await go(screen);});
    let checkingProgress=false;
    async function refreshProgress() {
      if(screen!=="translate" || document.hidden || busy || checkingProgress)return;
      const started=generation;
      checkingProgress=true;
      try{
        const latest=await api("progress");
        if(started!==generation || busy || screen!=="translate")return;
        const wasActive=active();
        const changed=job?.id!==latest?.id || job?.status!==latest?.status;
        job=latest;
        if(wasActive!==active())render();
        else if(changed || active())renderProgress();
      }catch{}
      finally{checkingProgress=false;}
    }
    async function pollProgress() {
      await refreshProgress();
      setTimeout(pollProgress,active()?2000:5000);
    }
    setTimeout(pollProgress,5000);
    document.addEventListener("visibilitychange",()=>void refreshProgress());

  };
})();
