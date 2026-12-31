const kinds = {"":"全部",image:"圖片",video:"影片",comic:"漫畫",audio:"音訊",other:"其他"};
const pageSize = 48;
const removed = () => state.view === "trash";
const selectedItems = () => state.items.filter(item => state.selected.has(item.item_key));
const keyFor = item => item.media_type !== "comic" && item.entry_id ? "entry_id" : "asset_id";

function endSelection() {
  state.selecting = false;
  state.selected.clear();
  $("#batch").hidden = true;
  $("#batch input").value = "";
  $("#multi")?.setAttribute("aria-pressed","false");
}
function pager(page, total, size) {
  if (total <= size) return "";
  return `<button data-page="${page - 1}" aria-label="上一頁" ${page ? "" : "disabled"}>${icon("left")}</button>
    第 ${page + 1} / ${Math.ceil(total / size)} 頁
    <button data-page="${page + 1}" aria-label="下一頁" ${(page+1)*size >= total ? "disabled" : ""}>${icon("right")}</button>`;
}
async function loadLibrary() {
  const params = new URLSearchParams({state:removed() ? "removed" : "active", sort:$("#sort").value,
    query:state.query, media_type:state.kind, platform:state.origin, asset_id:state.exact,
    offset:String(state.page * pageSize), limit:String(pageSize)});
  const data = await api(`/api/assets?${params}`);
  return () => {
    if (!data.count && state.page > 0) {
      state.page = Math.max(0, Math.ceil(data.total / pageSize) - 1);
      return refresh();
    }
    state.items = data.assets;
    state.total = data.total;
    tabs("#asset-type-seg",kinds,state.kind);
    const sources = new Set(data.facets.platforms);
    if (state.origin) sources.add(state.origin);
    const select = $("#asset-platform-filter");
    select.replaceChildren(new Option("全部來源",""));
    for (const s of sources) select.add(new Option(s === "local" ? "本機" : s,s));
    select.value = state.origin;
    $("#total").textContent = `${data.total.toLocaleString()} 筆`;
    $("#pages").innerHTML = pager(state.page, data.total, pageSize);
    const note = $("#filter-note");
    note.hidden = !(state.query || state.exact || state.kind || state.origin);
    note.innerHTML = `${state.query ? "搜尋「" + esc(state.query) + "」" : state.exact ? "此下載的檔案" : "已套用篩選"}
      <button data-reset>清除篩選 ${icon("close")}</button>`;
    renderItems();
  };
}
function renderItems() {
  const el = $("#assets");
  el.className = state.layout;
  $("#multi").disabled = !state.items.length;
  $("#multi").setAttribute("aria-pressed",String(state.selecting));
  $("#batch").hidden = !state.selecting;
  const count = state.selected.size;
  $("#selected").textContent = `已選 ${count} 筆`;
  $("#choose-all").textContent = count === state.items.length ? "全部取消" : "全選本頁";
  $("#batch-tags").hidden = removed();
  $("#batch-tags button").disabled = !count;
  const action = $("#batch-change");
  action.className = removed() ? "primary" : "danger";
  action.disabled = !count;
  action.innerHTML = removed() ? icon("restore") + "還原" : icon("trash") + "移除";
  for (const b of $$("[data-layout]")) b.setAttribute("aria-pressed",String(b.dataset.layout === state.layout));
  if (!state.items.length) {
    if (!$("#filter-note").hidden) {
      el.innerHTML = empty("找不到相符的媒體","試試其他檔名、標籤或來源。",'<button data-reset>清除篩選</button>');
    } else if (removed()) {
      el.innerHTML = empty("沒有已移除的檔案","移除的媒體會留在這裡，清理前隨時可以還原。",'<a class="btn" href="#library">回媒體庫</a>');
    } else {
      el.innerHTML = empty("加入第一筆媒體","貼上貼文或媒體網址，下載完成後就能在這裡預覽、搜尋和整理。",
        `<button class="primary" data-open="add">${icon("plus")}新增下載</button><a class="btn" href="#subscriptions">${icon("rss")}追蹤訂閱</a>`,true);
    }
    return;
  }
  el.innerHTML = state.items.map((item,index) => {
    const selected = state.selected.has(item.item_key);
    const file = esc(item.filename);
    const list = state.layout === "list";
    const type = item.media_type;
    const sub = [item.platform === "local" ? "本機" : item.platform, bytes(item.size_bytes)];
    if (list) sub.push(date(item.created_at), ...item.tags.slice(0,3));
    return `<button data-item="${index}" class="${list ? "row" : "tile"}" title="${file}"
      ${state.selecting ? `aria-pressed="${selected}"` : ""}>
      <span class="thumb">${icon(type)}
        ${item.thumbnail_url ? `<img loading="lazy" decoding="async" alt="" src="${esc(item.thumbnail_url)}">` : ""}
        ${!list && type !== "image" ? `<em>${kinds[type]}</em>` : ""}
        ${state.selecting ? `<span class="check">${selected ? icon("check") : ""}</span>` : ""}
      </span>
      <span class="caption"><span class="name">${file}</span><span class="sub">${esc(sub.join(" · "))}</span></span>
      ${list ? icon("right") : ""}
    </button>`;
  }).join("");
}
$("#assets").addEventListener("error",e => { if (e.target.matches("img")) e.target.remove(); },true);
$("#assets").onclick = e => {
  const tile = e.target.closest("[data-item]");
  if (!tile) return;
  const index = Number(tile.dataset.item);
  if (!state.selecting) return showItem(index);
  const key = state.items[index].item_key;
  if (state.selected.has(key)) state.selected.delete(key);
  else state.selected.add(key);
  renderItems();
  $(`[data-item="${index}"]`).focus({preventScroll:true});
};
$("#asset-type-seg").onclick = e => {
  const b = e.target.closest("button");
  if (b) { state.kind = b.dataset.value; filter(); }
};
function filter() {
  state.origin = $("#asset-platform-filter").value;
  state.page = 0;
  endSelection();
  run(refresh);
}
$("#asset-platform-filter").onchange = $("#sort").onchange = filter;
$("#layout").onclick = e => {
  const layout = e.target.closest("button")?.dataset.layout;
  if (!layout) return;
  state.layout = layout;
  try { localStorage.setItem("mediagent-layout",layout); } catch {}
  renderItems();
};
try { if (localStorage.getItem("mediagent-layout") === "list") state.layout = "list"; } catch {}
$("#choose-all").onclick = () => {
  state.selected = state.selected.size === state.items.length ? new Set() : new Set(state.items.map(a => a.item_key));
  renderItems();
};
$("#clear").onclick = () => { endSelection(); renderItems(); };
$("#batch").onsubmit = e => {
  e.preventDefault();
  const tag = $("#batch input").value.trim();
  if (!tag) { $("#batch input").focus(); return; }
  run(() => batch("tag",selectedItems(),tag));
};
$("#batch-change").onclick = () => run(() => batch(removed() ? "restore" : "remove",selectedItems()));
let changing = false;
async function batch(action,items,tag) {
  if (!items.length || changing) return;
  const view = state.view;
  const assets = new Set(), entries = new Set();
  for (const a of items) {
    if (action === "tag" || keyFor(a) === "asset_id") assets.add(a.asset_id);
    else entries.add(a.entry_id);
  }
  const label = {tag:"加標籤",remove:"移除",restore:"還原"}[action];
  if (action === "remove" && !await ask(`移除 ${items.length} 筆媒體？`,
    "選取的檔案會移到「已移除」，漫畫會整部移除。清理前可隨時還原。","移除")) return;
  changing = true;
  $("#batch").inert = true;
  try {
    const data = await api("/api/assets/batch","POST",{action,asset_ids:[...assets],entry_ids:[...entries],add_tags:tag ? [tag] : []});
    const failed = new Set(data.failed.map(f => f.entry_id || f.asset_id));
    const succeeded = items.filter(a => !failed.has(action === "tag" ? a.asset_id : a[keyFor(a)]));
    if (state.view === view && libraryView()) { endSelection(); await refresh(); }
    if (data.failed.length) {
      state.selected = new Set(state.items.filter(a => failed.has(action === "tag" ? a.asset_id : a[keyFor(a)])).map(a => a.item_key));
      state.selecting = state.view === view && libraryView() && state.selected.size > 0;
      if (state.selecting) renderItems();
      report(new Error(`${label}完成 ${data.succeeded.length} 筆，失敗 ${data.failed.length} 筆。${data.failed.map(f => f.code).join("、")}`));
    }
    if (data.succeeded.length) toast(`已${label} ${data.succeeded.length} 筆`,
      action === "remove" ? () => batch("restore",succeeded) : null);
  } finally { changing = false; $("#batch").inert = false; }
}
function showItem(index) {
  const a = state.items[index];
  if (!a) return;
  state.index = index;
  preview.querySelector(".error")?.remove();
  const player = $("#player");
  const url = esc(a.media_url);
  if (removed()) player.textContent = "還原後即可預覽";
  else if (a.preview_kind === "image") player.innerHTML = `<img alt="${esc(a.filename)}" src="${url}">`;
  else if (a.preview_kind === "video") player.innerHTML = `<video controls playsinline src="${url}"></video>`;
  else if (a.preview_kind === "audio") player.innerHTML = `<audio controls src="${url}"></audio>`;
  else if (a.preview_kind === "comic" && a.thumbnail_url) player.innerHTML = `<img alt="漫畫封面" src="${esc(a.thumbnail_url)}">`;
  else player.textContent = "此格式請下載後開啟";
  if (player.firstChild instanceof HTMLElement) player.firstChild.onerror = () => { player.textContent = "無法預覽，請確認原檔是否存在。"; };
  $("#position").textContent = `${state.page * pageSize + index + 1} / ${state.total}`;
  $("#prev").disabled = state.page === 0 && index === 0;
  $("#next").disabled = state.page * pageSize + index + 1 >= state.total;
  $("#file-title").textContent = a.filename;
  $("#metadata").innerHTML = `<div>${kinds[a.media_type]} · ${bytes(a.size_bytes)} · ${esc(a.platform === "local" ? "本機" : a.platform)}</div>
    <div>加入於 ${date(a.created_at)}</div>${a.author_name ? `<div>作者　${esc(a.author_name)}</div>` : ""}
    ${a.source_url ? `<a href="${esc(a.source_url)}" target="_blank" rel="noreferrer">開啟原始連結 ↗</a>` : ""}
    ${a.sibling_count > 1 ? `<div>此組共 ${a.sibling_count} 個檔案，共用標籤。</div>` : ""}`;
  $("#tag-form input").value = "";
  $("#tag-form").hidden = removed();
  paintTags(a);
  $("#file-actions").innerHTML = removed() ? `<button class="primary">${icon("restore")}還原</button>` :
    `<a class="btn primary" href="${url}${url.includes("?") ? "&" : "?"}download=1">${icon("download")}下載原檔</a>
     <button class="danger">${icon("trash")}移除</button>`;
  if (!preview.open) preview.showModal();
  $(".details").scrollTop = 0;
}
function paintTags(a) {
  $("#tags").innerHTML = a.tags.map(t => removed() || /^(source|type):/i.test(t) ? `<span class="pill">${esc(t)}</span>` :
    `<button data-tag="${esc(t)}" aria-label="移除標籤 ${esc(t)}">${esc(t)} ${icon("close")}</button>`).join("") || "<small>尚無標籤</small>";
}
async function changeTag(changes) {
  const a = state.items[state.index];
  preview.inert = true;
  try {
    const {metadata} = await api(`/api/assets/${a.asset_id}/tags`,"PATCH",changes);
    for (const item of state.items) if (item.asset_id === a.asset_id) item.tags = metadata.tags;
    paintTags(a);
    renderItems();
    $("#tag-form input").value = "";
    preview.querySelector(".error")?.remove();
  } finally { preview.inert = false; }
  $("#tag-form input").focus();
}
$("#tag-form").onsubmit = e => {
  e.preventDefault();
  const tag = $("#tag-form input").value.trim();
  if (tag) run(() => changeTag({add:[tag]}));
};
$("#tags").onclick = e => {
  const tag = e.target.closest("[data-tag]")?.dataset.tag;
  if (tag) run(() => changeTag({remove:[tag]}));
};
$("#file-actions").onclick = e => {
  if (!e.target.closest("button")) return;
  const a = state.items[state.index];
  const action = removed() ? "restore" : "remove";
  run(async () => {
    if (action === "remove" && !await ask(a.media_type === "comic" ? "移除整部漫畫？" : "移除此檔案？",
      `「${a.filename}」將移到「已移除」，清理前可還原。`,"移除")) return;
    await api(`/api/assets/${a.asset_id}/${action}`,"POST",keyFor(a) === "entry_id" ? {entry_id:a.entry_id} : {});
    preview.close();
    toast(action === "remove" ? "已移除" : "已還原",action === "remove" ? () => batch("restore",[a]) : null);
    await refresh();
  },e.target.closest("button"));
};
async function move(delta) {
  if (preview.inert) return;
  let index = state.index + delta;
  if (index < 0 || index >= state.items.length) {
    const previous = state.page;
    state.page += delta;
    preview.inert = true;
    try { await refresh(true); } catch (e) { state.page = previous; throw e; }
    finally { preview.inert = false; }
    if (!state.items.length || state.page === previous) { preview.close(); return; }
    index = delta < 0 ? state.items.length - 1 : 0;
  }
  if (preview.open) showItem(index);
}
$("#prev").onclick = () => run(() => move(-1));
$("#next").onclick = () => run(() => move(1));
preview.onclose = () => {
  $("#player").replaceChildren();
  if (state.authenticated && libraryView()) {
    $(`[data-item="${state.index}"]`)?.focus({preventScroll:true});
    if (state.query) run(() => refresh(true));
  }
};
