/* HR workspace tools: how a requirement's evidence is shown. */
window.HireFlowHR = (function () {
  const { escapeHtml } = window.HireFlowAPI;

  const VERDICTS = {
    met: ["\u2713", "Met"],
    partial: ["\u25d0", "Partly"],
    not_found: ["\u2717", "Not shown"],
  };

  function evidenceItem(r) {
    const [icon, word] = VERDICTS[r.verdict];
    const evidence = r.quote
      ? `<q>${escapeHtml(r.quote)}</q>`
      : `<span class="muted">${r.unverified ? "The AI's quote was not in the resume, so it does not count" : "No evidence in the resume"}</span>`;
    return `<li class="verdict-${r.verdict}">
      <span aria-hidden="true">${icon}</span>
      <div><strong>${escapeHtml(r.text)}</strong>${r.kind === "nice" ? " (nice to have)" : ""} <span class="muted">${word}</span><br />${evidence}</div>
    </li>`;
  }

  return { evidenceItem };
})();
