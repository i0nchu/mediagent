"use strict";

const $ = selector => document.querySelector(selector);
const $$ = selector => Array.from(document.querySelectorAll(selector));
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => (
  {"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[ch]
));
const paths = {
  eye:"M2 12c4-9 16-9 20 0-4 9-16 9-20 0ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  drive:"M3 13 5.3 5.5Q5.7 4 7.2 4h9.6q1.5 0 1.9 1.5L21 13M5 12h14a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2Zm2 4h.1m3 0h.1",
  chevron:"m6 9 6 6 6-6",
  success:"M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0ZM8 12l3 3 5-6",
  warning:"M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0ZM12 7.5V13m0 3.5v-.1",
  lock:"M7 10V7a5 5 0 0 1 10 0v3M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2Zm6 4v3",
  external:"M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6M15 3h6v6m0-6-10 10",
  rail:"M5 3.5h14a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2ZM9 4v16",
  photos:"M3 16V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 15l6-6 6 6 3-3 3 3M15 8h.1M7 21h10",
  heart:"M12 21C10 19 2 14 2 8a5.5 5.5 0 0 1 10-3 5.5 5.5 0 0 1 10 3c0 6-8 11-10 13Z",
  tune:"M3 7h9m4 0h5M3 17h4m4 0h10M16 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0M11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
  gear:"M9 4l.6-2h4.8l.6 2 2.2 1.3 2.2-.3 2.4 4.1-1.6 1.6v2.6l1.6 1.6-2.4 4.1-2.2-.3L15 20l-.6 2H9.6L9 20l-2.2-1.3-2.2.3-2.4-4.1 1.6-1.6v-2.6L2.2 9.1 4.6 5l2.2.3ZM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  hide:"M3 3l18 18M9 5.5Q17 3 22 12l-3 4M6 7q-3 2-4 5 5 9 14 6M9 9a4 4 0 0 0 6 6",
  zoomOut:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6M7 10h6",
  zoom:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6M7 10h6m-3-3v6",
  compact:"M3 3h3v3H3zM10.5 3h3v3h-3zM18 3h3v3h-3zM3 10.5h3v3H3zM10.5 10.5h3v3h-3zM18 10.5h3v3h-3zM3 18h3v3H3zM10.5 18h3v3h-3zM18 18h3v3h-3z",
  sun:"M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4",
  moon:"M21 14A9 9 0 0 1 10 3 9 9 0 1 0 21 14Z",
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
  check:"M4 12l5 5 11-11", select:"M7 3.5h10A3.5 3.5 0 0 1 20.5 7v10a3.5 3.5 0 0 1-3.5 3.5H7A3.5 3.5 0 0 1 3.5 17V7A3.5 3.5 0 0 1 7 3.5Zm1 8.5 3 3 5-6",
  tag:"M4 4h9l8 8-9 9-8-8zM8 8h.5v.5H8z",
  logout:"M10 3H4v18h6m-1-9h12m-5-5 5 5-5 5",
  restore:"M4 5v6h6M4 11a8 8 0 1 1 1 6",
  image:"M6 3.5h12a3 3 0 0 1 3 3v11a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3v-11a3 3 0 0 1 3-3ZM3 16l6-6 5 5 3-3 4 4 M16 8h.5",
  video:"M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm5 4 6 4-6 4z",
  audio:"M9 17V5l11-2v12M9 17a3 3 0 1 1-6 0 3 3 0 0 1 6 0m11-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  comic:"M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4zM12 6v15",
  other:"M5 3h9l5 5v13H5zM14 3v6h5",
};
function icon(name) {
  return `<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="${paths[name] || paths.other}"/></svg>`;
}
$$("[data-icon]").forEach(el => el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)));
const labels = {library:"媒體庫", queue:"下載佇列", subscriptions:"追蹤訂閱", trash:"已移除", providers:"來源模組"};
const state = {
  view:"library", page:0, jobsPage:0, status:"", kind:"", origin:"", query:"", exact:"",
  items:[], selected:new Set(), selecting:false, layout:"grid", index:0, total:0, authenticated:false,
};
const preview = $("#asset-lightbox");
const dialog = () => $("#curtain").open ? $("#curtain") : $("#confirm").open ? $("#confirm") : $$("dialog[open]").at(-1);
const libraryView = () => ["library", "trash"].includes(state.view);
const bytes = size => {
  if (!size) return "—";
  const power = Math.max(0, Math.min(Math.floor(Math.log2(size) / 10), 4));
  return `${Number((size / 1024 ** power).toFixed(1))} ${["B","KiB","MiB","GiB","TiB"][power]}`;
};
const dateFormat = new Intl.DateTimeFormat("zh-TW", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
const date = raw => raw && Number.isFinite(Date.parse(raw)) ? dateFormat.format(new Date(raw)) : "—";
function empty(title, copy, buttons = "") {
  const symbol = {library:"photos",queue:"download",subscriptions:"rss",trash:"trash",providers:"plug"};
  const glyph = state.query ? "search" : state.kind === "liked" ? "heart" : symbol[state.view];
  return `<div class="empty">${icon(glyph)}<h2>${esc(title)}</h2>
    <p>${esc(copy)}</p><div class="actions">${buttons}</div></div>`;
}
function report(error) {
  if (error.name === "AbortError") return;
  if (curtain.open) {
    // Keep late errors behind the privacy screen and discard them on logout.
    const epoch = session;
    curtain.addEventListener("close",() => { if (session === epoch) report(error); },{once:true});
    return;
  }
  const modal = dialog();
  const msg = error.message || "操作失敗，請再試一次。";
  if (modal) {
    const field = {add:"textarea",subscribe:"#target-label input",login:"#token"}[modal.id];
    if (field && ["invalid_url","invalid_input","invalid_target","invalid_token"].includes(error.code)) {
      const input = modal.querySelector(field);
      if (input.getClientRects().length) return fieldError(input,msg);
    }
    let alert = modal.querySelector(".error");
    if (!alert) {
      alert = document.createElement("div");
      alert.setAttribute("role", "alert");
      alert.className = "error";
      (modal.querySelector(".details") || modal.querySelector("form") || modal).prepend(alert);
    }
    alert.textContent = msg;
    alert.insertAdjacentHTML("afterbegin",icon("warning"));
    alert.scrollIntoView({block:"nearest"});
  } else {
    $("#notice").textContent = msg;
    $("#notice").insertAdjacentHTML("afterbegin",icon("warning"));
    $("#notice").insertAdjacentHTML("beforeend", '<button data-refresh>重新整理</button>');
    $("#notice").hidden = false;
  }
}
async function run(fn, button) {
  if (button?.disabled || button?.hasAttribute("aria-busy")) return;
  // Keep focus on the invoker while loading so the dialog can restore it on close.
  button?.setAttribute("aria-busy","true");
  button?.setAttribute("aria-disabled","true");
  try { await fn(); } catch (error) { report(error); }
  finally {
    button?.removeAttribute("aria-disabled");
    button?.removeAttribute("aria-busy");
  }
}
function ask(title, message, action) {
  hideHint();
  const modal = $("#confirm");
  $("#confirm-title").textContent = title;
  $("#confirm p").textContent = message;
  $("#confirm .danger").textContent = action;
  modal.returnValue = "";
  modal.showModal();
  return new Promise(resolve => modal.addEventListener("close", () => resolve(modal.returnValue === "ok"), {once:true}));
}
const errors = {
  request_too_large:"一次送出的資料太多，請分批加入。",
  invalid_asset_tags:"標籤限 80 字以內，請避開保留前綴 source: 和 type:。",
  transient_network:"來源暫時無法連線，請稍後再試。", auth_required:"請先在伺服器設定來源帳號和工作階段。",
  unsupported_media:"找不到支援的媒體格式。", policy_limit:"超過檔案大小限制，請檢查伺服器設定。",
  invalid_input:"請檢查輸入內容與長度。", database_busy:"資料庫忙碌中，請稍後重試。",
  invalid_token:"權杖不正確，請重新輸入。", invalid_url:"請使用公開的 HTTPS 網址，移除帳密、權杖與網址片段。",
  provider_disabled:"此來源已停用。請先在「來源模組」啟用。", invalid_target:"請檢查帳號名稱或作品編號。",
  subscription_exists:"這個目標已在訂閱清單中。", subscription_running:"此訂閱正在同步。", worker_busy:"背景服務忙碌中，請稍後再試。",
  unauthorized:"請登入以繼續。", internal_error:"服務暫時無法完成操作，請稍後重試。", asset_not_found:"找不到這筆媒體，請重新整理。",
};
// Only validated GET representations live in memory. Never persist search terms or file data.
const pages = new Map();
let revision = 0, pendingRead, session = 0, searchTimer;
async function api(url, method = "GET", body, signal) {
  const epoch = session;
  const cached = method === "GET" && pages.get(url);
  const headers = body ? {"Content-Type":"application/json"} : {};
  if (cached) headers["If-None-Match"] = cached.etag;
  let res;
  try {
    res = await fetch(url,{method, headers, signal, body:JSON.stringify(body), cache:"no-store"});
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error("無法連上 Mediagent，請確認網路與服務狀態。");
  }
  if (epoch !== session) throw new DOMException("Session changed", "AbortError");
  if (res.status === 304 && cached) return cached.data;
  const data = await res.json().catch(() => null);
  if (epoch !== session) throw new DOMException("Session changed", "AbortError");
  if (res.status === 401 && url !== "/api/auth/session") {
    lock();
    throw new DOMException("Session ended","AbortError");
  }
  if (!res.ok || !data) {
    const detail = data?.detail;
    const message = errors[detail?.code] || detail?.message || (res.status === 422 ? "請檢查欄位內容。" : "服務回應異常（" + res.status + "）");
    const error = new Error(Number.isInteger(detail?.index) ? "第 " + detail.index + " 筆網址有誤。" + message : message);
    error.code = detail?.code;
    throw error;
  }
  const etag = res.headers.get("ETag");
  if (etag && method === "GET") {
    pages.delete(url);
    pages.set(url,{data,etag});
    if (pages.size > 8) pages.delete(pages.keys().next().value);
  }
  return data;
}
function lock() {
  if ($("#login").open) return;
  hideHint();
  closePickers();
  disposePlayer();
  maskToken();
  state.authenticated = false;
  session++;
  revision++;
  clearTimeout(searchTimer);
  pendingRead?.abort();
  pages.clear();
  for (const el of $$("dialog[open]")) el.close();
  for (const form of $$("form")) form.reset();
  $("#shield").checked = preference("shield") === "true";
  clearFilters();
  state.items = [];
  state.total = 0;
  state.version = null;
  $("#rows").lastHTML = "";
  $("#filters").hidePopover?.();
  for (const name of ["assets","rows","metadata","storage","tags","choices","player","total","filter-note","file-title","file-actions","confirm-title","confirm p","toast","notice","asset-platform-filter","source","pages","pending","position","job-filters"]) {
    $("#" + name).replaceChildren();
  }
  dismissToast();
  $("#notice").hidden = $("#loading").hidden = true;
  $("#login").showModal();
}
async function health() {
  const h = await api("/api/status");
  const changed = state.version !== h.revision;
  state.version = h.revision;
  state.authenticated = true;
  $("#logout").hidden = !h.auth_required;
  $("#dot").classList.toggle("ok", h.worker_running);
  const status = h.worker_running ? "背景服務運作中" : "背景服務已停止";
  if ($("#status").textContent !== status) $("#status").textContent = status;
  if ($("#worker").textContent !== status) $("#worker").textContent = status;
  $("[data-open=setup]").dataset.tip = "快速設定 · " + status;
  const count = h.jobs.pending + h.jobs.running;
  $("#pending").textContent = count;
  $("#pending").hidden = !count;
  return changed;
}
function clearFilters() {
  clearTimeout(searchTimer);
  state.page = 0;
  state.query = state.exact = state.kind = state.origin = $("#query").value = "";
  showSearch(false);
  $("#sort").value = "newest";
  $("#asset-platform-filter").value = "";
  syncPickers();
  endSelection();
}
async function navigate(view, {query = "", exact = ""} = {}) {
  if (!state.authenticated) return;
  clearFilters();
  const switched = state.view !== view;
  state.view = view;
  state.query = $("#query").value = query;
  state.exact = exact;
  state.status = "";
  state.jobsPage = 0;
  if (location.hash !== "#" + view) history.pushState(null,"","#" + view);
  document.title = curtain.open ? "Mediagent" : "Mediagent · " + labels[view];
  $("#filters").hidePopover?.();
  $("#search").hidden = !libraryView();
  $("#job-filters").hidden = view !== "queue";
  if (query) $("#find").setAttribute("aria-expanded","true");
  $("#title").textContent = labels[view];
  if (switched) {
    $("#total").textContent = "";
    $("#rows").replaceChildren();
    $("#assets").replaceChildren();
    state.items = [];
    $("#pages").replaceChildren();
    $("#filter-note").hidden = true;
  }
  $("#asset-type-seg").hidden = $("#tools").hidden = $("#library").hidden = !libraryView();
  $("#other").hidden = libraryView();
  $("#new-sub").hidden = true;
  $("#rows").classList.toggle("providers", view === "providers");
  $("#query").placeholder = view === "trash" ? "搜尋已移除" : "搜尋檔名、作者或標籤";
  for (const link of $$("nav a")) {
    if (link.hash === "#" + view) link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  }
  $("#job-filters").replaceChildren();
  window.scrollTo(0,0);
  await refresh();
}
async function refresh(quiet = false) {
  if (!state.authenticated) return;
  const id = ++revision;
  pendingRead?.abort();
  pendingRead = new AbortController();
  const timer = setTimeout(() => {
    if (id === revision) $("#loading").hidden = false;
  },140);
  if (!quiet) $("#notice").hidden = true;
  if (libraryView()) updateFilters();
  try {
    const {signal} = pendingRead;
    const render = await (libraryView() ? loadLibrary(signal) : loadActivity(state.view,signal));
    if (id !== revision) return;
    // A slow filter response must never retarget a visible preview or its actions.
    if (preview.open && !preview.inert) {
      dirty = true;
      return;
    }
    await render();
  } catch (e) {
    if (id === revision) throw e;
  } finally {
    clearTimeout(timer);
    if (id === revision) {
      pendingRead = null;
      $("#loading").hidden = true;
    }
  }
}
function route() {
  const key = location.hash.slice(1);
  return navigate(Object.hasOwn(labels,key) ? key : "library");
}
function search() {
  clearTimeout(searchTimer);
  const value = $("#query").value.trim();
  if (state.query === value) return;
  state.query = value;
  state.exact = "";
  filter();
}
// Use the same controls and input on both layouts so rotation preserves drafts.
const narrow = matchMedia("(max-width: 900px)");
function arrangeHeader() {
  const brand = $(".brand-row"), utilities = $(".utilities");
  if (narrow.matches) {
    if ($("#query").value) $("#find").setAttribute("aria-expanded","true");
    $(".heading").prepend(brand);
    $("#new-job").before(utilities);
  } else {
    $("header").prepend(brand);
    $("header").append(utilities);
  }
}
narrow.addEventListener("change",arrangeHeader);
arrangeHeader();
$("#rail").onclick = () => {
  const collapsed = document.body.classList.toggle("collapsed");
  $("#rail").setAttribute("aria-pressed",String(collapsed));
  $("#rail").dataset.tip = collapsed ? "展開側欄" : "精簡側欄";
};
for (const link of $$("nav a")) link.dataset.tip = link.querySelector("span").textContent;
function showSearch(expanded) {
  $("#find").setAttribute("aria-expanded",String(expanded));
  if (expanded) $("#query").select();
}
$("#find").onclick = () => {
  if ($("#find").getAttribute("aria-expanded") === "true") $("#close-search").click();
  else showSearch(true);
};
$("#clear-query").onclick = () => {
  $("#query").value = "";
  search();
  $("#query").focus();
};
$("#close-search").onclick = () => {
  $("#query").value = "";
  showSearch(false);
  search();
  $("#find").focus();
};
$("#query").onkeydown = e => {
  if (e.key !== "Escape" || e.isComposing) return;
  if (e.target.value) {
    e.preventDefault();
    $("#clear-query").click();
  } else if (narrow.matches) $("#close-search").click();
};
$("#search").onsubmit = e => { e.preventDefault(); search(); if (narrow.matches) $("#query").blur(); };
$("#query").oninput = e => {
  clearTimeout(searchTimer);
  if (!e.isComposing) searchTimer = setTimeout(search,e.target.value ? 160 : 0);
};
$("#query").oncompositionend = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(search,160);
};
const curtain = $("#curtain");
function conceal() {
  if (curtain.open || !state.authenticated) return;
  hideHint();
  closePickers();
  concealPlayback();
  $("#filters").hidePopover?.();
  curtain.showModal();
  document.title = "Mediagent";
}
$("#hide").onclick = conceal;
curtain.onclose = () => { document.title = "Mediagent · " + labels[state.view]; };
function preference(key,value) {
  try {
    const name = "mediagent-" + key;
    if (value == null) return localStorage.getItem(name);
    localStorage.setItem(name,value);
  } catch {}
}
function theme(light) {
  document.documentElement.classList.toggle("light",light);
  $('meta[name="theme-color"]').content = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  $("#theme").innerHTML = light ? icon("moon")+"深色模式" : icon("sun")+"淺色模式";
}
theme(preference("theme") !== "dark");
$("#theme").onclick = () => {
  const light = !document.documentElement.classList.contains("light");
  preference("theme",light ? "light" : "dark");
  theme(light);
};
$("#shield").checked = preference("shield") === "true";
$("#shield").onchange = e => preference("shield",String(e.target.checked));
document.addEventListener("pointerdown",() => document.body.classList.remove("keyboard"),true);
document.addEventListener("keydown", event => {
  document.body.classList.add("keyboard");
  const key = event.key.toLowerCase();
  if (event.altKey || event.isComposing || !state.authenticated) return;
  if (!dialog() && libraryView() && (event.ctrlKey || event.metaKey) && key === "k") {
    event.preventDefault();
    showSearch(true);
    return;
  }
  if (event.ctrlKey || event.metaKey || event.target.matches("input:not([type=range],[type=checkbox]), textarea, select")) return;
  if (key === "p" && !event.repeat) return curtain.open ? curtain.close() : conceal();
  if (event.target.closest('[role="combobox"]')) return;
  if (event.target.matches("input[type=range]") && key.startsWith("arrow")) return;
  if (!dialog()) {
    if (key === "n") run(() => openDialog("add"));
    if (key === "/" && libraryView()) { event.preventDefault(); showSearch(true); }
    if (key === "escape" && state.selecting && !$("#filters").matches(":popover-open")) endSelection();
  }
  if (dialog() !== preview || event.target.closest("video,audio") || preview.inert) return;
  if (key === "z" && !$("#zoom").hidden) $("#zoom").click();
  if (key === "arrowright") $("#next").click();
  if (key === "arrowleft") $("#prev").click();
  if (key === "f" && !removed() && !event.repeat) $("#love").click();
});
