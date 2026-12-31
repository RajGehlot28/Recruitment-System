(function () {
  const { apiFetch, showAlert, runSingleFlight } = window.HireFlowAPI;

  let mode = "login";
  const heading = document.getElementById("auth-heading");
  const tabLogin = document.getElementById("tab-login");
  const tabRegister = document.getElementById("tab-register");
  const registerFields = document.getElementById("register-fields");
  const nameInput = document.getElementById("cand-name");
  const locInput = document.getElementById("cand-location");
  const phoneInput = document.getElementById("cand-phone");
  const emailInput = document.getElementById("cand-email");
  const passInput = document.getElementById("cand-password");
  const submitBtn = document.getElementById("cand-submit");
  const alertEl = document.getElementById("cand-auth-alert");
  const form = document.getElementById("cand-auth-form");

  function setMode(next) {
    mode = next;
    showAlert(alertEl, "", "error");
    if (mode === "login") {
      heading.textContent = "Candidate Sign In";
      submitBtn.textContent = "Sign In";
      registerFields.classList.add("hidden");
      nameInput.required = false;
      passInput.minLength = 6;
      tabLogin.className = "btn";
      tabRegister.className = "btn btn-outline";
    } else {
      heading.textContent = "Create Candidate Account";
      submitBtn.textContent = "Create Account";
      registerFields.classList.remove("hidden");
      nameInput.required = true;
      passInput.minLength = 8;
      tabLogin.className = "btn btn-outline";
      tabRegister.className = "btn";
    }
  }

  tabLogin.addEventListener("click", () => setMode("login"));
  tabRegister.addEventListener("click", () => setMode("register"));

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const label = mode === "login" ? "Signing in..." : "Creating...";
    await runSingleFlight(submitBtn, label, async () => {
      showAlert(alertEl, "", "error");
      try {
        if (mode === "login") {
          await apiFetch("/api/v1/auth/candidate/login", {
            method: "POST",
            body: JSON.stringify({
              email: emailInput.value.trim(),
              password: passInput.value,
            }),
          });
        } else {
          await apiFetch("/api/v1/auth/candidate/register", {
            method: "POST",
            body: JSON.stringify({
              email: emailInput.value.trim(),
              password: passInput.value,
              full_name: nameInput.value.trim(),
              location: locInput.value.trim() || null,
              phone: phoneInput.value.trim() || null,
            }),
          });
        }
        const params = new URLSearchParams(window.location.search);
        const jobId = params.get("job") || params.get("apply");
        window.location.replace(
          jobId ? `/job?id=${encodeURIComponent(jobId)}&apply=1` : "/portal/dashboard"
        );
      } catch (err) {
        showAlert(alertEl, err.message || "Authentication failed", "error");
      }
    });
  });
})();
