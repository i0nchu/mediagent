"""Self-contained, offline-first WebUI dashboard for Mediagent."""

from __future__ import annotations

WEBUI_HTML = """<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Mediagent Control Center</title>
  <style>
    :root {
      --bg: #f6f5f0;
      --surface: #ffffff;
      --surface-alt: #f0eee6;
      --border: #dcd8cc;
      --text: #1c1b18;
      --muted: #666257;
      --accent: #2c5f4f;
      --accent-hover: #21493c;
      --danger: #b43c2f;
      --warn: #b36b00;
      --ok: #266b41;
      --radius: 10px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    header {
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      padding: 14px 24px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }
    .brand { display: flex; align-items: baseline; gap: 10px; }
    .brand h1 { margin: 0; font-size: 1.25rem; letter-spacing: -0.01em; }
    .brand span { color: var(--muted); font-size: 0.85rem; }
    .status-strip { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-size: 0.78rem;
      padding: 3px 10px;
      border-radius: 999px;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      font-variant-numeric: tabular-nums;
    }
    .pill.ok { background: #e8f5ec; border-color: #b7dfc4; color: var(--ok); }
    .pill.warn { background: #fef3dc; border-color: #f0d08a; color: var(--warn); }
    .pill.err { background: #fceae8; border-color: #ebb7b1; color: var(--danger); }
    main { max-width: 1160px; margin: 20px auto; padding: 0 20px 48px; }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 18px 20px;
      margin-bottom: 18px;
    }
    .card h2 { margin: 0 0 10px; font-size: 1.05rem; }
    .muted { color: var(--muted); font-size: 0.88rem; }
    textarea, input[type="text"], input[type="number"], select {
      width: 100%;
      padding: 9px 11px;
      border: 1px solid var(--border);
      border-radius: 7px;
      font: inherit;
      background: #fff;
      color: var(--text);
    }
    textarea { min-height: 76px; resize: vertical; }
    button {
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      padding: 7px 14px;
      border-radius: 7px;
      font: inherit;
      font-size: 0.88rem;
      cursor: pointer;
    }
    button:hover { background: var(--surface-alt); }
    button.primary {
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }
    button.primary:hover { background: var(--accent-hover); }
    button.danger {
      background: #fff;
      border-color: #e4b5af;
      color: var(--danger);
    }
    button.danger:hover { background: #fceae8; }
    .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    .tabs {
      display: flex;
      gap: 6px;
      border-bottom: 1px solid var(--border);
      margin-bottom: 16px;
      flex-wrap: wrap;
    }
    .tab-btn {
      border: none;
      border-bottom: 2px solid transparent;
      border-radius: 0;
      background: transparent;
      padding: 9px 14px;
      font-weight: 500;
      color: var(--muted);
    }
    .tab-btn.active {
      color: var(--accent);
      border-bottom-color: var(--accent);
    }
    .panel { display: none; }
    .panel.active { display: block; }
    table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
    th, td {
      text-align: left;
      padding: 9px 8px;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
    }
    th { color: var(--muted); font-weight: 600; font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.03em; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.82rem; word-break: break-all; }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 14px; }
    .provider-card {
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 14px;
      background: var(--surface);
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .wizard-banner {
      background: #eef6f2;
      border: 1px solid #b8d8cb;
      border-radius: var(--radius);
      padding: 16px 20px;
      margin-bottom: 18px;
    }
    .toast {
      position: fixed;
      right: 20px;
      bottom: 20px;
      background: var(--text);
      color: #fff;
      padding: 10px 16px;
      border-radius: 8px;
      font-size: 0.88rem;
      display: none;
      z-index: 50;
    }
    .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 12px; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>Mediagent</h1>
      <span>Media Collector &amp; Subscription Hub</span>
    </div>
    <div class="status-strip" id="health-strip">
      <span class="pill">Loading health…</span>
    </div>
  </header>

  <main>
    <section id="setup-banner" class="wizard-banner" style="display:none;">
      <div class="row" style="justify-content:space-between;">
        <div>
          <strong>First-Run Setup Wizard</strong>
          <div class="muted">Select the platform providers you want enabled and confirm storage readiness.</div>
        </div>
        <button class="primary" id="open-setup-tab-btn" type="button">Configure Now</button>
      </div>
    </section>

    <section class="card" id="intake-card">
      <h2>Submit Links</h2>
      <p class="muted" style="margin-top:0;">Paste one or more media URLs (one per line). Downloads run in the background with streaming, resume, and 16 GiB video policy.</p>
      <textarea id="submit-urls" placeholder="https://x.com/...&#10;https://www.instagram.com/p/...&#10;https://www.pixiv.net/artworks/..."></textarea>
      <div class="row" style="margin-top:10px; justify-content:space-between;">
        <span class="muted" id="policy-hint"></span>
        <button class="primary" id="submit-jobs-btn" type="button">Queue Download</button>
      </div>
    </section>

    <nav class="tabs" role="tablist">
      <button class="tab-btn active" data-tab="jobs" type="button">Queue</button>
      <button class="tab-btn" data-tab="subscriptions" type="button">Subscriptions</button>
      <button class="tab-btn" data-tab="providers" type="button">Providers</button>
      <button class="tab-btn" data-tab="assets" type="button">Recent Library</button>
      <button class="tab-btn" data-tab="setup" type="button">Setup &amp; Health</button>
    </nav>

    <section class="panel active card" id="panel-jobs">
      <div class="row" style="justify-content:space-between; margin-bottom:10px;">
        <h2 style="margin:0;">Intake Queue</h2>
        <div class="row">
          <select id="jobs-filter" style="width:auto;">
            <option value="">All statuses</option>
            <option value="pending">Pending</option>
            <option value="running">Running</option>
            <option value="succeeded">Succeeded</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
          <button id="refresh-jobs-btn" type="button">Refresh</button>
        </div>
      </div>
      <table>
        <thead>
          <tr><th>Status</th><th>Input</th><th>Attempts</th><th>Detail</th><th>Actions</th></tr>
        </thead>
        <tbody id="jobs-tbody"><tr><td colspan="5" class="muted">Loading…</td></tr></tbody>
      </table>
    </section>

    <section class="panel card" id="panel-subscriptions">
      <h2>Target Subscriptions</h2>
      <p class="muted" style="margin-top:0;">Track specific Instagram accounts or JMComic works/favorites incrementally with duplicate &amp; tombstone protection.</p>
      <div class="form-grid">
        <select id="sub-provider">
          <option value="instagram">Instagram</option>
          <option value="jmcomic">JMComic</option>
        </select>
        <select id="sub-kind">
          <option value="account">Account</option>
          <option value="comic">Comic</option>
          <option value="favorites">Favorites</option>
        </select>
        <input type="text" id="sub-target" placeholder="@username or album ID / URL" />
        <input type="number" id="sub-interval" value="3600" min="60" placeholder="Interval (sec)" />
      </div>
      <div class="row" style="margin-bottom:14px;">
        <button class="primary" id="add-sub-btn" type="button">Add Subscription</button>
      </div>
      <table>
        <thead>
          <tr><th>Provider</th><th>Target</th><th>Schedule</th><th>Last Run</th><th>Actions</th></tr>
        </thead>
        <tbody id="subs-tbody"><tr><td colspan="5" class="muted">Loading…</td></tr></tbody>
      </table>
    </section>

    <section class="panel card" id="panel-providers">
      <h2>Modular Providers</h2>
      <p class="muted" style="margin-top:0;">Enable or disable platform modules and adjust non-secret settings. Credentials stay in environment variables or mounted session files.</p>
      <div class="grid" id="providers-grid"></div>
    </section>

    <section class="panel card" id="panel-assets">
      <div class="row" style="justify-content:space-between; margin-bottom:10px;">
        <div>
          <h2 style="margin:0;">Recent Library Items</h2>
          <span class="muted">Browse full photo/video galleries in Immich External Library. Deletions here write tombstones so removed items are never re-downloaded.</span>
        </div>
        <div class="row">
          <input type="text" id="asset-query" placeholder="Filter by filename or tag" style="width:220px;" />
          <label class="row" style="gap:5px; font-size:0.85rem;">
            <input type="checkbox" id="asset-include-removed" /> Show removed
          </label>
          <button id="refresh-assets-btn" type="button">Search</button>
        </div>
      </div>
      <table>
        <thead>
          <tr><th>Asset</th><th>Type</th><th>Tags</th><th>State</th><th>Actions</th></tr>
        </thead>
        <tbody id="assets-tbody"><tr><td colspan="5" class="muted">Loading…</td></tr></tbody>
      </table>
    </section>

    <section class="panel card" id="panel-setup">
      <h2>Setup Wizard &amp; System Health</h2>
      <div id="setup-storage-info" class="muted" style="margin-bottom:12px;"></div>
      <div id="setup-provider-checks" class="grid" style="margin-bottom:14px;"></div>
      <button class="primary" id="complete-setup-btn" type="button">Save &amp; Complete Setup</button>
    </section>
  </main>

  <div class="toast" id="toast"></div>

  <script>
    const state = { providers: [], health: null };

    function toast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.style.display = "block";
      clearTimeout(toast._t);
      toast._t = setTimeout(() => { el.style.display = "none"; }, 3000);
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
        ...opts,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const msg = (data.detail && (data.detail.message || data.detail.code)) || res.statusText;
        throw new Error(msg);
      }
      return data;
    }

    function esc(str) {
      return String(str ?? "").replace(/[&<>"']/g, c => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
      ));
    }

    function switchTab(name) {
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
      document.querySelectorAll(".panel").forEach(p => p.classList.toggle("active", p.id === `panel-${name}`));
    }

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    document.getElementById("open-setup-tab-btn").addEventListener("click", () => switchTab("setup"));

    async function loadHealth() {
      const h = await api("/api/health");
      state.health = h;
      const strip = document.getElementById("health-strip");
      const gib = (h.download_policy.video_max_bytes / (1024 ** 3)).toFixed(0);
      strip.innerHTML = `
        <span class="pill ${h.worker_running ? "ok" : "warn"}">Worker: ${h.worker_running ? "Running" : "Idle"}</span>
        <span class="pill">Schema v${esc(h.schema_version)}</span>
        <span class="pill">Pending: ${h.jobs.pending}</span>
        <span class="pill">Running: ${h.jobs.running}</span>
        <span class="pill ${h.jobs.failed ? "err" : "ok"}">Failed: ${h.jobs.failed}</span>
      `;
      document.getElementById("policy-hint").textContent = `Video limit: ${gib} GiB · Subscriptions: ${h.subscriptions}`;
      document.getElementById("setup-banner").style.display = h.setup.completed ? "none" : "block";
      document.getElementById("setup-storage-info").innerHTML = `
        Data dir: <span class="mono">${esc(h.setup.data_dir)}</span> (${h.setup.data_dir_writable ? "writable" : "NOT writable"})<br/>
        Library dir: <span class="mono">${esc(h.setup.library_dir)}</span> (${h.setup.library_dir_writable ? "writable" : "NOT writable"})
      `;
    }

    async function loadJobs() {
      const status = document.getElementById("jobs-filter").value;
      const data = await api(`/api/jobs${status ? `?status=${encodeURIComponent(status)}` : ""}`);
      const tbody = document.getElementById("jobs-tbody");
      if (!data.jobs.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="muted">No jobs in queue.</td></tr>`;
        return;
      }
      tbody.innerHTML = data.jobs.map(j => {
        const cls = j.status === "succeeded" ? "ok" : (j.status === "failed" ? "err" : "warn");
        const detail = j.error_message
          ? `${esc(j.failure_kind || "error")}: ${esc(j.error_message)}`
          : (j.asset_ids.length ? `${j.asset_ids.length} asset(s) ingested` : "Waiting");
        return `
          <tr>
            <td><span class="pill ${cls}">${esc(j.status)}</span></td>
            <td class="mono">${esc(j.input_url)}</td>
            <td>${j.attempts}/${j.max_attempts}</td>
            <td>${detail}</td>
            <td class="row">
              ${j.status !== "running" ? `<button data-retry="${esc(j.id)}">Retry</button>` : ""}
              ${(j.status === "pending" || j.status === "running") ? `<button class="danger" data-cancel="${esc(j.id)}">Cancel</button>` : ""}
            </td>
          </tr>
        `;
      }).join("");
      tbody.querySelectorAll("[data-retry]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/jobs/${b.dataset.retry}/retry`, { method: "POST" });
        toast("Job queued for retry");
        await refreshAll();
      }));
      tbody.querySelectorAll("[data-cancel]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/jobs/${b.dataset.cancel}/cancel`, { method: "POST" });
        toast("Job cancelled");
        await refreshAll();
      }));
    }

    async function loadSubscriptions() {
      const data = await api("/api/subscriptions");
      const tbody = document.getElementById("subs-tbody");
      if (!data.subscriptions.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="muted">No subscriptions yet.</td></tr>`;
        return;
      }
      tbody.innerHTML = data.subscriptions.map(s => `
        <tr>
          <td>${esc(s.provider)} / ${esc(s.target_kind)}</td>
          <td class="mono">${esc(s.display_name || s.target_id)}</td>
          <td>${s.enabled ? `Every ${s.interval_seconds}s` : "Paused"}</td>
          <td>${esc(s.last_status || "never")}</td>
          <td class="row">
            <button data-run-sub="${esc(s.id)}">Run</button>
            <button data-toggle-sub="${esc(s.id)}" data-enabled="${s.enabled ? "0" : "1"}">${s.enabled ? "Pause" : "Resume"}</button>
            <button class="danger" data-del-sub="${esc(s.id)}">Delete</button>
          </td>
        </tr>
      `).join("");
      tbody.querySelectorAll("[data-run-sub]").forEach(b => b.addEventListener("click", async () => {
        try {
          await api(`/api/subscriptions/${b.dataset.runSub}/run`, { method: "POST" });
          toast("Subscription run triggered");
        } catch (e) { toast(`Run failed: ${e.message}`); }
        await loadSubscriptions();
      }));
      tbody.querySelectorAll("[data-toggle-sub]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/subscriptions/${b.dataset.toggleSub}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: b.dataset.enabled === "1" }),
        });
        toast("Subscription updated");
        await loadSubscriptions();
      }));
      tbody.querySelectorAll("[data-del-sub]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/subscriptions/${b.dataset.delSub}`, { method: "DELETE" });
        toast("Subscription removed");
        await loadSubscriptions();
      }));
    }

    async function loadProviders() {
      const data = await api("/api/providers");
      state.providers = data.providers;
      const grid = document.getElementById("providers-grid");
      grid.innerHTML = data.providers.map(p => `
        <div class="provider-card">
          <div class="row" style="justify-content:space-between;">
            <strong>${esc(p.display_name)}</strong>
            <span class="pill ${p.dependencies_available ? "ok" : "warn"}">
              ${p.dependencies_available ? "Ready" : "Missing extra"}
            </span>
          </div>
          <div class="muted">${esc(p.description)}</div>
          <div class="row" style="justify-content:space-between; margin-top:auto;">
            <span class="muted">${p.enabled ? "Enabled" : "Disabled"}</span>
            <button data-toggle-provider="${esc(p.provider_id)}" data-next="${p.enabled ? "0" : "1"}">
              ${p.enabled ? "Disable" : "Enable"}
            </button>
          </div>
        </div>
      `).join("");
      grid.querySelectorAll("[data-toggle-provider]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/providers/${b.dataset.toggleProvider}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: b.dataset.next === "1" }),
        });
        toast("Provider updated");
        await loadProviders();
      }));

      const wizardGrid = document.getElementById("setup-provider-checks");
      wizardGrid.innerHTML = data.providers.map(p => `
        <label class="provider-card" style="cursor:pointer;">
          <div class="row">
            <input type="checkbox" class="wizard-provider-cb" value="${esc(p.provider_id)}" ${p.enabled ? "checked" : ""} />
            <strong>${esc(p.display_name)}</strong>
          </div>
          <span class="muted">${esc(p.description)}</span>
        </label>
      `).join("");
    }

    async function loadAssets() {
      const q = document.getElementById("asset-query").value.trim();
      const inc = document.getElementById("asset-include-removed").checked;
      const qs = new URLSearchParams({ include_removed: inc ? "true" : "false" });
      if (q) qs.set("query", q);
      const data = await api(`/api/assets?${qs.toString()}`);
      const tbody = document.getElementById("assets-tbody");
      const items = data.assets || [];
      if (!items.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="muted">No matching library assets.</td></tr>`;
        return;
      }
      tbody.innerHTML = items.map(a => `
        <tr>
          <td class="mono">${esc(a.filename || a.asset_id)}</td>
          <td>${esc(a.media_type || "")}</td>
          <td>${esc((a.tags || []).join(", "))}</td>
          <td><span class="pill ${a.lifecycle_state === "active" ? "ok" : "warn"}">${esc(a.lifecycle_state || "active")}</span></td>
          <td>
            ${a.lifecycle_state === "removed"
              ? `<button data-restore-asset="${esc(a.asset_id)}">Restore</button>`
              : `<button class="danger" data-remove-asset="${esc(a.asset_id)}">Remove (Tombstone)</button>`
            }
          </td>
        </tr>
      `).join("");
      tbody.querySelectorAll("[data-remove-asset]").forEach(b => b.addEventListener("click", async () => {
        if (!confirm("Remove this media file and record a tombstone so subscriptions will not re-download it?")) return;
        await api(`/api/assets/${b.dataset.removeAsset}/remove`, {
          method: "POST",
          body: JSON.stringify({ reason: "webui_remove" }),
        });
        toast("Asset removed with tombstone");
        await loadAssets();
      }));
      tbody.querySelectorAll("[data-restore-asset]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/assets/${b.dataset.restoreAsset}/restore`, { method: "POST" });
        toast("Asset restored");
        await loadAssets();
      }));
    }

    document.getElementById("submit-jobs-btn").addEventListener("click", async () => {
      const urls = document.getElementById("submit-urls").value
        .split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
      if (!urls.length) return toast("Enter at least one URL");
      try {
        await api("/api/jobs", { method: "POST", body: JSON.stringify({ urls }) });
        document.getElementById("submit-urls").value = "";
        toast(`Queued ${urls.length} link(s)`);
        await refreshAll();
      } catch (e) { toast(`Submit failed: ${e.message}`); }
    });

    document.getElementById("add-sub-btn").addEventListener("click", async () => {
      try {
        await api("/api/subscriptions", {
          method: "POST",
          body: JSON.stringify({
            provider: document.getElementById("sub-provider").value,
            target_kind: document.getElementById("sub-kind").value,
            target: document.getElementById("sub-target").value,
            interval_seconds: Number(document.getElementById("sub-interval").value || 3600),
          }),
        });
        document.getElementById("sub-target").value = "";
        toast("Subscription added");
        await loadSubscriptions();
      } catch (e) { toast(`Add failed: ${e.message}`); }
    });

    document.getElementById("complete-setup-btn").addEventListener("click", async () => {
      const enabled = Array.from(document.querySelectorAll(".wizard-provider-cb"))
        .filter(cb => cb.checked).map(cb => cb.value);
      await api("/api/setup", { method: "POST", body: JSON.stringify({ enabled_providers: enabled }) });
      toast("Setup completed");
      await refreshAll();
    });

    document.getElementById("jobs-filter").addEventListener("change", loadJobs);
    document.getElementById("refresh-jobs-btn").addEventListener("click", loadJobs);
    document.getElementById("refresh-assets-btn").addEventListener("click", loadAssets);
    document.getElementById("asset-include-removed").addEventListener("change", loadAssets);

    async function refreshAll() {
      await Promise.all([loadHealth(), loadJobs(), loadSubscriptions(), loadProviders(), loadAssets()]);
    }
    refreshAll();
    setInterval(() => { loadHealth(); loadJobs(); }, 5000);
  </script>
</body>
</html>
"""


def render_webui_html() -> str:
    """Return the self-contained WebUI HTML document."""

    return WEBUI_HTML
