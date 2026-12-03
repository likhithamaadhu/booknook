import { api, coverUrl, escapeHtml as e } from "./api.js";

const $ = (s) => document.querySelector(s);
let groupBy = "genre";

function card(book, extra = "") {
  return `
    <a class="card" href="/reader.html?id=${book.id}" title="${e(book.title)}">
      <img loading="lazy" src="${coverUrl(book.id)}" alt="">
      <div class="meta">
        <strong>${e(book.title)}</strong>
        <span>${e(book.author || "Unknown author")}</span>
        <span class="pill">${e(book.genre || book.format.toUpperCase())}</span>
        ${extra}
      </div>
    </a>`;
}

function render(items, emptyText) {
  $("#grid").innerHTML = items.length ? items.map((b) => card(b, b._extra || "")).join("") : `<p class="muted">${emptyText}</p>`;
}

async function loadFolders() {
  const folders = await api.folders(groupBy);
  $("#folders").innerHTML =
    `<li><button data-name="">All books</button></li>` +
    folders.map((f) => `<li><button data-name="${e(f.name)}">${e(f.name)} <span>${f.count}</span></button></li>`).join("");
}

async function openFolder(name) {
  $("#elsewhere").innerHTML = "";
  const params = { limit: 200, sort: groupBy === "author" ? "title" : "author" };
  if (name) params[groupBy] = name;
  const { items, total } = await api.books(params);
  $("#heading").textContent = name || "All books";
  $("#subheading").textContent = `${total} book${total === 1 ? "" : "s"}`;
  render(items, "No books yet. Put EPUB or PDF files in your library folder and press Rescan.");
}

async function runSearch(q) {
  $("#elsewhere").innerHTML = "";
  $("#heading").textContent = `Results for “${q}”`;
  const { items } = await api.search(q);
  items.forEach((b) => {
    if (b.matched_characters) b._extra = `<span class="hint">Character: ${e(b.matched_characters.join(", "))}</span>`;
  });
  $("#subheading").innerHTML = items.length
    ? `${items.length} match${items.length === 1 ? "" : "es"}`
    : `Nothing found. <button class="link" id="try-plot">Describe the plot instead?</button>`;
  render(items, "");
  $("#try-plot")?.addEventListener("click", showPlotPanel);
}

async function runPlotSearch(text) {
  $("#heading").textContent = "Books matching your plot";
  $("#subheading").textContent = "Searching your library and asking the AI…";
  $("#grid").innerHTML = "";
  const res = await api.plot(text);
  res.in_library.forEach((b) => { if (b.why) b._extra = `<span class="hint">${e(b.why)}</span>`; });
  $("#subheading").textContent = res.note || (res.in_library.length ? "In your library" : "None of your books match.");
  render(res.in_library, "");
  $("#elsewhere").innerHTML = res.elsewhere.length
    ? `<h2>Not in your library</h2><div class="grid">${res.elsewhere.map((b) => `
        <a class="card external" href="${e(b.url || "#")}" target="_blank" rel="noopener">
          ${b.cover_url ? `<img loading="lazy" src="${e(b.cover_url)}" alt="">` : `<img src="/img/no-cover.svg" alt="">`}
          <div class="meta"><strong>${e(b.title)}</strong><span>${e(b.author || "")} ${b.year ? "· " + b.year : ""}</span>
          ${b.why ? `<span class="hint">${e(b.why)}</span>` : ""}</div>
        </a>`).join("")}</div>`
    : "";
}

function showPlotPanel() {
  $("#plot-panel").hidden = false;
  $("#plot").focus();
}

async function refreshStatus() {
  const s = await api.status();
  const total = Object.values(s.books).reduce((a, b) => a + b, 0);
  const busy = s.worker.scanning || s.worker.queued || s.worker.current_book_id;
  $("#status").textContent = busy
    ? `Indexing… ${s.books.indexed || 0}/${total} ready, ${s.worker.queued} queued`
    : `${s.books.indexed || 0} books indexed${s.books.error ? `, ${s.books.error} failed` : ""}`;
  return busy;
}

// ---- events
$("#search-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const q = $("#q").value.trim();
  q ? runSearch(q) : openFolder("");
});
$("#plot-toggle").addEventListener("click", () => ($("#plot-panel").hidden ? showPlotPanel() : ($("#plot-panel").hidden = true)));
$("#plot-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const text = $("#plot").value.trim();
  if (text.length >= 10) runPlotSearch(text).catch((err) => ($("#subheading").textContent = err.message));
});
$("#folders").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button");
  if (btn) openFolder(btn.dataset.name);
});
document.querySelectorAll(".tab").forEach((tab) =>
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
    groupBy = tab.dataset.by;
    loadFolders();
  }),
);
$("#rescan").addEventListener("click", async () => { await api.rescan(); poll(); });

// Poll while the worker is busy, so new books appear as they're indexed.
let wasBusy = false;
async function poll() {
  const busy = await refreshStatus();
  if (busy || wasBusy) {
    await loadFolders();
    if (!$("#q").value.trim()) openFolder(""); // show newly indexed books
  }
  wasBusy = Boolean(busy);
  if (busy) setTimeout(poll, 3000);
}

loadFolders();
openFolder("");
poll();
