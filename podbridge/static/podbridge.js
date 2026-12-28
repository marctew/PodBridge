// PodBridge's page script. The CSP is script-src 'self', so nothing is inline: this file does every page's part,
// and each piece looks for its own markup. The pages all work without it (links and forms), just with reloads.
import { toast } from "./design/toast.js";

const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

async function post(url, fields) {
  const body = fields instanceof URLSearchParams ? fields : new URLSearchParams(fields);
  const r = await fetch(url, { method: "POST", body, headers: { "X-Requested-With": "fetch", "X-CSRF-Token": csrf } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "That didn't work. Reload the page and try again.");
  return data;
}

// ---- iPhone and iPad: open the YouTube, Patreon or Pocket Casts app ------------------------------------
// iOS hands a link to an app only when the tap goes straight to the app's web address (a universal link); a
// redirect through /go/<id> keeps it in Safari. So links point at their direct URL (position from the last sync).
const ua = navigator.userAgent;
const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
function directLinks(root) {
  if (!ios) return;
  for (const a of $$("a[data-direct]", root)) {
    if (!a.dataset.direct) continue;
    a.href = a.dataset.direct;
    a.removeAttribute("target");
  }
  for (const a of $$('a[href^="https://www.youtube.com/"], a[href^="https://www.patreon.com/"]', root)) a.removeAttribute("target");
}
if (ios) document.documentElement.classList.add("ios");
directLinks(document);

// ---- menus: the phone's More (DESIGN-SPEC 6.2) and an episode's ⋯ close on a tap outside, or Escape ---------
const openMenus = () => $$("details.nav-more[open], details[data-menu][open]");
document.addEventListener("click", (e) => { for (const m of openMenus()) if (!m.contains(e.target)) m.open = false; });
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || $(".confirm")) return;          // Escape answers an open question first
  for (const m of openMenus()) { m.open = false; $("summary", m).focus(); }
});

// ---- toasts, with Undo where the server can put it back ------------------------------------------------
function said(message, undo, after) {
  if (!undo) return toast(message);
  toast(message, "ok", { action: "Undo", onAction: async () => {
    const data = await post("/undo", { token: undo });
    await after();
    toast(data.message);
  } });
}
for (const t of $$("template.flash-toast")) {
  said(t.content.textContent.trim(), t.dataset.undo, () => new Promise(() => location.reload()));
}

// ---- Home's list: the time chips, Show all and Mark as played redraw it in place -----------------------
async function redraw(url = location.href) {
  const r = await fetch(url, { headers: { Accept: "text/html" } });
  const fresh = r.ok && !r.redirected && new DOMParser().parseFromString(await r.text(), "text/html").getElementById("next");
  if (!fresh) return location.assign(url);           // signed out, or something new: a normal page load says it
  directLinks(fresh);
  document.getElementById("next").replaceWith(document.adoptNode(fresh));
}
document.addEventListener("click", async (e) => {
  const a = e.target.closest("#next a[data-redraw]");
  if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  const key = a.dataset.redraw;
  try {
    await redraw(a.href);
    history.replaceState(null, "", a.href);
    $(`#next [data-redraw="${CSS.escape(key)}"]`)?.focus();
  } catch { location.assign(a.href); }
});
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("form[data-mark]");
  if (!form) return;
  e.preventDefault();
  const button = $("button", form);
  button.disabled = true;
  try {
    const data = await post(form.action, { played: "1" });
    await redraw();
    said(data.message, data.undo, () => redraw());
    $("#next-title")?.focus();
  } catch (err) {
    button.disabled = false;
    toast(err.message, "error");
  }
});

// ---- the star on artwork cards: My List, in place --------------------------------------------------------
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("form.card-star");
  if (!form) return;
  e.preventDefault();
  const button = $("button", form);
  button.disabled = true;
  try {
    const data = await post(form.action, { in_list: button.value });
    for (const b of $$(`.card-star button[data-episode="${CSS.escape(button.dataset.episode)}"]`)) {   // it can be on several shelves
      const label = data.in_list ? "Remove from My List" : "Save to My List";
      b.value = data.in_list ? "0" : "1";
      b.classList.toggle("on", data.in_list);
      b.setAttribute("aria-pressed", String(data.in_list));
      b.title = label;
      b.setAttribute("aria-label", label);
    }
    toast(data.message, data.level === "ok" ? "ok" : "error");
    if ($("#next")) await redraw();
  } catch (err) { toast(err.message, "error"); }
  button.disabled = false;
});

// ---- "Open with…": thumbnails of matched episodes ask whether to watch or listen ------------------------
// Modifier-clicks (open in a new tab and so on) skip the sheet.
const sheet = document.getElementById("open-with");
if (sheet?.showModal) {
  const video = $("#open-with-video"), pc = $("#open-with-pc"), info = $("#open-with-info");
  const aim = (link, desktop, direct) => {
    link.href = ios ? (direct || desktop) : desktop;
    if (ios) link.removeAttribute("target"); else link.target = "_blank";
  };
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-choose]");
    if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const d = a.dataset;
    $("#open-with-title").textContent = d.title;
    $("#open-with-position").textContent = d.positionLabel || (d.position ? `Resume at ${d.position}` : "From the start");
    aim(video, d.videoUrl, d.videoDirect);
    $("span", video).textContent = `Watch on ${d.videoLabel}`;
    aim(pc, d.pcUrl, d.pcDirect);
    info.hidden = !d.info;                           // not shown on the episode's own page
    if (d.info) info.href = d.info;
    sheet.showModal();
  });
  for (const link of [video, pc]) link.addEventListener("click", () => setTimeout(() => sheet.close(), 50));
  $("#open-with-cancel").addEventListener("click", () => sheet.close());
  sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); });      // the backdrop
}

// ---- My List: drag to reorder (the arrows do it too, and work without this) ------------------------------
const list = document.getElementById("my-list");
if (list) {
  let dragging = null;
  list.addEventListener("dragstart", (e) => {
    dragging = e.target.closest(".my-list-item");
    if (!dragging) return;
    dragging.classList.add("drag-ghost");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", dragging.dataset.id);
  });
  list.addEventListener("dragover", (e) => {
    if (!dragging) return;
    e.preventDefault();
    const over = e.target.closest(".my-list-item");
    if (!over || over === dragging) return;
    const box = over.getBoundingClientRect();
    list.insertBefore(dragging, e.clientY > box.top + box.height / 2 ? over.nextSibling : over);
  });
  list.addEventListener("drop", (e) => e.preventDefault());
  list.addEventListener("dragend", async () => {
    if (!dragging) return;
    dragging.classList.remove("drag-ghost");
    dragging = null;
    try { await post(list.dataset.orderUrl, { order: $$(".my-list-item", list).map((li) => li.dataset.id).join(",") }); }
    catch { location.reload(); }
  });
}

// ---- matching by hand: the filter over the Pocket Casts episodes ------------------------------------------
const filter = document.getElementById("candidate-filter");
if (filter) {
  const rows = $$("#candidates tbody tr"), count = $("#candidate-count"), empty = $("#candidate-empty");
  // Fold accents, curly quotes and dashes so "pierres" finds "Pierre’s".
  const fold = (s) => s.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[‘’“”'"]/g, "").replace(/[–—]/g, "-").toLowerCase();
  for (const row of rows) row.dataset.search = fold(row.dataset.search || "");
  filter.addEventListener("input", () => {
    const words = fold(filter.value).split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const row of rows) {
      row.hidden = !words.every((w) => row.dataset.search.includes(w));
      if (!row.hidden) shown++;
    }
    count.textContent = words.length ? `${shown} of ${rows.length} episodes` : `${rows.length} episodes`;
    empty.hidden = shown > 0;
  });
}

// ---- Sources: the label follows the collection picked -----------------------------------------------------
const covers = document.getElementById("collection_id");
covers?.addEventListener("change", () => {
  const title = covers.selectedOptions[0].dataset.title;
  document.getElementById("label").placeholder = title;
  document.getElementById("default_label").value = title;
});

// ---- Stats: what a week's column says, on hover, focus or a tap --------------------------------------------
const tip = $(".chart-tip");
if (tip) {
  const rest = tip.textContent;
  const show = (col) => { tip.textContent = col.dataset.tip; tip.classList.add("on"); };
  const hide = () => { tip.textContent = rest; tip.classList.remove("on"); };
  for (const col of $$(".col-chart .col")) {
    col.addEventListener("mouseenter", () => show(col));
    col.addEventListener("focus", () => show(col));
    col.addEventListener("mouseleave", hide);
    col.addEventListener("blur", hide);
  }
}

// ---- the Copy buttons on a new API token and signing secret: the design's own are inline, which the CSP stops --------
document.addEventListener("click", async (e) => {
  const box = e.target.closest(":is([data-api-tokens], [data-webhooks-card]) .banner button")?.parentElement.querySelector("input");
  if (!box) return;
  box.select();
  try { await navigator.clipboard.writeText(box.value); } catch { document.execCommand("copy"); }     // plain http on the LAN has no clipboard API
  toast("Copied");
});
