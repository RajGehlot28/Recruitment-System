(function () {
  const {
    apiBase,
    apiFetch,
    escapeHtml,
    showAlert,
    runSingleFlight,
    statusText,
    requireSession,
    signOut,
    loaderHtml,
  } = window.HireFlowAPI;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("int-alert");

  // Only https addresses become links.
  const meetingLink = (url) =>
    url && url.startsWith("https://")
      ? `<a class="btn" href="${escapeHtml(url)}" target="_blank" rel="noopener">Join meeting</a>`
      : `<span class="muted">No meeting link</span>`;

  function feedbackHtml(item) {
    if (item.feedback_rating) {
      return `<p style="margin:0;"><strong>Your feedback:</strong> ${item.feedback_rating}/5,
        ${escapeHtml(statusText(item.feedback_recommendation))}</p>
        <p class="muted" style="margin:0;">${escapeHtml(item.feedback_summary || item.feedback_notes || "")}</p>`;
    }
    const id = escapeHtml(item.id);
    return `
      <form class="stack" data-feedback="${id}">
        <div class="row">
          <label>Rating
            <select class="select" name="rating" required>
              <option value="">Choose</option>
              ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}">${n}</option>`).join("")}
            </select>
          </label>
          <label>Recommendation
            <select class="select" name="recommendation" required>
              <option value="">Choose</option>
              <option value="hire">Hire</option>
              <option value="another_round">Another round</option>
              <option value="no_hire">Do not hire</option>
            </select>
          </label>
        </div>
        <textarea class="textarea" name="notes" rows="3" minlength="3" maxlength="4000" required
                  aria-label="Feedback notes" placeholder="What did you see? Job-related evidence only."></textarea>
        <div><button type="submit" class="btn">Save feedback</button></div>
      </form>`;
  }

  function card(item) {
    const resume = item.has_resume
      ? `<a class="btn btn-outline" href="${escapeHtml(`${apiBase()}/api/v1/interviewer/interviews/${item.id}/resume`)}">Resume</a>`
      : `<span class="muted">No resume</span>`;
    return `
      <article class="card stack">
        <div>
          <strong>${escapeHtml(item.candidate_name)}</strong>
          <span class="muted">${escapeHtml(item.candidate_email)}</span>
          <p class="muted" style="margin:2px 0 0 0;">
            ${escapeHtml(item.job_title)}, round ${item.round_number} &middot;
            ${escapeHtml(new Date(item.scheduled_at).toLocaleString())} &middot; ${item.duration_minutes} min
          </p>
        </div>
        <div class="row">${resume}${meetingLink(item.meeting_url)}</div>
        ${feedbackHtml(item)}
      </article>`;
  }

  const list = (items, empty) =>
    items.length ? items.map(card).join("") : `<p class="muted">${escapeHtml(empty)}</p>`;

  async function loadInterviews() {
    try {
      const view = await apiFetch("/api/v1/interviewer/interviews");
      $("upcoming-count").textContent = String(view.upcoming_count);
      $("past-count").textContent = String(view.past_count);
      $("upcoming-list").innerHTML = list(view.upcoming_interviews, "No upcoming interviews.");
      $("past-list").innerHTML = list(view.past_interviews, "No past interviews.");
    } catch (err) {
      $("upcoming-list").innerHTML = "";
      showAlert(alertEl, err.message, "error");
    }
  }

  document.addEventListener("submit", (e) => {
    const form = e.target.closest("[data-feedback]");
    if (!form) return;
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    void runSingleFlight(form.querySelector("button"), "Saving...", async () => {
      try {
        const result = await apiFetch(
          `/api/v1/interviewer/interviews/${form.dataset.feedback}/feedback`,
          { method: "POST", body: JSON.stringify({ ...data, rating: Number(data.rating) }) }
        );
        showAlert(alertEl, ["Feedback saved.", ...result.notes].join(" "), "success");
        await loadInterviews();
      } catch (err) {
        showAlert(alertEl, err.message, "error");
      }
    });
  });

  $("int-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("interviewer"),
    redirect: "/login",
    onReady: (user) => {
      $("int-identity").textContent = user.full_name;
      $("upcoming-list").innerHTML = loaderHtml("Loading interviews...");
      void loadInterviews();
    },
  });
})();
