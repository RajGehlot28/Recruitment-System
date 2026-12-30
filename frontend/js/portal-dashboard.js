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
  const alertEl = $("portal-dash-alert");
  const appsList = $("my-applications");
  const resumeList = $("resume-list");
  const consentStatusEl = $("future-consent-status");
  const profileForm = $("profile-form");
  const PROFILE_FIELDS = {
    "prof-name": "full_name",
    "prof-email": "email",
    "prof-phone": "phone",
    "prof-loc": "location",
    "prof-linkedin": "linkedin_url",
    "prof-summary": "summary",
  };

  let profileDirty = false;
  let pollTimer = null;

  function renderProfile(profile) {
    $("cand-identity").textContent = `Signed in as ${profile.full_name} (${profile.email})`;
    // A background refresh must not overwrite what is being typed.
    if (!profileDirty) {
      Object.entries(PROFILE_FIELDS).forEach(([id, key]) => {
        $(id).value = profile[key] || "";
      });
    }
    $("profile-save-btn").disabled = false;
  }

  function renderResume(docs) {
    const latest = docs[0];
    clearTimeout(pollTimer);
    if (!latest) {
      resumeList.innerHTML = `<p class="muted" style="margin:0;">No resume uploaded yet.</p>`;
      return;
    }
    const reading = latest.parse_status === "pending";
    const skills = (latest.structured_data && latest.structured_data.skills) || [];
    let note = "";
    if (reading) note = loaderHtml("Reading your resume...");
    else if (latest.parse_status === "failed") {
      note = `<p class="muted">${escapeHtml(latest.parse_error || "Details could not be read.")}</p>`;
    } else if (skills.length) {
      note = `<p class="muted">Skills found: ${escapeHtml(skills.slice(0, 12).join(", "))}</p>`;
    }
    resumeList.innerHTML = `
      <div class="card" style="padding:12px;background:#f8fafc;">
        <strong style="font-size:13px;">Current resume: ${escapeHtml(latest.filename)}</strong>
        ${note}
      </div>`;
    const age = Date.now() - new Date(latest.created_at).getTime();
    if (reading && age < 24 * 60 * 60 * 1000) {
      pollTimer = setTimeout(() => void loadResume(), 3000);
    }
  }

  function renderApplications(apps) {
    appsList.innerHTML = apps.length
      ? apps
          .map(
            (a) => `
            <div class="card" style="padding:14px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">
              <div>
                <strong style="font-size:14px;">${escapeHtml(a.job_title)}</strong>
                <p class="muted" style="margin:2px 0 0 0;">
                  ${escapeHtml(a.department)} &middot; ${escapeHtml(a.location)} &middot; Applied ${escapeHtml(new Date(a.applied_at).toLocaleDateString())}
                </p>
              </div>
              <div class="row">
                <span class="pill status-${escapeHtml(a.status)}">${escapeHtml(statusText(a.status))}</span>
                ${a.can_decline_offer ? `<button type="button" class="btn btn-outline" data-decline="${escapeHtml(a.id)}" data-job="${escapeHtml(a.job_title)}">Decline offer</button>` : ""}
                ${a.can_withdraw ? `<button type="button" class="btn btn-outline" data-withdraw="${escapeHtml(a.id)}" data-job="${escapeHtml(a.job_title)}">Withdraw</button>` : ""}
              </div>
            </div>`
          )
          .join("")
      : `<p class="muted" style="margin:0;">No applications yet. Browse open jobs to apply.</p>`;
  }

  function renderConsent(consents) {
    const latest = consents.find((c) => c.purpose === "future_recruitment");
    const optedIn = Boolean(latest && latest.granted && !latest.withdrawn_at);
    consentStatusEl.textContent = optedIn ? "Granted" : "Not granted";
    $("grant-consent").classList.toggle("hidden", optedIn);
    $("withdraw-consent").classList.toggle("hidden", !optedIn);
  }

  function section(path, render, target, options) {
    return load(path, render, {
      onMiss: () => {
        if (target) target.innerHTML = loaderHtml("Loading...");
      },
      ...options,
    }).catch((err) => {
      if (target) target.innerHTML = "";
      showAlert(alertEl, err.message || "Failed to load your data", "error");
    });
  }

  const loadResume = () => section("/api/v1/candidate/resumes", renderResume, resumeList);

  // Each panel appears as soon as its own data arrives.
  function loadAll() {
    void section("/api/v1/candidate/profile", renderProfile, null);
    void loadResume();
    void section("/api/v1/candidate/applications", renderApplications, appsList);
    void section("/api/v1/candidate/consents", renderConsent, consentStatusEl);
    void load(
      "/api/v1/public/branding",
      (branding) => {
        $("consent-future-label").textContent = branding.consent_future_recruitment_text || "";
      },
      { freshMs: 300000 }
    ).catch(() => {});
  }

  const CANDIDATE_ACTIONS = {
    withdraw: {
      title: "Withdraw application",
      message: (job) =>
        `Withdraw your application for ${job}? This cannot be undone and you cannot apply for this job again.`,
      confirmLabel: "Withdraw",
      busy: "Withdrawing...",
      path: "withdraw",
      done: "Application withdrawn.",
    },
    decline: {
      title: "Decline offer",
      message: (job) => `Decline the offer for ${job}? This cannot be undone.`,
      confirmLabel: "Decline offer",
      busy: "Declining...",
      path: "decline-offer",
      done: "Offer declined.",
    },
  };

  appsList.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-withdraw], [data-decline]");
    if (!button) return;
    const action = CANDIDATE_ACTIONS[button.dataset.withdraw ? "withdraw" : "decline"];
    const applicationId = button.dataset.withdraw || button.dataset.decline;
    const confirmed = await confirmDialog({
      title: action.title,
      message: action.message(button.dataset.job),
      confirmLabel: action.confirmLabel,
      danger: true,
    });
    if (!confirmed) return;
    void runSingleFlight(button, action.busy, async () => {
      try {
        await apiFetch(`/api/v1/candidate/applications/${applicationId}/${action.path}`, {
          method: "POST",
        });
        showAlert(alertEl, action.done, "success");
      } catch (err) {
        showAlert(alertEl, err.message || "The action failed", "error");
      }
      await section("/api/v1/candidate/applications", renderApplications, appsList, { freshMs: 0 });
    });
  });

  const resumeInput = $("resume-upload");
  const resumeUploadBtn = $("resume-upload-btn");
  resumeUploadBtn.addEventListener("click", () => resumeInput.click());
  resumeInput.addEventListener("change", async () => {
    const file = resumeInput.files && resumeInput.files[0];
    if (!file) return;
    await runSingleFlight(resumeUploadBtn, "Uploading...", async () => {
      showAlert(alertEl, "", "error");
      try {
        const form = new FormData();
        form.append("file", file);
        const doc = await apiFetch("/api/v1/candidate/resumes", { method: "POST", body: form });
        showAlert(alertEl, `${doc.filename} uploaded.`, "success");
        renderResume([doc]);
      } catch (err) {
        showAlert(alertEl, err.message || "Resume upload failed", "error");
      } finally {
        resumeInput.value = "";
      }
    });
  });

  profileForm.addEventListener("input", () => {
    profileDirty = true;
  });
  profileForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await runSingleFlight($("profile-save-btn"), "Saving...", async () => {
      showAlert(alertEl, "", "error");
      try {
        // Empty text is sent as is, so that a cleared field is really cleared.
        const body = {};
        Object.entries(PROFILE_FIELDS).forEach(([id, key]) => {
          if (key !== "email") body[key] = $(id).value.trim();
        });
        const profile = await apiFetch("/api/v1/candidate/profile", {
          method: "PATCH",
          body: JSON.stringify(body),
        });
        profileDirty = false;
        renderProfile(profile);
        showAlert(alertEl, "Profile updated.", "success");
      } catch (err) {
        showAlert(alertEl, err.message || "Profile update failed", "error");
      }
    });
  });

  async function setConsent(btn, granted) {
    await runSingleFlight(btn, "Saving...", async () => {
      showAlert(alertEl, "", "error");
      try {
        const record = await apiFetch("/api/v1/candidate/consents/future-recruitment", {
          method: "POST",
          body: JSON.stringify({ granted }),
        });
        renderConsent([record]);
        showAlert(
          alertEl,
          granted ? "Opted in to future recruitment." : "Future recruitment consent withdrawn.",
          "success"
        );
      } catch (err) {
        showAlert(alertEl, err.message || "Failed to update consent", "error");
      }
    });
  }

  $("grant-consent").addEventListener("click", (e) => void setConsent(e.currentTarget, true));
  $("withdraw-consent").addEventListener("click", (e) => void setConsent(e.currentTarget, false));
  $("cand-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/"))
  );

  void requireSession({
    allow: (user) => user.account_type === "candidate",
    redirect: "/portal/login",
    onReady: loadAll,
  });
})();
