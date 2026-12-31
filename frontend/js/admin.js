(function () {
  const {
    apiFetch,
    load,
    escapeHtml,
    showAlert,
    runSingleFlight,
    statusText,
    confirmDialog,
    loaderHtml,
    requireSession,
    signOut,
  } = window.HireFlowAPI;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("admin-alert");
  const statsEl = $("admin-stats");
  const usersEl = $("users-list");
  const recentAppsEl = $("recent-apps");

  function renderOverview(overview) {
    const kpis = [
      ["Total Jobs", overview.total_jobs],
      ["Published Jobs", overview.published_jobs],
      ["Applications", overview.total_applications],
      ["Shortlisted", overview.shortlisted_count],
      ["Interviews", overview.interviews_count],
      ["Selected", overview.selected_count],
      ["Recruiters", overview.active_recruiters],
      ["Interviewers", overview.active_interviewers],
    ];
    statsEl.innerHTML = kpis
      .map(
        ([label, value]) => `
        <div class="card" style="padding:14px;">
          <div class="muted">${escapeHtml(label)}</div>
          <div class="stat-value">${escapeHtml(value)}</div>
        </div>`
      )
      .join("");

    recentAppsEl.innerHTML = overview.recent_applications.length
      ? overview.recent_applications
          .map(
            (a) => `
            <div class="applicant">
              <span><strong>${escapeHtml(a.candidate_name)}</strong> &rarr; ${escapeHtml(a.job_title)}</span>
              <span class="pill status-${escapeHtml(a.status)}">${escapeHtml(statusText(a.status))}</span>
            </div>`
          )
          .join("")
      : `<p class="muted">No applications yet.</p>`;
  }

  function renderUsers(users) {
    usersEl.innerHTML = users
      .map((u) => {
        const toggle = u.roles.includes("admin")
          ? ""
          : `<button type="button" class="btn btn-outline" data-user-id="${escapeHtml(u.id)}" data-active="${u.is_active}">${u.is_active ? "Deactivate" : "Activate"}</button>`;
        return `
          <div class="applicant">
            <div>
              <strong>${escapeHtml(u.full_name)}</strong>
              <div class="muted">${escapeHtml(u.email)}</div>
            </div>
            <div class="row">
              ${u.roles.map((r) => `<span class="pill">${escapeHtml(r)}</span>`).join("")}
              ${u.is_active ? "" : `<span class="pill">inactive</span>`}
              ${toggle}
            </div>
          </div>`;
      })
      .join("");
  }

  function renderSettings(settings) {
    const branding = settings.branding || {};
    $("fixed-company-name").textContent = branding.company_name || "HireFlow";
    $("fixed-brand-color").textContent = branding.primary_color || "#0F766E";
  }

  function section(path, render, target) {
    return load(path, render, {
      onMiss: () => {
        if (target) target.innerHTML = loaderHtml("Loading...");
      },
    }).catch((err) => {
      if (target) target.innerHTML = "";
      showAlert(alertEl, err.message || "Failed to load", "error");
    });
  }

  function loadAll() {
    void section("/api/v1/admin/overview", renderOverview, statsEl);
    void section("/api/v1/admin/users", renderUsers, usersEl);
    void section("/api/v1/admin/settings", renderSettings, null);
  }

  usersEl.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-user-id]");
    if (!btn) return;
    const activate = btn.dataset.active !== "true";
    if (
      !activate &&
      !(await confirmDialog({
        title: "Deactivate account",
        message: "Deactivate this account? They will be signed out.",
        confirmLabel: "Deactivate",
        danger: true,
      }))
    ) {
      return;
    }
    void runSingleFlight(btn, "Saving...", async () => {
      try {
        await apiFetch(`/api/v1/admin/users/${btn.dataset.userId}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: activate }),
        });
        showAlert(alertEl, activate ? "Account activated." : "Account deactivated.", "success");
        loadAll();
      } catch (err) {
        showAlert(alertEl, err.message || "Failed to update account", "error");
      }
    });
  });

  $("create-user-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    await runSingleFlight($("create-user-btn"), "Creating...", async () => {
      showAlert(alertEl, "", "error");
      try {
        await apiFetch("/api/v1/admin/users", {
          method: "POST",
          body: JSON.stringify({
            full_name: $("u-name").value.trim(),
            email: $("u-email").value.trim(),
            password: $("u-pass").value,
            roles: [form.querySelector('input[name="u-role"]:checked').value],
          }),
        });
        form.reset();
        showAlert(alertEl, "Internal account created.", "success");
        loadAll();
      } catch (err) {
        showAlert(alertEl, err.message || "Failed to create account", "error");
      }
    });
  });

  $("admin-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("admin"),
    redirect: "/login",
    onReady: (user) => {
      $("admin-email").textContent = user.email;
      loadAll();
    },
  });
})();
