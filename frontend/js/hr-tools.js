/* HR workspace tools: candidate comparison and message drafts. */
window.HireFlowHR = (function () {
  const { apiFetch, escapeHtml, showAlert, runSingleFlight, statusText, loaderHtml } =
    window.HireFlowAPI;

  const VERDICTS = {
    met: ["\u2713", "Met"],
    partial: ["\u25d0", "Partly"],
    not_found: ["\u2717", "Not shown"],
  };
  const KINDS = [
    ["update", "Application update"],
    ["interview_invite", "Interview invitation"],
    ["offer", "Offer"],
    ["rejection", "Rejection"],
  ];

  function openDialog(title, bodyHtml) {
    const dialog = document.createElement("dialog");
    dialog.className = "modal modal-wide";
    dialog.innerHTML = `
      <h2>${escapeHtml(title)}</h2>
      <div class="stack" data-body>${bodyHtml}</div>
      <div class="modal-actions"><button type="button" class="btn btn-outline" data-close>Close</button></div>`;
    document.body.appendChild(dialog);
    dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => dialog.remove());
    dialog.showModal();
    return dialog;
  }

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

  /** Requirement by requirement, side by side. `people` are {name, match}. */
  function openCompare(people) {
    const requirements = people[0].match.results;
    const head = people
      .map(
        (p) =>
          `<th scope="col">${escapeHtml(p.name)}<div class="muted">${p.match.score}% &middot; ${p.match.must_met}/${p.match.must_total} must-haves</div></th>`
      )
      .join("");
    const rows = requirements
      .map((requirement) => {
        const cells = people
          .map((p) => {
            const r = p.match.results.find((x) => x.id === requirement.id);
            if (!r) return "<td></td>";
            const [icon, word] = VERDICTS[r.verdict];
            const quote = r.quote ? `<div class="muted"><q>${escapeHtml(r.quote)}</q></div>` : "";
            return `<td class="verdict-${r.verdict}"><span aria-hidden="true">${icon}</span> ${word}${quote}</td>`;
          })
          .join("");
        return `<tr><th scope="row">${escapeHtml(requirement.text)}</th>${cells}</tr>`;
      })
      .join("");
    openDialog(
      "Compare candidates",
      `<div class="table-scroll"><table class="data-table"><thead><tr><th scope="col">Requirement</th>${head}</tr></thead><tbody>${rows}</tbody></table></div>
       <p class="muted">Based on resume text only. It is a guide: you decide.</p>`
    );
  }

  /** Write, edit and approve messages. Nothing is sent from HireFlow. */
  function openDrafts(applicationId, name) {
    const path = `/api/v1/applications/${applicationId}/drafts`;
    const dialog = openDialog(
      `Messages for ${name}`,
      `<div class="row">
         <select class="select" data-kind aria-label="Type of message">
           ${KINDS.map(([value, text]) => `<option value="${value}">${text}</option>`).join("")}
         </select>
         <button type="button" class="btn" data-write>Write draft</button>
       </div>
       <p class="muted">Review, edit and approve, then copy it into your email. HireFlow does not send messages.</p>
       <div class="alert hidden" data-alert></div>
       <div class="stack" data-list>${loaderHtml("Loading drafts...")}</div>`
    );
    const list = dialog.querySelector("[data-list]");
    const alertEl = dialog.querySelector("[data-alert]");

    async function refresh() {
      const drafts = await apiFetch(path);
      list.innerHTML = drafts.length
        ? drafts
            .map(
              (d) => `
          <form class="card stack" data-draft="${escapeHtml(d.id)}">
            <div class="row">
              <span class="pill ${d.status === "approved" ? "pill-teal" : ""}">${d.status === "approved" ? "Approved" : "Draft"}</span>
              <span class="muted">${escapeHtml(statusText(d.kind))} to ${escapeHtml(d.recipient)}</span>
            </div>
            <input class="input" name="subject" required minlength="3" maxlength="200" value="${escapeHtml(d.subject)}" aria-label="Subject" />
            <textarea class="textarea" name="body" rows="8" required minlength="10" maxlength="5000" aria-label="Message">${escapeHtml(d.body)}</textarea>
            <div class="row">
              <button type="button" class="btn btn-outline" data-act="save">Save changes</button>
              <button type="button" class="btn" data-act="approve" ${d.status === "approved" ? "disabled" : ""}>Approve</button>
              <button type="button" class="btn btn-outline" data-act="copy" ${d.status === "approved" ? "" : "disabled"}>Copy</button>
            </div>
          </form>`
            )
            .join("")
        : `<p class="muted">No drafts yet.</p>`;
    }

    function attempt(button, label, action) {
      void runSingleFlight(button, label, async () => {
        showAlert(alertEl, "", "error");
        try {
          await action();
        } catch (err) {
          showAlert(alertEl, err.message || "Something went wrong", "error");
        }
      });
    }

    dialog.querySelector("[data-write]").addEventListener("click", (e) => {
      const kind = dialog.querySelector("[data-kind]").value;
      attempt(e.currentTarget, "Writing...", async () => {
        await apiFetch(path, { method: "POST", body: JSON.stringify({ kind }) });
        await refresh();
      });
    });

    list.addEventListener("input", (e) => {
      const form = e.target.closest("[data-draft]");
      if (!form) return;
      // Unsaved edits must not be approved or copied.
      form.querySelector('[data-act="approve"]').disabled = true;
      form.querySelector('[data-act="copy"]').disabled = true;
    });

    list.addEventListener("click", (e) => {
      const button = e.target.closest("[data-act]");
      if (!button) return;
      const form = button.closest("[data-draft]");
      const id = form.dataset.draft;
      const subject = form.elements.subject.value;
      const body = form.elements.body.value;
      if (button.dataset.act === "copy") {
        attempt(button, "Copying...", async () => {
          await navigator.clipboard.writeText(`${subject}\n\n${body}`);
          showAlert(alertEl, "Copied. Paste it into your email.", "success");
        });
        return;
      }
      if (!form.reportValidity()) return;
      attempt(button, "Saving...", async () => {
        if (button.dataset.act === "save") {
          await apiFetch(`/api/v1/drafts/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ subject, body }),
          });
        } else {
          await apiFetch(`/api/v1/drafts/${id}/approve`, { method: "POST" });
        }
        await refresh();
      });
    });

    refresh().catch((err) => {
      list.innerHTML = "";
      showAlert(alertEl, err.message || "Could not load drafts", "error");
    });
  }

  return { openCompare, openDrafts, evidenceItem };
})();
