(function () {
  const { apiFetch, escapeHtml, runSingleFlight, requireSession, signOut, loaderHtml } =
    window.HireFlowAPI;

  function renderRows(tbody, rows, emptyLabel) {
    if (!rows || !rows.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="muted" style="text-align:center;padding:20px;">${escapeHtml(emptyLabel)}</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map(
        (item) => `
        <tr>
          <td>${escapeHtml(new Date(item.scheduled_at).toLocaleString())}</td>
          <td><strong>${escapeHtml(item.candidate_name)}</strong></td>
          <td>${escapeHtml(item.candidate_email)}</td>
          <td>${
            item.resume_download_url
              ? `<a href="${escapeHtml(item.resume_download_url)}" target="_blank" rel="noopener" style="color:var(--primary-color);font-weight:600;">${escapeHtml(item.resume_filename || "View Resume")}</a>`
              : `<span class="muted">Not attached</span>`
          }</td>
          <td>${
            item.zoom_link
              ? `<a href="${escapeHtml(item.zoom_link)}" target="_blank" rel="noopener" class="btn">Join Zoom</a>`
              : `<span class="muted">-</span>`
          }</td>
        </tr>
      `
      )
      .join("");
  }

  async function loadInterviews() {
    const upcoming = document.getElementById("upcoming-body");
    const past = document.getElementById("past-body");
    [upcoming, past].forEach((body) => {
      body.innerHTML = `<tr><td colspan="5">${loaderHtml("Loading interviews...")}</td></tr>`;
    });
    try {
      const view = await apiFetch("/api/v1/interviewer/interviews");
      document.getElementById("upcoming-count").textContent = String(view.upcoming_count);
      document.getElementById("past-count").textContent = String(view.past_count);
      document.getElementById("int-note").textContent = view.note || "";
      renderRows(upcoming, view.upcoming_interviews, "No upcoming interviews scheduled yet.");
      renderRows(past, view.past_interviews, "No past interviews recorded yet.");
    } catch (err) {
      renderRows(upcoming, [], err.message);
      renderRows(past, [], err.message);
    }
  }

  document.getElementById("int-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("interviewer"),
    redirect: "/login",
    onReady: (user) => {
      document.getElementById("int-identity").textContent = user.full_name;
      void loadInterviews();
    },
  });
})();
