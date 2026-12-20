"""Self-contained HTML report.

One file, no network, no CDN, no build step - open it in any browser. All data
is embedded as JSON in a <script> tag and rendered client side.

If a TextStore was captured (``--with-text``), the extracted text is embedded
too and the file modal shows it. Without it the report still renders in full;
the modal just says the text was not captured. The banner at the top makes it
obvious which of the two you are looking at, because one is safe to share and
the other is not.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path


def _esc(value) -> str:
    """Escape a value for interpolation into server-rendered markup.

    File names come from the filesystem and are attacker-controlled in the
    sense that anyone who can drop a file into input/ chooses them. A name like
    ``<img src=x onerror=...>.txt`` must render as text, not as markup.
    """
    return escape(str("" if value is None else value), quote=True)

_CSS = """
:root{
  --bg:#f7f8fa; --panel:#fff; --ink:#1a1d23; --muted:#6b7280; --line:#e4e7ec;
  --accent:#2563eb; --t0:#7c3aed; --t1:#0891b2; --t2:#d97706; --uniq:#9ca3af;
  --danger:#dc2626; --ok:#059669; --shadow:0 1px 3px rgba(0,0,0,.08);
}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
  --bg:#14161a; --panel:#1c1f26; --ink:#e8eaed; --muted:#9aa2b1; --line:#2c313b;
  --accent:#60a5fa; --t0:#a78bfa; --t1:#22d3ee; --t2:#fbbf24; --uniq:#6b7280;
  --danger:#f87171; --ok:#34d399; --shadow:0 1px 3px rgba(0,0,0,.4);
}}
:root[data-theme="dark"]{
  --bg:#14161a; --panel:#1c1f26; --ink:#e8eaed; --muted:#9aa2b1; --line:#2c313b;
  --accent:#60a5fa; --t0:#a78bfa; --t1:#22d3ee; --t2:#fbbf24; --uniq:#6b7280;
  --danger:#f87171; --ok:#34d399; --shadow:0 1px 3px rgba(0,0,0,.4);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1280px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:16px;margin:32px 0 12px}
.sub{color:var(--muted);font-size:13px;margin-bottom:20px}
.banner{padding:10px 14px;border-radius:8px;margin-bottom:20px;font-size:13px;
  border:1px solid transparent}
.banner.warn{background:rgba(220,38,38,.09);border-color:var(--danger);color:var(--danger)}
.banner.info{background:rgba(37,99,235,.09);border-color:var(--accent);color:var(--accent)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:14px;box-shadow:var(--shadow)}
.card .n{font-size:26px;font-weight:600;line-height:1.1}
.card .l{color:var(--muted);font-size:12px;margin-top:4px}
table{width:100%;border-collapse:collapse;background:var(--panel);
  border:1px solid var(--line);border-radius:10px;overflow:hidden;font-size:13px}
th{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);
  color:var(--muted);font-weight:600;font-size:12px;white-space:nowrap;
  cursor:pointer;user-select:none}
th:hover{color:var(--ink)}
td{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:none}
tbody tr{cursor:pointer}
tbody tr:hover{background:rgba(127,127,127,.07)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.tag{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;
  font-weight:600;white-space:nowrap;color:#fff}
.tag.byte_identical{background:var(--t0)} .tag.content_identical{background:var(--t1)}
.tag.near_duplicate{background:var(--t2)} .tag.unique{background:var(--uniq)}
.tag.ocr{background:var(--ok)} .tag.no-text{background:var(--danger)}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden;
  min-width:56px;margin-top:4px}
.bar>i{display:block;height:100%;background:var(--accent)}
.muted{color:var(--muted)}
.controls{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
input[type=search],select{padding:7px 10px;border:1px solid var(--line);
  border-radius:7px;background:var(--panel);color:var(--ink);font-size:13px}
input[type=search]{flex:1;min-width:180px}
.group{background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:14px;margin-bottom:10px;box-shadow:var(--shadow)}
.group h3{margin:0 0 8px;font-size:13px;display:flex;gap:10px;align-items:center}
.group ul{margin:0;padding-left:18px} .group li{margin:2px 0}
.pair{display:flex;justify-content:space-between;gap:12px;padding:4px 0;
  border-top:1px dashed var(--line);font-size:12px;margin-top:6px}
dialog{border:none;border-radius:12px;padding:0;max-width:900px;width:92vw;
  background:var(--panel);color:var(--ink);box-shadow:0 8px 40px rgba(0,0,0,.35)}
dialog::backdrop{background:rgba(0,0,0,.55)}
.mhead{padding:16px 20px;border-bottom:1px solid var(--line);display:flex;
  justify-content:space-between;align-items:flex-start;gap:16px}
.mbody{padding:16px 20px;max-height:66vh;overflow:auto}
.close{background:none;border:1px solid var(--line);border-radius:7px;
  color:var(--ink);cursor:pointer;padding:5px 11px;font-size:16px;line-height:1}
.kv{display:grid;grid-template-columns:150px 1fr;gap:6px 14px;font-size:13px}
.kv dt{color:var(--muted)} .kv dd{margin:0;word-break:break-all}
pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;
  padding:12px;overflow:auto;max-height:340px;white-space:pre-wrap;
  word-break:break-word;font-size:12px;line-height:1.55;margin:0}
.tabs{display:flex;gap:6px;margin:14px 0 8px}
.tabs button{padding:6px 12px;border:1px solid var(--line);background:var(--bg);
  color:var(--ink);border-radius:7px;cursor:pointer;font-size:12px}
.tabs button[aria-selected="true"]{background:var(--accent);color:#fff;
  border-color:var(--accent)}
@media (max-width:640px){
  .wrap{padding:16px} .kv{grid-template-columns:1fr} .hide-sm{display:none}
}
"""

_JS = r"""
const D = window.__DEDUP__;
const pct = v => (v == null ? "-" : v.toFixed(2) + "%");
const bytes = n => n == null ? "-" :
  n < 1024 ? n + " B" :
  n < 1048576 ? (n/1024).toFixed(1) + " KB" : (n/1048576).toFixed(1) + " MB";
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const shortType = t => (t||"").split(";")[0].split("/").pop()
  .replace("vnd.openxmlformats-officedocument.","")
  .replace("wordprocessingml.document","docx")
  .replace("spreadsheetml.sheet","xlsx").replace("presentationml.presentation","pptx");

let sortKey = "verdict", sortDir = 1;

function fileRows() {
  const q = document.getElementById("q").value.toLowerCase();
  const f = document.getElementById("filter").value;
  let rows = D.files.filter(r =>
    (!q || r.path.toLowerCase().includes(q)) && (!f || r.verdict === f));
  const order = {byte_identical:0, content_identical:1, near_duplicate:2, unique:3};
  rows.sort((a,b) => {
    let x, y;
    if (sortKey === "verdict") { x = order[a.verdict]; y = order[b.verdict]; }
    else { x = a[sortKey]; y = b[sortKey]; }
    if (typeof x === "string") return sortDir * x.localeCompare(y);
    return sortDir * ((x ?? -1) - (y ?? -1));
  });
  return rows;
}

function renderFiles() {
  const rows = fileRows();
  document.getElementById("shown").textContent =
    rows.length + " of " + D.files.length + " files";
  document.getElementById("files").innerHTML = rows.map(r => `
    <tr onclick="openFile('${esc(r.file_id).replace(/'/g,"\\'")}')">
      <td><strong>${esc(r.file_name)}</strong>
        ${r.ocr_used ? '<span class="tag ocr">OCR</span>' : ""}
        ${r.status !== "ok" ? '<span class="tag no-text">no text</span>' : ""}</td>
      <td class="hide-sm mono">${esc(shortType(r.content_type)) || "-"}</td>
      <td class="hide-sm">${bytes(r.size_bytes)}</td>
      <td class="hide-sm">${r.token_count ?? 0}</td>
      <td><span class="tag ${r.verdict}">${r.verdict.replace(/_/g," ")}</span></td>
      <td>${pct(r.percent)}<div class="bar"><i style="width:${r.percent||0}%"></i></div></td>
      <td>${r.duplicate_of.length
            ? r.duplicate_of.map(esc).join("<br>")
            : (r.best_match
               ? `<span class="muted">best: ${esc(r.best_match)} (${pct(r.best_match_percent)})</span>`
               : '<span class="muted">-</span>')}</td>
    </tr>`).join("");
}

// Numeric columns are most useful highest-first, names A-Z.
const DESC_FIRST = new Set(["percent", "size_bytes", "token_count"]);
function sortBy(k) {
  sortDir = (sortKey === k) ? -sortDir : (DESC_FIRST.has(k) ? -1 : 1);
  sortKey = k;
  renderFiles();
}

function openFile(id) {
  const r = D.files.find(x => x.file_id === id);
  const t = D.texts ? D.texts[id] : null;
  const pairs = D.pair_scores
    .filter(p => p.a === id || p.b === id)
    .sort((x,y) => y.similarity - x.similarity).slice(0, 25);

  document.getElementById("mtitle").innerHTML =
    `<strong>${esc(r.file_name)}</strong>
     <div class="muted mono" style="font-size:12px">${esc(r.path)}</div>`;

  const meta = `
    <dl class="kv">
      <dt>verdict</dt><dd><span class="tag ${r.verdict}">${r.verdict.replace(/_/g," ")}</span> at ${pct(r.percent)}</dd>
      <dt>duplicate of</dt><dd>${r.duplicate_of.length ? r.duplicate_of.map(esc).join("<br>") : "<span class='muted'>nothing</span>"}</dd>
      <dt>byte group (T0)</dt><dd>${r.byte_group.length ? r.byte_group.map(esc).join("<br>") : "<span class='muted'>no byte-identical match</span>"}</dd>
      <dt>content group (T1)</dt><dd>${r.content_group.length ? r.content_group.map(esc).join("<br>") : "<span class='muted'>no exact-content match</span>"}</dd>
      <dt>near group (T2)</dt><dd>${r.near_group.length ? r.near_group.map(esc).join("<br>") : "<span class='muted'>no near-duplicate match</span>"}</dd>
      <dt>best match</dt><dd>${r.best_match ? esc(r.best_match) + " &mdash; " + pct(r.best_match_percent) + " <span class='muted'>(" + esc(r.best_match_method) + ")</span>" : "<span class='muted'>-</span>"}</dd>
      <dt>content type</dt><dd class="mono">${esc(r.content_type) || "-"}</dd>
      <dt>tika parsers</dt><dd class="mono">${r.parsers.map(esc).join(", ") || "-"}</dd>
      <dt>ocr used</dt><dd>${r.ocr_used ? "yes" : "no"}</dd>
      <dt>status</dt><dd>${esc(r.status)}${r.note ? " &mdash; <span class='muted'>" + esc(r.note) + "</span>" : ""}</dd>
      <dt>size</dt><dd>${bytes(r.size_bytes)}</dd>
      <dt>tokens / shingles</dt><dd>${r.token_count ?? 0} / ${r.shingle_count ?? 0}</dd>
      <dt>file sha-256</dt><dd class="mono">${esc(r.file_sha256) || "-"}</dd>
      <dt>content hmac</dt><dd class="mono">${esc(r.content_hash) || "<span class='muted'>none - no text extracted</span>"}</dd>
    </dl>`;

  const scores = pairs.length ? `<table style="margin-top:8px">
      <thead><tr><th>compared with</th><th>similarity</th><th>method</th><th>≥ threshold</th></tr></thead>
      <tbody>${pairs.map(p => {
        const other = p.a === id ? p.b : p.a;
        return `<tr style="cursor:default"><td>${esc(other)}</td><td>${pct(p.percent)}
          <div class="bar"><i style="width:${p.percent}%"></i></div></td>
          <td class="mono">${esc(p.method)}</td>
          <td>${p.above_threshold ? "yes" : "<span class='muted'>no</span>"}</td></tr>`;
      }).join("")}</tbody></table>`
    : "<p class='muted'>No pairwise scores (this file produced no text, so it was never compared on content).</p>";

  const textPane = t
    ? `<p class="muted" style="margin:0 0 8px">${t.raw_chars.toLocaleString()} characters extracted${t.truncated ? " (truncated for display)" : ""}.</p>
       <div class="tabs">
         <button onclick="showText('raw')" id="tab-raw" aria-selected="true">Extracted text</button>
         <button onclick="showText('normalized')" id="tab-normalized" aria-selected="false">Normalised (what is hashed)</button>
       </div>
       <pre id="txt-raw">${esc(t.raw) || "(empty)"}</pre>
       <pre id="txt-normalized" hidden>${esc(t.normalized) || "(empty)"}</pre>`
    : `<p class="muted">Extracted text was not captured. Re-run with
       <code>--with-text</code> to store it and see it here.</p>`;

  document.getElementById("mbody").innerHTML =
    meta + "<h2 style='margin-top:22px'>Pairwise scores</h2>" + scores +
    "<h2 style='margin-top:22px'>Extracted text</h2>" + textPane;
  document.getElementById("modal").showModal();
}

function showText(which) {
  for (const k of ["raw","normalized"]) {
    document.getElementById("txt-" + k).hidden = (k !== which);
    document.getElementById("tab-" + k).setAttribute("aria-selected", k === which);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("q").addEventListener("input", renderFiles);
  document.getElementById("filter").addEventListener("change", renderFiles);
  renderFiles();
});
"""


def _groups_html(title: str, note: str, groups: list[dict], show_pairs: bool) -> str:
    if not groups:
        return f"<h2>{title}</h2><p class='muted'>{note}<br>No groups.</p>"
    out = [f"<h2>{title}</h2><p class='muted' style='margin-top:-6px'>{note}</p>"]
    for group in groups:
        head = (f"<code>{_esc(group['group_id'])}</code> &middot; "
                f"{group['member_count']} files")
        if group["shared_hash"]:
            head += (f" &middot; <span class='mono muted'>"
                     f"{_esc(group['shared_hash'][:24])}…</span>")
        else:
            head += f" &middot; min similarity {group['min_similarity'] * 100:.2f}%"
        members = "".join(
            f"<li><strong>{_esc(m['file_name'])}</strong> "
            f"<span class='muted'>&middot; {m['token_count'] or 0} tokens"
            f"{' &middot; OCR' if m['ocr_used'] else ''}</span></li>"
            for m in group["members"]
        )
        pairs = ""
        if show_pairs and group["pairs"]:
            pairs = "".join(
                f"<div class='pair'><span>{_esc(p['a'])} &harr; {_esc(p['b'])}</span>"
                f"<span><strong>{p['similarity'] * 100:.2f}%</strong> "
                f"<span class='muted'>{_esc(p['method'])}</span></span></div>"
                for p in group["pairs"]
            )
        out.append(f"<div class='group'><h3>{head}</h3><ul>{members}</ul>{pairs}</div>")
    return "".join(out)


def render_html(report: dict, texts: dict | None = None) -> str:
    """Build the standalone HTML report."""
    totals = report["totals"]
    settings = report["settings"]
    has_text = bool(texts)

    banner = (
        "<div class='banner warn'><strong>Contains extracted document text.</strong> "
        "This report embeds the text Tika extracted, so treat it as sensitive as "
        "the documents themselves. Re-run without <code>--with-text</code> for a "
        "shareable, text-free report.</div>"
        if has_text else
        "<div class='banner info'>No document text is embedded in this report - "
        "only file names, hashes and scores. Re-run with <code>--with-text</code> "
        "if you want to inspect the extracted text here.</div>"
    )

    cards = [
        ("files", totals["files_in_db"]),
        ("fingerprinted", totals["files_fingerprinted"]),
        ("no text", totals["files_without_text"]),
        ("via OCR", totals["files_with_ocr"]),
        ("T0 byte-identical", totals["byte_identical_groups"]),
        ("T1 content-identical", totals["content_identical_groups"]),
        ("T2 near-duplicate", totals["near_duplicate_groups"]),
        ("pairs scored", len(report["pair_scores"])),
    ]
    cards_html = "".join(
        f"<div class='card'><div class='n'>{value}</div><div class='l'>{label}</div></div>"
        for label, value in cards
    )

    # Every sub-threshold pair, best first. Kept even when they all score 0%:
    # "nothing came close" is a real answer, and a silently missing section is
    # indistinguishable from a bug.
    near_misses = [p for p in report["pair_scores"] if not p["above_threshold"]][:20]
    misses_html = "".join(
        f"<tr style='cursor:default'><td>{_esc(p['a'])}</td><td>{_esc(p['b'])}</td>"
        f"<td>{p['percent']:.2f}%<div class='bar'>"
        f"<i style='width:{p['percent']}%'></i></div></td>"
        f"<td class='mono'>{_esc(p['method'])}</td></tr>"
        for p in near_misses
    )
    misses_section = (
        "<h2>Near misses</h2><p class='muted' style='margin-top:-6px'>"
        f"Scored below the {settings['near_threshold'] * 100:.0f}% threshold. "
        "These are the pairs to look at when deciding whether the threshold is "
        "right for your corpus.</p>"
        "<table><thead><tr><th>file A</th><th>file B</th><th>similarity</th>"
        f"<th>method</th></tr></thead><tbody>{misses_html}</tbody></table>"
        if near_misses else ""
    )

    payload = json.dumps(
        {"files": report["files"], "pair_scores": report["pair_scores"],
         "texts": texts or None},
        ensure_ascii=False,
    ).replace("</", "<\\/")

    strategy = (
        "all pairs compared"
        if not settings["lsh_bands"]
        else f"MinHash LSH {settings['lsh_bands']}×{settings['lsh_rows']}"
    )

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dedup Report</title><style>{_CSS}</style></head><body><div class="wrap">

<h1>jarvis_dedup report</h1>
<div class="sub">{report['generated_at']} &middot; {report['tika_version']} &middot;
  threshold {settings['near_threshold'] * 100:.0f}% &middot;
  scoring <code>{_esc(settings['scoring'])}</code> &middot; {strategy} &middot;
  {settings['shingle_size']}-word shingles &middot; {settings['num_perm']} perms</div>

{banner}
<div class="cards">{cards_html}</div>

<h2>Files</h2>
<p class="muted" style="margin-top:-6px">Click any row for hashes, every pairwise
score, and the extracted text.</p>
<div class="controls">
  <input type="search" id="q" placeholder="filter by name…">
  <select id="filter">
    <option value="">all verdicts</option>
    <option value="byte_identical">byte identical (T0)</option>
    <option value="content_identical">content identical (T1)</option>
    <option value="near_duplicate">near duplicate (T2)</option>
    <option value="unique">unique</option>
  </select>
  <span class="muted" id="shown" style="align-self:center"></span>
</div>
<table><thead><tr>
  <th onclick="sortBy('file_name')">file</th>
  <th class="hide-sm" onclick="sortBy('content_type')">type</th>
  <th class="hide-sm" onclick="sortBy('size_bytes')">size</th>
  <th class="hide-sm" onclick="sortBy('token_count')">tokens</th>
  <th onclick="sortBy('verdict')">verdict</th>
  <th onclick="sortBy('percent')">score</th>
  <th>duplicate of</th>
</tr></thead><tbody id="files"></tbody></table>

{_groups_html("T0 &middot; Byte-identical",
              "Identical raw bytes (SHA-256). Needs no text extraction.",
              report["byte_identical_groups"], False)}
{_groups_html("T1 &middot; Exact content duplicates",
              "Identical normalised text (HMAC-SHA256), regardless of file format.",
              report["content_identical_groups"], False)}
{_groups_html(f"T2 &middot; Near duplicates &ge; {settings['near_threshold'] * 100:.0f}%",
              "Jaccard over word shingles. Groups that are purely exact "
              "duplicates are excluded here.",
              report["near_duplicate_groups"], True)}

{misses_section}

<dialog id="modal">
  <div class="mhead"><div id="mtitle"></div>
    <button class="close" onclick="document.getElementById('modal').close()">&times;</button></div>
  <div class="mbody" id="mbody"></div>
</dialog>

</div>
<script>window.__DEDUP__ = {payload};</script>
<script>{_JS}</script>
</body></html>
"""


def write_html(report: dict, report_dir: Path, stamp: str, texts: dict | None) -> tuple[Path, Path]:
    report_dir.mkdir(parents=True, exist_ok=True)
    html = render_html(report, texts)
    timestamped = report_dir / f"dedup_report_{stamp}.html"
    latest = report_dir / "latest.html"
    timestamped.write_text(html, encoding="utf-8")
    latest.write_text(html, encoding="utf-8")
    return timestamped, latest
