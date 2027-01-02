// The outer index always identifies a library tile. Opening a gallery must not
// replace those rows or let the last member wrap into the next work.
let memberPage, memberRead, wholeScope = false;
const visitPositions = new Map();
const previewCard = () => state.items[state.index];
const workView = () => Boolean(previewCard()?.work_id && !previewCard().member_id);
const previewRows = () => memberPage?.assets ?? state.items;
const previewIndex = () => memberPage?.index ?? state.index;
const previewItem = () => previewRows()[previewIndex()];
const actionItem = () => wholeScope ? previewCard() : previewItem();
const inspector = $("#preview-details");
const narrowInspector = matchMedia("(max-width:840px)");
const inspectorOverlay = () => narrowInspector.matches && !inspector.hidden;

function syncInspector() {
  for (const sibling of preview.children) {
    if (sibling !== inspector && !sibling.matches(".error")) sibling.inert = inspectorOverlay();
  }
  requestAnimationFrame(() => centerFrame(false));
}
function showInspector(open,focus = true) {
  hideHint();
  cancelRename();
  inspector.hidden = !open;
  $("#info").setAttribute("aria-expanded",String(open));
  syncInspector();
  if (!open && wholeScope) setScope(false);
  if (focus) $(open ? "#details-close" : "#info").focus({preventScroll:true});
}
narrowInspector.addEventListener("change",() => {
  if (!preview.open) return;
  syncInspector();
  if (inspectorOverlay() && !inspector.contains(document.activeElement)) $("#details-close").focus();
});
$("#details-close").onclick = () => showInspector(false);
$("#info").onclick = () => showInspector(inspector.hidden);
preview.addEventListener("cancel",event => {
  if (!inspector.hidden) {
    event.preventDefault();
    if (!$("#rename-form").hidden) cancelRename(true);
    else showInspector(false);
  }
});
function setScope(whole) {
  cancelRename();
  wholeScope = whole;
  clearFieldError($("#tag-form input"));
  $("#tag-form input").value = "";
  renderDetails();
}
$("#scope-work").onclick = () => setScope(true);
$("#scope-item").onclick = () => setScope(false);
$("#work-love").onclick = () => run(() => toggleLike(previewCard()));

function resetPreview() {
  memberRead?.abort();
  memberRead = null;
  wholeScope = false;
  memberPage = null;
  clearReel();
  showInspector(false,false);
  preview.removeAttribute("aria-busy");
  preview.querySelector(".error")?.remove();
}
function rememberMember() {
  const item = previewItem();
  if (!item || (!memberPage && !state.parent?.fromPreview)) return;
  const key = state.view + item.work_id;
  // A filtered or sorted grid has a different rank. Seek by ID on return.
  const offset = memberPage ? memberPage.offset+memberPage.index : null;
  visitPositions.delete(key);
  visitPositions.set(key,{id:item.member_id,offset});
  if (visitPositions.size > 32) visitPositions.delete(visitPositions.keys().next().value);
}

function workHeader() {
  const card = previewCard();
  const works = workView();
  $("#work-name").hidden = $("#work-position").hidden = $("#work-nav").hidden = !works;
  $("#preview-back").lastChild.textContent = state.parent ? "項目" : labels[state.view];
  if (works) {
    $("#work-name").textContent = card.filename.replace(/\.[a-z0-9]{1,8}$/i,"");
    $("#work-position").textContent = "作品 "+(workOffset()+state.index+1)+(state.total == null ? "" : " / "+state.total);
    $("#work-prev").disabled = !state.index && !cursorFor(-1);
    $("#work-next").disabled = state.index === state.items.length-1 && !cursorFor(1);
  }
  $("#show-members").hidden = !canExpand(card) || card.member_count <= 1;
  if (!$("#show-members").hidden) {
    $("#show-members").setAttribute("aria-label","查看全部 "+card.member_count+" 個項目");
    $("#show-members").innerHTML = icon("grid")+"全部 "+Number(card.member_count).toLocaleString()+" 項";
  }
}

function openPreview(index,direction = 0) {
  const card = state.items[index];
  if (!card) return;
  const opening = !preview.open;
  if (opening || workView() || memberPage) resetPreview();
  else cancelRename();
  state.index = index;
  workHeader();
  if (!canExpand(card)) return renderPreview(direction);
  // Show the already decoded cover immediately. No actions (including F)
  // may target that aggregate while we resolve the actual member.
  memberPage = {assets:[],index:0,offset:0};
  disposePlayer();
  $("#file-title").textContent = card.filename;
  $("#position").textContent = "正在載入項目…";
  $("#prev").disabled = $("#next").disabled = true;
  for (const id of ["prev","next","info","love","zoom"]) $("#"+id).hidden = true;
  const cover = $("#assets").children[index]?.querySelector(".thumb img");
  if (cover?.naturalWidth && !removed()) $("#player").append(cover.cloneNode());
  if (opening) {
    preview.showModal();
    expandPreview(index);
  }
  return readMembers(0,direction);
}

async function readMembers(step,direction) {
  const card = previewCard(), old = memberPage;
  const controller = new AbortController();
  memberRead?.abort();
  memberRead = controller;
  preview.setAttribute("aria-busy","true");
  const {signal} = controller;
  const limit = limitedDevice() ? 24 : 48;
  const params = {view:"members",work_id:card.work_id,sort:"position",limit,state:removed() ? "removed" : "active"};
  const get = extra => api("/api/works/query","POST",{...params,...extra},signal);
  const prior = visitPositions.get(state.view+card.work_id);
  const cursor = step < 0 ? "prev_cursor" : "next_cursor";
  const active = () => !signal.aborted && preview.open && previewCard() === card && old === memberPage;
  try {
    let data;
    try {
      const seek = prior && (prior.offset === null || prior.offset >= limit);
      data = await get(step ? {cursor:old[cursor]} : seek ? {anchor_id:prior.id} : {});
    } catch (error) {
      if (!active() || error.code !== "stale_cursor") throw error;
      if (step) {
        const page = await get({anchor_id:previewItem().member_id,limit:1});
        if (!page[cursor]) throw error;
        data = await get({cursor:page[cursor]});
      } else data = await get({});
    }
    if (!active()) return;
    // Resolve a concurrent edit by stable work ID, without replacing the gallery
    // behind the dialog. Only accept a card from the same revision as its members.
    if (data.assets.length && data.assets[0].revision !== card.revision) {
      const result = await api("/api/works/query","POST",{
        view:"works",state:params.state,anchor_id:card.work_id,limit:1,
      },signal);
      if (!active()) return;
      const fresh = result.assets[0];
      if (fresh?.work_id !== card.work_id || !canExpand(fresh) || fresh.revision !== data.assets[0].revision)
        throw new Error(errors.revision_conflict);
      Object.assign(card,fresh);
      dirty = true;
      workHeader();
    }
    const wanted = prior?.id || card.cover_member_id;
    const saved = step ? -1 : data.assets.findIndex(item => item.member_id === wanted);
    // A visual cover may follow several pages of non-visual items.
    if (!step && !prior && wanted && saved < 0 && data.next_cursor) {
      data = await get({anchor_id:wanted});
      if (!active()) return;
      if (data.assets[0]?.member_id !== wanted) throw new Error(errors.revision_conflict);
    }
    if (!data.assets.length || data.assets.some(item =>
      item.work_id !== card.work_id || !item.member_id || item.mode !== "parts" || item.revision !== card.revision
    )) throw new Error(errors.revision_conflict);
    const index = step < 0 ? data.assets.length-1 : Math.max(0,saved);
    memberPage = {...data,index};
    renderPreview(direction);
  } catch (error) {
    if (!active()) return;
    dirty = true;
    if (!step) {
      $("#position").textContent = "無法載入項目";
      $("#player").innerHTML = '<button class="btn" id="retry-members">再試一次</button>';
      $("#retry-members").onclick = () => run(() => openPreview(state.index));
    }
    throw error;
  } finally {
    if (memberRead === controller) {
      memberRead = null;
      preview.removeAttribute("aria-busy");
    }
  }
}
function selectMember(index,direction) {
  if (!memberPage?.assets[index] || preview.inert || memberRead) return;
  memberPage.index = index;
  renderPreview(direction);
}
function moveItem(delta,slide) {
  if (preview.inert || inspectorOverlay() || memberRead || !preview.open) return;
  if (!memberPage) {
    if (!workView()) return moveThroughLibrary(delta,slide);
    return;
  }
  const i = memberPage.index+delta;
  const direction = slide ? delta : 0;
  if (memberPage.assets[i]) return selectMember(i,direction);
  if (memberPage[delta < 0 ? "prev_cursor" : "next_cursor"]) return readMembers(delta,direction);
}
function paintPosition() {
  const i = previewIndex(), item = previewItem();
  const position = (memberPage?.offset ?? (item.work_id ? workOffset() : state.page*pageSize))+i+1;
  const total = memberPage ? memberPage.total : state.total;
  const single = workView() && (!memberPage || total === 1);
  const prev = memberPage ? memberPage.prev_cursor : item.work_id ? cursorFor(-1) : state.page;
  const next = memberPage ? memberPage.next_cursor : item.work_id ? cursorFor(1) : position < total;
  $("#position").textContent = single ? (item.media_type === "comic" ? "漫畫章節" : "單項作品")
    : (item.work_id ? "項目 " : "")+position+(total == null ? "" : " / "+total);
  $("#prev").disabled = single || (i === 0 && !prev);
  $("#next").disabled = single || (i === previewRows().length-1 && !next);
  $("#prev").hidden = $("#prev").disabled;
  $("#next").hidden = $("#next").disabled;
}
$("#work-prev").onclick = event => run(() => moveThroughLibrary(-1,event.isTrusted));
$("#work-next").onclick = event => run(() => moveThroughLibrary(1,event.isTrusted));
$("#prev").onclick = event => run(() => moveItem(-1,event.isTrusted));
$("#next").onclick = event => run(() => moveItem(1,event.isTrusted));
