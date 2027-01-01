(function () {
  const { apiFetch, escapeHtml, showAlert, runSingleFlight, statusText, requireSession, signOut } =
    window.HireFlowAPI;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("ins-alert");
  const figure = (value, unit = "") => (value === null ? "-" : `${value}${unit}`);

  function renderAnalytics(data) {
    $("ins-figures").innerHTML = [
      ["Average days to hire", figure(data.average_days_to_hire)],
      ["Interviewed and selected", figure(data.interview_to_selection_pct, "%")],
      ["Offers accepted", figure(data.offer_acceptance_pct, "%")],
      ["Withdrew or declined", data.dropped_off],
    ]
      .map(
        ([label, value]) =>
          `<div class="card"><p class="muted" style="margin:0;">${label}</p><div class="stat-value">${escapeHtml(value)}</div></div>`
      )
      .join("");
    $("ins-funnel").innerHTML = data.funnel
      .map((row) => `<tr><td>${escapeHtml(row.stage)}</td><td>${row.count}</td></tr>`)
      .join("");
    const items = [
      ...data.follow_ups,
      ...data.waiting_longest.map((w) => `${w.name}: ${w.status} for ${w.days} days`),
    ];
    $("ins-attention").innerHTML = items.length
      ? items.map((text) => `<p style="margin:0;">${escapeHtml(text)}</p>`).join("")
      : `<p class="muted" style="margin:0;">Nothing is waiting.</p>`;
    const names = {
      email: "Email",
      google_calendar: "Google Calendar",
      google_sheets: "Google Sheets",
      zoom: "Zoom",
    };
    $("ins-connections").textContent = Object.entries(names)
      .map(([key, name]) => `${name}: ${data.connected[key] ? "connected" : "not connected"}`)
      .join("  ·  ");
  }

  function renderOffers(offers) {
    $("ins-offers").innerHTML = offers.length
      ? offers
          .map(
            (o) => `<tr><td>${escapeHtml(o.candidate_name)}</td><td>${escapeHtml(o.job_title)}</td>
              <td>${escapeHtml(o.salary)}</td><td>${escapeHtml(statusText(o.status))}</td>
              <td>${escapeHtml(o.expires_on)}</td></tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted">No offers yet.</td></tr>`;
  }

  function renderTemplates(data) {
    $("tpl-offer").value = data.offer_letter || "";
    $("tpl-criteria").value = (data.evaluation_criteria || []).join("\n");
  }

  const lines = (id) =>
    $(id)
      .value.split("\n")
      .map((line) => line.trim())
      .filter(Boolean);

  const show = (path, render) =>
    apiFetch(path)
      .then(render)
      .catch((err) => showAlert(alertEl, err.message, "error"));

  $("templates-form").addEventListener("submit", (e) => {
    e.preventDefault();
    void runSingleFlight(e.target.querySelector("button"), "Saving...", async () => {
      try {
        await apiFetch("/api/v1/templates", {
          method: "PUT",
          body: JSON.stringify({
            offer_letter: $("tpl-offer").value,
            evaluation_criteria: lines("tpl-criteria"),
          }),
        });
        showAlert(alertEl, "Templates saved.", "success");
      } catch (err) {
        showAlert(alertEl, err.message, "error");
      }
    });
  });

  $("sync-btn").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Syncing...", async () => {
      try {
        const result = await apiFetch("/api/v1/sheets/sync", { method: "POST" });
        const changes = result.changes.map(
          (c) => `${c.name}: the sheet asks for ${statusText(c.to)} (now ${statusText(c.from)})`
        );
        $("sync-result").textContent = [
          `Synced ${result.rows} applications to the ${result.sheet}.`,
          ...changes,
          changes.length ? "Ask the chatbot to sync the sheet to review and apply them." : "",
        ].join("\n");
      } catch (err) {
        showAlert(alertEl, err.message, "error");
      }
    })
  );

  $("ins-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("recruiter") && !user.roles.includes("admin"),
    redirect: "/login",
    onReady: (user) => {
      $("ins-identity").textContent = user.full_name;
      void show("/api/v1/analytics", renderAnalytics);
      void show("/api/v1/offers", renderOffers);
      void show("/api/v1/templates", renderTemplates);
    },
  });
})();
