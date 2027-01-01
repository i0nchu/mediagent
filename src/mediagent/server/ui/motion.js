// Each effect follows a real state change. No media copies, snapshots or idle frame loop.
const lessMotion = matchMedia("(prefers-reduced-motion: reduce)");
const finePointer = matchMedia("(hover:hover) and (pointer:fine)");
const galleryMotion = new Map();
const easeOut = getComputedStyle(document.documentElement).getPropertyValue("--ease-out").trim();
function motionOK() {
  return !lessMotion.matches && !document.hidden && !curtain.open && !$("#login").open &&
    !document.body.classList.contains("keyboard") && typeof Element.prototype.animate === "function";
}

function animateOnce(node,frames,duration,easing = easeOut,delay = 0) {
  galleryMotion.get(node)?.cancel();
  const effect = node.animate(frames,{duration,easing,delay,fill:"backwards"});
  galleryMotion.set(node,effect);
  effect.onfinish = effect.oncancel = () => {
    if (galleryMotion.get(node) === effect) galleryMotion.delete(node);
  };
  return effect;
}
function stopGalleryMotion() {
  for (const effect of galleryMotion.values()) effect.cancel();
  galleryMotion.clear();
  resetHover();
}
document.addEventListener("visibilitychange",stopGalleryMotion);
document.addEventListener("keydown",stopGalleryMotion,true);
window.addEventListener("resize",stopGalleryMotion);
lessMotion.addEventListener("change",stopGalleryMotion);

// Move one highlight between the selected buttons. Read the in-flight position on reversal.
function setActive(group,next,attribute = "aria-pressed") {
  if (!next) return;
  let mark = group.querySelector(".active-mark");
  if (mark?.parentElement === next) return;
  // Read both positions up front, before moving the marker or invalidating layout.
  const visible = group.id === "views" ? !narrow.matches : group.id !== "layout";
  const from = mark && visible && motionOK() && mark.getBoundingClientRect();
  const to = from?.width && next.getBoundingClientRect();
  for (const control of group.children) {
    if (attribute === "aria-pressed") control.setAttribute(attribute,String(control === next));
    else if (control === next) control.setAttribute(attribute,"page");
    else control.removeAttribute(attribute);
  }
  if (!mark) {
    mark = document.createElement("i");
    mark.className = "active-mark";
    mark.setAttribute("aria-hidden","true");
  }
  galleryMotion.get(mark)?.cancel();
  next.append(mark);
  if (!to?.width) return;
  animateOnce(mark,[
    {transform:`translate(${from.left - to.left}px,${from.top - to.top}px) scaleX(${from.width / to.width})`},
    {transform:"none"},
  ],200);
}

function showCount(node,value) {
  const next = value.toLocaleString();
  if (node.textContent === next) return;
  const old = node.textContent;
  node.textContent = next;
  if (!old || !motionOK() || node.closest("[hidden]")) return;
  const direction = value > Number(old.replace(/\D/g,"")) ? 1 : -1;
  animateOnce(node,[{transform:`translateY(${direction * 5}px)`,opacity:.4},{transform:"none",opacity:1}],160);
}
function pulseFavorite(button) {
  if (!motionOK()) return;
  const heart = button.querySelector("svg");
  const effect = animateOnce(heart,[
    {transform:"scale(.82)"},
    {transform:"scale(1.38) rotate(-10deg)",offset:.38},
    {transform:"scale(.96) rotate(4deg)",offset:.76},
    {transform:"none"},
  ],280,"ease");
  button.classList.add("celebrate");
  // A fast rollback can remove the pseudo-element before its CSS animation starts.
  const clear = () => {
    const current = galleryMotion.get(heart);
    if (!current || current === effect) button.classList.remove("celebrate");
  };
  effect.finished.then(clear,clear);
}

// Measure before and after the layout mutation in separate passes. Animate only visible tiles.
function galleryPositions(target) {
  if (!motionOK() || !libraryView() || preview.open) return;
  resetHover();
  const rects = new Map();
  const board = $("#assets");
  const list = board.classList.contains("list");
  if (!list && target !== "list") {
    for (const tile of board.children) {
      const box = tile.getBoundingClientRect();
      if (box.bottom > 0 && box.top < innerHeight) rects.set(tile,box);
    }
  }
  for (const tile of board.children) galleryMotion.get(tile)?.cancel();
  return {rects,list};
}
let galleryOpened = false;
function settleGallery(before) {
  if (!before) return;
  const board = $("#assets");
  const initial = !galleryOpened;
  galleryOpened = true;
  // List rows have a different crop and text. Never stretch a photo into a line.
  const list = board.classList.contains("list");
  if (list || before.list) {
    animateOnce(board,[{opacity:.55,transform:"translateY(6px)"},{opacity:1,transform:"none"}],160);
    return;
  }
  galleryMotion.get(board)?.cancel();
  const visible = [];
  for (const tile of board.children) {
    const to = tile.getBoundingClientRect();
    if (to.top >= innerHeight || visible.length === 32) break;
    if (to.width && to.bottom > 0) visible.push({tile,to,from:before.rects.get(tile)});
  }
  for (const [index,{tile,to,from}] of visible.entries()) {
    if (!from) {
      const delay = initial ? Math.min(64,Math.sqrt(index)*18) : 0;
      animateOnce(tile,[{opacity:.25,transform:"translateY(12px) scale(.98)"},{opacity:1,transform:"none"}],initial ? 230 : 160,easeOut,delay);
      continue;
    }
    const dx = from.left - to.left, dy = from.top - to.top;
    if (Math.abs(dx) + Math.abs(dy) + Math.abs(from.width-to.width) < 1) continue;
    const scale = from.width / to.width;
    animateOnce(tile,[
      {transform:`translate(${dx}px,${dy}px) scale(${scale})`},
      {transform:"none"},
    ],250);
  }
}

// Pick the next tile along the requested axis. The feature can span both rows and columns.
function focusNeighbor(button,key) {
  const box = button.getBoundingClientRect();
  const vertical = key === "ArrowUp" || key === "ArrowDown";
  const direction = key === "ArrowUp" || key === "ArrowLeft" ? -1 : 1;
  const [start,end,near,far] = vertical ? ["top","bottom","left","right"] : ["left","right","top","bottom"];
  const center = (box[near] + box[far]) / 2;
  let best, distance = Infinity;
  for (const tile of $("#assets").children) {
    const rect = tile.getBoundingClientRect();
    const gap = direction > 0 ? rect[start] - box[end] : box[start] - rect[end];
    if (gap < -1 || rect[near] >= box[far] || rect[far] <= box[near]) continue;
    const cost = gap + Math.max(0,rect[near] - center,center - rect[far]);
    if (cost < distance) { best = tile.firstElementChild; distance = cost; }
  }
  if (!best && !vertical) best = $("#assets").children[Number(button.dataset.item) + direction]?.firstElementChild;
  best?.focus();
}

// One image follows the pointer. The clickable surface never moves or changes size.
let hoverFrame = 0, hovered, px, py;
function resetHover() {
  if (hoverFrame) cancelAnimationFrame(hoverFrame);
  hoverFrame = 0;
  if (hovered) hovered.style.transform = "";
  hovered = null;
}
function followPointer() {
  hoverFrame = 0;
  const rect = hovered.parentElement?.getBoundingClientRect();
  if (!rect?.width || !motionOK()) return resetHover();
  const x = (px - rect.left) / rect.width - .5;
  const y = (py - rect.top) / rect.height - .5;
  hovered.style.transform = `perspective(900px) rotateX(${-y*4}deg) rotateY(${x*4}deg) translate(${-x*3}%,${-y*3}%) scale(1.065)`;
}
$("#assets").addEventListener("pointermove",event => {
  if (event.pointerType !== "mouse" || !finePointer.matches || state.selecting ||
      state.layout === "list" || !motionOK()) return;
  const img = event.target.closest(".tile")?.querySelector(".thumb img");
  if (img !== hovered) resetHover();
  if (!img) return;
  hovered = img;
  px = event.clientX;
  py = event.clientY;
  if (!hoverFrame) hoverFrame = requestAnimationFrame(followPointer);
});
$("#assets").addEventListener("pointerleave",resetHover);
$("#assets").addEventListener("pointerout",e => {
  if (hovered && !hovered.closest(".tile")?.contains(e.relatedTarget)) resetHover();
});
document.addEventListener("pointerdown",resetHover,true);
