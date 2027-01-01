/* Opt-out from the link in an email. Acts only on a click, so link scanners change nothing. */
(function () {
  const { apiFetch, showAlert, runSingleFlight } = window.HireFlowAPI;

  const button = document.getElementById("unsub-button");
  const alertEl = document.getElementById("unsub-alert");
  const token = new URLSearchParams(window.location.search).get("token") || "";

  button.addEventListener("click", () =>
    runSingleFlight(button, "Saving...", async () => {
      try {
        await apiFetch("/api/v1/public/unsubscribe", {
          method: "POST",
          body: JSON.stringify({ token }),
        });
        showAlert(alertEl, "You will not receive optional emails any more.", "success");
        button.classList.add("hidden");
      } catch (err) {
        showAlert(alertEl, err.message, "error");
      }
    })
  );
})();
