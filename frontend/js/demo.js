// The public demo's one-click sign-ins and read-only notice. Does nothing elsewhere.
(function () {
  const { apiFetch, showAlert, runSingleFlight } = window.HireFlowAPI;
  const PORTALS = [
    ["recruiter", "Try as Recruiter (chatbot)", "/chatbot"],
    ["admin", "Try as Admin", "/admin"],
    ["interviewer", "Try as Interviewer", "/interviewer"],
    ["candidate", "Try as Candidate", "/portal/dashboard"],
  ];

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  }

  function offerSignIn(form) {
    const alertEl = document.querySelector("#staff-login-alert, #cand-auth-alert");
    const box = element("div", "stack", "");
    box.append(
      element(
        "p",
        "muted",
        "Just looking? No account needed: the demo uses a made-up company and changes nothing."
      )
    );
    for (const [portal, label, page] of PORTALS) {
      const button = element("button", "btn btn-dark", label);
      button.type = "button";
      button.addEventListener("click", () =>
        runSingleFlight(button, "Opening the demo...", async () => {
          try {
            await apiFetch("/api/v1/auth/demo", {
              method: "POST",
              body: JSON.stringify({ portal }),
            });
            window.location.replace(page);
          } catch (err) {
            showAlert(alertEl, err.message || "Could not open the demo.", "error");
          }
        })
      );
      box.append(button);
    }
    form.after(box);
  }

  function showNotice() {
    const notice = element(
      "div",
      "alert",
      "Demo: made-up data. You can look and ask, but nothing changes. "
    );
    const link = element("a", "", "Switch portal");
    link.href = "/login";
    notice.append(link);
    document.body.prepend(notice);
  }

  async function start() {
    let enabled = false;
    let active = false;
    try {
      ({ enabled, active } = await apiFetch("/api/v1/demo"));
    } catch {
      return; // The page works as usual.
    }
    const form = document.querySelector("#staff-login-form, #cand-auth-form");
    if (form && enabled) offerSignIn(form);
    else if (!form && active) showNotice();
  }

  void start();
})();
