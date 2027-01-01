(function () {
  const apiBase = () => window.HIREFLOW_API_URL || "http://localhost:8000";

  const CACHE_PREFIX = "hf-cache:";
  const EPOCH_KEY = "hf-epoch";
  const inFlight = new Map();
  let activeRequests = 0;
  let loginPath = null;

  /* ---------- loading indicator ---------- */

  function trackRequest(delta) {
    activeRequests = Math.max(0, activeRequests + delta);
    let bar = document.getElementById("hf-progress");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "hf-progress";
      bar.className = "progress-bar";
      document.body.appendChild(bar);
    }
    bar.classList.toggle("active", activeRequests > 0);
  }

  function loaderHtml(text) {
    return `<div class="loader" role="status"><span class="spinner"></span><span>${escapeHtml(text)}</span></div>`;
  }

  /* ---------- cache ----------
     Responses are kept per browser tab. Any change (or sign in / out) moves the
     shared epoch forward, which discards cached data in every tab. */

  const epoch = () => localStorage.getItem(EPOCH_KEY) || "0";

  function clearCache() {
    localStorage.setItem(EPOCH_KEY, `${Date.now()}-${Math.random()}`);
    Object.keys(sessionStorage)
      .filter((key) => key.startsWith(CACHE_PREFIX))
      .forEach((key) => sessionStorage.removeItem(key));
    inFlight.clear();
  }

  function readCache(path) {
    try {
      const entry = JSON.parse(sessionStorage.getItem(CACHE_PREFIX + path));
      return entry && entry.epoch === epoch() ? entry : null;
    } catch {
      return null;
    }
  }

  function writeCache(path, data, startedEpoch) {
    if (startedEpoch !== epoch()) return;
    try {
      sessionStorage.setItem(
        CACHE_PREFIX + path,
        JSON.stringify({ epoch: startedEpoch, at: Date.now(), data })
      );
    } catch {
      // Storage full or unavailable: carry on without caching.
    }
  }

  /* ---------- requests ---------- */

  function errorMessage(data, status) {
    const detail = data && data.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          const field = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "";
          return `${String(field).replace(/_/g, " ")}: ${item.msg}`;
        })
        .join(". ");
    }
    return `Request failed (${status})`;
  }

  async function apiFetch(path, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
    const headers = Object.assign(
      {},
      isFormData || !options.body ? {} : { "Content-Type": "application/json" },
      options.headers || {}
    );

    trackRequest(1);
    try {
      let response;
      try {
        response = await fetch(`${apiBase()}${path}`, {
          ...options,
          credentials: "include",
          headers,
        });
      } catch {
        throw new Error(
          `Cannot reach HireFlow API at ${apiBase()}. Make sure the backend server is running.`
        );
      }

      if (!response.ok) {
        const data = await response.json().catch(() => null);
        const error = new Error(errorMessage(data, response.status));
        error.status = response.status;
        if (response.status === 401 && loginPath && !path.includes("/auth/")) {
          clearCache();
          window.location.replace(loginPath);
        }
        throw error;
      }

      const body = await response.json();
      if (method !== "GET") clearCache();
      return body;
    } finally {
      trackRequest(-1);
    }
  }

  function fetchAndCache(path) {
    if (inFlight.has(path)) return inFlight.get(path);
    const startedEpoch = epoch();
    const request = apiFetch(path)
      .then((data) => {
        writeCache(path, data, startedEpoch);
        return data;
      })
      .finally(() => inFlight.delete(path));
    inFlight.set(path, request);
    return request;
  }

  /**
   * Show cached data at once, then check the server unless it is younger than freshMs
   * (only for data that rarely changes; other users' changes must show up).
   * render(data) runs again only if the server returned something different.
   */
  async function load(path, render, { freshMs = 0, onMiss } = {}) {
    const cached = readCache(path);
    if (cached) {
      render(cached.data);
      if (Date.now() - cached.at < freshMs) return cached.data;
    } else if (onMiss) {
      onMiss();
    }
    const data = await fetchAndCache(path);
    if (!cached || JSON.stringify(cached.data) !== JSON.stringify(data)) render(data);
    return data;
  }

  /** Cached value if fresh, otherwise fetched. For data that is not rendered directly. */
  function get(path, { freshMs = 15000 } = {}) {
    const cached = readCache(path);
    if (cached && Date.now() - cached.at < freshMs) return Promise.resolve(cached.data);
    return fetchAndCache(path);
  }

  /* ---------- formatting ---------- */

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function inlineMarkdown(escaped) {
    return escaped
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(
        /(https?:\/\/[^\s<]+[^\s<.,;:)])/g,
        '<a href="$1" target="_blank" rel="noopener">$1</a>'
      );
  }

  /** Headings, lists, emphasis and links. Input is escaped first, so it is safe. */
  function renderMarkdown(text) {
    let listTag = null;
    const out = [];
    const closeList = () => {
      if (listTag) out.push(`</${listTag}>`);
      listTag = null;
    };
    String(text ?? "")
      .split(/\r?\n/)
      .forEach((line) => {
        const heading = line.match(/^\s*(#{1,6})\s+(.*)$/);
        const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
        const numbered = line.match(/^\s*(\d+)[.)]\s+(.*)$/);
        const item = bullet ? bullet[1] : numbered && numbered[2];
        if (bullet || numbered) {
          const tag = bullet ? "ul" : "ol";
          if (listTag !== tag) {
            closeList();
            // A numbered list broken by bullet points carries on from its own number.
              out.push(numbered ? `<ol start="${Number(numbered[1])}">` : "<ul>");
            listTag = tag;
          }
          out.push(`<li>${inlineMarkdown(escapeHtml(item))}</li>`);
          return;
        }
        closeList();
        if (heading) {
          const level = Math.min(heading[1].length + 1, 5);
          out.push(`<h${level}>${inlineMarkdown(escapeHtml(heading[2]))}</h${level}>`);
        } else if (/^\s*-{3,}\s*$/.test(line)) {
          out.push("<hr />");
        } else if (line.trim()) {
          out.push(`<p>${inlineMarkdown(escapeHtml(line))}</p>`);
        }
      });
    closeList();
    return out.join("");
  }

  const statusText = (status) => String(status ?? "").replace(/_/g, " ");

  // In-page confirmation, resolving true only when the action button is chosen.
  function confirmDialog({ title, message, confirmLabel = "Confirm", danger = false }) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "modal";
      dialog.innerHTML = `
        <form method="dialog" class="stack">
          <h2></h2>
          <p class="muted"></p>
          <div class="row modal-actions">
            <button value="cancel" class="btn btn-outline">Cancel</button>
            <button value="ok" class="btn ${danger ? "btn-danger" : ""}" data-modal-ok></button>
          </div>
        </form>`;
      dialog.querySelector("h2").textContent = title;
      dialog.querySelector("p").textContent = message;
      dialog.querySelector("[data-modal-ok]").textContent = confirmLabel;
      dialog.addEventListener("close", () => {
        dialog.remove();
        resolve(dialog.returnValue === "ok");
      });
      document.body.appendChild(dialog);
      dialog.showModal();
    });
  }

  function showAlert(el, message, type) {
    if (!el) return;
    if (!message) {
      el.className = "alert hidden";
      el.textContent = "";
      return;
    }
    el.className = `alert ${type === "success" ? "alert-success" : "alert-error"}`;
    el.textContent = message;
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function runSingleFlight(button, loadingText, fn) {
    if (button) {
      if (button.dataset.busy === "1" || button.disabled) return undefined;
      button.dataset.busy = "1";
      button.disabled = true;
      button.dataset.originalHtml = button.innerHTML;
      button.innerHTML = `<span class="spinner spinner-inline"></span>${escapeHtml(loadingText || "Working...")}`;
    }
    try {
      return await fn();
    } finally {
      if (button) {
        delete button.dataset.busy;
        button.disabled = false;
        button.innerHTML = button.dataset.originalHtml;
        delete button.dataset.originalHtml;
      }
    }
  }

  /* ---------- session ---------- */

  /**
   * Gate a protected page. Redirects only when the server says the session is not
   * valid; a network or server problem shows a retry message instead.
   */
  async function requireSession({ allow, redirect, onReady }) {
    loginPath = redirect;
    const gate = document.getElementById("auth-gate");
    const shell = document.getElementById("protected-shell");
    let started = false;
    const reveal = (user) => {
      if (!allow(user)) {
        // An admin who opens a page that is not theirs goes back to the admin page.
        window.location.replace(user.roles.includes("admin") ? "/admin" : redirect);
        return;
      }
      gate.classList.add("hidden");
      shell.classList.remove("hidden");
      if (!started) {
        started = true;
        onReady(user);
      }
    };
    try {
      await load("/api/v1/auth/me", reveal, {
        onMiss: () => {
          gate.innerHTML = loaderHtml("Checking your session...");
        },
      });
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        clearCache();
        window.location.replace(redirect);
        return;
      }
      if (started) return;
      gate.classList.remove("hidden");
      gate.innerHTML = `<div class="card auth-card stack"><div class="alert alert-error">${escapeHtml(err.message)}</div><button type="button" class="btn" onclick="location.reload()">Try again</button></div>`;
    }
  }

  async function signOut(redirect) {
    try {
      await apiFetch("/api/v1/auth/logout", { method: "POST" });
    } finally {
      clearCache();
      window.location.replace(redirect);
    }
  }

  function applyBranding(branding) {
    if (branding.primary_color) {
      document.documentElement.style.setProperty("--primary-color", branding.primary_color);
    }
    document.getElementById("brand-logo").textContent = branding.logo_text || "HF";
    document.getElementById("brand-title").textContent =
      `${branding.company_name || "HireFlow"} Careers`;
    document.getElementById("brand-tagline").textContent = branding.tagline || "";
  }

  window.HireFlowAPI = {
    apiBase,
    apiFetch,
    load,
    get,
    escapeHtml,
    renderMarkdown,
    statusText,
    loaderHtml,
    showAlert,
    confirmDialog,
    runSingleFlight,
    requireSession,
    signOut,
    applyBranding,
  };
})();
