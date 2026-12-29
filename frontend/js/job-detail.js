(function () {
  const {
    apiFetch,
    load,
    get,
    showAlert,
    runSingleFlight,
    renderMarkdown,
    loaderHtml,
    applyBranding,
  } = window.HireFlowAPI;

  const params = new URLSearchParams(window.location.search);
  const jobId = params.get("id");
  const shouldAutoOpenApply = params.get("apply") === "1";
  const MAX_RESUME_BYTES = 5 * 1024 * 1024;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("job-alert");
  const applyAlertEl = $("apply-alert");
  const loadingEl = $("job-loading");
  const jobCardEl = $("job-card");
  const openBtn = $("open-apply-btn");
  const applySectionEl = $("apply-section");
  const resumeBtnEl = $("job-resume-btn");
  const resumeInputEl = $("job-resume-upload");
  const submitBtn = $("job-apply-submit");

  let currentJob = null;
  let isCandidate = false;
  let lastResume = null;
  let hasApplied = false;
  let prefilled = false;
  let detailsReady = null;

  function markAsApplied() {
    hasApplied = true;
    applySectionEl.classList.add("hidden");
    openBtn.textContent = "Already Applied";
    openBtn.disabled = true;
    openBtn.classList.add("btn-applied");
  }

  function renderResume() {
    $("last-resume-name").textContent = lastResume ? lastResume.filename : "No resume uploaded yet";
    $("last-resume-hint").textContent = lastResume
      ? "This resume will be sent with your application. Upload a new one to replace it."
      : "Upload a PDF or DOCX file (max 5 MB).";
    resumeBtnEl.textContent = lastResume ? "Replace Resume" : "Upload Your Resume";
  }

  async function loadCandidateDetails() {
    const [profile, docs, consents] = await Promise.all([
      get("/api/v1/candidate/profile"),
      get("/api/v1/candidate/resumes", { freshMs: 0 }),
      get("/api/v1/candidate/consents", { freshMs: 0 }),
    ]);
    lastResume = docs[0] || null;
    renderResume();
    if (prefilled) return;
    prefilled = true;
    const fill = (id, value) => {
      if (!$(id).value) $(id).value = value || "";
    };
    fill("apply-name", profile.full_name);
    fill("apply-email", profile.email);
    fill("apply-phone", profile.phone);
    fill("apply-location", profile.location);
    fill("apply-linkedin", profile.linkedin_url);
    // Keep an earlier choice, so applying again does not silently withdraw it.
    const future = consents.find((c) => c.purpose === "future_recruitment");
    $("job-consent-future").checked = Boolean(future && future.granted && !future.withdrawn_at);
  }

  async function openApplyForm() {
    if (hasApplied) return;
    if (!isCandidate) {
      window.location.href = `/portal/login?job=${encodeURIComponent(jobId)}`;
      return;
    }
    applySectionEl.classList.remove("hidden");
    applySectionEl.scrollIntoView({ behavior: "smooth" });
    submitBtn.disabled = true;
    $("apply-loading").innerHTML = loaderHtml("Loading your details...");
    try {
      detailsReady = detailsReady || loadCandidateDetails();
      await detailsReady;
      showAlert(applyAlertEl, "", "error");
    } catch (err) {
      detailsReady = null;
      showAlert(applyAlertEl, err.message || "Could not load your details", "error");
    } finally {
      $("apply-loading").innerHTML = "";
      submitBtn.disabled = false;
    }
  }

  async function detectSession() {
    let me;
    try {
      me = await get("/api/v1/auth/me");
    } catch {
      return;
    }
    if (me.account_type !== "candidate") return;
    isCandidate = true;
    $("portal-signin-btn").classList.add("hidden");
    await load("/api/v1/candidate/applications", (apps) => {
      if (apps.some((app) => String(app.job_id) === String(jobId))) markAsApplied();
    });
  }

  function renderJob(job) {
    currentJob = job;
    document.title = `${job.title} — HireFlow Careers`;
    $("job-title").textContent = job.title;
    $("job-meta").textContent = `${job.department} · ${job.location} · ${job.employment_type}`;
    $("job-jd").innerHTML = renderMarkdown(job.content_markdown);
    $("apply-role-name").textContent = job.title;
    loadingEl.classList.add("hidden");
    jobCardEl.classList.remove("hidden");
  }

  async function init() {
    if (!jobId) {
      window.location.replace("/");
      return;
    }

    load(
      "/api/v1/public/branding",
      (branding) => {
        applyBranding(branding);
        if (branding.consent_future_recruitment_text) {
          $("job-consent-future-label").textContent = branding.consent_future_recruitment_text;
        }
      },
      { freshMs: 300000 }
    ).catch(() => {});

    openBtn.disabled = true;
    const session = detectSession()
      .catch(() => {})
      .finally(() => {
        if (!hasApplied) openBtn.disabled = false;
      });

    try {
      await load(`/api/v1/public/jobs/${encodeURIComponent(jobId)}`, renderJob, {
        onMiss: () => {
          loadingEl.innerHTML = loaderHtml("Loading job details...");
        },
      });
    } catch (err) {
      loadingEl.classList.add("hidden");
      jobCardEl.classList.add("hidden");
      showAlert(
        alertEl,
        err.status === 404 || err.status === 422
          ? "This position is no longer open."
          : err.message,
        "error"
      );
      return;
    }

    await session;
    if (shouldAutoOpenApply && isCandidate && !hasApplied) void openApplyForm();
  }

  openBtn.addEventListener("click", () => void openApplyForm());
  $("cancel-apply-btn").addEventListener("click", () => applySectionEl.classList.add("hidden"));

  resumeBtnEl.addEventListener("click", () => resumeInputEl.click());
  resumeInputEl.addEventListener("change", async () => {
    const file = resumeInputEl.files && resumeInputEl.files[0];
    if (!file) return;
    if (file.size > MAX_RESUME_BYTES) {
      showAlert(applyAlertEl, "The file is larger than 5 MB.", "error");
      resumeInputEl.value = "";
      return;
    }
    submitBtn.disabled = true;
    await runSingleFlight(resumeBtnEl, "Uploading...", async () => {
      showAlert(applyAlertEl, "", "error");
      try {
        const form = new FormData();
        form.append("file", file);
        lastResume = await apiFetch("/api/v1/candidate/resumes", { method: "POST", body: form });
        showAlert(applyAlertEl, `${lastResume.filename} uploaded.`, "success");
      } catch (err) {
        showAlert(applyAlertEl, err.message || "Resume upload failed", "error");
      } finally {
        resumeInputEl.value = "";
      }
    });
    submitBtn.disabled = false;
    renderResume();
  });

  $("job-apply-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!currentJob || hasApplied) return;

    const value = (id) => $(id).value.trim();
    if (!value("apply-name") || !value("apply-email") || !value("apply-phone")) {
      showAlert(applyAlertEl, "Full Name, Email, and Phone are required.", "error");
      return;
    }
    if (!lastResume) {
      showAlert(applyAlertEl, "Please upload your resume (PDF or DOCX) first.", "error");
      return;
    }
    if (!$("job-consent-proc").checked) {
      showAlert(applyAlertEl, "Please tick the data processing consent to apply.", "error");
      return;
    }

    await runSingleFlight(submitBtn, "Submitting...", async () => {
      showAlert(applyAlertEl, "", "error");
      try {
        await apiFetch("/api/v1/candidate/applications", {
          method: "POST",
          body: JSON.stringify({
            job_id: currentJob.id,
            resume_document_id: lastResume.id,
            full_name: value("apply-name"),
            email: value("apply-email"),
            phone: value("apply-phone"),
            location: value("apply-location") || null,
            linkedin_url: value("apply-linkedin") || null,
            cover_note: value("job-cover-note") || null,
            consent_application_processing: true,
            consent_future_recruitment: $("job-consent-future").checked,
          }),
        });
        markAsApplied();
        showAlert(
          alertEl,
          "Application submitted! You can track its status in your Candidate Portal.",
          "success"
        );
      } catch (err) {
        if ((err.message || "").toLowerCase().includes("already applied")) {
          markAsApplied();
          showAlert(alertEl, err.message, "error");
          return;
        }
        showAlert(applyAlertEl, err.message || "Could not submit application", "error");
      }
    });
  });

  void init();
})();
