(function () {
  const { apiFetch, showAlert, runSingleFlight } = window.HireFlowAPI;

  const form = document.getElementById("staff-login-form");
  const emailInput = document.getElementById("staff-email");
  const passInput = document.getElementById("staff-password");
  const submitBtn = document.getElementById("staff-submit");
  const alertEl = document.getElementById("staff-login-alert");

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    await runSingleFlight(submitBtn, "Signing in...", async () => {
      showAlert(alertEl, "", "error");
      try {
        const user = await apiFetch("/api/v1/auth/login", {
          method: "POST",
          body: JSON.stringify({
            email: emailInput.value.trim(),
            password: passInput.value,
          }),
        });
        if (user.roles.includes("admin")) {
          window.location.replace("/admin");
        } else if (user.roles.includes("recruiter")) {
          window.location.replace("/hr");
        } else {
          window.location.replace("/interviewer");
        }
      } catch (err) {
        showAlert(alertEl, err.message || "Login failed", "error");
      }
    });
  });
})();
