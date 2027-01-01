(function () {
  const {
    load,
    escapeHtml,
    showAlert,
    runSingleFlight,
    statusText,
    loaderHtml,
    requireSession,
    signOut,
  } = window.HireFlowAPI;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("talent-alert");
  const listEl = $("talent-list");
  let query = "";

  function card(c) {
    const contact = [c.email, c.phone, c.location].filter(Boolean).map(escapeHtml).join(" &middot; ");
    const experience =
      c.years_of_experience === null ? "" : `<div class="muted">${escapeHtml(c.years_of_experience)} years of experience</div>`;
    const chips = c.skills.map((s) => `<span class="chip">${escapeHtml(s)}</span>`).join("");
    const applications = c.applications
      .map(
        (a) =>
          `<div>${escapeHtml(a.job_title)} <span class="pill status-${escapeHtml(a.status)}">${escapeHtml(statusText(a.status))}</span></div>`
      )
      .join("");
    const duplicates = c.duplicates.length
      ? `<div class="match-warning">Possible duplicate: ${c.duplicates
          .map((d) => `${escapeHtml(d.name)} (${escapeHtml(d.reason.toLowerCase())})`)
          .join(", ")}. Check before acting.</div>`
      : "";
    return `
      <article class="applicant">
        <div class="applicant-body">
          <strong class="applicant-name">${escapeHtml(c.name)}</strong>
          <div class="muted">${contact}</div>
          ${experience}${duplicates}
          ${chips ? `<div class="chips">${chips}</div>` : ""}
          ${applications}
        </div>
      </article>`;
  }

  function render(data) {
    $("talent-count").textContent = `${data.total} candidate${data.total === 1 ? "" : "s"}`;
    listEl.innerHTML = data.candidates.length
      ? data.candidates.map(card).join("")
      : `<p class="muted">No candidates found.</p>`;
  }

  function refresh() {
    const wanted = query;
    return load(
      `/api/v1/talent/candidates?q=${encodeURIComponent(wanted)}`,
      (data) => {
        if (wanted === query) render(data);
      },
      {
        onMiss: () => {
          listEl.innerHTML = loaderHtml("Loading candidates...");
        },
      }
    ).catch((err) => {
      listEl.innerHTML = "";
      showAlert(alertEl, err.message || "Could not load candidates", "error");
    });
  }

  $("talent-search").addEventListener("submit", (e) => {
    e.preventDefault();
    query = $("talent-query").value.trim();
    void refresh();
  });

  $("talent-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("recruiter") && !user.roles.includes("admin"),
    redirect: "/login",
    onReady: (user) => {
      $("talent-identity").textContent = user.full_name;
      void refresh();
    },
  });
})();
