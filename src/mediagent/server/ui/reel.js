// Nested member thumbnails are independent of the underlying library grid.
function previewThumb(index) {
  if (!memberPage) return $("#assets").children[index]?.querySelector(".thumb img");
  if (reelItems === memberPage.assets) {
    const image = reel.children[index]?.querySelector("img");
    if (image?.naturalWidth) return image;
  }
  if (memberPage.assets[index]?.member_id === previewCard().cover_member_id)
    return $("#assets").children[state.index]?.querySelector(".thumb img");
}
const reel = $("#reel");
let reelItems, reelEvents;
function clearReel() {
  reelEvents?.abort();
  reelItems = reelEvents = null;
  reel.replaceChildren();
  reel.hidden = true;
}

function makeFrame(item,index) {
  const frame = document.createElement("button");
  frame.type = "button";
  frame.tabIndex = -1;
  frame.setAttribute("aria-label","預覽 " + item.filename);
  frame.dataset.index = index;
  frame.dataset.tip = item.filename;
  frame.innerHTML = icon(item.media_type);
  if (memberPage && item.thumbnail_url) {
    const img = new Image();
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.onerror = () => { frame.innerHTML = icon(item.media_type); };
    img.src = item.thumbnail_url;
    frame.replaceChildren(img);
    return frame;
  }
  const thumb = previewThumb(index);
  if (!thumb) return frame;
  function paint() {
    if (!thumb.naturalWidth) return;
    // Share the decoded image. One canvas per frame stalls the first preview on some GPUs.
    frame.replaceChildren(thumb.cloneNode());
  }
  if (thumb.complete) paint();
  else thumb.addEventListener("load",paint,{once:true,signal:reelEvents.signal});
  return frame;
}

function updateReel(index,opening) {
  if (removed() || (workView() && !memberPage) || previewRows().length < 2) return clearReel();
  const focus = reel.contains(document.activeElement);
  const rebuild = reelItems !== previewRows();
  if (rebuild) {
    clearReel();
    reelEvents = new AbortController();
    reelItems = previewRows();
    reel.replaceChildren(...reelItems.map(makeFrame));
    reel.hidden = false;
  }
  const last = reel.querySelector("[aria-current]");
  if (last) {
    last.removeAttribute("aria-current");
    last.tabIndex = -1;
  }
  const active = reel.children[index];
  active.setAttribute("aria-current","true");
  active.tabIndex = 0;
  if (focus) active.focus({preventScroll:true});
  centerFrame(!rebuild && !opening && motionOK());
}
function centerFrame(smooth) {
  const active = reel.querySelector("[aria-current]");
  if (!active || !reel.clientWidth) return;
  const left = active.offsetLeft - (reel.clientWidth - active.offsetWidth) / 2;
  reel.scrollTo({left,behavior:smooth ? "smooth" : "instant"});
}
reel.onclick = event => {
  const button = event.target.closest("button");
  if (!button || preview.inert || curtain.open || previewRows() !== reelItems) return;
  const index = Number(button.dataset.index);
  const direction = Math.sign(index-previewIndex());
  if (!direction) return;
  if (memberPage) selectMember(index,direction);
  else run(() => openPreview(index,direction));
};
window.addEventListener("resize",() => { if (preview.open) centerFrame(false); });
