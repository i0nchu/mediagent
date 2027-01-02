"use strict";

const $ = selector => document.querySelector(selector);
const $$ = selector => Array.from(document.querySelectorAll(selector));
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => (
  {"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[ch]
));
const paths = {
  back:"M20 12H4m7-7-7 7 7 7",
  previousWork:"M5 5v14M18 5l-7 7 7 7",
  nextWork:"M19 5v14M6 5l7 7-7 7",
  info:"M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0ZM12 16.5v-5m0-4v.1",
  stack:"M9 3h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 8v10a3 3 0 0 0 3 3h10",
  eye:"M2 12c4-9 16-9 20 0-4 9-16 9-20 0ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  drive:"M3 13 5.3 5.5Q5.7 4 7.2 4h9.6q1.5 0 1.9 1.5L21 13M5 12h14a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2Zm2 4h.1m3 0h.1",
  chevron:"m6 9 6 6 6-6",
  success:"M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0ZM8 12l3 3 5-6",
  warning:"M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0ZM12 7.5V13m0 3.5v-.1",
  lock:"M7 10V7a5 5 0 0 1 10 0v3M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2Zm6 4v3",
  external:"M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6M15 3h6v6m0-6-10 10",
  rail:"M7 3.5h10A4 4 0 0 1 21 7.5v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4v-9a4 4 0 0 1 4-4Zm2 0v17",
  photos:"M6.5 3.5h11A3.5 3.5 0 0 1 21 7v8a3.5 3.5 0 0 1-3.5 3.5h-11A3.5 3.5 0 0 1 3 15V7a3.5 3.5 0 0 1 3.5-3.5ZM3 14l4.3-4.3a1.7 1.7 0 0 1 2.4 0l5.2 5.2m-1.5-1.5 2.3-2.2a1.8 1.8 0 0 1 2.5 0l2.8 2.9M15.6 7.5h.15M7 21.5h10",
  heart:"M12 20.8S2.3 15.1 2.3 8.7C2.3 3.2 8.6 1.5 12 6c3.4-4.5 9.7-2.8 9.7 2.7 0 6.4-9.7 12.1-9.7 12.1Z",
  tune:"M3 7h3.5m5 0H21M3 17h9.5m5 0H21M11.5 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Zm6 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Z",
  gear:"M9 4l.6-2h4.8l.6 2 2.2 1.3 2.2-.3 2.4 4.1-1.6 1.6v2.6l1.6 1.6-2.4 4.1-2.2-.3L15 20l-.6 2H9.6L9 20l-2.2-1.3-2.2.3-2.4-4.1 1.6-1.6v-2.6L2.2 9.1 4.6 5l2.2.3ZM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  hide:"M3 3l18 18M9 5.5Q17 3 22 12l-3 4M6 7q-3 2-4 5 5 9 14 6M9 9a4 4 0 0 0 6 6",
  zoomOut:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6M7 10h6",
  zoom:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6M7 10h6m-3-3v6",
  compact:"M3 3h3v3H3zM10.5 3h3v3h-3zM18 3h3v3h-3zM3 10.5h3v3H3zM10.5 10.5h3v3h-3zM18 10.5h3v3h-3zM3 18h3v3H3zM10.5 18h3v3h-3zM18 18h3v3h-3z",
  sun:"M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4",
  moon:"M21 14A9 9 0 0 1 10 3 9 9 0 1 0 21 14Z",
  mosaic:"M5 4h6v16H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM15 4h4a2 2 0 0 1 2 2v4h-6ZM15 14h6v4a2 2 0 0 1-2 2h-4Z",
  grid:"M5 3h3q2 0 2 2v3q0 2-2 2H5Q3 10 3 8V5q0-2 2-2Zm11 0h3q2 0 2 2v3q0 2-2 2h-3q-2 0-2-2V5q0-2 2-2ZM5 14h3q2 0 2 2v3q0 2-2 2H5q-2 0-2-2v-3q0-2 2-2Zm11 0h3q2 0 2 2v3q0 2-2 2h-3q-2 0-2-2v-3q0-2 2-2Z",
  list:"M4 5h.4M9 5h11M4 12h.4M9 12h11M4 19h.4M9 19h11",
  download:"M12 3v12m-4.5-4.5L12 15l4.5-4.5M3.5 14v3a3.5 3.5 0 0 0 3.5 3.5h10a3.5 3.5 0 0 0 3.5-3.5v-3",
  rss:"M12 14a2 2 0 1 1 0-4 2 2 0 0 1 0 4Zm-4.3 2.3a6 6 0 0 1 0-8.6m8.6 0a6 6 0 0 1 0 8.6M5 19a10 10 0 0 1 0-14m14 0a10 10 0 0 1 0 14",
  trash:"M3.5 6.5h17M9 6V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v1M5.5 7l.8 11a3 3 0 0 0 3 3h5.4a3 3 0 0 0 3-3l.8-11M10 11v5m4-5v5",
  plug:"M12 2.5 21.5 8 12 13.5 2.5 8 12 2.5ZM3 12l9 5.3 9-5.3M3 16l9 5.3 9-5.3",
  plus:"M12 4v16M4 12h16", close:"M5 5l14 14M5 19 19 5",
  left:"M15 5l-7 7 7 7", right:"M9 5l7 7-7 7",
  search:"M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5 5",
  check:"M4 12l5 5 11-11", select:"M20.5 11v5.5a4 4 0 0 1-4 4h-9a4 4 0 0 1-4-4v-9a4 4 0 0 1 4-4H14M9 11.5l3.2 3.2L21 5.5",
  tag:"M3.5 5.5a2 2 0 0 1 2-2h6l9 9a1.5 1.5 0 0 1 0 2.1l-6 6a1.5 1.5 0 0 1-2.1 0l-8.9-9V5.5ZM8 8h.2",
  logout:"M10 3H4v18h6m-1-9h12m-5-5 5 5-5 5",
  restore:"M4 5v6h6M4 11a8 8 0 1 1 1 6",
  image:"M6 3.5h12a3 3 0 0 1 3 3v11a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3v-11a3 3 0 0 1 3-3ZM3 16l6-6 5 5 3-3 4 4 M16 8h.5",
  video:"M6.5 4h11A3.5 3.5 0 0 1 21 7.5v9a3.5 3.5 0 0 1-3.5 3.5h-11A3.5 3.5 0 0 1 3 16.5v-9A3.5 3.5 0 0 1 6.5 4ZM10 8.5v7l6-3.5-6-3.5Z",
  audio:"M9 17V5l11-2v12M9 17a3 3 0 1 1-6 0 3 3 0 0 1 6 0m11-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  comic:"M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4zM12 6v15",
  other:"M5 3h9l5 5v13H5zM14 3v6h5",
};
function icon(name) {
  return `<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7"><path d="${paths[name] || paths.other}"/></svg>`;
}
$$("[data-icon]").forEach(el => el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)));
const labels = {library:"媒體庫", queue:"下載佇列", subscriptions:"追蹤訂閱", trash:"已移除", providers:"來源模組"};
const state = {
  works:false, unit:"works", parent:null,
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
      (modal === preview ? (inspector.hidden ? modal : inspector) : modal.querySelector("form") || modal).prepend(alert);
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
  invalid_filename:"請使用有效的檔名，並保留原本的副檔名。",
  filename_conflict:"已有同名檔案，請換個名稱。",
  references_conflict:"共用此檔案的項目有變動，請再確認一次。",
  stale_cursor:"清單已更新，請重新整理。",
  revision_conflict:"作品已變更，請重新整理後再選取。",
  scope_conflict:"這件作品需整組管理，請回到作品檢視。",
  needs_review:"舊資料的歸屬待核對，目前僅供瀏覽。",
  operation_pending:"上次操作仍在處理中，稍後再試。",
  work_removed:"這件作品已整件移除。請結束多選，開啟項目並選「還原整件作品」。",
  content_unavailable:"找不到可用的檔案，請檢查媒體庫。",
  not_found:"找不到這件作品，請重新整理。",
  operation_conflict:"這筆操作已變更，請重新整理。",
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
    const message = detail?.code === "invalid_target" && url.startsWith("/api/works/")
      ? "選取的項目已變更，請重新整理。"
      : errors[detail?.code] || detail?.message || (res.status === 422 ? "請檢查欄位內容。" : "服務回應異常（" + res.status + "）");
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
  stopGalleryMotion();
  stopPreviewMotion();
  closePickers();
  disposePlayer();
  resetPreview();
  visitPositions.clear();
  $("#resume-preview").hidden = true;
  filenameButton.removeAttribute("aria-label");
  $("#show-members").removeAttribute("aria-label");
  maskToken();
  $("#naming").open = false;
  $("#naming-status").textContent = "";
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
  for (const name of ["assets","rows","metadata","storage","tags","choices","player","total","filter-note","file-title","file-actions","confirm-title","confirm p","toast","notice","asset-platform-filter","source","pages","pending","position","job-filters","work-label","details-name","details-scope","work-name","work-position"]) {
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
  state.works = h.works_enabled === true;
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
  resetWorkList();
  state.parent = null;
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
  showUnit();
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
  setActive($("nav"),$("nav a[href='#" + view + "']"),"aria-current");
  $("#job-filters").replaceChildren();
  window.scrollTo(0,0);
  await refresh();
}
async function refresh(quiet = false, step = 0) {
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
    const render = await (libraryView() ? loadLibrary(signal,step) : loadActivity(state.view,signal));
    if (id !== revision) return;
    // A slow filter response must never retarget a visible preview or its actions.
    if ((preview.open && (!step || !preview.inert)) || (step && state.selecting)) {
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
function setRail(collapsed) {
  document.body.classList.toggle("collapsed",collapsed);
  $("#rail").setAttribute("aria-pressed",String(collapsed));
  $("#rail").dataset.tip = collapsed ? "展開側欄" : "精簡側欄";
}
setRail(preference("rail") !== "expanded");
$("#rail").onclick = () => {
  const before = galleryPositions();
  const collapsed = !document.body.classList.contains("collapsed");
  setRail(collapsed);
  preference("rail",collapsed ? "compact" : "expanded");
  settleGallery(before);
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
  stopGalleryMotion();
  stopPreviewMotion();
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
theme(preference("theme") === "light");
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
    if (key === "escape" && !$("#filters").matches(":popover-open")) {
      if (state.selecting) endSelection();
      else if (state.parent) $("#work-back").click();
    }
  }
  if (dialog() !== preview || event.target.closest("video,audio") || preview.inert) return;
  if (inspectorOverlay()) return;
  if (key === "z" && !$("#zoom").hidden) $("#zoom").click();
  if (key === "arrowright" || key === "arrowleft") {
    event.preventDefault();
    run(() => moveItem(key === "arrowright" ? 1 : -1,false));
  }
  if (key === "f" && !removed() && !$("#love").hidden && !event.repeat) $("#love").click();
});
