const NEWS_REFRESH_MS = 60000;

function _escapeHtml(s) {
  const div = document.createElement("div");
  div.textContent = s == null ? "" : String(s);
  return div.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function _safeNewsLink(link) {
  return typeof link === "string" && /^https?:\/\//i.test(link) ? link : "#";
}

function _newsTimeAgo(publishedAt) {
  if (!publishedAt) return "";
  const diffMs = Date.now() - new Date(publishedAt).getTime();
  if (Number.isNaN(diffMs)) return "";
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

async function refreshNews() {
  const el = document.getElementById("news-list");
  try {
    const data = await apiGet("/api/news?limit=5");
    const items = data.items || [];
    if (!items.length) {
      el.textContent = "No news available right now.";
    } else {
      el.innerHTML = items
        .map((n) => `<a class="news-item" href="${_escapeHtml(_safeNewsLink(n.link))}" target="_blank" rel="noopener noreferrer">
          <span class="news-source-tag tag-${n.category === "announcement" ? "announcement" : "news"}">${_escapeHtml(n.source)}</span>
          <span class="news-title">${_escapeHtml(n.title)}</span>
          <span class="news-time">${_escapeHtml(_newsTimeAgo(n.published_at))}</span>
        </a>`)
        .join("");
    }
    document.getElementById("news-updated-at").textContent =
      data.updated_at ? `Updated ${new Date(data.updated_at).toLocaleTimeString("en-IN")}` : "";
  } catch (e) {
    el.textContent = "News unavailable";
  }
}

pollWhileVisible("overview", refreshNews, NEWS_REFRESH_MS);
