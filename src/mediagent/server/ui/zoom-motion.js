// Animate the mounted surfaces only. No duplicate image, media request or page snapshot.
let previewMotion;
function stopPreviewMotion() {
  if (!previewMotion) return;
  previewMotion.animation.cancel();
  previewMotion.tile?.classList.remove("returning");
  previewMotion = null;
}
function playPreviewMotion(node,from,to,duration,tile) {
  const easing = getComputedStyle(node).getPropertyValue("--ease-out").trim();
  const animation = node.animate([from,to],{duration,easing});
  previewMotion = {animation,tile};
  animation.onfinish = animation.oncancel = () => {
    if (previewMotion?.animation === animation) stopPreviewMotion();
  };
}

// Map the cover crop in the grid to the contained picture in the viewer.
// A single scale preserves the picture's proportions even for a portrait on a wide screen.
function previewBounds(index) {
  if (!motionOK() || removed() || curtain.open || !preview.open) return;
  const thumb = $("#assets").children[index]?.querySelector(".thumb");
  if (!thumb) return;
  const source = thumb.getBoundingClientRect();
  if (!source.width || !source.height || source.bottom <= 0 || source.top >= innerHeight) return;
  const pane = $("#player").getBoundingClientRect();
  if (!pane.width || !pane.height) return;
  const image = thumb.querySelector("img");
  const w = image?.naturalWidth || pane.width, h = image?.naturalHeight || pane.height;
  const fit = Math.min(pane.width / w,pane.height / h);
  const scale = Math.min(1,Math.max(source.width / w,source.height / h) / fit);
  return {thumb,source,pane,scale};
}

function expandPreview(index) {
  const bounds = previewBounds(index);
  if (!bounds) return;
  const {source,pane,scale} = bounds;
  const box = preview.getBoundingClientRect();
  const left = pane.left - box.left + (pane.width - source.width / scale) / 2;
  const top = pane.top - box.top + (pane.height - source.height / scale) / 2;
  const right = box.width - left - source.width / scale;
  const bottom = box.height - top - source.height / scale;
  const x = source.left - box.left - left * scale;
  const y = source.top - box.top - top * scale;
  playPreviewMotion(preview,{
    transform:`translate(${x}px,${y}px) scale(${scale})`,
    clipPath:`inset(${top}px ${right}px ${bottom}px ${left}px round ${10 / scale}px)`,
    opacity:.5,
  },{transform:"none",clipPath:"inset(0px round 0px)",opacity:1},250);
}

function slidePreview(media,direction) {
  if (!direction || !motionOK() || curtain.open || !media?.matches("img,video")) return;
  playPreviewMotion(media,{transform:`translateX(${direction * 16}px)`,opacity:.6},
    {transform:"none",opacity:1},160);
}

// Only the explicit close button returns to the grid. Escape, deletion, logout
// and history changes keep the normal synchronous dismissal path.
preview.querySelector("[data-close]").addEventListener("click",() => {
  stopPreviewMotion();
  const bounds = previewBounds(state.index);
  disposePlayer();
  if (!bounds || !bounds.thumb.querySelector("img")?.naturalWidth) return;
  const {thumb,source,pane,scale} = bounds;
  const x = pane.left - source.left + (pane.width - source.width) / 2;
  const y = pane.top - source.top + (pane.height - source.height) / 2;
  const tile = thumb.closest(".tile");
  tile.classList.add("returning");
  playPreviewMotion(thumb,{transform:`translate(${x}px,${y}px) scale(${1 / scale})`},
    {transform:"none"},200,tile);
});
document.addEventListener("pointerdown",event => {
  if (previewMotion && !event.target.closest("#asset-lightbox [data-close]")) stopPreviewMotion();
},true);
document.addEventListener("keydown",stopPreviewMotion,true);
document.addEventListener("visibilitychange",stopPreviewMotion);
window.addEventListener("resize",stopPreviewMotion);
lessMotion.addEventListener("change",stopPreviewMotion);
preview.addEventListener("beforetoggle",event => {
  if (event.newState === "closed" && !previewMotion?.tile) stopPreviewMotion();
});
