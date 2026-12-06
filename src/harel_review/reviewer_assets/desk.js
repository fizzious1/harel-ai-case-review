(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const { context, documents, sources, findings, initial } = JSON.parse($("review-data").textContent);
  const form = $("feedback-form");
  const dialog = $("feedback-dialog");
  let activeFinding = initial;
  let activeRef = findings[initial].selected;
  let feedbackFinding;
  let trigger;
  let noticeTimer;
  const sourceLabel = src => src.title + " · p. " + src.page + ", passage " + src.passage;

  function displayPassage(node, ref, fallback, finding) {
    const formatted = (finding && $("marked:" + finding + ":" + ref)) || $("passage:" + ref);
    if (formatted) node.replaceChildren(formatted.content.cloneNode(true));
    else node.textContent = sources[ref]?.text ?? fallback;
  }

  function makeCitation(key, ref) {
    const src = sources[ref];
    if (!src) {
      const missing = document.createElement("span");
      missing.className = "missing";
      missing.textContent = "Unresolved reference · " + ref;
      return missing;
    }
    const a = document.createElement("a");
    a.className = "cite";
    a.href = src.url || "#source-panel";
    a.dataset.ref = ref;
    a.dataset.finding = key;
    a.textContent = sourceLabel(src);
    return a;
  }

  function showEvidence(key, ref, moveFocus = false) {
    const item = findings[key];
    if (!item) return;
    activeFinding = key;
    activeRef = ref;
    const src = sources[ref];
    $("source-title").textContent = src ? src.title : "Source unavailable";
    $("source-address").textContent = src ? src.filename + " · Page " + src.page + " · Passage " + src.passage : "";
    displayPassage($("source-text"), ref, "No indexed passage accompanies this finding.", key);
    const link = $("open-pdf");
    link.hidden = !src?.url;
    if (src?.url) link.href = src.url;
    else link.removeAttribute("href");
    const related = item.refs.filter(r => r !== ref);
    $("related-sources").hidden = !related.length;
    $("source-list").replaceChildren(...related.map(r => makeCitation(key, r)));
    $("source-finding").textContent = item.title;
    document.querySelectorAll(".mismatch-table a[data-ref]").forEach(citation => {
      if (citation.dataset.finding === key && citation.dataset.ref === ref) {
        citation.setAttribute("aria-current", "true");
      } else {
        citation.removeAttribute("aria-current");
      }
    });
    document.querySelectorAll("[data-item]").forEach(node => {
      node.classList.toggle("selected", node.dataset.item === key);
    });
    if (moveFocus) {
      const panel = $("source-panel");
      panel.focus({ preventScroll: true });
      if (matchMedia("(max-width: 850px)").matches || panel.getBoundingClientRect().bottom < 150) {
        panel.scrollIntoView({ block: "start" });
      }
    }
  }

  document.querySelectorAll("details.finding").forEach(node => {
    let wasOpen = node.open;
    node.addEventListener("toggle", () => {
      if (node.open && !wasOpen) showEvidence(node.dataset.item, findings[node.dataset.item].selected);
      wasOpen = node.open;
    });
  });

  document.addEventListener("click", event => {
    const cite = event.target.closest("a[data-ref]");
    if (cite && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      showEvidence(cite.dataset.finding, cite.dataset.ref, true);
      return;
    }
    const button = event.target.closest("button[data-feedback]");
    if (button) openFeedback(button);
  });
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  function selectTab(selected) {
    for (const tab of tabs) {
      const active = tab === selected;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      $(tab.getAttribute("aria-controls")).hidden = !active;
    }
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", event => {
      const next = {
        ArrowRight: (index + 1) % tabs.length,
        ArrowLeft: (index - 1 + tabs.length) % tabs.length,
        Home: 0, End: tabs.length - 1
      }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      selectTab(tabs[next]);
      tabs[next].focus();
    });
  });
  function openSection(hash) {
    const target = $(hash.slice(1));
    if (!target) return;
    const panel = target.closest('[role="tabpanel"]');
    if (panel) selectTab($(panel.getAttribute("aria-labelledby")));
    if (target.id === "overview") selectTab(tabs[0]);
    if (target.matches("details")) target.open = true;
  }
  document.querySelectorAll('a[href^="#"]:not([data-ref])').forEach(link => {
    link.addEventListener("click", () => openSection(link.hash));
  });
  selectTab(tabs[0]);
  window.addEventListener("hashchange", () => openSection(location.hash));
  openSection(location.hash);
  $("print").addEventListener("click", () => window.print());

  const mode = () => form.elements["source-mode"].value;
  const modeRadio = value => form.querySelector('input[name="source-mode"][value="' + value + '"]');
  const sourceEntries = Object.entries(sources);
  const pdfDocs = documents.filter(doc => /\.pdf$/i.test(doc.filename));
  const option = (text, value) => new Option(text, value);
  $("manual-doc").replaceChildren(...pdfDocs.map(doc => option(doc.filename, doc.filename)));

  function filterPassages(prefer) {
    const needle = $("source-search").value.trim().toLowerCase();
    const matching = sourceEntries.filter(([ref, src]) =>
      (ref + " " + sourceLabel(src) + " " + src.text).toLowerCase().includes(needle));
    const picker = $("source-picker");
    picker.replaceChildren(...matching.map(([ref, src]) => option(sourceLabel(src) + " · " + src.filename, ref)));
    if (matching.some(([ref]) => ref === prefer)) picker.value = prefer;
    if (!matching.length) picker.add(option("No matching passages", ""));
    displayPassage($("picked-text"), picker.value, "Try another search or enter the PDF location.");
  }

  function syncFields() {
    const indexed = mode() === "indexed", manual = mode() === "manual";
    $("indexed-fields").hidden = !indexed;
    $("manual-fields").hidden = !manual;
    $("source-picker").required = indexed;
    for (const id of ["manual-doc", "manual-page", "manual-quote"]) $(id).required = manual;
    const selectedDoc = pdfDocs.find(doc => doc.filename === $("manual-doc").value);
    if (selectedDoc?.page_count) $("manual-page").max = selectedDoc.page_count;
    else $("manual-page").removeAttribute("max");
    $("manual-page").disabled = !manual;
    $("manual-quote").disabled = !manual;
    const confirmed = $("observation").value === "confirmed";
    $("correction-label").textContent = confirmed ? "Reviewer note (optional)" : "What should the finding say?";
    $("correction").required = !confirmed;
    $("feedback-heading").textContent = confirmed ? "Confirm finding" : "Correct this finding";
    $("source-picker").setCustomValidity("");
    $("correction").setCustomValidity("");
    $("manual-quote").setCustomValidity("");
  }

  function openFeedback(button) {
    trigger = button;
    feedbackFinding = button.dataset.finding;
    const item = findings[feedbackFinding];
    const ref = feedbackFinding === activeFinding ? activeRef : item.selected;
    form.reset();
    $("feedback-context").textContent = item.title + " · " + item.detail;
    $("observation").value = button.dataset.feedback === "confirm" ? "confirmed" : "missed_evidence";
    modeRadio("indexed").disabled = !sourceEntries.length;
    modeRadio("manual").disabled = !pdfDocs.length;
    modeRadio(ref ? "indexed" : "none").checked = true;
    filterPassages(ref);
    if (ref && sources[ref]) {
      $("manual-doc").value = sources[ref].filename;
      $("manual-page").value = sources[ref].page;
    }
    syncFields();
    dialog.showModal();
    $("observation").focus();
  }
  form.addEventListener("change", syncFields);
  form.addEventListener("input", event => {
    if (event.target === $("source-search")) filterPassages($("source-picker").value);
    if (event.target.setCustomValidity) event.target.setCustomValidity("");
  });
  $("source-picker").addEventListener("change", () => {
    displayPassage($("picked-text"), $("source-picker").value, "");
  });
  form.querySelectorAll("[data-dismiss]").forEach(button => {
    button.addEventListener("click", () => dialog.close());
  });
  dialog.addEventListener("close", () => trigger?.focus({ preventScroll: true }));

  form.addEventListener("submit", event => {
    event.preventDefault();
    const type = $("observation").value;
    const corrected = $("correction").value.trim();
    if (type !== "confirmed" && !corrected) {
      $("correction").setCustomValidity("Describe the correction.");
      $("correction").reportValidity();
      return;
    }
    let evidence = { type: "none" };
    if (mode() === "indexed") {
      const ref = $("source-picker").value;
      const src = sources[ref];
      if (!src) return;
      evidence = { type: "indexed", ref, filename: src.filename, physical_page: src.page,
                   passage: src.passage, quote: src.text };
    } else if (mode() === "manual") {
      const quote = $("manual-quote").value.trim();
      if (!quote) {
        $("manual-quote").setCustomValidity("Enter the exact words from the page.");
        $("manual-quote").reportValidity();
        return;
      }
      evidence = { type: "reviewer_supplied", filename: $("manual-doc").value,
                   physical_page: Number($("manual-page").value),
                   printed_line_or_section: $("manual-line").value.trim() || null, quote };
    } else if (["incorrect_citation", "missed_evidence"].includes(type)) {
      modeRadio("none").setCustomValidity("Select the passage or PDF location for this correction.");
      modeRadio("none").reportValidity();
      modeRadio("none").setCustomValidity("");
      return;
    }
    const item = findings[feedbackFinding];
    const record = {
      ...context, created_at: new Date().toISOString(), finding_id: feedbackFinding,
      original_finding: item, observation: type, evidence, reviewer_text: corrected || null,
      reviewer_recommendation: $("disposition").value
    };
    const blob = new Blob([JSON.stringify(record, null, 2) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "review-feedback-" + context.report_sha256.slice(0, 10) + "-" +
                 feedbackFinding + "-" + record.created_at.replace(/[:.]/g, "-") + ".json";
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    dialog.close();
    $("notice").textContent = "Feedback export requested. Check your browser downloads.";
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { $("notice").textContent = ""; }, 6500);
  });

  showEvidence(initial, activeRef);
  document.documentElement.classList.add("js");
})();

