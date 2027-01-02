// Feedback shared by dialogs, inline editors and the workspace.
const downloadURLs = value => [...new Set(value.split(/\r?\n/).map(line => line.trim()).filter(Boolean))];
const urlInput = $("#add textarea");
function showURLCount() {
  const count = downloadURLs(urlInput.value).length;
  $("#url-count").textContent = `${count} / 100`;
  $("#url-count").classList.toggle("blocked",count > 100);
}
urlInput.addEventListener("input",showURLCount);
urlInput.form.addEventListener("reset",() => queueMicrotask(showURLCount));

function clearFieldError(input) {
  const id = input.getAttribute("aria-errormessage");
  if (id) document.getElementById(id)?.remove();
  input.removeAttribute("aria-invalid");
  input.removeAttribute("aria-errormessage");
}
function fieldError(input,message) {
  clearFieldError(input);
  const note = document.createElement("small");
  note.id = input.form.id + "-issue";
  note.className = "field-error";
  note.setAttribute("role","alert");
  note.innerHTML = icon("warning");
  note.append(document.createTextNode(message));
  const field = input.closest(".secret-field,label");
  if (field) field.after(note);
  else input.parentElement.append(note);
  input.setAttribute("aria-invalid","true");
  input.setAttribute("aria-errormessage",note.id);
  input.focus();
  note.scrollIntoView({block:"nearest"});
}
const missing = {
  "add-form":"請輸入媒體或貼文網址。",
  "login-form":"請輸入伺服器存取權杖。",
  "subscribe-form":"請輸入訂閱目標。",
  "tag-form":"請先輸入標籤。",
  batch:"請先輸入標籤。",
};
for (const [id,message] of Object.entries(missing)) {
  const form = $("#" + id);
  const input = form.querySelector("textarea,input:not([hidden])");
  // Keep required semantics. Report constraint failures at the field, including whitespace.
  input.addEventListener("invalid",event => {
    event.preventDefault();
    fieldError(input,message);
  });
  form.addEventListener("submit",event => {
    if (input.disabled || !input.required) return;
    const tooMany = input === urlInput && downloadURLs(input.value).length > 100;
    if (!tooMany && input.value.trim()) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    fieldError(input,tooMany ? "一次最多加入 100 筆網址，請分批加入。" : message);
  },true);
  input.addEventListener("input",() => clearFieldError(input));
  form.addEventListener("reset",() => clearFieldError(input));
  form.closest("dialog")?.addEventListener("close",() => clearFieldError(input));
}

function maskToken(visible = false) {
  $("#token").type = visible ? "text" : "password";
  $("#reveal").setAttribute("aria-label",visible ? "隱藏權杖" : "顯示權杖");
  $("#reveal").innerHTML = icon(visible ? "hide" : "eye");
}
$("#reveal").onclick = () => maskToken($("#token").type === "password");
$("#login").addEventListener("close",() => maskToken());
document.addEventListener("visibilitychange",() => {
  if (document.hidden) maskToken();
});

// A single top-layer hint follows toolbar controls and stays inside the viewport.
const hint = $("#hint");
let hintTarget, hintTimer, lastHint = -Infinity;
function hideHint() {
  if (!hintTarget) return;
  clearTimeout(hintTimer);
  hintTarget = null;
  if (hint.matches(":popover-open")) {
    hint.hidePopover();
    lastHint = performance.now();
  }
  hint.replaceChildren();
}
function requestHint(target,keyboard) {
  if (!target || target === hintTarget || target.disabled || target.hasAttribute("aria-busy") || curtain.open) return;
  if (target.matches("nav a") && (!document.body.classList.contains("collapsed") || narrow.matches)) return;
  if (target.matches(".name") && target.scrollWidth <= target.clientWidth) return;
  hideHint();
  hintTarget = target;
  const quick = keyboard || performance.now() - lastHint < 400;
  hintTimer = setTimeout(() => {
    if (!target.isConnected || !target.getClientRects().length || document.hidden || curtain.open) return;
    const label = target.dataset.tip || target.getAttribute("aria-label");
    const shortcut = label.match(/ \(([^()]{1,3})\)$/);
    hint.textContent = shortcut ? label.slice(0,-shortcut[0].length) : label;
    if (shortcut) {
      const key = document.createElement("kbd");
      key.textContent = shortcut[1];
      hint.append(key);
    }
    hint.classList.toggle("instant",quick);
    hint.showPopover();
    const rect = target.getBoundingClientRect();
    const x = rect.left + (rect.width - hint.offsetWidth) / 2;
    const above = rect.top - hint.offsetHeight - 8;
    hint.style.left = Math.max(8,Math.min(x,document.documentElement.clientWidth - hint.offsetWidth - 8)) + "px";
    hint.style.top = Math.max(8,Math.min(above >= 8 ? above : rect.bottom + 8,innerHeight - hint.offsetHeight - 8)) + "px";
  },quick ? 0 : 450);
}
const hinted = "[data-tip],button.icon[aria-label],.playback-controls button[aria-label]";
document.addEventListener("pointerover",e => {
  if (e.pointerType === "mouse" && matchMedia("(hover:hover) and (pointer:fine)").matches)
    requestHint(e.target.closest(hinted),false);
});
document.addEventListener("pointerout",e => {
  if (hintTarget && !hintTarget.contains(e.relatedTarget)) hideHint();
});
document.addEventListener("focusin",e => {
  if (document.body.classList.contains("keyboard")) requestHint(e.target.closest(hinted),true);
});
for (const event of ["pointerdown","focusout","keydown","scroll","visibilitychange","close"]) {
  document.addEventListener(event,hideHint,true);
}
window.addEventListener("resize",hideHint);
window.addEventListener("blur",hideHint);

// Pause the undo deadline while the action is obscured or being read.
const notification = $("#toast");
let expiry, remaining = 0, since;
function dismissToast() {
  clearTimeout(expiry);
  since = null;
  notification.hidden = true;
  // Keep the message intact during fade-out. Never retain an undo callback.
  const undo = notification.querySelector("button");
  if (undo) undo.onclick = null;
}
function scheduleToast() {
  if (notification.hidden) return;
  clearTimeout(expiry);
  if (since != null) remaining -= performance.now() - since;
  since = null;
  if (document.hidden || dialog() || notification.matches(":focus-within") ||
      (matchMedia("(hover:hover) and (pointer:fine)").matches && notification.matches(":hover"))) return;
  since = performance.now();
  expiry = setTimeout(dismissToast,remaining);
}
function toast(message,undo,label = "復原") {
  clearTimeout(expiry);
  since = null;
  remaining = undo ? 8500 : 3500;
  notification.innerHTML = icon("success");
  notification.append(document.createTextNode(message));
  if (undo) {
    const button = document.createElement("button");
    button.textContent = label;
    button.onclick = () => { dismissToast(); run(undo); };
    notification.append(button);
  }
  notification.hidden = false;
  scheduleToast();
}
for (const event of ["pointerenter","pointerleave","focusin","focusout"]) {
  notification.addEventListener(event,() => queueMicrotask(scheduleToast));
}
document.addEventListener("visibilitychange",scheduleToast);
const watchDialogs = new MutationObserver(scheduleToast);
for (const modal of $$("dialog")) watchDialogs.observe(modal,{attributeFilter:["open"]});
