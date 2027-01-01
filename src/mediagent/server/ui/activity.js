const jobStates = {"":"全部", pending:"等待中", running:"下載中", succeeded:"完成", failed:"失敗", cancelled:"已取消"};
const newJob = `<button class="primary" data-open="add">${icon("plus")}新增下載</button>`;
function jobRow(j) {
  const status = j.status;
  const sum = j.result?.summary || {};
  const count = Number(sum.files_downloaded || 0) + Number(sum.files_deduplicated || 0);
  const reason = errors[j.error_code] || (j.error_code && errors[j.failure_kind]) || j.error_message;
  const detail = [date(j.created_at)];
  if (status === "succeeded") detail.push(count ? `已入庫 ${count} 個檔案` : `關聯 ${j.asset_ids.length} 筆媒體`);
  else detail.push(`嘗試 ${j.attempts}/${j.max_attempts}`);
  if (j.retryable && j.next_attempt_at) detail.push(`重試時間 ${date(j.next_attempt_at)}`);
  if (reason) detail.push(reason);
  const links = j.asset_ids.map((id,i) =>
    `<button data-result="${esc(id)}">查看媒體${j.asset_ids.length > 1 ? " " + (i+1) : ""}</button>`).join("");
  return `<div class="row">
    <span class="pill ${esc(status)}">${jobStates[status] || "未知"}</span>
    <div class="caption"><b class="name" data-tip="${esc(j.input_url)}">${esc(j.input_url)}</b>
      <span class="sub">${esc(detail.join(" · "))}</span></div>
    <div class="actions">${links}
    ${["failed","cancelled"].includes(status) ? `<button data-job="retry" data-id="${esc(j.id)}">重試</button>` : ""}
    ${["pending","running"].includes(status) ? `<button data-job="cancel" data-id="${esc(j.id)}">取消</button>` : ""}
    </div></div>`;
}
function toggle(kind,id,enabled,name) {
  return `<button role="switch" class="switch" aria-label="啟用 ${esc(name)}" aria-checked="${enabled}"
    data-toggle="${kind}" data-id="${esc(id)}"></button>`;
}
function subRow(s) {
  const label = {account:"帳號", work:"作品", favorites:"收藏"}[s.target_kind];
  const active = s.enabled ? `下次 ${date(s.next_run_at)}` : "已暫停";
  const result = s.last_status === "running" ? "同步中" : jobStates[s.last_status] || "尚未同步";
  const detail = [s.provider,label,`每 ${s.interval_seconds / 60} 分鐘`,active,result];
  if (s.last_error_code) detail.push(errors[s.last_error_code] || s.last_error_message || s.last_error_code);
  return `<div class="row"><div class="caption"><b class="name">${esc(s.display_name || s.target_id)}</b>
    <span class="sub">${esc(detail.join(" · "))}</span></div>
    <div class="actions"><button data-run="${esc(s.id)}" ${!s.enabled || s.last_status === "running" ? "disabled" : ""}>立即同步</button>
    ${toggle("subscriptions",s.id,s.enabled,s.display_name)}
    <button class="icon" data-delete="${esc(s.id)}" aria-label="刪除訂閱">${icon("trash")}</button></div></div>`;
}
function providerRow(p) {
  const status = !p.dependencies_available ? "缺少套件 " + p.missing_modules.join(", ") :
    !p.enabled ? "已停用" : "已啟用";
  return `<div class="row"><span class="initial">${esc(p.display_name.slice(0,2).toUpperCase())}</span>
    <div class="caption"><b class="name">${esc(p.display_name)}</b><span class="sub">${esc(status)}</span></div>
    ${toggle("providers",p.provider_id,p.enabled,p.display_name)}</div>`;
}
const jobPageSize = 30;
async function loadActivity(view,signal) {
  const url = view === "queue" ? `/api/jobs?status=${state.status}&limit=${jobPageSize}&offset=${state.jobsPage*jobPageSize}` : `/api/${view}`;
  const data = await api(url,"GET",undefined,signal);
  return () => {
    let html;
    if (view === "queue") {
      const filters = $("#job-filters");
      // Polling must not replace focused buttons or reset horizontal scrolling.
      if (!filters.childElementCount) {
        for (const [key,label] of Object.entries(jobStates)) {
          const button = document.createElement("button");
          button.dataset.value = key;
          button.textContent = label;
          filters.append(button);
        }
      }
      for (const button of filters.children) {
        button.setAttribute("aria-pressed",String(button.dataset.value === state.status));
      }
      const total = state.status ? data.summary[state.status] : Object.values(data.summary).reduce((a,b) => a+b,0);
      if (!data.jobs.length && state.jobsPage > 0) { state.jobsPage--; return refresh(); }
      html = data.jobs.map(jobRow).join("") || empty(state.status ? "沒有符合的任務" : "下載佇列是空的",
        "加入網址後，可在這裡查看進度或重試失敗的下載。",newJob);
      html += `<div class="actions page-nav">${pager(state.jobsPage,total,jobPageSize)}</div>`;
      $("#total").textContent = total.toLocaleString();
    } else if (view === "subscriptions") {
      html = data.subscriptions.map(subRow).join("") || empty("自動追蹤新內容",
        "訂閱 Instagram 帳號、收藏或 JMComic 作品，讓背景服務定期同步。",
        `<button data-open="subscribe" class="primary">${icon("plus")}新增訂閱</button>`);
    } else {
      html = data.providers.map(providerRow).join("");
    }
    if (view !== "queue") $("#total").textContent = String((data.providers || data.subscriptions).length);
    $("#new-sub").hidden = view !== "subscriptions" || !data.subscriptions.length;
    const rows = $("#rows");
    if (rows.lastHTML !== html || !rows.childElementCount) {
      const buttons = Array.from(rows.querySelectorAll("button"));
      const active = buttons.indexOf(document.activeElement);
      const key = active < 0 ? "" : JSON.stringify(buttons[active].dataset);
      rows.innerHTML = html;
      if (active >= 0) {
        const updated = Array.from(rows.querySelectorAll("button"));
        const same = updated.find(b => !b.disabled && JSON.stringify(b.dataset) === key);
        (same || $("#main")).focus({preventScroll:true});
      }
      rows.lastHTML = html;
    }
  };
}
$("#job-filters").onclick = e => {
  const button = e.target.closest("button");
  if (!button) return;
  button.scrollIntoView({block:"nearest",inline:"nearest"});
  window.scrollTo(0,0);
  state.status = button.dataset.value;
  state.jobsPage = 0;
  run(refresh);
};
$("#rows").onclick = e => {
  const b = e.target.closest("button");
  if (!b || b.hasAttribute("data-page") || b.hasAttribute("data-open")) return;
  const d = b.dataset;
  run(async () => {
    if (d.result) return navigate("library",{exact:d.result});
    if (d.job) {
      if (d.job === "cancel" && !await ask("取消下載？","將停止後續重試。已開始傳輸的檔案仍可能完成入庫。","取消下載")) return;
      const {job} = await api(`/api/jobs/${d.id}/${d.job}`,"POST");
      toast(job.status === "cancelled" ? "已取消" : job.status === "pending" ? "已重新排程" : "任務狀態已更新");
    } else if (d.toggle) {
      const enabled = b.getAttribute("aria-checked") !== "true";
      await api(`/api/${d.toggle}/${d.id}`,"PATCH",{enabled});
      toast(enabled ? "已啟用" : "已停用");
    } else if (d.run) {
      b.textContent = "同步中…";
      try {
        await api(`/api/subscriptions/${d.run}/run`,"POST");
        toast("已完成同步");
      } finally { await refresh(); }
      return;
    } else if (d.delete) {
      if (!await ask("刪除這筆訂閱？","會停止同步並刪除訂閱記錄。已下載的檔案仍保留在媒體庫。","刪除")) return;
      await api(`/api/subscriptions/${d.delete}`,"DELETE");
      toast("已刪除訂閱");
    }
    await Promise.all([refresh(),health()]);
  },b);
};

async function openDialog(id) {
  const modal = $("#" + id);
  if (id === "setup") {
    const [{setup:status}, {providers}] = await Promise.all([api("/api/health"),api("/api/providers")]);
    $("#storage").innerHTML = ["data_dir","library_dir"].map((key,index) => {
      const ready = status[key+"_writable"];
      return `<div><b>${index ? "媒體庫" : "資料庫"}</b>
        <span class="${ready ? "ready" : "blocked"}">${icon(ready ? "check" : "warning")}${ready ? "可寫入" : "無法寫入"}</span>
        <small>${esc(status[key])}</small></div>`;
    }).join("");
    $("#choices").innerHTML = providers.map(p =>
      `<label><input name="enabled" type="checkbox" value="${esc(p.provider_id)}" ${p.enabled ? "checked" : ""}>${esc(p.display_name)}</label>`).join("");
  }
  if (id === "subscribe") {
    const {providers} = await api("/api/providers");
    const enabled = providers.filter(p => p.available);
    const select = $("#source");
    select.replaceChildren();
    const descriptions = {account:"帳號",favorites:"我的收藏",work:"作品"};
    for (const p of enabled) {
      for (const kind of p.subscription_targets) {
        select.add(new Option(`${p.display_name} · ${descriptions[kind]}`, `${p.provider_id}/${kind}`));
      }
    }
    if (!select.options.length) throw new Error("請先到「來源模組」啟用 Instagram 或 JMComic 並安裝所需套件。");
    updateTarget();
  }
  if (state.authenticated && !curtain.open && !dialog()) {
    syncPickers();
    hideHint();
    modal.showModal();
    modal.querySelector("[autofocus]")?.focus();
  }
}
function updateTarget() {
  const kind = $("#source").value.split("/")[1];
  const input = $("#target-label input");
  $("#target-label").hidden = kind === "favorites";
  input.required = kind !== "favorites";
  clearFieldError(input);
  input.value = "";
  $("#target-label span").textContent = kind === "account" ? "帳號名稱或個人檔案網址" : "作品編號或網址";
}
$("#source").onchange = updateTarget;
function onSubmit(selector,fn) {
  const form = $(selector);
  form.onsubmit = e => {
    e.preventDefault();
    run(() => fn(new FormData(form),form),e.submitter || form.querySelector("button.primary"));
  };
}
onSubmit("#add-form",async (values,form) => {
  const urls = downloadURLs(values.get("urls"));
  if (!urls.length || urls.length > 100) throw new Error("請輸入 1 到 100 筆網址。");
  const {count} = await api("/api/jobs","POST",{urls});
  form.reset();
  $("#add").close();
  toast(`已加入 ${count} 筆下載`);
  await Promise.all([navigate("queue"),health()]);
  schedule(700);
});
onSubmit("#subscribe-form",async (values,form) => {
  const [provider,target_kind] = values.get("source").split("/");
  await api("/api/subscriptions","POST",{provider,target_kind,target:values.get("target").trim(),interval_seconds:Number(values.get("interval"))});
  form.reset();
  $("#subscribe").close();
  toast("已建立訂閱");
  await refresh();
});
onSubmit("#setup-form",async values => {
  await api("/api/setup","POST",{enabled_providers:values.getAll("enabled")});
  $("#setup").close();
  toast("已儲存設定");
  if (state.view === "providers") await refresh();
});
onSubmit("#login-form",async (values,form) => {
  maskToken();
  await api("/api/auth/session","POST",{token:values.get("token").trim()});
  form.reset();
  $("#login").close();
  await start();
});
$("#login").oncancel = e => e.preventDefault();
$("#logout").onclick = () => run(async () => {
  await api("/api/auth/session","DELETE");
  location.reload();
});
document.addEventListener("click",e => {
  const b = e.target.closest("button,a");
  if (!b) return;
  if (b.matches("a[href^='#']") && Object.hasOwn(labels,b.hash.slice(1))) {
    e.preventDefault();
    run(() => navigate(b.hash.slice(1)));
  } else if (b.hasAttribute("data-close")) b.closest("dialog").close();
  else if (b.dataset.open) run(() => openDialog(b.dataset.open),b);
  else if (b.hasAttribute("data-reset")) {
    $("#filters").hidePopover?.();
    run(() => navigate(state.view));
  }
  else if (b.hasAttribute("data-refresh")) run(state.authenticated ? refresh : start);
  else if (b.id === "multi") {
    if (state.selecting) return endSelection();
    state.selecting = true;
    syncSelection();
  } else if (b.hasAttribute("data-page")) {
    if (libraryView()) { endSelection(); state.page = Number(b.dataset.page); }
    else state.jobsPage = Number(b.dataset.page);
    window.scrollTo(0,0);
    run(refresh);
  }
});
$$("dialog").forEach(modal => modal.addEventListener("close", () => modal.querySelector(".error")?.remove()));
window.addEventListener("popstate", () => {
  if (!state.authenticated || location.hash === "#main") return;
  for (const open of $$("dialog[open]")) if (open !== curtain) open.close();
  run(route);
});
async function start() {
  await health();
  if (state.authenticated) await route();
}
let pollTimer, polling = false, failures = 0, dirty = false;
function schedule(delay) {
  clearTimeout(pollTimer);
  if (!document.hidden) pollTimer = setTimeout(poll,delay);
}
async function poll() {
  if (polling) return;
  polling = true;
  try {
    if (!state.authenticated || document.hidden || curtain.open) return;
    const changed = await health();
    dirty ||= changed;
    if (dirty && !editing.size && !pendingRead && !dialog() && !state.selecting && !changing && !$("#rows [aria-busy]")) {
      await refresh(true);
      dirty = Boolean(dialog() || pendingRead);
    }
    failures = 0;
  } catch {
    failures = Math.min(4,failures+1);
    $("#dot").classList.remove("ok");
    $("#worker").textContent = $("#status").textContent = $("[data-open=setup]").dataset.tip = "連線中斷，正在重試";
  } finally {
    polling = false;
    schedule(failures ? 3000 * 2**failures : $("#pending").hidden ? 12000 : 2500);
  }
}
document.addEventListener("visibilitychange",() => {
  if (document.hidden && $("#shield").checked) conceal();
  schedule(0);
});
window.addEventListener("online",() => schedule(0));
window.addEventListener("pageshow",e => { if (e.persisted) schedule(0); });
initPickers();
run(start);
schedule(5000);
