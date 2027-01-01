/* Candidate portal: own upcoming interviews, past interviews and offers. */
(function () {
  const { apiFetch, escapeHtml, showAlert, runSingleFlight, confirmDialog, statusText } =
    window.HireFlowAPI;

  const $ = (id) => document.getElementById(id);
  const alertEl = $("portal-dash-alert");
  const when = (value) => new Date(value).toLocaleString();
  const empty = (text) => `<p class="muted" style="margin:0;">${escapeHtml(text)}</p>`;

  const isUpcoming = (item) =>
    item.status === "scheduled" &&
    new Date(item.scheduled_at).getTime() + item.duration_minutes * 60000 > Date.now();

  function interviewHtml(item) {
    const url = item.meeting_url;
    const join =
      isUpcoming(item) && url && url.startsWith("https://")
        ? `<div><a class="btn" href="${escapeHtml(url)}" target="_blank" rel="noopener">Join meeting</a></div>`
        : "";
    return `<div class="card stack" style="padding:14px;">
      <strong>${escapeHtml(item.job_title)} interview, round ${item.round_number}</strong>
      <p class="muted" style="margin:0;">${escapeHtml(when(item.scheduled_at))}</p>
      ${join}</div>`;
  }

  function offerHtml(offer) {
    const actions =
      offer.status === "sent"
        ? `<div class="row">
             <button type="button" class="btn" data-offer="${escapeHtml(offer.id)}" data-accept="true">Accept offer</button>
             <button type="button" class="btn btn-outline" data-offer="${escapeHtml(offer.id)}" data-accept="false">Decline</button>
           </div>`
        : "";
    const state = offer.status === "sent" ? "waiting for your answer" : statusText(offer.status);
    return `<div class="card stack" style="padding:14px;">
      <strong>Offer for ${escapeHtml(offer.job_title)}: ${escapeHtml(state)}</strong>
      <p style="margin:0;white-space:pre-line;">${escapeHtml(offer.letter)}</p>
      ${actions}</div>`;
  }

  async function loadHiring() {
    try {
      const [interviews, offers] = await Promise.all([
        apiFetch("/api/v1/candidate/interviews"),
        apiFetch("/api/v1/candidate/offers"),
      ]);
      const upcoming = interviews.filter(isUpcoming);
      const past = interviews.filter((item) => !isUpcoming(item));
      $("upcoming-interviews").innerHTML =
        upcoming.map(interviewHtml).join("") || empty("No upcoming interviews.");
      $("past-interviews").innerHTML =
        past.map(interviewHtml).join("") || empty("No past interviews.");
      $("my-offers").innerHTML = offers.map(offerHtml).join("") || empty("No offers yet.");
    } catch (err) {
      showAlert(alertEl, err.message, "error");
    }
  }

  $("my-offers").addEventListener("click", async (e) => {
    const offer = e.target.closest("[data-offer]");
    if (!offer) return;
    const accept = offer.dataset.accept === "true";
    const confirmed = await confirmDialog({
      title: accept ? "Accept offer" : "Decline offer",
      message: accept ? "Accept this offer?" : "Decline this offer? This cannot be undone.",
      confirmLabel: accept ? "Accept" : "Decline",
      danger: !accept,
    });
    if (!confirmed) return;
    await runSingleFlight(offer, "Saving...", async () => {
      try {
        await apiFetch(`/api/v1/candidate/offers/${offer.dataset.offer}/respond`, {
          method: "POST",
          body: JSON.stringify({ accept }),
        });
        showAlert(alertEl, accept ? "Offer accepted." : "Offer declined.", "success");
        await loadHiring();
      } catch (err) {
        showAlert(alertEl, err.message, "error");
      }
    });
  });

  void loadHiring();
})();
