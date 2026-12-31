(function () {
  const { load, get, escapeHtml, showAlert, loaderHtml, applyBranding } = window.HireFlowAPI;

  const params = new URLSearchParams(window.location.search);
  const deepJobId = params.get("job") || params.get("apply");
  if (deepJobId) {
    const suffix = params.get("apply") ? "&apply=1" : "";
    window.location.replace(`/job?id=${encodeURIComponent(deepJobId)}${suffix}`);
    return;
  }

  const alertEl = document.getElementById("portal-alert");
  const emptyEl = document.getElementById("jobs-empty");
  const listEl = document.getElementById("jobs-list");
  const filterForm = document.getElementById("filter-form");
  const searchEl = document.getElementById("filter-search");
  const deptEl = document.getElementById("filter-dept");
  const locEl = document.getElementById("filter-loc");

  let jobs = null;
  let appliedJobIds = new Set();

  const includes = (value, term) => String(value || "").toLowerCase().includes(term);

  // Every published job is already loaded, so filtering needs no further requests.
  function filteredJobs() {
    const search = searchEl.value.trim().toLowerCase();
    const dept = deptEl.value.trim().toLowerCase();
    const loc = locEl.value.trim().toLowerCase();
    return jobs.filter(
      (job) =>
        (!search ||
          includes(job.title, search) ||
          includes(job.jd_title, search) ||
          includes(job.content_markdown, search)) &&
        (!dept || includes(job.department, dept)) &&
        (!loc || includes(job.location, loc))
    );
  }

  function render() {
    if (!jobs) return;
    const visible = filteredJobs();
    listEl.classList.toggle("hidden", !visible.length);
    emptyEl.classList.toggle("hidden", Boolean(visible.length));
    document.getElementById("jobs-empty-title").textContent = jobs.length
      ? "No positions match your filters."
      : "No open positions right now.";
    document.getElementById("jobs-empty-text").textContent = jobs.length
      ? "Try a different search or clear the filters."
      : "Please check back soon.";

    listEl.innerHTML = visible
      .map((job) => {
        const action = appliedJobIds.has(String(job.id))
          ? `<span class="btn btn-applied">Already Applied</span>`
          : `<span class="btn">View Job &amp; Apply &rarr;</span>`;
        return `
        <a href="/job?id=${encodeURIComponent(job.id)}" class="list-item" style="display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;padding:18px 20px;">
          <div>
            <div class="row">
              <strong style="font-size:16px;">${escapeHtml(job.title)}</strong>
              <span class="pill">${escapeHtml(job.employment_type)}</span>
            </div>
            <p class="muted" style="margin:6px 0 0 0;">
              ${escapeHtml(job.department)} &middot; ${escapeHtml(job.location)}
            </p>
          </div>
          ${action}
        </a>`;
      })
      .join("");
  }

  async function markApplied() {
    try {
      const me = await get("/api/v1/auth/me");
      if (me.account_type !== "candidate") return;
      document.getElementById("portal-signin-btn").classList.add("hidden");
      await load("/api/v1/candidate/applications", (apps) => {
        appliedJobIds = new Set(apps.map((a) => String(a.job_id)));
        render();
      });
    } catch {
      // Visitors who are not signed in simply see every job as open.
    }
  }

  filterForm.addEventListener("input", render);
  filterForm.addEventListener("reset", () => setTimeout(render));
  filterForm.addEventListener("submit", (e) => {
    e.preventDefault();
    render();
  });

  load("/api/v1/public/branding", applyBranding, { freshMs: 300000 }).catch(() => {});

  load(
    "/api/v1/public/jobs",
    (rows) => {
      jobs = rows;
      render();
    },
    {
      onMiss: () => {
        listEl.classList.remove("hidden");
        listEl.innerHTML = loaderHtml("Loading open positions...");
      },
    }
  ).catch((err) => {
    if (!jobs) listEl.classList.add("hidden");
    showAlert(alertEl, err.message || "Failed to load career portal", "error");
  });

  void markApplied();
})();
