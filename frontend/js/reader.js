// Book reader. One shell UI, two engines with the same interface (strategy pattern):
//   EpubEngine (epub.js)  — locations are CFIs, "pages" are generated locations
//   PdfEngine  (pdf.js)   — locations are page numbers, highlights are stored as page + rectangles
import { api, fileUrl, escapeHtml as e, debounce } from "./api.js";

const $ = (s) => document.querySelector(s);
const bookId = Number(new URLSearchParams(location.search).get("id"));
const COLORS = { yellow: "rgba(255,226,71,.45)", green: "rgba(110,220,130,.45)", blue: "rgba(110,180,255,.45)", pink: "rgba(255,140,190,.45)" };

let engine;
let bookmarks = [];
let highlights = [];
let pendingSelection = null; // {locator, text} waiting for a colour pick

// ======================================================================= EPUB
class EpubEngine {
  async init(container, startAt, onRelocate) {
    this.book = ePub(fileUrl(bookId), { openAs: "epub" });
    this.rendition = this.book.renderTo(container, { width: "100%", height: "100%", flow: "paginated", spread: "none" });
    // Book text follows the app's colours, so it stays readable in dark mode.
    const css = getComputedStyle(document.documentElement);
    this.rendition.themes.default({
      body: { color: `${css.getPropertyValue("--ink").trim()} !important`, background: "transparent !important" },
      "p, span, div, li, h1, h2, h3, h4, h5, h6": { color: "inherit !important" },
      a: { color: `${css.getPropertyValue("--accent").trim()} !important` },
    });
    // ~1 "page" per 1200 characters. Counting is slow for long books, so it's cached per book.
    const cacheKey = `booknook:locations:${bookId}`;
    this.ready = this.book.ready.then(async () => {
      try {
        const saved = localStorage.getItem(cacheKey);
        if (saved) { this.book.locations.load(saved); return; }
      } catch { /* storage unavailable: count again */ }
      await this.book.locations.generate(1200);
      try { localStorage.setItem(cacheKey, this.book.locations.save()); } catch { /* fine */ }
    });
    this.rendition.on("relocated", (loc) => {
      this.current = loc.start.cfi;
      this.ready.then(() => {
        const total = this.book.locations.length();
        const page = this.book.locations.locationFromCfi(loc.start.cfi) + 1;
        onRelocate({ page, total, locator: loc.start.cfi, percent: (100 * page) / Math.max(total, 1) });
      });
    });
    this.rendition.on("selected", async (cfiRange, contents) => {
      const range = await this.book.getRange(cfiRange);
      const text = range.toString().trim();
      this.lastContents = contents;
      setSelection(text ? { locator: cfiRange, text } : null);
    });
    // A click inside the book clears the selection, so forget it too.
    this.rendition.on("click", () => setTimeout(() => { if (!this.hasSelection()) setSelection(null); }, 0));
    this.rendition.on("mousedown", () => closePanel());
    await this.rendition.display(startAt || undefined);
    this.opened = true;
  }
  async toc() {
    const nav = await this.book.loaded.navigation;
    const flat = [];
    const walk = (items, level) => items.forEach((i) => { flat.push({ title: i.label.trim(), target: this.resolveHref(i.href), level }); walk(i.subitems || [], level + 1); });
    walk(nav.toc, 0);
    return flat;
  }
  // Chapter links are relative to the contents file (e.g. "text/nav.xhtml"), but the reader
  // wants paths relative to the book's root ("text/chapter1.xhtml"). Resolve them.
  resolveHref(href) {
    if (!href) return href;
    const [path, hash] = href.split("#");
    const navPath = this.book.packaging.navPath || this.book.packaging.ncxPath || "";
    const candidates = [path];
    if (navPath.includes("/")) {
      const parts = navPath.split("/").slice(0, -1);
      for (const seg of path.split("/")) seg === ".." ? parts.pop() : seg !== "." && parts.push(seg);
      candidates.unshift(parts.join("/"));
    }
    const file = path.split("/").pop();
    let item = candidates.map((c) => this.book.spine.get(c)).find(Boolean);
    item ??= this.book.spine.spineItems.find((x) => x.href.split("/").pop() === file);
    return item ? item.href + (hash ? `#${hash}` : "") : href;
  }
  goTo(target) { return this.rendition.display(target); }
  pagesReady() { return Boolean(this.opened) && this.book.locations.length() > 0; }
  goToPage(n) {
    if (!this.pagesReady()) return;
    const total = this.book.locations.length();
    return this.rendition.display(this.book.locations.cfiFromLocation(Math.min(Math.max(1, n), total) - 1));
  }
  // Do two highlights cover any of the same text? Only answerable inside the chapter on screen.
  async overlaps(locatorA, locatorB) {
    const chapter = (cfi) => cfi.split("!")[0];
    if (chapter(locatorA) !== chapter(locatorB)) return false;
    if (locatorA === locatorB) return true;
    const [a, b] = await Promise.all([this.book.getRange(locatorA), this.book.getRange(locatorB)]);
    if (!a || !b) return false;
    const inside = (r, node, offset) => { try { return r.comparePoint(node, offset) === 0; } catch { return false; } };
    return inside(a, b.startContainer, b.startOffset) || inside(a, b.endContainer, b.endOffset) ||
           inside(b, a.startContainer, a.startOffset);
  }
  next() { return this.rendition.next(); }
  prev() { return this.rendition.prev(); }
  locatorLabel(locator) {
    const page = this.book.locations.length() ? this.book.locations.locationFromCfi(locator) + 1 : "?";
    return `Page ${page}`;
  }
  showHighlight(h) {
    this.rendition.annotations.highlight(h.locator, { id: h.id }, null, "hl", { fill: COLORS[h.color], "fill-opacity": "1", "mix-blend-mode": "multiply" });
  }
  removeHighlight(h) { this.rendition.annotations.remove(h.locator, "highlight"); }
  hasSelection() { return Boolean(this.lastContents?.window.getSelection()?.toString().trim()); }
  clearSelection() { this.lastContents?.window.getSelection().removeAllRanges(); }
}

// ======================================================================== PDF
class PdfEngine {
  async init(container, startAt, onRelocate) {
    const pdfjs = await import("https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/build/pdf.min.mjs");
    pdfjs.GlobalWorkerOptions.workerSrc = "https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/build/pdf.worker.min.mjs";
    this.pdfjs = pdfjs;
    // pdf.js fetches only the byte ranges it needs (HTTP Range), so a 300 MB PDF opens fast.
    this.doc = await pdfjs.getDocument({ url: fileUrl(bookId) }).promise;
    this.container = container;
    this.onRelocate = onRelocate;
    this.total = this.doc.numPages;
    container.addEventListener("mouseup", () => this.captureSelection());
    container.addEventListener("mousedown", () => closePanel());
    window.addEventListener("resize", debounce(() => this.render(this.page), 200));
    await this.render(Number(startAt) || 1);
  }
  async render(n) {
    this.page = Math.min(Math.max(1, n), this.total);
    const page = await this.doc.getPage(this.page);
    const base = page.getViewport({ scale: 1 });
    const scale = Math.min((this.container.clientWidth - 16) / base.width, (this.container.clientHeight - 16) / base.height) || 1;
    const viewport = page.getViewport({ scale });
    const ratio = window.devicePixelRatio || 1;

    const wrap = document.createElement("div");
    wrap.className = "pdf-page";
    wrap.style.width = `${viewport.width}px`;
    wrap.style.height = `${viewport.height}px`;
    const canvas = document.createElement("canvas");
    canvas.width = viewport.width * ratio;
    canvas.height = viewport.height * ratio;
    canvas.style.width = "100%";
    const textDiv = document.createElement("div");
    textDiv.className = "textLayer";
    textDiv.style.setProperty("--scale-factor", scale);
    const hlDiv = document.createElement("div");
    hlDiv.className = "hl-layer";
    wrap.append(canvas, hlDiv, textDiv);
    this.container.replaceChildren(wrap);
    this.wrap = wrap;
    this.hlDiv = hlDiv;

    await page.render({ canvasContext: canvas.getContext("2d"), viewport, transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : null }).promise;
    await new this.pdfjs.TextLayer({ textContentSource: page.streamTextContent(), container: textDiv, viewport }).render();
    highlights.forEach((h) => this.showHighlight(h));
    this.onRelocate({ page: this.page, total: this.total, locator: String(this.page), percent: (100 * this.page) / this.total });
  }
  async toc() {
    const outline = (await this.doc.getOutline()) || [];
    const flat = [];
    const walk = (items, level) => items.forEach((i) => { flat.push({ title: i.title, target: i.dest, level }); walk(i.items || [], level + 1); });
    walk(outline, 0);
    return flat;
  }
  async goTo(target) {
    if (typeof target === "number" || /^\d+$/.test(target)) return this.render(Number(target));
    const dest = typeof target === "string" ? await this.doc.getDestination(target) : target;
    if (!dest) return;
    const index = await this.doc.getPageIndex(dest[0]);
    return this.render(index + 1);
  }
  next() { return this.render(this.page + 1); }
  prev() { return this.render(this.page - 1); }
  pagesReady() { return true; }
  goToPage(n) { return this.render(n); }
  async overlaps(locatorA, locatorB) {
    const a = JSON.parse(locatorA), b = JSON.parse(locatorB);
    if (a.page !== b.page) return false;
    // Rectangles are [x, y, w, h] as fractions of the page; touching the same line counts.
    const hit = ([x1, y1, w1, h1], [x2, y2, w2, h2]) =>
      Math.min(x1 + w1, x2 + w2) - Math.max(x1, x2) > 0.002 && Math.min(y1 + h1, y2 + h2) - Math.max(y1, y2) > h1 * 0.4;
    return a.rects.some((ra) => b.rects.some((rb) => hit(ra, rb)));
  }
  locatorLabel(locator) {
    const page = /^\d+$/.test(locator) ? locator : JSON.parse(locator).page;
    return `Page ${page}`;
  }
  captureSelection() {
    const sel = window.getSelection();
    const text = sel.toString().trim();
    if (!text || !sel.rangeCount || !this.wrap.contains(sel.anchorNode)) return setSelection(null);
    // Store rectangles as fractions of the page so highlights survive zoom and window resizes.
    const box = this.wrap.getBoundingClientRect();
    const rects = [...sel.getRangeAt(0).getClientRects()]
      .filter((r) => r.width > 1)
      .map((r) => [(r.left - box.left) / box.width, (r.top - box.top) / box.height, r.width / box.width, r.height / box.height].map((v) => +v.toFixed(4)));
    setSelection({ locator: JSON.stringify({ page: this.page, rects }), text });
  }
  showHighlight(h) {
    const loc = JSON.parse(h.locator);
    if (loc.page !== this.page) return;
    for (const [x, y, w, hgt] of loc.rects) {
      const d = document.createElement("div");
      d.className = "hl";
      d.dataset.id = h.id;
      Object.assign(d.style, { left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${hgt * 100}%`, background: COLORS[h.color] });
      this.hlDiv.append(d);
    }
  }
  removeHighlight(h) { this.hlDiv.querySelectorAll(`[data-id="${h.id}"]`).forEach((d) => d.remove()); }
  hasSelection() {
    const sel = window.getSelection();
    return Boolean(sel.toString().trim() && this.wrap?.contains(sel.anchorNode));
  }
  clearSelection() { window.getSelection().removeAllRanges(); }
}

// ====================================================================== shell
// Highlighting: select text in the book, then press "Highlight" in the top bar and pick a colour.
function setSelection(selection) {
  pendingSelection = selection;
  $("#highlight-btn").classList.toggle("ready", Boolean(selection));
}

let overlapping = []; // existing highlights under the current selection

async function toggleHighlightMenu(open) {
  const menu = $("#hl-menu");
  open ??= menu.hidden;
  const hasText = Boolean(pendingSelection && engine?.hasSelection());
  if (open && hasText) {
    const checks = await Promise.all(highlights.map((h) => engine.overlaps(h.locator, pendingSelection.locator)));
    overlapping = highlights.filter((_, i) => checks[i]);
  } else if (!open) {
    overlapping = [];
  }
  $("#hl-hint").hidden = hasText;
  $("#hl-colors").hidden = !hasText;
  $("#hl-remove").hidden = !(open && overlapping.length);
  const current = overlapping.length ? overlapping[0].color : null;
  $("#hl-colors").querySelectorAll("[data-color]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.color === current)));
  menu.hidden = !open;
  $("#highlight-btn").setAttribute("aria-expanded", String(open));
}

function finishHighlightAction() {
  toggleHighlightMenu(false);
  engine.clearSelection();
  setSelection(null);
  renderHighlights();
}

async function deleteHighlights(list) {
  for (const h of list) {
    await api.deleteHighlight(h.id);
    engine.removeHighlight(h);
  }
  highlights = highlights.filter((h) => !list.includes(h));
}

// Keep the text selection alive while clicking the toolbar (a click would otherwise clear it).
for (const el of [$("#highlight-btn"), $("#hl-menu")]) el.addEventListener("mousedown", (ev) => ev.preventDefault());
$("#highlight-btn").addEventListener("click", () => toggleHighlightMenu());

// A colour picked on text that is already highlighted recolours that highlight: no duplicates.
$("#hl-colors").addEventListener("click", async (ev) => {
  const color = ev.target.dataset.color;
  if (!color || !pendingSelection) return;
  const existing = overlapping;
  if (existing.length && existing.every((h) => h.color === color)) return finishHighlightAction();
  const selection = existing.length
    ? { locator: existing[0].locator, text: existing[0].text }  // keep the original highlight's extent
    : pendingSelection;
  await deleteHighlights(existing);
  const saved = await api.addHighlight(bookId, { ...selection, color });
  highlights.push(saved);
  engine.showHighlight(saved);
  finishHighlightAction();
});

$("#hl-remove").addEventListener("click", async () => {
  await deleteHighlights(overlapping);
  finishHighlightAction();
});
document.addEventListener("mousedown", (ev) => { if (!ev.target.closest(".hl-wrap")) toggleHighlightMenu(false); });

const saveProgress = debounce((p) => api.saveProgress(bookId, { locator: p.locator, percent: Math.min(100, p.percent) }), 1500);
let current = null;

function onRelocate(p) {
  current = p;
  const input = $("#page-input"), slider = $("#page-slider");
  input.max = slider.max = p.total;
  if (document.activeElement !== input) input.value = p.page;
  if (!slider.matches(":active")) slider.value = p.page;
  $("#page-total").textContent = p.total;
  $("#page-loading").hidden = true;
  $("#page-jump").hidden = false;
  const marked = bookmarks.some((b) => b.locator === p.locator);
  $("#bookmark-btn").innerHTML = marked ? `★<span class="label"> Bookmarked</span>` : `☆<span class="label"> Bookmark</span>`;
  $("#bookmark-btn").title = marked ? "Remove bookmark" : "Bookmark this page";
  $("#bookmark-btn").setAttribute("aria-pressed", String(marked));
  saveProgress(p);
}

async function renderToc() {
  const items = await engine.toc();
  $("#toc").innerHTML = items.length
    ? items.map((t, i) => `<li style="padding-left:${t.level * 14}px"><button data-i="${i}">${e(t.title)}</button></li>`).join("")
    : `<li class="muted">This book has no table of contents.</li>`;
  $("#toc").onclick = (ev) => {
    const i = ev.target.dataset.i;
    if (i !== undefined) { engine.goTo(items[i].target); closePanel(); }
  };
}

function renderBookmarks() {
  $("#bookmarks").innerHTML = bookmarks.length
    ? bookmarks.map((b) => `<li><button data-go="${e(b.locator)}">${e(b.label || engine.locatorLabel(b.locator))}</button><button class="x" data-del="${b.id}" aria-label="Delete">×</button></li>`).join("")
    : `<li class="muted">No bookmarks yet.</li>`;
}

function renderHighlights() {
  $("#highlights").innerHTML = highlights.length
    ? highlights.map((h) => `<li><button data-go="${e(h.locator)}" class="quote" style="border-color:${COLORS[h.color]}">“${e(h.text.slice(0, 180))}”</button><button class="x" data-del="${h.id}" aria-label="Delete">×</button></li>`).join("")
    : `<li class="muted">Select text in the book to highlight it.</li>`;
}

$("#bookmarks").addEventListener("click", async (ev) => {
  if (ev.target.dataset.go) engine.goTo(ev.target.dataset.go);
  if (ev.target.dataset.del) {
    await api.deleteBookmark(ev.target.dataset.del);
    bookmarks = bookmarks.filter((b) => b.id !== Number(ev.target.dataset.del));
    renderBookmarks();
    if (current) onRelocate(current);
  }
});

$("#highlights").addEventListener("click", async (ev) => {
  const go = ev.target.dataset.go;
  if (go) engine.goTo(engine instanceof PdfEngine ? JSON.parse(go).page : go);
  if (ev.target.dataset.del) {
    const h = highlights.find((x) => x.id === Number(ev.target.dataset.del));
    await api.deleteHighlight(h.id);
    engine.removeHighlight(h);
    highlights = highlights.filter((x) => x !== h);
    renderHighlights();
  }
});

$("#bookmark-btn").addEventListener("click", async () => {
  if (!current) return;
  const existing = bookmarks.find((b) => b.locator === current.locator);
  if (existing) {
    await api.deleteBookmark(existing.id);
    bookmarks = bookmarks.filter((b) => b !== existing);
  } else {
    bookmarks.push(await api.addBookmark(bookId, { locator: current.locator, label: `Page ${current.page} of ${current.total}` }));
  }
  renderBookmarks();
  onRelocate(current);
});

document.querySelectorAll(".panel .tab").forEach((tab) =>
  tab.addEventListener("click", () => {
    document.querySelectorAll(".panel .tab").forEach((t) => t.classList.toggle("active", t === tab));
    document.querySelectorAll(".pane").forEach((p) => (p.hidden = p.id !== tab.dataset.pane));
  }),
);
function closePanel() { $("#panel").hidden = true; }
$("#panel-toggle").addEventListener("click", () => ($("#panel").hidden = !$("#panel").hidden));
// Clicking the page (or the arrows) closes the Contents panel.
for (const el of [$("#prev"), $("#next")]) el.addEventListener("mousedown", closePanel);
$("#close-btn").addEventListener("click", () => location.assign("/"));
$("#next").addEventListener("click", () => engine.next());
$("#prev").addEventListener("click", () => engine.prev());
document.addEventListener("keydown", (ev) => {
  if (ev.target.closest?.("input")) return;   // typing a page number
  if (ev.key === "ArrowRight") engine.next();
  if (ev.key === "ArrowLeft") engine.prev();
  if (ev.key === "Escape") { toggleHighlightMenu(false); $("#panel").hidden = true; }
});

// Jump to a page: type a number, or drag the slider.
function jumpToPage(n) {
  if (!engine?.pagesReady() || !Number.isFinite(n)) return;
  closePanel();
  Promise.resolve(engine.goToPage(Math.round(n))).catch((err) => console.warn("Could not open that page:", err));
}
$("#page-input").addEventListener("change", (ev) => jumpToPage(Number(ev.target.value)));
$("#page-input").addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.target.blur(); });
$("#page-input").addEventListener("focus", (ev) => ev.target.select());
$("#page-slider").addEventListener("input", (ev) => ($("#page-input").value = ev.target.value));
$("#page-slider").addEventListener("change", (ev) => jumpToPage(Number(ev.target.value)));

async function main() {
  const book = await api.book(bookId);
  document.title = `${book.title} — BookNook`;
  $("#book-title").textContent = book.title;
  [bookmarks, highlights] = await Promise.all([api.bookmarks(bookId), api.highlights(bookId)]);
  engine = book.format === "epub" ? new EpubEngine() : new PdfEngine();
  await engine.init($("#viewer"), book.progress?.locator, onRelocate);
  if (engine instanceof EpubEngine) highlights.forEach((h) => engine.showHighlight(h));
  renderToc();
  renderBookmarks();
  renderHighlights();
}

main().catch((err) => { $("#viewer").innerHTML = `<p class="error">Could not open this book: ${e(err.message)}</p>`; });
