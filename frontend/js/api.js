// Thin wrapper around the backend REST API.
async function request(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`${res.status}: ${detail.slice(0, 200)}`);
  }
  return res.status === 204 ? null : res.json();
}

export const api = {
  status: () => request("GET", "/api/status"),
  rescan: () => request("POST", "/api/library/scan"),
  folders: (by) => request("GET", `/api/folders?by=${by}`),
  books: (params = {}) => request("GET", "/api/books?" + new URLSearchParams(params)),
  book: (id) => request("GET", `/api/books/${id}`),
  search: (q) => request("GET", "/api/search?" + new URLSearchParams({ q })),
  plot: (description) => request("POST", "/api/search/plot", { description }),
  highlights: (id) => request("GET", `/api/books/${id}/highlights`),
  addHighlight: (id, h) => request("POST", `/api/books/${id}/highlights`, h),
  deleteHighlight: (hid) => request("DELETE", `/api/highlights/${hid}`),
  bookmarks: (id) => request("GET", `/api/books/${id}/bookmarks`),
  addBookmark: (id, b) => request("POST", `/api/books/${id}/bookmarks`, b),
  deleteBookmark: (bid) => request("DELETE", `/api/bookmarks/${bid}`),
  saveProgress: (id, p) => request("PUT", `/api/books/${id}/progress`, p),
};

export const fileUrl = (id) => `/api/books/${id}/file`;
export const coverUrl = (id) => `/api/books/${id}/cover`;

export function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

export function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}
