// The library only sends a fixed request to a public feed after the user asks.
(function () {
  "use strict";
  const el = (id) => document.getElementById(id);
  const box = el("record-results");
  const examples = el("record-examples");
  const names = { federal_register: "Federal Register", fda_recalls: "FDA drug recalls", epa_echo: "EPA facilities" };
  let request = 0;

  function add(parent, tag, text, css) {
    const item = document.createElement(tag);
    item.textContent = text;
    if (css) item.className = css;
    parent.appendChild(item);
    return item;
  }

  function card(rec, sample) {
    const p = rec.payload;
    const kind = sample ? (rec.is_fictional ? "Fictional example" : "Saved example")
      : rec.fetch_mode === "retained_extract" ? "Saved extract" : "Agency record";
    const article = add(box, "article", "", "record-card");
    article.dataset.kind = sample ? "example" : rec.fetch_mode === "retained_extract" ? "extract" : "live";
    add(article, "p", kind + " · " + (names[rec.source_id] || rec.source_id.replaceAll("_", " ")), "card-meta");
    add(article, "h3", p.title || p.facility || p.facility_name || p.product_description || p.committee_name || p.name || rec.record_id, "card-title");
    const date = p.publication_date || p.report_date || p.published_at;
    if (rec.source_id === "epa_echo" && !sample) {
      add(article, "p", [p.city, p.state, p.zip].filter(Boolean).join(" ") +
        " · Last inspection " + (p.last_inspection || "not listed"));
      if (p.archive_member_timestamp) add(article, "p", "EPA file dated " + p.archive_member_timestamp.slice(0, 10));
      if (p.scope) add(article, "p", p.scope, "coverage-note");
    } else if (date) {
      add(article, "p", (p.report_date ? "Reported " : "Published ") +
        String(date).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3"));
    }
    add(article, "p", rec.record_id + " · Saved " + rec.updated_at.slice(0, 10), "coverage-note");
    if (!sample) {
      let href;
      if (rec.source_id === "federal_register" && /^https:\/\/www\.federalregister\.gov\/documents\//.test(p.html_url)) {
        href = p.html_url;
      } else if (rec.source_id === "fda_recalls") {
        href = "https://api.fda.gov/drug/enforcement.json?search=" + encodeURIComponent('recall_number:"' + rec.record_id + '"');
      } else if (rec.source_id === "epa_echo" && /^\d{12}$/.test(p.registry_id)) {
        href = "https://echo.epa.gov/detailed-facility-report?fid=" + p.registry_id;
      }
      if (href) {
        const link = add(article, "a", "Open agency record");
        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
    }
    const details = add(article, "details", "");
    add(details, "summary", "Saved fields and file details");
    add(details, "pre", JSON.stringify(p, null, 2), "mono-out");
    add(details, "p", "Saved record SHA-256 · " + rec.content_sha256, "coverage-note");
  }

  async function load() {
    const current = ++request;
    const useExamples = !!(examples && examples.checked);
    const query = new URLSearchParams({ q: el("record-search").value, examples: useExamples ? "1" : "0" });
    box.replaceChildren();
    const status = el("record-count");
    status.textContent = "Checking local records…";
    try {
      const response = await fetch("/api/local/records?" + query);
      if (!response.ok) throw Error();
      const data = await response.json();
      if (current !== request) return;
      status.textContent = !data.total_stored
        ? (data.examples ? "Load examples first." : "No agency records saved yet. Refresh to get a small sample.")
        : !data.records.length ? "No match in the saved records. This collection is partial."
        : (data.more ? "First 25 matches. Narrow your search to see more." : data.records.length + " shown.") +
          " " + data.total_stored + (data.examples ? " examples saved." : " official records saved. Coverage is partial.");
      data.records.forEach((r) => card(r, data.examples));
    } catch {
      if (current === request) status.textContent = "The saved records could not be read.";
    }
  }

  el("record-form").onsubmit = (event) => { event.preventDefault(); load(); };
  if (examples) examples.onchange = load;
  async function update(sample) {
    const status = el(sample ? "src-index-status" : "record-refresh-status");
    const controls = [el("src-index-all-btn"), el("record-refresh")].filter(Boolean);
    controls.forEach((b) => { b.disabled = true; });
    if (status) status.textContent = sample ? "Loading examples…" : "Checking agency records…";
    try {
      const response = await fetch("/api/local/sources/" + (sample ? "index" : "refresh"), {
        method: "POST", headers: { "X-Local-Action": "refresh" }
      });
      if (!response.ok) throw Error();
      const result = await response.json();
      if (status) status.textContent = sample
        ? result.coverage.total_indexed_records + " examples from " + result.indexed_sources + " sources. ICIJ import is disabled."
        : (result.offline
          ? "Offline mode active — external agency refresh disabled; previous saved records kept."
          : result.details.map((d) => names[d.source_id] + " · " +
            (d.blocked ? "unavailable, previous records kept" : d.received + " received")).join(" · "));
      if (examples) examples.checked = sample;
      await load();
      if (sample) el("record-search").focus();
    } catch {
      if (status) status.textContent = "Could not complete the update. Check saved records before retrying.";
    } finally {
      controls.forEach((b) => { b.disabled = false; });
    }
  }
  const indexBtn = el("src-index-all-btn");
  if (indexBtn) indexBtn.onclick = () => update(true);
  el("record-refresh").onclick = () => update(false);
  load();
})();
