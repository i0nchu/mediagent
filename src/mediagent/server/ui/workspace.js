"use strict";

const $ = selector => document.querySelector(selector);
const $$ = selector => Array.from(document.querySelectorAll(selector));
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => (
  {"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[ch]
));
const paths = {
  grid:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  list:"M3 5h1m4 0h13M3 12h1m4 0h13M3 19h1m4 0h13",
  download:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  rss:"M4 4a16 16 0 0 1 16 16M4 10a10 10 0 0 1 10 10 M6 18a1 1 0 1 1-2 0 1 1 0 1 1 2 0",
  trash:"M3 6h18M9 6V3h6v3m-10 0 1 15h12l1-15M10 10v7m4-7v7",
  plug:"M9 3v5m6-5v5M6 8h12v4a6 6 0 0 1-12 0zM12 18v3",
  settings:"M3 7h5m4 0h9M3 17h9m4 0h5M8 5h4v4H8zM12 15h4v4h-4z",
  plus:"M12 4v16M4 12h16", close:"M5 5l14 14M5 19 19 5",
  left:"M15 5l-7 7 7 7", right:"M9 5l7 7-7 7",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
  check:"M4 12l5 5 11-11", select:"M4 4h16v16H4z M8 12l3 3 5-6",
  tag:"M4 4h9l8 8-9 9-8-8zM8 8h.5v.5H8z",
  logout:"M10 3H4v18h6m-1-9h12m-5-5 5 5-5 5",
  restore:"M4 5v6h6M4 11a8 8 0 1 1 1 6",
  image:"M3 4h18v16H3z M3 16l6-6 5 5 3-3 4 4 M16 8h.5",
  video:"M4 4h16v16H4z M10 8l6 4-6 4z",
  audio:"M9 17V5l11-2v12M9 17a3 3 0 1 1-6 0 3 3 0 0 1 6 0m11-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  comic:"M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4zM12 6v15",
  other:"M5 3h9l5 5v13H5zM14 3v6h5",
};
function icon(name) {
  return `<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"><path d="${paths[name] || paths.other}"/></svg>`;
}
$$("[data-icon]").forEach(el => el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)));
const labels = {library:"媒體庫", queue:"下載佇列", subscriptions:"追蹤訂閱", trash:"已移除", providers:"來源模組"};
const state = {
  view:"library", page:0, jobsPage:0, status:"", kind:"", origin:"", query:"", exact:"",
  items:[], selected:new Set(), selecting:false, layout:"grid", index:0, total:0, authenticated:false,
};
const preview = $("#asset-lightbox");
const dialog = () => $$("dialog[open]").at(-1);
const libraryView = () => ["library", "trash"].includes(state.view);
const bytes = size => {
  if (!size) return "—";
  const power = Math.max(0, Math.min(Math.floor(Math.log2(size) / 10), 4));
  return `${Number((size / 1024 ** power).toFixed(1))} ${["B","KiB","MiB","GiB","TiB"][power]}`;
};
const date = raw => raw ? new Date(raw).toLocaleString("zh-TW", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "—";
function tabs(selector, values, selected) {
  $(selector).innerHTML = Object.entries(values).map(([key,label]) =>
    `<button data-value="${key}" aria-pressed="${selected === key}">${label}</button>`).join("");
}
function empty(title, copy, buttons = "", art = false) {
  return `<div class="empty">${art ? $("#empty-art").innerHTML : ""}<h2>${esc(title)}</h2>
    <p>${esc(copy)}</p><div class="actions">${buttons}</div></div>`;
}
function toast(message, undo, label = "復原") {
  const el = $("#toast");
  clearTimeout(toast.timer);
  el.textContent = message;
  el.hidden = false;
  if (undo) {
    const button = document.createElement("button");
    button.textContent = label;
    button.onclick = () => run(async () => { el.hidden = true; await undo(); });
    el.append(button);
  }
  toast.timer = setTimeout(() => { el.hidden = true; }, undo ? 8500 : 3500);
}
function report(error) {
  const modal = dialog();
  const msg = error.message || "操作失敗，請再試一次。";
  if (modal) {
    let alert = modal.querySelector(".error");
    if (!alert) {
      alert = document.createElement("div");
      alert.setAttribute("role", "alert");
      alert.className = "error";
      (modal.querySelector(".details") || modal.querySelector("form")).prepend(alert);
    }
    alert.textContent = msg;
    alert.scrollIntoView({block:"nearest"});
  } else {
    $("#notice").textContent = msg;
    $("#notice").insertAdjacentHTML("beforeend", '<button data-refresh>重新整理</button>');
    $("#notice").hidden = false;
  }
}
async function run(fn, button) {
  if (button?.disabled) return;
  if (button) { button.disabled = true; button.setAttribute("aria-busy","true"); }
  try { await fn(); } catch (error) { report(error); }
  finally { if (button) { button.disabled = false; button.removeAttribute("aria-busy"); } }
}
function ask(title, message, action) {
  const modal = $("#confirm");
  $("#confirm-title").textContent = title;
  $("#confirm p").textContent = message;
  $("#confirm .danger").textContent = action;
  modal.returnValue = "";
  modal.showModal();
  return new Promise(resolve => modal.addEventListener("close", () => resolve(modal.returnValue === "ok"), {once:true}));
}
const errors = {
  invalid_token:"權杖不正確，請重新輸入。", invalid_url:"請使用公開的 HTTPS 網址，移除帳密、權杖與網址片段。",
  provider_disabled:"此來源已停用。請先在「來源模組」啟用。", invalid_target:"請檢查帳號名稱或作品編號。",
  subscription_exists:"這個目標已在訂閱清單中。", subscription_running:"此訂閱正在同步。", worker_busy:"背景服務忙碌中，請稍後再試。",
  unauthorized:"請登入以繼續。", internal_error:"服務暫時無法完成操作，請稍後重試。", asset_not_found:"找不到這筆媒體，請重新整理。",
};
async function api(url, method = "GET", body) {
  let res;
  try {
    res = await fetch(url, {method, headers:body ? {"Content-Type":"application/json"} : {}, body:JSON.stringify(body)});
  } catch {
    throw new Error("無法連上 Mediagent，請確認網路與服務狀態。");
  }
  const data = await res.json().catch(() => null);
  if (res.status === 401 && url !== "/api/auth/session") lock();
  if (!res.ok || !data) {
    const detail = data?.detail;
    const message = errors[detail?.code] || detail?.message || (res.status === 422 ? "請檢查欄位內容。" : "服務回應異常（" + res.status + "）");
    throw new Error(Number.isInteger(detail?.index) ? "第 " + detail.index + " 筆網址有誤。" + message : message);
  }
  return data;
}

let revision = 0;
function lock() {
  if ($("#login").open) return;
  state.authenticated = false;
  revision++;
  for (const open of $$("dialog[open]")) open.close();
  state.items = [];
  $("#rows").lastHTML = "";
  state.selected.clear();
  state.query = state.exact = $("#query").value = "";
  for (const name of ["assets","rows","metadata","storage","tags","choices","player","total","filter-note"]) {
    $("#" + name).replaceChildren();
  }
  $("#toast").hidden = $("#notice").hidden = true;
  $("#login").showModal();
}
async function health() {
  const h = await api("/api/health");
  if (h.auth_required && !h.authenticated) { lock(); return; }
  state.authenticated = true;
  $("#logout").hidden = $("#mobile-logout").hidden = !h.auth_required;
  $("#dot").classList.toggle("ok", h.worker_running);
  $("#status").textContent = h.worker_running ? "背景服務運作中" : "背景服務已停止";
  if (state.finished != null && h.jobs.succeeded > state.finished && state.view === "library") {
    if (!state.selecting && !state.page && !dialog()) await refresh(true);
    else toast("有新下載完成", () => navigate("library"), "查看");
  }
  state.finished = h.jobs.succeeded;
  $("#pending").textContent = h.jobs.pending + h.jobs.running;
  $("#pending").hidden = !Number($("#pending").textContent);
}
function clearFilters() {
  state.page = 0;
  state.query = state.exact = state.kind = state.origin = $("#query").value = "";
  $("#sort").value = "newest";
  endSelection();
}
async function navigate(view, {query = "", exact = ""} = {}) {
  clearFilters();
  state.view = view;
  state.query = $("#query").value = query;
  state.exact = exact;
  state.status = "";
  state.jobsPage = 0;
  if (location.hash !== "#" + view) history.pushState(null,"","#" + view);
  document.title = "Mediagent · " + labels[view];
  $("#title").textContent = labels[view];
  $("#library").hidden = !libraryView();
  $("#other").hidden = libraryView();
  $("#rows").classList.toggle("providers", view === "providers");
  $("#query").placeholder = view === "trash" ? "搜尋已移除的檔案" : "搜尋檔名、標籤或作者";
  for (const link of $$("nav a")) {
    if (link.hash === "#" + view) link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  }
  $("#tools").innerHTML = libraryView() ? `<button id="multi">${icon("select")}多選</button>` :
    view === "subscriptions" ? `<button data-open="subscribe">${icon("plus")}新增訂閱</button>` : "";
  $("#job-filters").replaceChildren();
  window.scrollTo(0,0);
  await refresh();
}
async function refresh(quiet = false) {
  if (!state.authenticated) return;
  const id = ++revision;
  const view = state.view;
  if (!quiet) {
    $("#notice").hidden = true;
    $("#loading").hidden = false;
    $("#total").textContent = "";
    $("#rows").replaceChildren();
    if (libraryView()) {
      $("#multi").disabled = true;
      $("#assets").replaceChildren();
      $("#pages").replaceChildren();
    }
  }
  try {
    const render = await (libraryView() ? loadLibrary() : loadActivity(view));
    if (id === revision) await render();
  } catch (e) {
    if (id === revision) throw e;
  } finally {
    if (id === revision) $("#loading").hidden = true;
  }
}
function route() {
  const key = location.hash.slice(1);
  return navigate(Object.hasOwn(labels,key) ? key : "library");
}
$("#search").onsubmit = event => {
  event.preventDefault();
  run(() => navigate(state.view === "trash" ? "trash" : "library", {query:$("#query").value.trim()}));
};
$("#query").addEventListener("search", () => {
  if (!$("#query").value && libraryView() && state.query) run(() => navigate(state.view));
});
document.addEventListener("keydown", event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.target.matches("input, textarea, select")) return;
  if (!dialog() && event.key === "/") { event.preventDefault(); $("#query").focus(); }
  if (!dialog() && event.key === "Escape" && state.selecting) { endSelection(); renderItems(); }
  if (dialog() !== preview || event.target.closest("video,audio") || preview.inert) return;
  if (event.key === "ArrowRight") $("#next").click();
  if (event.key === "ArrowLeft") $("#prev").click();
});
