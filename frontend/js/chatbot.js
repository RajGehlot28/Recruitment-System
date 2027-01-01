(function () {
  const {
    apiFetch,
    load,
    get,
    escapeHtml,
    apiBase,
    showAlert,
    runSingleFlight,
    renderMarkdown,
    loaderHtml,
    requireSession,
    signOut,
  } = window.HireFlowAPI;

  const $ = (id) => document.getElementById(id);
  const threadsListEl = $("threads-list");
  const threadTitleEl = $("thread-title");
  const alertEl = $("chatbot-alert");
  const feedEl = $("chat-feed");
  const inputEl = $("chatbot-input");
  const sendBtn = $("chatbot-send-btn");

  const STARTER_PROMPTS = [
    "Create a Python Developer job in Jaipur requiring Python, FastAPI, PostgreSQL and draft the JD",
    "Approve and publish it now",
    "How many applications do we have?",
    "Close this job",
  ];

  let threads = [];
  let activeId = null;
  const conversations = new Map(); // id -> conversation with messages
  const pending = new Map(); // id -> message awaiting a reply

  function renderThreads() {
    const active = conversations.get(activeId);
    const rows =
      active && !threads.some((t) => t.id === active.id) ? [active, ...threads] : threads;
    threadsListEl.innerHTML = rows.length
      ? rows
          .map(
            (t) => `
          <button type="button" class="chatgpt-thread-btn ${t.id === activeId ? "active" : ""}" data-thread-id="${escapeHtml(t.id)}">
            <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(t.title)}</div>
            <div style="font-size:11px;color:#94a3b8;margin-top:2px;">${escapeHtml(new Date(t.created_at).toLocaleDateString())}</div>
          </button>`
          )
          .join("")
      : `<div style="font-size:12px;color:#94a3b8;">No chat history yet.</div>`;
  }

  function downloadLink(message) {
    const file = message.metadata_json && message.metadata_json.download;
    if (!file || !file.path.startsWith("/api/v1/")) return "";
    return `<div class="row"><a class="btn" href="${escapeHtml(apiBase() + file.path)}">${escapeHtml(file.label)}</a></div>`;
  }

  function bubble(message) {
    return message.role === "user"
      ? `<div class="chatgpt-bubble chatgpt-bubble-user">${escapeHtml(message.content)}</div>`
      : `<div class="chatgpt-bubble chatgpt-bubble-assistant markdown">${renderMarkdown(message.content)}</div>${downloadLink(message)}`;
  }

  // Draws only the open thread, so a late reply can never appear in another one.
  function renderFeed() {
    const conv = conversations.get(activeId);
    const waiting = pending.get(activeId);
    sendBtn.disabled = !conv || Boolean(waiting);
    if (!conv) {
      feedEl.innerHTML = loaderHtml("Loading conversation...");
      return;
    }
    threadTitleEl.textContent = conv.title;
    let html = conv.messages.map(bubble).join("");
    const last = conv.messages[conv.messages.length - 1];
    if (!waiting && last && last.metadata_json && last.metadata_json.pending_status) {
      html += `
        <div class="row">
          <button type="button" class="btn" data-reply="Confirm">Confirm change</button>
          <button type="button" class="btn btn-outline" data-reply="Cancel">Cancel</button>
        </div>`;
    }
    if (waiting) {
      html += bubble({ role: "user", content: waiting });
      html += `<div class="chatgpt-bubble chatgpt-bubble-assistant">${loaderHtml("Working on it...")}</div>`;
    }
    if (!html) {
      html = `
        <div class="card stack" style="margin-top:24px;text-align:center;">
          <h2 style="margin:0;font-size:18px;">How can I help with hiring today?</h2>
          <p class="muted" style="margin:0;">I can create jobs, draft Job Descriptions, publish after your review, and close roles.</p>
          <div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:center;">
            ${STARTER_PROMPTS.map((p) => `<button type="button" class="btn btn-outline starter-chip">${escapeHtml(p)}</button>`).join("")}
          </div>
        </div>`;
    }
    feedEl.innerHTML = html;
    feedEl.scrollTop = feedEl.scrollHeight;
  }

  async function openThread(id) {
    activeId = id;
    showAlert(alertEl, "", "error");
    threadTitleEl.textContent = (threads.find((t) => t.id === id) || {}).title || "Loading...";
    renderThreads();
    renderFeed();
    try {
      await load(`/api/v1/assistant/conversations/${id}`, (conv) => {
        if (pending.has(id)) return;
        conversations.set(id, conv);
        if (activeId === id) renderFeed();
      });
    } catch (err) {
      if (activeId !== id) return;
      feedEl.innerHTML = "";
      showAlert(alertEl, err.message || "Failed to load thread", "error");
    }
  }

  async function createThread(jobId = null) {
    const conv = await apiFetch("/api/v1/assistant/conversations", {
      method: "POST",
      body: JSON.stringify({ job_id: jobId, title: "New Chat" }),
    });
    conversations.set(conv.id, conv);
    activeId = conv.id;
    renderThreads();
    renderFeed();
    inputEl.focus();
  }

  async function refreshThreads() {
    await load("/api/v1/assistant/conversations", (rows) => {
      threads = rows;
      renderThreads();
    });
  }

  async function send(text) {
    const id = activeId;
    const conv = conversations.get(id);
    if (!conv || pending.has(id)) return;
    pending.set(id, text);
    inputEl.value = "";
    showAlert(alertEl, "", "error");
    renderFeed();
    try {
      const turn = await apiFetch(`/api/v1/assistant/conversations/${id}/messages`, {
        method: "POST",
        body: JSON.stringify({ message: text }),
      });
      conv.title = turn.conversation_title || conv.title;
      conv.messages = [...conv.messages, turn.user_message, turn.assistant_message];
      conv.job_id = turn.job_id || conv.job_id;
      pending.delete(id);
      if (activeId === id) {
        renderFeed();
        if (turn.published) {
          showAlert(alertEl, "Job published. Candidates can now see it.", "success");
        } else if (turn.job_created) {
          showAlert(
            alertEl,
            "Job created. Review the description, then say 'Approve and publish'.",
            "success"
          );
        }
      }
      await refreshThreads();
    } catch (err) {
      pending.delete(id);
      if (activeId === id) {
        renderFeed();
        inputEl.value = text; // Keep the message so it can be sent again.
        showAlert(alertEl, err.message || "Chatbot request failed", "error");
      }
    }
  }

  async function start() {
    threadsListEl.innerHTML = loaderHtml("Loading chats...");
    feedEl.innerHTML = loaderHtml("Loading...");
    sendBtn.disabled = true;
    const params = new URLSearchParams(window.location.search);
    const conversationId = params.get("conversation_id");
    const jobId = params.get("job_id");
    try {
      threads = await get("/api/v1/assistant/conversations");
      renderThreads();
      const existing = jobId ? threads.find((t) => t.job_id === jobId) : null;
      if (conversationId) await openThread(conversationId);
      else if (existing) await openThread(existing.id);
      else if (jobId) await createThread(jobId);
      else if (threads.length) await openThread(threads[0].id);
      else await createThread();
    } catch (err) {
      threadsListEl.innerHTML = "";
      feedEl.innerHTML = "";
      showAlert(alertEl, err.message || "Failed to load the assistant", "error");
    }
  }

  threadsListEl.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-thread-id]");
    if (btn) void openThread(btn.dataset.threadId);
  });
  feedEl.addEventListener("click", (e) => {
    const answer = e.target.closest("[data-reply]");
    if (answer) {
      void send(answer.dataset.reply);
      return;
    }
    const chip = e.target.closest(".starter-chip");
    if (!chip) return;
    inputEl.value = chip.textContent;
    inputEl.focus();
  });
  $("new-thread-btn").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Creating...", () =>
      createThread().catch((err) => showAlert(alertEl, err.message, "error"))
    )
  );
  $("chatbot-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = inputEl.value.trim();
    if (text) void send(text);
  });
  $("chatbot-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("recruiter") && !user.roles.includes("admin"),
    redirect: "/login",
    onReady: () => void start(),
  });
})();
