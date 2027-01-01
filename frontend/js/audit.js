(function () {
  const { apiBase, load, escapeHtml, showAlert, loaderHtml, requireSession, signOut, runSingleFlight } =
    window.HireFlowAPI;

  const PAGE_SIZE = 50;
  const $ = (id) => document.getElementById(id);
  let offset = 0;
  let total = 0;
  let wanted = 0; // the latest request; older answers are ignored

  function filters() {
    const params = new URLSearchParams();
    for (const [key, id] of [["area", "f-area"], ["actor_type", "f-actor"], ["date_from", "f-from"], ["date_to", "f-to"]]) {
      if ($(id).value) params.set(key, $(id).value);
    }
    return params;
  }

  const readable = (action) => action.replace(/[._]/g, " ");

  function detailText(details) {
    return Object.entries(details || {})
      .map(([key, value]) => `${key.replace(/_/g, " ")}: ${Array.isArray(value) ? value.join(", ") : typeof value === "object" ? JSON.stringify(value) : value}`)
      .join(" · ");
  }

  function render(data) {
    total = data.total;
    const area = $("f-area");
    const chosen = area.value;
    area.innerHTML =
      '<option value="">All</option>' +
      data.areas.map((a) => `<option value="${escapeHtml(a)}">${escapeHtml(readable(a))}</option>`).join("");
    area.value = chosen;
    $("rows").innerHTML = data.entries.length
      ? data.entries
          .map(
            (e) => `<tr>
              <td>${escapeHtml(new Date(e.at).toLocaleString())}</td>
              <td>${escapeHtml(e.actor)}</td>
              <td>${escapeHtml(readable(e.action))}</td>
              <td title="${escapeHtml(e.resource_id)}">${escapeHtml(readable(e.resource_type))}</td>
              <td class="muted">${escapeHtml(detailText(e.details))}</td>
            </tr>`
          )
          .join("")
      : '<tr><td colspan="5" class="muted">No entries match these filters.</td></tr>';
    $("page-label").textContent = total
      ? `${offset + 1}–${offset + data.entries.length} of ${total}`
      : "0 entries";
    $("prev-btn").disabled = offset === 0;
    $("next-btn").disabled = offset + PAGE_SIZE >= total;
  }

  function refresh() {
    const params = filters();
    params.set("limit", PAGE_SIZE);
    params.set("offset", offset);
    const mine = ++wanted;
    showAlert($("page-alert"), "", "error");
    load(`/api/v1/admin/audit?${params}`, (data) => mine === wanted && render(data), {
      onMiss: () => {
        $("rows").innerHTML = `<tr><td colspan="5">${loaderHtml("Loading...")}</td></tr>`;
      },
    }).catch((err) => showAlert($("page-alert"), err.message || "Failed to load", "error"));
  }

  $("filters").addEventListener("change", () => {
    offset = 0;
    refresh();
  });
  $("filters").addEventListener("submit", (e) => e.preventDefault());
  $("prev-btn").addEventListener("click", () => {
    offset = Math.max(0, offset - PAGE_SIZE);
    refresh();
  });
  $("next-btn").addEventListener("click", () => {
    offset += PAGE_SIZE;
    refresh();
  });

  $("export-btn").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Preparing...", async () => {
      try {
        const response = await fetch(`${apiBase()}/api/v1/admin/audit/export.csv?${filters()}`, {
          credentials: "include",
        });
        if (!response.ok) throw new Error("The file could not be prepared.");
        const link = document.createElement("a");
        link.href = URL.createObjectURL(await response.blob());
        link.download = "audit-log.csv";
        link.click();
        URL.revokeObjectURL(link.href);
        refresh();
      } catch (err) {
        showAlert($("page-alert"), err.message, "error");
      }
    })
  );

  $("admin-logout").addEventListener("click", (e) =>
    void runSingleFlight(e.currentTarget, "Signing out...", () => signOut("/login"))
  );

  void requireSession({
    allow: (user) => user.roles.includes("admin"),
    redirect: "/login",
    onReady: (user) => {
      $("admin-email").textContent = user.email;
      refresh();
    },
  });
})();
