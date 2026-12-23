"""Self-contained report. Only a deliberate click on a source opens a website."""

from html import escape

from investigations.bill_graph import LINK, MENTION


def anchor(url: str, label: str) -> str:
    return f'<a href="{escape(url)}" rel="noreferrer noopener" target="_blank">{escape(label)} ↗</a>'


def render(report: dict) -> str:
    records = report["records"]
    rows = []
    for i, row in enumerate(records):
        links = []
        for pac in row["pacs"]:
            sources = anchor(pac["url"], pac["label"])
            if pac["url"] != pac["fec"]:
                sources += " · " + anchor(pac["fec"], pac["id"][4:])
            links.append(f'<div class="pac"><strong>{escape(pac["name"])}</strong><br>{sources}</div>')
        pacs = "".join(links) or "No supported PAC link in this result."
        rows.append(f"""<details class="row" data-id="{escape(row['id'])}" {'open' if not i else ''}>
<summary>{escape(row['name'])} <span>{len(links)} PAC {'link' if len(links) == 1 else 'links'} shown</span></summary>
<div class="trail"><div><small>Lobbying client</small>{escape(row['id'][9:])}<br>
{anchor(row['url'], 'Lobbying report (LD-2)')}</div><div><small>Political action committee</small>{pacs}</div></div>
<button type="button" class="review">Write a review note</button></details>""")
    count = sum(len(row["pacs"]) for row in records)
    state = "Local replay" if report["replay"] else "API results"
    coverage = "Partial results" if any(not w.startswith("Local replay") for w in report["warnings"]) else "Returned records"
    messages = " ".join(report["warnings"])
    if not records:
        messages += (" No supported paths to display." if report["warnings"]
                     else " No matching filings in the checked records.")
    fixes = report["corrected_urls"]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{escape(report['bill'])} · Private investigation</title><style>{STYLE}</style></head>
<body><header><div>ChatWith™ / Government <span>Private · {state}</span></div></header>
<main data-bill="{escape(report['bill'])}"><small>{escape(report['bill'].upper())} · Checked {escape(report['checked'][:10])} UTC</small>
<h1>Who listed this bill in a lobbying report?</h1>
<p>{anchor(report['url'], report['title'])}</p>
<div class="metrics"><div><b>{len(records)}</b> Client records shown</div><div><b>{count}</b> PAC links shown</div></div>
<aside><strong>{coverage}.</strong> {escape(messages)} Counts apply only to this response.
Check the original filings before drawing conclusions.</aside>
<p>{MENTION} {LINK} See each filing for dates. The service check date is not an event date.</p>
<details class="source"><summary>Source and coverage</summary>
<p>ChatWith Congress graph · checked {escape(report['checked'])}. Up to 150 connections, including sponsor records.
This view shows bill mentions and their reviewed PAC links only. It omits unsupported links and gift totals.
Contribution links corrected using the original filing ID · {fixes}.</p>
<p>Fingerprint of the API response only (SHA-256)<br><code>{escape(report['response_sha256'])}</code></p></details>
<label for="filter">Find a client or committee in these records</label>
<input id="filter" type="search" placeholder="Name or record ID" autocomplete="off">
<p id="status" role="status"></p>
<section aria-label="Filing results">{''.join(rows)}</section>
<dialog aria-labelledby="note-title"><h2 id="note-title">Private review note</h2>
<p id="subject"></p><label for="kind">Request</label>
<select id="kind"><option>Add a source</option><option>Suggest a connection</option>
<option>Correct a record</option><option>Challenge a finding</option></select>
<label for="note">What should a reviewer check?</label>
<textarea id="note" rows="4" placeholder="Include a public source, the date and the specific record. Leave out personal details."></textarea>
<p>Downloads a local draft only. Nothing is submitted or added to the shared graph.</p>
<button id="save" disabled>Save draft</button> <button id="cancel">Close</button></dialog>
</main><script>{SCRIPT}</script></body></html>"""


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f5f6f2;color:#172f3d;font:16px/1.55 system-ui;overflow-wrap:anywhere}
header{background:#113244;color:white;font-weight:650;padding:18px 0}header div,main{width:min(94%,870px);margin:auto}
header div, .metrics{display:flex;flex-wrap:wrap;gap:8px 24px;justify-content:space-between;align-items:center}
header span{color:#9de3cf;font-weight:500;font-size:.9rem}main{padding:36px 6px 80px}
h1{font:600 clamp(2rem,5vw,3.25rem)/1.12 Georgia,serif;max-width:740px;margin:12px 0}
a{color:#006658;text-underline-offset:3px}small{display:block;letter-spacing:.08em;text-transform:uppercase;font-weight:700;color:#45616b}
.metrics{justify-content:flex-start;gap:10px 44px;margin:22px 0 10px}b{font-size:2rem;vertical-align:middle;margin-right:6px}
aside{background:#fff2cf;border-left:4px solid #a35c00;padding:12px 18px}
summary,button{cursor:pointer;font-weight:650}summary{padding:14px 0}summary span{display:block;font-size:.9rem;color:#506574;font-weight:400}
.row{background:white;border:1px solid #ccd8d9;border-radius:9px;margin:10px 0;padding:0 18px}
.trail{display:grid;grid-template-columns:2fr 3fr;gap:16px;border-top:1px solid #e0e6e5;padding:16px 0}
.pac+.pac{margin-top:12px}.source{border-block:1px solid #bdcdce}label{display:block;font-weight:600;margin:20px 0 6px}
input,select,textarea,button{padding:11px;border:1px solid #627981;border-radius:6px;font:inherit;background:white;color:inherit;width:100%}
button{background:#005e54;color:white;width:auto;border:none;margin-bottom:14px}button:disabled{background:#64747c}
dialog{width:min(92%,500px);color:inherit;border:0;border-radius:12px;padding:24px}dialog::backdrop{background:#0e273b99}
:focus-visible{outline:3px solid #b55000;outline-offset:3px}#status{margin:6px 0}
@media(max-width:620px){.trail{grid-template-columns:1fr}main{padding-top:22px}.metrics{display:block}}
@media print{button,input,label,dialog{display:none}details{break-inside:avoid}}
"""

SCRIPT = """
const find = id => document.getElementById(id);
const rows = Array.from(document.querySelectorAll('.row'));
find('filter').oninput = e => {
  const q = e.target.value.trim().toLowerCase();
  for (const row of rows) row.hidden = !row.textContent.toLowerCase().includes(q);
  const count = rows.filter(r => !r.hidden).length;
  find('status').textContent = count ? count + ' client records shown' : 'No match in these results.';
};
const dialog = document.querySelector('dialog');
let active;
for (const row of rows) row.querySelector('button').onclick = () => {
  active = row;
  find('subject').textContent = row.querySelector('summary').firstChild.textContent;
  find('note').value = '';
  find('kind').selectedIndex = 0;
  find('save').disabled = true;
  dialog.showModal();
};
find('note').oninput = e => find('save').disabled = !e.target.value.trim();
find('cancel').onclick = () => dialog.close();
find('save').onclick = () => {
  const draft = {status:'unreviewed', action:find('kind').value, bill:document.querySelector('main').dataset.bill,
    client:active.dataset.id, note:find('note').value, response_sha256:document.querySelector('code').textContent,
    sources:Array.from(active.querySelectorAll('a'), a => a.href)};
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(draft,null,2)], {type:'application/json'}));
  link.download = 'private-review.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  dialog.close();
};
"""
