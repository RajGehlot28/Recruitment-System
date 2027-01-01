(function () {
  const {
    apiBase,
    apiFetch,
    load,
    escapeHtml,
    showAlert,
    runSingleFlight,
    renderMarkdown,
    statusText,
    confirmDialog,
    loaderHtml,
    requireSession,
    signOut,
  } = window.HireFlowAPI;
  const { openCompare, openDrafts, evidenceItem } = window.HireFlowHR;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("hr-alert");
  const activeListEl = $("active-jobs-list");
  const pastListEl = $("past-jobs-list");
  const emptyEl = $("hr-empty");
  const jobDetailEl = $("hr-job-detail");
  const loadingEl = $("detail-loading");
  const jdBox = $("detail-jd-box");
  const appsList = $("applicants-list");

  const ACTIVE_STATUSES = new Set(["draft", "pending_approval", "published"]);
  // Applications that are out of the process are not ranked.
  const UNRANKED_STATUSES = new Set(["rejected", "withdrawn", "offer_declined", "revoked"]);

  let jobsList = [];
  let selectedId = null;
  let detail = null;
  let editing = false;

  function statusLabel(status) {
    if (status === "published") return "Published (Live)";
    if (status === "pending_approval") return "Awaiting approval";
    return statusText(status);
  }

  function renderJobList(container, items, emptyText) {
    container.innerHTML = items.length
      ? items
          .map(
            (c) => `
          <button type="button" class="list-item ${c.id === selectedId ? "active" : ""}" data-job-id="${escapeHtml(c.id)}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <strong style="font-size:13px;">${escapeHtml(c.title)}</strong>
              <span class="pill ${c.status === "published" ? "pill-teal" : ""}">${escapeHtml(statusLabel(c.status))}</span>
            </div>
            <div class="muted" style="margin-top:4px;">${escapeHtml(c.location)} &middot; ${escapeHtml(c.applications_count)} application${c.applications_count === 1 ? "" : "s"} &middot; ${escapeHtml(new Date(c.created_at).toLocaleDateString())}</div>
          </button>`
          )
          .join("")
      : `<p class="muted" style="margin:0;">${escapeHtml(emptyText)}</p>`;
  }

  function renderSidebar() {
    const active = jobsList.filter((c) => ACTIVE_STATUSES.has(c.status));
    const past = jobsList.filter((c) => !ACTIVE_STATUSES.has(c.status));
    $("active-count-title").textContent = `Active Jobs (${active.length})`;
    $("past-count-title").textContent = `Past Jobs (${past.length})`;
    renderJobList(activeListEl, active, "No active jobs yet. Use the Chatbot to create one.");
    renderJobList(pastListEl, past, "No past jobs yet.");
  }

  function actionButtons(job) {
    const hasJd = Boolean(job.job_description);
    const actions = [];
    const add = (action, label, style = "btn-outline") =>
      actions.push(`<button type="button" class="btn ${style}" data-action="${action}">${label}</button>`);
    if (job.status === "closed") {
      add("reopen", "Reopen Job", "");
    } else if (hasJd && job.status !== "published") {
      add("publish", "Approve &amp; Publish", "");
    }
    add("edit", hasJd ? "Edit Description" : "Write Description");
    add("generate", hasJd ? "Regenerate with AI" : "Generate with AI");
    if (job.status === "published") {
      add("copy", "Copy Public Link");
    }
    if (job.status !== "closed") add("close", "Close Job");
    return actions.join("");
  }

  function requirementsHtml(req) {
    const list = (label, values) =>
      values && values.length ? `<div><strong>${label}:</strong> ${escapeHtml(values.join(", "))}</div>` : "";
    const rows = [
      list("Must have", req.must_have_skills),
      list("Nice to have", req.nice_to_have_skills),
      req.experience_years != null
        ? `<div><strong>Experience:</strong> ${escapeHtml(req.experience_years)} years</div>`
        : "",
      req.compensation_range
        ? `<div><strong>Compensation:</strong> ${escapeHtml(req.compensation_range)}</div>`
        : "",
    ].join("");
    return rows ? `<div class="muted">${rows}</div>` : "";
  }

  function renderDetail(job) {
    if (job.id !== selectedId) return;
    detail = job;
    loadingEl.innerHTML = "";
    emptyEl.classList.add("hidden");
    jobDetailEl.classList.remove("hidden");
    $("detail-title").textContent = job.title;
    $("detail-meta").textContent =
      `${job.department} · ${job.location} · ${job.employment_type}`;
    const pill = $("detail-status-pill");
    pill.textContent = statusLabel(job.status);
    pill.className = `pill ${job.status === "published" ? "pill-teal" : ""}`;
    $("open-job-chatbot").href = `/chatbot?job_id=${encodeURIComponent(job.id)}`;
    $("job-actions").innerHTML = actionButtons(job);
    $("detail-requirements").innerHTML = requirementsHtml(job.requirements || {});

    if (editing) return;
    const jd = job.job_description;
    jdBox.innerHTML = jd
      ? `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
           <strong>${escapeHtml(jd.title)}</strong>
           <span class="pill">${escapeHtml(jd.approval_status)}</span>
         </div>
         <div class="markdown">${renderMarkdown(jd.content_markdown)}</div>`
      : `<p class="muted" style="margin:0;">No Job Description yet. Write one, generate one, or use the Chatbot.</p>`;
  }

  let applicantList = [];
  let ranking = null;
  const compared = new Set();

  function matchHtml(match) {
    if (!match) return "";
    const warning = match.flags.length
      ? `<div class="match-warning">This resume contains text that tries to instruct the AI. It was ignored: check the resume yourself.</div>`
      : "";
    if (match.state === "no_resume") return `${warning}<div class="muted">No readable resume to assess.</div>`;
    if (match.state === "outdated") {
      return `${warning}<div class="muted">The requirements or resume changed. Ask the Chatbot to rank again.</div>`;
    }
    if (match.state !== "assessed") return warning;
    const rows = match.results.map(evidenceItem).join("");
    return `${warning}
      <div class="match-summary">
        <strong>#${match.rank} &middot; ${match.score}% match</strong>
        <span class="muted">${match.must_met} of ${match.must_total} must-haves met</span>
      </div>
      <details><summary>Evidence for each requirement</summary><ul class="evidence">${rows}</ul></details>`;
  }

  function applicantCard(a, match) {
    const snap = a.applicant_snapshot || {};
    const skills = (a.parsed_profile && a.parsed_profile.skills) || [];
    const initials = a.candidate_name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0].toUpperCase())
      .join("");
    const resume = a.resume_document_id
      ? `<a class="btn btn-outline" href="${escapeHtml(apiBase())}/api/v1/applications/${encodeURIComponent(a.id)}/resume">Download resume</a>`
      : `<span class="muted">No resume</span>`;
    const linkedin = /^https?:\/\//i.test(snap.linkedin_url || "")
      ? `<a class="btn btn-outline" href="${escapeHtml(snap.linkedin_url)}" target="_blank" rel="noopener">LinkedIn</a>`
      : "";
    const contact = [a.candidate_email, snap.phone, snap.location]
      .filter(Boolean)
      .map(escapeHtml)
      .join(" &middot; ");
    const chips = skills
      .slice(0, 10)
      .map((skill) => `<span class="chip">${escapeHtml(skill)}</span>`)
      .join("");
    const more = skills.length > 10 ? `<span class="chip">+${skills.length - 10}</span>` : "";
    const report = `<a class="btn btn-outline" href="${escapeHtml(apiBase())}/api/v1/applications/${encodeURIComponent(a.id)}/report">Download report</a>`;
    const control = a.next_statuses.length
      ? `<div class="row">
           <select class="select status-select" aria-label="Next status for ${escapeHtml(a.candidate_name)}">
             <option value="">Choose next step</option>
             ${a.next_statuses.map((s) => `<option value="${s.value}" data-final="${s.final}">${statusText(s.value)}</option>`).join("")}
           </select>
           <button type="button" class="btn" data-update disabled>Update status</button>
         </div>`
      : `<span class="muted">Final status, no further changes</span>`;
    return `
      <article class="applicant" data-app-id="${escapeHtml(a.id)}" data-name="${escapeHtml(a.candidate_name)}">
        <div class="avatar" aria-hidden="true">${escapeHtml(initials)}</div>
        <div class="applicant-body">
          <div class="row">
            <strong class="applicant-name">${escapeHtml(a.candidate_name)}</strong>
            <span class="pill status-${escapeHtml(a.status)}">${escapeHtml(statusText(a.status))}</span>
          </div>
          <div class="muted">${contact}</div>
          <div class="muted">Applied ${escapeHtml(new Date(a.applied_at).toLocaleDateString())}</div>
          ${matchHtml(match)}
          ${!match && ranking && ranking.job_id === selectedId && ranking.candidates.some((m) => m.state === "assessed") && UNRANKED_STATUSES.has(a.status) ? `<div class="muted">Not ranked: this application is closed.</div>` : ""}
          ${match && match.state === "assessed" ? `<label class="muted"><input type="checkbox" data-compare ${compared.has(a.id) ? "checked" : ""} /> Compare</label>` : ""}
          ${chips ? `<div class="chips">${chips}${more}</div>` : ""}
          ${a.cover_note ? `<details><summary>Cover letter</summary><div class="cover-note">${escapeHtml(a.cover_note)}</div></details>` : ""}
          <div class="applicant-actions">
            <div class="row">${resume}${report}${linkedin}<button type="button" class="btn btn-outline" data-drafts>Messages</button></div>
            ${control}
          </div>
        </div>
      </article>`;
  }

  function renderApplicants(jobId, apps) {
    if (jobId !== selectedId) return;
    // The cached job list can be behind, so the loaded applicants decide the tab.
    if (!tabChosen && !editing) showTab(apps.length ? "applicants" : "description");
    $("applicants-title").textContent = `Applicants (${apps.length})`;
    applicantList = apps;
    drawApplicants();
  }

  function drawApplicants() {
    const matches = new Map();
    const order = new Map();
    ((ranking && ranking.job_id === selectedId && ranking.candidates) || []).forEach((m, i) => {
      matches.set(m.application_id, m);
      order.set(m.application_id, i);
    });
    const position = (a) => (order.has(a.id) ? order.get(a.id) : Number.MAX_SAFE_INTEGER);
    const sorted = [...applicantList].sort((a, b) => position(a) - position(b));
    // A redraw (ranking arriving late) must not wipe a status already being chosen.
    const chosen = [...appsList.querySelectorAll(".status-select")]
      .filter((select) => select.value)
      .map((select) => [select.closest("[data-app-id]").dataset.appId, select.value]);
    appsList.innerHTML = sorted.length
      ? sorted.map((a) => applicantCard(a, matches.get(a.id))).join("")
      : `<p class="muted" style="margin:0;">No applications yet.</p>`;
    chosen.forEach(([id, value]) => {
      const card = appsList.querySelector(`[data-app-id="${id}"]`);
      const select = card && card.querySelector(".status-select");
      if (!select || ![...select.options].some((o) => o.value === value)) return;
      select.value = value;
      card.querySelector("[data-update]").disabled = false;
    });
    drawRankingBar(matches);
    drawCompareButton();
  }

  function comparable() {
    if (!ranking || ranking.job_id !== selectedId) return [];
    return ranking.candidates
      .filter((m) => m.state === "assessed" && compared.has(m.application_id))
      .map((match) => ({
        match,
        name: (applicantList.find((a) => a.id === match.application_id) || {}).candidate_name || "",
      }));
  }

  function drawCompareButton() {
    const count = comparable().length;
    const button = $("compare-btn");
    button.classList.toggle("hidden", count < 2);
    button.textContent = `Compare ${count} candidates`;
  }

  function drawRankingBar(matches) {
    $("ranking-bar").classList.toggle("hidden", !applicantList.length);
    const values = [...matches.values()];
    const waiting = values.filter((m) => m.state === "not_assessed" || m.state === "outdated").length;
    const ranked = values.filter((m) => m.state === "assessed").length;
    let note = 'To rank applicants, ask the Chatbot: "best candidates for this job".';
    if (ranking && ranking.job_id === selectedId && !ranking.requirement_count) {
      note = "Add requirements to this job in the Chatbot to rank applicants.";
    } else if (ranked) {
      note = `${ranked} ranked${waiting ? `, ${waiting} to assess` : ""}. A guide only: you decide.`;
    }
    $("ranking-note").textContent = note;
  }

  function loadRanking(jobId) {
    return load(`/api/v1/jobs/${jobId}/ranking`, (data) => {
      if (jobId !== selectedId) return;
      ranking = data;
      drawApplicants();
    }).catch(() => {});
  }

  let tabChosen = false;

  function showTab(name) {
    document.querySelectorAll("[data-tab]").forEach((tab) => {
      const active = tab.dataset.tab === name;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", String(active));
    });
    $("panel-applicants").classList.toggle("hidden", name !== "applicants");
    $("panel-description").classList.toggle("hidden", name !== "description");
  }

  function fail(err, message) {
    loadingEl.innerHTML = "";
    showAlert(alertEl, err.message || message, "error");
  }

  function selectJob(id) {
    if (id !== selectedId) {
      editing = false;
      detail = null;
      showAlert(alertEl, "", "error");
      jobDetailEl.classList.add("hidden");
      const summary = jobsList.find((job) => job.id === id);
      tabChosen = false;
      compared.clear();
      showTab(summary && summary.applications_count ? "applicants" : "description");
      appsList.innerHTML = loaderHtml("Loading applicants...");
      $("applicants-title").textContent = "Applicants";
    }
    selectedId = id;
    renderSidebar();
    emptyEl.classList.add("hidden");

    void load(`/api/v1/jobs/${id}`, renderDetail, {
      onMiss: () => {
        loadingEl.innerHTML = loaderHtml("Loading job...");
      },
    })
      .then(() => {
        if (id === selectedId) loadingEl.innerHTML = "";
      })
      .catch((err) => fail(err, "Failed to load job"));
    void loadRanking(id);
    void load(`/api/v1/jobs/${id}/applications`, (apps) => renderApplicants(id, apps)).catch(
      (err) => fail(err, "Failed to load applicants")
    );
  }

  async function loadJobs() {
    try {
      await load(
        "/api/v1/jobs",
        (jobs) => {
          jobsList = jobs;
          renderSidebar();
          if (!selectedId) {
            const first = jobs.find((c) => ACTIVE_STATUSES.has(c.status)) || jobs[0];
            if (first) selectJob(first.id);
            else emptyEl.classList.remove("hidden");
          }
        },
        {
          onMiss: () => {
            activeListEl.innerHTML = loaderHtml("Loading jobs...");
          },
        }
      );
    } catch (err) {
      activeListEl.innerHTML = "";
      showAlert(alertEl, err.message || "Failed to load jobs", "error");
    }
  }

  async function refreshAfterChange(updated) {
    if (updated) renderDetail(updated);
    await loadJobs();
    selectJob(selectedId);
  }

  function openEditor() {
    editing = true;
    showTab("description");
    const jd = detail.job_description;
    jdBox.innerHTML = `
      <form id="jd-form" class="stack">
        <input id="jd-title" class="input" required minlength="2" maxlength="200" />
        <textarea id="jd-content" class="textarea textarea-mono" rows="18" required minlength="10"></textarea>
        <p class="muted" style="margin:0;">Saving requires approval again before the changes are public.</p>
        <div class="row">
          <button id="jd-save" type="submit" class="btn">Save Description</button>
          <button id="jd-cancel" type="button" class="btn btn-outline">Cancel</button>
        </div>
      </form>`;
    $("jd-title").value = jd ? jd.title : detail.title;
    $("jd-content").value = jd ? jd.content_markdown : "";
    $("jd-cancel").addEventListener("click", () => {
      editing = false;
      renderDetail(detail);
    });
    $("jd-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const jobId = selectedId;
      void runSingleFlight($("jd-save"), "Saving...", async () => {
        try {
          await apiFetch(`/api/v1/jobs/${jobId}/jd`, {
            method: "PUT",
            body: JSON.stringify({
              title: $("jd-title").value.trim(),
              content_markdown: $("jd-content").value.trim(),
            }),
          });
          editing = false;
          showAlert(alertEl, "Description saved. Review it, then approve and publish.", "success");
          await refreshAfterChange();
        } catch (err) {
          showAlert(alertEl, err.message || "Could not save", "error");
        }
      });
    });
  }

  const ACTIONS = {
    publish: {
      busy: "Publishing...",
      confirm: {
        title: "Publish job",
        message: "Have you reviewed the description? It will be visible to candidates.",
        confirmLabel: "Publish",
      },
      run: (id) => publish(id),
      done: "Job published to the career portal.",
    },
    reopen: {
      busy: "Reopening...",
      confirm: {
        title: "Reopen job",
        message: "Candidates will be able to see this job and apply again.",
        confirmLabel: "Reopen",
      },
      // Without a description there is nothing to publish, so it returns as a draft.
      run: (id) => (detail.job_description ? publish(id) : setStatus(id, "draft")),
      done: "Job reopened.",
    },
    generate: {
      busy: "Generating...",
      confirm: {
        title: "Regenerate description",
        message: "This replaces the current description and needs approval again.",
        confirmLabel: "Regenerate",
      },
      run: (id) =>
        apiFetch(`/api/v1/jobs/${id}/jd/generate`, { method: "POST", body: "{}" }),
      done: "Description generated. Review it before publishing.",
    },
    close: {
      busy: "Closing...",
      confirm: {
        title: "Close job",
        message: "Candidates will not be able to see it or apply. You can reopen it later.",
        confirmLabel: "Close job",
        danger: true,
      },
      run: (id) => setStatus(id, "closed"),
      done: "Job closed.",
    },
  };

  function publish(id) {
    return apiFetch(`/api/v1/jobs/${id}/approve-publish`, {
      method: "POST",
      body: JSON.stringify({ publish_now: true }),
    });
  }

  function setStatus(id, status) {
    return apiFetch(`/api/v1/jobs/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  }

  $("job-actions").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn || !detail) return;
    const name = btn.dataset.action;
    if (name === "edit") {
      openEditor();
      return;
    }
    if (name === "copy") {
      const link = `${window.location.origin}/job?id=${encodeURIComponent(detail.id)}`;
      try {
        await navigator.clipboard.writeText(link);
        showAlert(alertEl, `Copied: ${link}`, "success");
      } catch {
        showAlert(alertEl, link, "success");
      }
      return;
    }
    const action = ACTIONS[name];
    const needsConfirm = name !== "generate" || detail.job_description;
    const jobId = detail.id;
    if (needsConfirm && !(await confirmDialog(action.confirm))) return;
    void runSingleFlight(btn, action.busy, async () => {
      showAlert(alertEl, "", "error");
      try {
        await action.run(jobId);
        editing = false;
        showAlert(alertEl, action.done, "success");
        await refreshAfterChange();
      } catch (err) {
        showAlert(alertEl, err.message || "Action failed", "error");
      }
    });
  });

  appsList.addEventListener("change", (e) => {
    const card = e.target.closest("[data-app-id]");
    if (!card || !e.target.matches(".status-select")) return;
    card.querySelector("[data-update]").disabled = !e.target.value;
  });

  appsList.addEventListener("change", (e) => {
    const card = e.target.closest("[data-app-id]");
    if (!card || !e.target.matches("[data-compare]")) return;
    if (e.target.checked && compared.size >= 4) {
      e.target.checked = false;
      showAlert(alertEl, "Compare up to 4 candidates at a time.", "error");
      return;
    }
    if (e.target.checked) compared.add(card.dataset.appId);
    else compared.delete(card.dataset.appId);
    drawCompareButton();
  });

  appsList.addEventListener("click", (e) => {
    const button = e.target.closest("[data-drafts]");
    if (!button) return;
    const card = button.closest("[data-app-id]");
    openDrafts(card.dataset.appId, card.dataset.name);
  });

  $("compare-btn").addEventListener("click", () => openCompare(comparable()));

  appsList.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-update]");
    if (!button) return;
    const card = button.closest("[data-app-id]");
    const choice = card.querySelector(".status-select").selectedOptions[0];
    const status = choice.value;
    const final = choice.dataset.final === "true";
    const warning = final ? " This is final and cannot be undone." : "";
    const jobId = selectedId;
    const confirmed = await confirmDialog({
      title: "Update application status",
      message: `Change ${card.dataset.name} to "${statusText(status)}"?${warning}`,
      confirmLabel: "Update status",
      danger: final,
    });
    if (!confirmed) return;
    void runSingleFlight(button, "Saving...", async () => {
      try {
        await apiFetch(`/api/v1/applications/${card.dataset.appId}/status`, {
          method: "PATCH",
          body: JSON.stringify({ status }),
        });
        showAlert(alertEl, "Application status updated.", "success");
      } catch (err) {
        showAlert(alertEl, err.message || "Failed to update status", "error");
      }
      await load(`/api/v1/jobs/${jobId}/applications`, (apps) => renderApplicants(jobId, apps));
      await loadRanking(jobId);
    });
  });

  document.querySelectorAll("[data-tab]").forEach((tab) =>
    tab.addEventListener("click", () => {
      tabChosen = true;
      showTab(tab.dataset.tab);
    })
  );

  [activeListEl, pastListEl].forEach((list) =>
    list.addEventListener("click", (e) => {
      const item = e.target.closest("[data-job-id]");
      if (item) selectJob(item.dataset.jobId);
    })
  );

  $("hr-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("recruiter") && !user.roles.includes("admin"),
    redirect: "/login",
    onReady: (user) => {
      $("hr-identity").textContent = `${user.full_name} · Recruiter Workspace`;
      void loadJobs();
    },
  });
})();
