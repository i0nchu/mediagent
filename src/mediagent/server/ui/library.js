const kinds = {"":"全部",image:"圖片",video:"影片",comic:"漫畫",audio:"音訊",other:"其他"};
const pageSize = 48;
const removed = () => state.view === "trash";
const selectedItems = () => state.items.filter(item => state.selected.has(item.item_key));
const keyFor = item => item.media_type !== "comic" && item.entry_id ? "entry_id" : "asset_id";

const favorite = "收藏";
const liked = item => item.tags.includes(favorite);
function endSelection() {
  state.anchor = null;
  state.selecting = false;
  state.selected.clear();
  clearFieldError($("#batch input"));
  $("#batch input").value = "";
  syncSelection();
}
function pager(page, total, size) {
  if (total <= size) return "";
  return `<button data-page="${page - 1}" aria-label="上一頁" ${page ? "" : "disabled"}>${icon("left")}</button>
    第 ${page + 1} / ${Math.ceil(total / size)} 頁
    <button data-page="${page + 1}" aria-label="下一頁" ${(page+1)*size >= total ? "disabled" : ""}>${icon("right")}</button>`;
}
function updateFilters() {
  setActive($("#asset-type-seg"),$("#asset-type-seg [data-value='" + state.kind + "']"));
  const changed = state.origin || $("#sort").value !== "newest";
  $("#filter").classList.toggle("active",Boolean(changed));
  const note = $("#filter-note");
  note.hidden = !(changed || state.exact);
  const summary = [state.exact && "此下載的檔案", state.origin === "local" ? "本機" : state.origin,
    $("#sort").value !== "newest" && $("#sort").selectedOptions[0].textContent];
  note.innerHTML = `<button data-reset aria-label="清除篩選">${esc(summary.filter(Boolean).join(" · "))} ${icon("close")}</button>`;
}
function paintFilters(data) {
  const sources = new Set(data.facets.platforms);
  if (state.origin) sources.add(state.origin);
  const select = $("#asset-platform-filter");
  select.replaceChildren(new Option("全部來源",""));
  for (const s of sources) select.add(new Option(s === "local" ? "本機" : s,s));
  select.value = state.origin;
  syncPickers();
  for (const b of $$("#asset-type-seg button")) {
    const kind = b.dataset.value;
    b.hidden = kind && kind !== "liked" && state.kind !== kind && !data.facets.media_types.includes(kind);
  }
}
async function loadLibrary(signal,step) {
  if (state.works) return loadWorks(signal,step);
  const params = {state:removed() ? "removed" : "active", sort:$("#sort").value,
    media_type:state.kind === "liked" ? "" : state.kind, platform:state.origin,
    offset:state.page * pageSize, limit:pageSize};
  const data = state.query || state.exact || state.kind === "liked"
    ? await api("/api/assets/search","POST",{...params, query:state.query, asset_id:state.exact,
        tag:state.kind === "liked" ? favorite : ""},signal)
    : await api(`/api/assets?${new URLSearchParams(params)}`,"GET",undefined,signal);
  return () => {
    if (!data.count && state.page > 0) {
      state.page = Math.max(0, Math.ceil(data.total / pageSize) - 1);
      return refresh();
    }
    // Do not let edits mutate an ETag-validated snapshot.
    state.items = data.assets.map(item => ({...item}));
    state.total = data.total;
    paintFilters(data);
    showCount($("#total"),data.total);
    $("#pages").innerHTML = pager(state.page, data.total, pageSize);
    renderItems();
  };
}
function setLayout(layout) {
  for (const group of [$("#views"),$("#layout")]) {
    setActive(group,group.querySelector(`[data-layout="${layout}"]`));
  }
  state.layout = layout;
  $("#assets").className = layout;
  $("#assets").classList.toggle("selecting",state.selecting);
}
function syncSelection(tile) {
  $("#multi").disabled = $("#assets").inert || !state.items.some(selectable);
  $("#multi").setAttribute("aria-pressed",String(state.selecting));
  $("#batch").hidden = !state.selecting;
  $("#assets").classList.toggle("selecting",state.selecting);
  const count = state.selected.size;
  if (state.works) {
    // Never discard selected IDs when moving the bounded cursor window.
    $("#earlier").disabled = count > 0;
    for (const button of $$("#pages [data-step]"))
      button.disabled = count > 0 || !cursorFor(Number(button.dataset.step));
  }
  showCount($("#selected b"),count);
  $("#choose-all").textContent = count && count === state.items.filter(selectable).length
    ? "全部取消" : state.works ? "全選已載入" : "全選本頁";
  $("#batch-tags").hidden = removed();
  $("#batch input").disabled = removed();
  $("#batch-tags button").disabled = !count;
  const action = $("#batch-change");
  action.disabled = !count;
  if (!tile) {
    action.className = removed() ? "primary" : "danger";
    action.innerHTML = removed() ? icon("restore") + "還原" : icon("trash") + "移除";
  }
  for (const t of tile ? [tile] : $$("#assets .tile")) {
    const button = t.firstElementChild;
    if (state.selecting) {
      button.setAttribute("aria-pressed",String(state.selected.has(t.dataset.key)));
      button.setAttribute("aria-disabled",String(!selectable(state.items[button.dataset.item])));
    } else {
      button.removeAttribute("aria-pressed");
      button.removeAttribute("aria-disabled");
    }
  }
}
function libraryEmpty() {
  if (state.kind === "liked" && !state.query && !state.origin && !removed()) {
    return empty("還沒有收藏","點選媒體上的愛心，就能在這裡快速找到它。",'<button data-reset>瀏覽全部</button>');
  }
  if (state.kind || state.query || state.origin || state.exact) {
    return empty("找不到相符的媒體","試試其他檔名、標籤或來源。",'<button data-reset>清除篩選</button>');
  }
  if (state.parent) return empty("這件作品已沒有可用項目","可返回作品清單繼續瀏覽。","");
  if (removed()) return empty("沒有已移除的檔案","移除的媒體會留在這裡，清理前隨時可以還原。",'<a class="btn" href="#library">回媒體庫</a>');
  return empty("加入第一筆媒體","貼上網址，下載完成後就能預覽、搜尋和整理。",
    `<button class="primary" data-open="add">${icon("plus")}新增下載</button><a class="btn" href="#subscriptions">${icon("rss")}追蹤訂閱</a>`);
}
function makeTile(item) {
  const tile = document.createElement("div");
  tile.className = "tile";
  tile.dataset.key = item.item_key;
  const type = item.media_type;
  tile.innerHTML = `<button class="open">
      <span class="thumb">${icon(type)}
        ${item.thumbnail_url ? `<img loading="lazy" decoding="async" alt="" src="${esc(item.thumbnail_url)}">` : ""}
        ${type !== "image" ? `<em>${icon(type)}${kinds[type]}</em>` : ""}
      </span>
      <span class="caption"><span class="name"></span><span class="sub"></span>
        <span class="feature-info"></span>
      </span>
      <span class="check">${icon("check")}</span>
    </button>
    ${removed() ? "" : `<button class="icon like" aria-label="收藏">${icon("heart")}</button>`}
    ${canExpand(item) ? `<button class="stack">${icon("stack")}<span></span></button>` : ""}
    ${item.work_id ? '<span class="item-state" hidden></span>' : ""}`;
  return tile;
}
function paintTile(tile,item,index) {
  const button = tile.firstElementChild;
  button.dataset.item = index;
  const scope = item.work_id ? scopeName(item) : "";
  button.setAttribute("aria-label",[scope,item.filename,item.review && "歸屬待核對"].filter(Boolean).join(" "));
  if (item.work_id) {
    const stack = tile.querySelector(".stack");
    if (stack) {
      const filtered = hasMatches(item);
      const count = filtered ? `符合 ${item.matched_count} 項` : item.member_count;
      stack.querySelector("span").textContent = count;
      stack.setAttribute("aria-label",filtered ? `查看符合條件的 ${item.matched_count} 個項目` : `查看全部 ${item.member_count} 個項目`);
    }
    const note = tile.querySelector(".item-state");
    note.hidden = !item.review && !requiresWorkRestore(item) && !(canExpand(item) && item.has_favorites);
    note.textContent = item.review ? "待核對" : requiresWorkRestore(item) ? "整件移除" : "含收藏項目";
  }
  const name = tile.querySelector(".name");
  if (name.textContent !== item.filename) {
    const ext = /\.[a-z0-9]{1,8}$/i.exec(item.filename);
    if (ext?.index) {
      const suffix = document.createElement("span");
      suffix.className = "suffix";
      suffix.textContent = ext[0];
      name.replaceChildren(item.filename.slice(0,ext.index),suffix);
    } else name.textContent = item.filename;
  }
  const tags = item.tags.filter(t => !/^(source|type):/i.test(t) && t !== favorite);
  const sub = [item.platform === "local" ? "本機" : item.platform, bytes(item.size_bytes), date(item.created_at),
    ...tags.slice(0,3)].join(" · ");
  const details = tile.querySelector(".sub");
  if (details.textContent !== sub) details.textContent = sub;
  const feature = tile.querySelector(".feature-info");
  const info = index === 0 ? (tags.length ? tags.slice(0,3) : [kinds[item.media_type],bytes(item.size_bytes)]).join("  ·  ") : "";
  if (feature.textContent !== info) feature.textContent = info;
  const heart = tile.querySelector(".like");
  if (heart) {
    heart.hidden = !!item.review;
    heart.setAttribute("aria-pressed",String(liked(item)));
    heart.dataset.tip = (liked(item) ? "取消收藏" : "收藏") + scope;
    heart.setAttribute("aria-label",`收藏${scope} ${item.filename}`);
  }
}
function renderItems(instant = false) {
  const el = $("#assets");
  el.inert = false;
  if (!state.items.length) { endSelection(); el.innerHTML = libraryEmpty(); }
  else {
    el.querySelector(".empty")?.remove();
    const changed = state.items.length !== el.childElementCount ||
      state.items.some((item,i) => el.children[i].dataset.key !== item.item_key);
    const before = changed && !instant && galleryPositions();
    const keep = new Set(state.items.map(a => a.item_key));
    const tiles = new Map();
    for (const tile of Array.from(el.children)) {
      if (keep.has(tile.dataset.key)) tiles.set(tile.dataset.key,tile);
      else tile.remove();
    }
    state.items.forEach((item,index) => {
      let tile = tiles.get(item.item_key);
      // New cover or management policy under the same stable key.
      if (tile && item.work_id && (tile.querySelector("img")?.getAttribute("src") !== (item.thumbnail_url || undefined)
          || !!tile.querySelector(".stack") !== canExpand(item))) {
        tile.remove();
        tile = null;
      }
      tile ||= makeTile(item);
      paintTile(tile,item,index);
      if (el.children[index] !== tile) el.insertBefore(tile,el.children[index] || null);
    });
    for (const key of state.selected) if (!keep.has(key)) state.selected.delete(key);
    if (changed) settleGallery(before);
  }
  syncSelection();
}
$("#assets").addEventListener("error",e => {
  if (e.target.matches("img")) e.target.remove();
},true);
$("#assets").onclick = e => {
  const tile = e.target.closest(".tile");
  if (!tile) return;
  const index = Number(tile.firstElementChild.dataset.item);
  if (e.target.closest(".stack")) {
    const item = state.items[index];
    return enterWork(item,hasMatches(item));
  }
  if (e.target.closest(".like")) return run(() => toggleLike(state.items[index]));
  if (!state.selecting) return run(() => openPreview(index));
  if (state.items[index].review) return report(new Error(errors.needs_review));
  if (requiresWorkRestore(state.items[index])) return report(new Error(errors.work_removed));
  const key = tile.dataset.key;
  if (e.shiftKey && state.anchor != null) {
    const start = Math.min(index,state.anchor);
    for (const a of state.items.slice(start,Math.max(index,state.anchor)+1)) if (selectable(a)) state.selected.add(a.item_key);
    syncSelection();
    return;
  }
  state.anchor = index;
  if (state.selected.has(key)) state.selected.delete(key);
  else state.selected.add(key);
  syncSelection(tile);
};
$("#assets").onkeydown = e => {
  const b = e.target.closest("[data-item]");
  if (!b || e.altKey || e.ctrlKey || e.metaKey || !e.key.startsWith("Arrow")) return;
  const el = $("#assets");
  if (state.layout === "mosaic") {
    e.preventDefault();
    return focusNeighbor(b,e.key);
  }
  const cols = state.layout === "list" ? 1 : Number(getComputedStyle(el).getPropertyValue("--cols"));
  const offset = {ArrowUp:-cols,ArrowDown:cols,ArrowLeft:-1,ArrowRight:1}[e.key];
  e.preventDefault();
  el.children[Number(b.dataset.item)+offset]?.firstElementChild.focus();
};
$("#asset-type-seg").onclick = e => {
  const b = e.target.closest("button");
  if (b && b.dataset.value !== state.kind) { state.kind = b.dataset.value; b.scrollIntoView({block:"nearest",inline:"nearest"}); filter(); }
};
function filter() {
  resetWorkList();
  state.origin = $("#asset-platform-filter").value;
  state.page = 0;
  endSelection();
  window.scrollTo(0,0);
  run(refresh);
}
$("#asset-platform-filter").onchange = $("#sort").onchange = filter;
function placeFilters() {
  const button = $("#filter").getBoundingClientRect();
  const popover = $("#filters");
  const right = Math.max(12,document.documentElement.clientWidth - button.right);
  popover.style.setProperty("--filter-right",right + "px");
  popover.style.setProperty("--filter-top",Math.max(8,Math.min(button.bottom + 8,window.innerHeight - 320)) + "px");
}
$("#filters").addEventListener("beforetoggle",e => { if (e.newState === "open") placeFilters(); });
window.addEventListener("resize",() => { if ($("#filters").matches(":popover-open")) placeFilters(); });
$("#layout").onclick = $("#views").onclick = e => {
  const layout = e.target.closest("button")?.dataset.layout;
  if (!layout) return;
  if (layout !== state.layout) {
    const before = galleryPositions(layout);
    setLayout(layout);
    window.scrollTo(0,0);
    settleGallery(before);
  } else window.scrollTo(0,0);
  preference("layout",layout);
  if ($("#filters").matches(":popover-open")) {
    $("#filters").hidePopover();
    $("#filter").focus();
  }
};
const savedLayout = preference("layout");
setLayout(["compact","list","grid"].includes(savedLayout) ? savedLayout : "mosaic");
$("#choose-all").onclick = () => {
  state.anchor = null;
  const allowed = state.items.filter(selectable);
  state.selected = state.selected.size === allowed.length ? new Set() : new Set(allowed.map(a => a.item_key));
  syncSelection();
};
$("#clear").onclick = () => endSelection();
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
  if (items[0].work_id) return workBatch(action,items,tag);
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
    if (libraryView()) { endSelection(); await refresh(); }
    if (data.failed.length && state.view === view && libraryView()) {
      state.selected = new Set(state.items.filter(a => failed.has(action === "tag" ? a.asset_id : a[keyFor(a)])).map(a => a.item_key));
      state.selecting = state.view === view && libraryView() && state.selected.size > 0;
      if (state.selecting) syncSelection();
      report(new Error(`${label}完成 ${data.succeeded.length} 筆，失敗 ${data.failed.length} 筆。${data.failed.map(f => f.code).join("、")}`));
    }
    if (data.succeeded.length) toast(`已${label} ${data.succeeded.length} 筆`,
      action === "remove" ? () => batch("restore",succeeded) : null);
  } finally { changing = false; $("#batch").inert = false; }
}
function disposePlayer() {
  disposePlayback();
  clearSwipe();
  const playing = $("#player :is(video,audio)");
  if (playing) {
    playing.onerror = null;
    playing.pause();
    playing.removeAttribute("src");
    playing.load();
  }
  $("#player").replaceChildren();
}
function renderPreview(direction = 0) {
  const a = previewItem();
  rememberMember();
  cancelRename();
  wholeScope = false;
  if (!previewMotion || direction) stopPreviewMotion();
  preview.querySelector(".error")?.remove();
  const player = $("#player");
  if (player.classList.contains("zoomed")) zoom(false);
  $("#zoom").hidden = removed() || !a.media_url || a.preview_kind !== "image";
  const url = esc(a.media_url);
  disposePlayer();
  if (removed()) player.textContent = requiresWorkRestore(a) ? "這件作品已整件移除，還原作品後即可預覽。" : "還原後即可預覽";
  else if (!a.media_url) player.textContent = "目前沒有可用的檔案。";
  else if (a.preview_kind === "image") player.innerHTML = `<img alt="${esc(a.filename)}" src="${url}">`;
  else if (a.preview_kind === "video") player.innerHTML = `<video playsinline src="${url}"></video>`;
  else if (a.preview_kind === "audio") player.innerHTML = `<audio src="${url}"></audio>`;
  else if (a.preview_kind === "comic" && a.thumbnail_url) player.innerHTML = `<img alt="漫畫封面" src="${esc(a.thumbnail_url)}">`;
  else player.textContent = "此格式請下載後開啟";
  const media = player.firstElementChild;
  // Keep the current frame visible while the full-size image arrives, even during a swipe.
  const thumb = previewThumb(previewIndex());
  if (media?.matches("img") && !media.complete && thumb?.naturalWidth && thumb.currentSrc !== media.src) {
    media.style.backgroundImage = `url(${JSON.stringify(thumb.currentSrc)})`;
    media.onload = () => { media.style.backgroundImage = ""; };
  }
  if (media) media.onerror = () => {
    if (player.firstElementChild !== media) return;
    disposePlayback();
    clearSwipe();
    $("#zoom").hidden = true;
    player.textContent = "無法預覽，請確認原檔是否存在。";
  };
  if (media?.matches("audio,video")) mountPlayback(media);
  $("#file-title").textContent = a.filename;
  $("#info").hidden = false;
  paintPosition();
  clearFieldError($("#tag-form input"));
  $("#tag-form input").value = "";
  renderDetails();
  hideHint();
  const opening = !preview.open;
  if (opening) preview.showModal();
  updateReel(previewIndex(),opening);
  if (opening) expandPreview(state.index);
  else slidePreview(media,direction);
  $(".details").scrollTop = 0;
}
function renderDetails() {
  const a = previewItem(), target = actionItem();
  const unit = target.work_id ? scopeName(target) : "";
  $("#details-scope").textContent = wholeScope ? "作品資訊" : unit+"資訊";
  $("#scope-picker").hidden = !memberPage || a.review || requiresWorkRestore(a);
  $("#scope-work").setAttribute("aria-pressed",String(wholeScope));
  $("#scope-item").setAttribute("aria-pressed",String(!wholeScope));
  paintFilename();
  const url = esc(a.media_url);
  $("#metadata").innerHTML = `<div>${kinds[a.media_type]} · ${bytes(a.size_bytes)} · ${esc(a.platform === "local" ? "本機" : a.platform)}</div>
    <div>加入於 ${date(a.created_at)}</div>${a.author_name ? `<div>作者　${esc(a.author_name)}</div>` : ""}
    ${a.source_url ? `<a href="${esc(a.source_url)}" target="_blank" rel="noreferrer">開啟原始連結 ${icon("external")}</a>` : ""}
    ${!a.work_id && a.sibling_count > 1 ? `<div>此組共 ${a.sibling_count} 個檔案，共用標籤。</div>` : ""}
    ${a.review ? "<div>舊資料歸屬待核對，暫時僅供瀏覽。</div>" : ""}
    ${a.mode === "whole" && a.media_type === "comic" ? "<div>漫畫以整章管理。</div>" : ""}`;
  clearFieldError($("#tag-form input"));
  $("#tag-form input").value = "";
  $("#tag-form").hidden = removed() || !!a.review;
  paintTags(target);
  const download = !wholeScope && a.media_url && !removed() ?
    `<a class="btn primary" href="${url}${url.includes("?") ? "&" : "?"}download=1">${icon("download")}下載原檔</a>` : "";
  const action = removed() ? `<button class="primary">${icon("restore")}還原${requiresWorkRestore(a) ? "整件作品" : unit.trim()}</button>` :
    `<button class="danger">${icon("trash")}移除${unit.trim()}</button>`;
  $("#file-actions").innerHTML = download + (a.review ? "" : action);
}
const editing = new Set();
function paintTags(a) {
  const shown = previewItem();
  const scope = a.work_id ? scopeName(a) : "";
  const visibleScope = shown.work_id ? scopeName(shown) : "";
  $("#love").hidden = removed() || !!shown.review;
  $("#love").setAttribute("aria-pressed",String(liked(shown)));
  $("#love").setAttribute("aria-label","收藏"+visibleScope);
  $("#love").dataset.tip = (liked(shown) ? "取消收藏" : "加入收藏") + visibleScope + " (F)";
  $("#work-love").hidden = !wholeScope || removed() || !!a.review;
  $("#work-love").setAttribute("aria-pressed",String(liked(a)));
  $("#work-love").lastChild.textContent = liked(a) ? "已收藏作品" : "收藏作品";
  $(".details h3").textContent = "標籤";
  $("#tags").setAttribute("aria-label",scope+"標籤");
  const visible = t => t !== favorite && !/^(source|type):/i.test(t);
  const own = a.tags.filter(visible).map(t => removed() || a.review ? `<span class="pill">${esc(t)}</span>` :
    `<button data-tag="${esc(t)}" aria-label="移除標籤 ${esc(t)}">${esc(t)} ${icon("close")}</button>`).join("");
  const inherited = (a.inherited_tags || []).filter(visible)
    .map(t => `<span class="pill inherited" data-tip="來自作品">${icon("stack")}<span class="visually-hidden">作品標籤 </span>${esc(t)}</span>`).join("");
  $("#tags").innerHTML = own+inherited;
  $("#tags").hidden = $(".details h3").hidden = !own && !inherited;
}
function assignTags(id,tags) {
  state.items.forEach((item,index) => {
    if (item.asset_id !== id) return;
    item.tags = tags;
    paintTile($("#assets").children[index],item,index);
    if (preview.open && index === state.index) paintTags(item);
  });
}
async function editTags(a,changes,optimistic) {
  if (a.work_id) return editWorkTags(a,changes,optimistic);
  const id = a.asset_id;
  if (editing.has(id)) return;
  editing.add(id);
  const before = a.tags;
  if (optimistic) assignTags(id,optimistic);
  try {
    const {metadata} = await api(`/api/assets/${id}/tags`,"PATCH",changes);
    assignTags(id,metadata.tags);
  } catch (error) {
    if (optimistic) assignTags(id,before);
    throw error;
  } finally { editing.delete(id); }
  if (!preview.open && libraryView() && (state.kind === "liked" || state.query)) await refresh(true);
}
function toggleLike(a) {
  if (a.review || removed()) return;
  if (!editing.has(a.work_id || a.asset_id) && !liked(a)) {
    const heart = preview.open ? $(a === previewItem() ? "#love" : "#work-love") : $("#assets").children[state.items.indexOf(a)]?.querySelector(".like");
    if (heart) pulseFavorite(heart);
  }
  return liked(a) ? editTags(a,{remove:[favorite]},a.tags.filter(t => t !== favorite)) :
    editTags(a,{add:[favorite]},[...a.tags,favorite]);
}
$("#love").onclick = () => run(() => toggleLike(previewItem()));
async function changeTag(changes) {
  const a = actionItem();
  if (a.review || editing.has(a.work_id || a.asset_id)) return;
  preview.inert = true;
  try {
    await editTags(a,changes);
    $("#tag-form input").value = "";
    preview.querySelector(".error")?.remove();
  } finally { preview.inert = false; }
  $("#tag-form input").focus();
}
function zoom(on) {
  clearSwipe();
  $("#player").classList.toggle("zoomed",on);
  $("#zoom").setAttribute("aria-pressed",String(on));
  $("#zoom").setAttribute("aria-label",on ? "符合視窗" : "放大圖片");
  $("#zoom").innerHTML = icon(on ? "zoomOut" : "zoom");
  const el = $("#player");
  if (el.firstElementChild) el.firstElementChild.style.cursor = "";
  el.scrollTo(on ? (el.scrollWidth - el.clientWidth) / 2 : 0, on ? (el.scrollHeight - el.clientHeight) / 2 : 0);
}
$("#zoom").onclick = () => zoom(!$("#player").classList.contains("zoomed"));
const stage = $("#player");
let drag, neighbor, swipeFrame, swipeX = 0, didDrag = false;
function clearTurnHint() {
  delete stage.dataset.turn;
}
stage.addEventListener("pointerleave",clearTurnHint);
function clearSwipe() {
  clearTurnHint();
  cancelAnimationFrame(swipeFrame);
  drag = null;
  neighbor?.remove();
  neighbor = null;
  if (swipeX && stage.firstElementChild) stage.firstElementChild.style.transform = "";
  swipeX = 0;
}
function positionSlide(x,width) {
  swipeX = x;
  stage.firstElementChild.style.transform = `translateX(${x}px)`;
  if (neighbor) neighbor.style.transform = `translateX(${x + neighbor.side * width}px)`;
}
function settleSlide(x,velocity,width) {
  if (lessMotion.matches || !x) return clearSwipe();
  // Analytic critically damped spring. A fresh touch can grab the current frame.
  const start = performance.now(), omega = 2 * Math.PI / 300;
  // Prevent extreme flicks from overshooting the destination.
  if (velocity * x < 0 && Math.abs(velocity) > Math.abs(omega * x)) velocity = -omega * x;
  function step(now) {
    const t = Math.max(0,now - start);
    const offset = (x + (velocity + omega * x) * t) * Math.exp(-omega * t);
    if (Math.abs(offset) < .5 || lessMotion.matches) return clearSwipe();
    positionSlide(offset,width);
    swipeFrame = requestAnimationFrame(step);
  }
  step(start);
}
// The image is object-fit:contain. Measure its painted width so a portrait
// keeps three usable zones even when the stage is much wider than the photo.
function imageSide(event) {
  const image = event.target;
  if (stage.classList.contains("zoomed")) return 0;
  const width = image.naturalWidth ? Math.min(image.clientWidth,image.clientHeight * image.naturalWidth / image.naturalHeight)
    : image.clientWidth;
  const x = event.offsetX - image.clientWidth / 2;
  return Math.abs(x) > width / 6 ? Math.sign(x) : 0;
}
function tapImage(e) {
  if (!e.target.matches("img") || !previewItem() || memberRead) return;
  const side = imageSide(e);
  if (side) return run(() => moveItem(side,true));
  if (!$("#zoom").hidden) zoom(!stage.classList.contains("zoomed"));
}
let tapped = false;
stage.onclick = e => {
  if (!didDrag && !tapped) tapImage(e);
};
stage.onpointerdown = e => {
  clearTurnHint();
  tapped = didDrag = false;
  if (!e.isPrimary) { clearSwipe(); didDrag = true; return; }
  if (e.pointerType === "mouse" || stage.classList.contains("zoomed") || !previewItem() ||
      e.target.closest(".playback-controls,button") || document.fullscreenElement || document.pictureInPictureElement) return;
  const media = stage.firstElementChild;
  const plain = !media?.matches("img");
  cancelAnimationFrame(swipeFrame);
  (media?.matches("img,video") ? media : stage).setPointerCapture(e.pointerId);
  drag = {id:e.pointerId, plain, start:e.clientX, top:e.clientY, from:swipeX, width:stage.clientWidth,
    x:e.clientX, time:e.timeStamp, velocity:0};
};
stage.onpointermove = e => {
  if (e.pointerType === "mouse" && e.target.matches("img")) {
    const side = imageSide(e);
    const turn = side && canMoveItem(side) && finePointer.matches ? (side < 0 ? "left" : "right") : null;
    if (turn && stage.dataset.turn !== turn) stage.dataset.turn = turn;
    else if (!turn && stage.dataset.turn) clearTurnHint();
    const cursor = !side ? "" : turn ? "pointer" : "default";
    if (e.target.style.cursor !== cursor) e.target.style.cursor = cursor;
    return;
  }
  if (drag?.id !== e.pointerId) return;
  const dx = e.clientX - drag.start, dy = e.clientY - drag.top;
  if (!didDrag && Math.max(Math.abs(dx),Math.abs(dy)) < 10) return;
  if (!didDrag && Math.abs(dy) > Math.abs(dx)) {
    didDrag = true;
    return clearSwipe();
  }
  didDrag = true;
  const x = drag.from + dx, side = -Math.sign(x), width = drag.width;
  drag.velocity = (e.clientX - drag.x) / Math.max(e.timeStamp - drag.time,8);
  drag.x = e.clientX;
  drag.time = e.timeStamp;
  if (lessMotion.matches || drag.plain) return;
  if (drag.side !== side) {
    drag.side = side;
    neighbor?.remove();
    // Reuse the visible thumbnail. Never fetch adjacent originals speculatively.
    const thumb = previewThumb(previewIndex()+side);
    neighbor = side && thumb?.naturalWidth ? thumb.cloneNode() : null;
    if (neighbor) {
      neighbor.className = "swipe-neighbor";
      neighbor.side = side;
      stage.append(neighbor);
    }
  }
  const edge = !canMoveItem(side);
  positionSlide(edge ? x * width * .55 / (width + .55 * Math.abs(x)) : x,width);
};
stage.onpointercancel = stage.onlostpointercapture = e => {
  if (drag?.id !== e.pointerId) return;
  settleSlide(swipeX,0,drag.width);
  drag = null;
};
stage.onpointerup = e => {
  if (drag?.id !== e.pointerId) return;
  const {width,from,start,time,plain} = drag;
  const velocity = e.timeStamp - time < 50 ? drag.velocity : 0;
  drag = null;
  const delta = e.clientX - start;
  // Mobile browsers can suppress the synthetic click immediately after a swipe.
  // Handle the finger release once, leaving drag, pinch and playback to their owners.
  if (!didDrag && !plain && e.pointerType === "touch" && dialog() === preview && Math.abs(delta) < 10) {
    tapped = true;
    clearSwipe();
    return tapImage(e);
  }
  const step = delta < 0 ? 1 : -1;
  const blocked = !canMoveItem(step);
  // A quick flick can advance with less travel, a reversal can cancel a long drag.
  const projected = delta + velocity * .99 / (1 - .99);
  if (!didDrag || dialog() !== preview || blocked || -step * projected < Math.min(96,width / 4)) {
    settleSlide(swipeX,blocked ? 0 : velocity,width);
    return;
  }
  const previous = stage.firstElementChild;
  run(() => moveItem(step,false));
  if (plain) return;
  if (previous === stage.firstElementChild) return settleSlide(swipeX,0,width);
  if (lessMotion.matches || !stage.firstElementChild?.matches("img")) return;
  neighbor = previous;
  neighbor.alt = "";
  neighbor.className = "swipe-neighbor";
  neighbor.side = -step;
  stage.append(neighbor);
  settleSlide(from + delta + step * width,velocity,width);
};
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
  const a = actionItem();
  const action = removed() ? "restore" : "remove";
  if (a.work_id) return run(() => workBatch(action,[a],null,requiresWorkRestore(a)),e.target.closest("button"));
  run(async () => {
    if (action === "remove" && !await ask(a.media_type === "comic" ? "移除整部漫畫？" : "移除此檔案？",
      `「${a.filename}」將移到「已移除」，清理前可還原。`,"移除")) return;
    await api(`/api/assets/${a.asset_id}/${action}`,"POST",keyFor(a) === "entry_id" ? {entry_id:a.entry_id} : {});
    preview.close();
    toast(action === "remove" ? "已移除" : "已還原",action === "remove" ? () => batch("restore",[a]) : null);
    await refresh();
  },e.target.closest("button"));
};
async function moveThroughLibrary(delta,slide) {
  if (preview.inert) return;
  const fromReel = reel.contains(document.activeElement);
  let index = state.index + delta;
  if (index < 0 || index >= state.items.length) {
    const previous = state.works ? edge(delta) : state.page;
    state.anchor = null;
    if (!state.works) state.page += delta;
    preview.inert = true;
    try { await refresh(true,delta); } catch (e) {
      if (!state.works) state.page = previous;
      throw e;
    }
    finally {
      preview.inert = false;
      if (fromReel && preview.open && !curtain.open)
        reel.querySelector("[aria-current]")?.focus({preventScroll:true});
    }
    if (!state.items.length || (state.works ? edge(delta) : state.page) === previous) { preview.close(); return; }
    index = state.works ? (delta < 0 ? edge(delta).count-1 : state.items.length-edge(delta).count)
      : (delta < 0 ? state.items.length-1 : 0);
  }
  if (preview.open) {
    await openPreview(index,slide ? delta : 0);
    if (fromReel && !curtain.open && !reel.contains(document.activeElement))
      (reel.querySelector("[aria-current]") || $("#asset-lightbox [data-close]")).focus({preventScroll:true});
  }
}
preview.onclose = () => {
  if (preview.open) return;
  disposePlayer();
  resetPreview();
  if (state.authenticated && libraryView()) {
    const item = $(`[data-item="${state.index}"]`);
    item?.focus({preventScroll:true});
    item?.scrollIntoView({block:"nearest",inline:"nearest"});
    if (state.query || state.kind === "liked" || dirty) {
      dirty = false;
      run(() => refresh(true));
    }
  }
};
