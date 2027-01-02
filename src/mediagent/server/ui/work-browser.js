// Cursor window. Only the current and adjacent batches retain cards or media references.
let batches = [], returnAnchor, lastScroll = 0;
const metered = () => navigator.connection?.saveData || ["slow-2g","2g"].includes(navigator.connection?.effectiveType);
const limitedDevice = () => metered() || navigator.deviceMemory <= 2;
const edge = step => step < 0 ? batches[0] : batches.at(-1);
const cursorFor = step => step < 0 ? edge(step)?.prev_cursor : edge(step)?.next_cursor;
const inMembers = () => state.unit === "members" || Boolean(state.parent);
const memberScope = item => item.mode === "parts" && Boolean(item.member_id);
const requiresWorkRestore = item => item.work_removed && memberScope(item);
const selectable = item => !item.review && !requiresWorkRestore(item);
const scopeName = item => memberScope(item) ? "項目" : "作品";
const canExpand = item => item.mode === "parts" && !item.member_id;
const hasMatches = item => item.matched_count > 0 && !!(state.query || state.kind || state.origin || state.exact)
  && !(state.kind === "liked" && liked(item));
const unitName = () => inMembers() ? "項目" : "作品";

function resetWorkList() {
  batches = [];
  returnAnchor = null;
  $("#earlier").hidden = true;
  // Until the new scope arrives, old tiles must not accept actions or focus.
  $("#assets").inert = state.works;
  $("#pages").replaceChildren();
}
function showUnit() {
  const enabled = state.works && libraryView();
  const group = $("#unit-switch");
  group.hidden = !enabled || !!state.parent;
  if (!group.hidden) setActive(group,group.querySelector(`[data-unit="${state.unit}"]`));
  $("#work-back").hidden = $("#work-label").hidden = !enabled || !state.parent;
  $("#work-label").textContent = state.parent?.name || "";
  $("#resume-preview").hidden = !enabled || !state.parent?.fromPreview;
  $("#title").textContent = state.parent ? "項目" : labels[state.view];
  $("#total").removeAttribute("aria-label");
}

$("#unit-switch").onclick = event => {
  const unit = event.target.closest("button")?.dataset.unit;
  if (!unit || unit === state.unit) return;
  state.unit = unit;
  showUnit();
  filter();
};

function enterWork(item,matched = false) {
  if (!canExpand(item)) return;
  const index = state.items.indexOf(item);
  const parent = {
    id:item.work_id, name:item.filename, query:state.query, exact:state.exact, kind:state.kind,
    origin:state.origin, sort:$("#sort").value,
    anchor:workAnchor(index), fromPreview:preview.open,
  };
  if (preview.open) preview.close();
  if (!matched) clearFilters();
  state.parent = parent;
  showUnit();
  filter();
  $("#work-back").focus({preventScroll:true});
}
function clearWorkFilters() {
  const parent = state.parent;
  clearFilters();
  state.parent = parent;
  filter();
}
$("#show-members").onclick = () => enterWork(state.items[state.index]);
async function returnToWorks(resume) {
  const parent = state.parent;
  if (!parent) return;
  clearFilters();
  state.query = $("#query").value = parent.query;
  state.kind = parent.kind;
  state.exact = parent.exact;
  state.origin = parent.origin;
  $("#sort").value = parent.sort;
  $("#asset-platform-filter").value = parent.origin;
  syncPickers();
  if (state.query) $("#find").setAttribute("aria-expanded","true");
  showUnit();
  returnAnchor = parent.anchor;
  const expected = revision+1;
  await refresh();
  if (!resume || revision !== expected || dialog() || !libraryView() || inMembers()) return;
  const index = state.items.findIndex(row => row.work_id === parent.id);
  if (index >= 0) await openPreview(index);
}
$("#work-back").onclick = () => run(() => returnToWorks(false));
$("#resume-preview").onclick = () => run(() => returnToWorks(true));
function workOffset() { return batches[0]?.offset || 0; }
function workAnchor(index) {
  if (!batches.length) return;
  const board = $("#assets");
  if (index == null) {
    const top = $(".heading").getBoundingClientRect().bottom;
    index = Array.from(board.children).findIndex(tile => tile.getBoundingClientRect().bottom > top);
  }
  const item = state.items[index];
  if (!item) return;
  // Start at the original batch boundary, then restore the actual card's pixel position.
  const batch = index < batches[0].count ? batches[0] : batches.at(-1);
  return {id:item.item_key,start:batch.assets[0].item_key,offset:batch.offset,top:board.children[index].getBoundingClientRect().top};
}
function restoreAnchor(anchor,focus) {
  const index = state.items.findIndex(item => item.item_key === anchor?.id);
  if (index < 0) return;
  const tile = $("#assets").children[index];
  window.scrollBy(0,tile.getBoundingClientRect().top-anchor.top);
  if (focus) tile.firstElementChild.focus({preventScroll:true});
}

function paintWindow(data) {
  const first = workOffset()+1, last = workOffset()+state.items.length;
  const count = $("#total");
  const value = data.total ?? (data.has_more ? null : data.offset+data.count);
  if (value == null) count.textContent = "";
  else showCount(count,value);
  count.setAttribute("aria-label",value == null ? "符合的"+unitName() : `${value} ${unitName()}`);
  $("#earlier").hidden = !cursorFor(-1);
  $("#pages").innerHTML = cursorFor(-1) || cursorFor(1)
    ? `<button data-step="-1" aria-label="上一批" ${cursorFor(-1) ? "" : "disabled"}>${icon("left")}</button>
        ${first.toLocaleString()}–${last.toLocaleString()} ${unitName()}
       <button data-step="1" aria-label="下一批" ${cursorFor(1) ? "" : "disabled"}>${icon("right")}</button>`
    : "";
}

async function loadWorks(signal,step) {
  // Evict complete rows so the surviving tiles keep their horizontal position.
  const columns = state.layout === "list" ? 1 : Number(getComputedStyle($("#assets")).getPropertyValue("--cols")) || 1;
  const workLimit = limitedDevice() ? 24 : 48;
  const params = {
    state:removed() ? "removed" : "active",sort:$("#sort").value,
    view:inMembers() ? "members" : "works",work_id:state.parent?.id,asset_id:state.exact || undefined,
    query:state.query,tag:state.kind === "liked" ? favorite : "",
    media_type:state.kind === "liked" ? "" : state.kind,platform:state.origin,limit:workLimit-workLimit%columns,
  };
  const get = extra => api("/api/works/query","POST",{...params,...extra},signal);
  const cursor = step && cursorFor(step);
  const anchor = returnAnchor || (!step && batches.length && workAnchor());
  const seek = anchor && anchor.offset > 0;
  let data;
  try {
    data = await get(cursor ? {cursor} : seek ? {anchor_id:anchor.start,anchor_offset:anchor.offset} : {});
  } catch (error) {
    if (error.code !== "stale_cursor") throw error;
    if (cursor) {
      // Reacquire the boundary by stable ID. Never replay an old positional offset.
      const index = step < 0 ? 0 : state.items.length-1;
      const boundary = await get({anchor_id:state.items[index].item_key,anchor_offset:workOffset()+index,limit:1});
      const renewed = step < 0 ? boundary.prev_cursor : boundary.next_cursor;
      if (!renewed) throw error;
      data = await get({cursor:renewed});
      // A changed sort key can move retained rows across the recovered boundary.
      // A duplicate stable ID would make selection and preview indices ambiguous.
      const retained = new Set(edge(step).assets.map(a => a.item_key));
      if (data.assets.some(a => retained.has(a.item_key))) throw error;
    } else data = await get({});
  }
  return () => {
    const back = !!returnAnchor;
    const pinned = step ? workAnchor() : anchor;
    returnAnchor = null;
    if (!step) batches = [data];
    else if (step < 0) batches = [data,batches[0]];
    else batches = [batches.at(-1),data];
    state.items = batches.flatMap(batch => batch.assets);
    state.total = data.total;
    paintWindow(data);
    paintFilters(data);
    renderItems(!!step || !!pinned);
    if (pinned && !preview.open) restoreAnchor(pinned,back);
    lastScroll = scrollY;
  };
}

async function extendWorks(step,manual) {
  if (!state.works || !libraryView() || pendingRead || dialog() || editing.size || changing || !cursorFor(step)) return;
  if (state.selecting) {
    if (!manual || state.selected.size) return;
    endSelection();
  }
  const boundary = edge(step);
  await refresh(true,step);
  if (!manual || !batches.includes(boundary) || edge(step) === boundary) return;
  const index = step < 0 ? 0 : state.items.length-edge(step).count;
  const button = $("#assets").children[index]?.firstElementChild;
  button?.focus({preventScroll:true});
  button?.scrollIntoView({block:"start"});
}
$("#earlier").onclick = () => run(() => extendWorks(-1,true));
$("#pages").onclick = event => {
  const delta = Number(event.target.closest("[data-step]")?.dataset.step);
  if (delta) run(() => extendWorks(delta,true));
};

// Scroll in either direction. Suppress speculative loading on a metered connection.
// A changed DOM is pinned before the next frame; auto-loading never changes a selection.
window.addEventListener("scroll",() => {
  if (!state.works || !libraryView() || document.hidden || metered() || !batches.length) return;
  const step = Math.sign(scrollY-lastScroll);
  lastScroll = scrollY;
  if (!step || !cursorFor(step) || pendingRead || state.selecting || dialog()) return;
  const margin = limitedDevice() ? 80 : Math.min(innerHeight / 2,360);
  const gap = step < 0 ? scrollY : document.documentElement.scrollHeight-innerHeight-scrollY;
  if (gap < margin) run(() => extendWorks(step,false));
},{passive:true});
