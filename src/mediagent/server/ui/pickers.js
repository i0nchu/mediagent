// Keep form submission, reset and dynamic option ownership on the original selects.
const pickers = [];
function syncPickers() { for (const picker of pickers) picker.sync(); }
function closePickers() { for (const picker of pickers) picker.close(); }
function initPickers() {
  for (const select of $$("select")) pickers.push(createPicker(select));
  const place = () => { for (const picker of pickers) picker.place(); };
  window.addEventListener("resize",place);
  // Rapid taps can open a list before its containing sheet has settled.
  document.addEventListener("transitionend",event => {
    if (event.propertyName === "transform" && event.target.matches("#filters,#subscribe")) place();
  });
  window.visualViewport?.addEventListener("resize",place);
  window.visualViewport?.addEventListener("scroll",place);
  document.addEventListener("scroll",event => {
    if (!event.target.classList?.contains("picker-list")) place();
  },true);
}

function createPicker(select) {
  const label = select.closest("label");
  const button = document.createElement("button");
  const list = document.createElement("div");
  select.hidden = true;
  label.after(select,list);
  const name = select.getAttribute("aria-label") || label.textContent.trim();
  button.id = select.id + "-picker";
  button.type = "button";
  button.className = "picker";
  button.setAttribute("role","combobox");
  button.setAttribute("aria-label",name);
  button.setAttribute("aria-expanded","false");
  if (select.required) button.setAttribute("aria-required","true");
  button.innerHTML = "<span></span>" + icon("chevron");
  list.id = select.id + "-options";
  list.className = "picker-list";
  list.setAttribute("role","listbox");
  list.setAttribute("aria-label",name);
  // A nested top-layer popover escapes scroll clipping without closing its parent.
  list.popover = "auto";
  button.popoverTargetElement = list;
  button.setAttribute("aria-controls",list.id);
  label.htmlFor = button.id;
  label.append(button);

  const open = () => list.matches(":popover-open");
  let options, active, prefix = "", lastKey = 0;
  function mark(index) {
    if (index < 0) return;
    list.children[active]?.classList.remove("highlight");
    active = index;
    const item = list.children[index];
    item.classList.add("highlight");
    button.setAttribute("aria-activedescendant",item.id);
    item.scrollIntoView({block:"nearest"});
  }
  function place() {
    if (!open()) return;
    const box = button.getBoundingClientRect();
    const view = window.visualViewport;
    const top = (view?.offsetTop || 0) + 8;
    const bottom = top + (view?.height || innerHeight) - 16;
    const above = box.top - top - 6, below = bottom - box.bottom - 6;
    list.style.width = box.width + "px";
    list.style.left = box.left + "px";
    const up = below < Math.min(list.scrollHeight + 2,300) && above > below;
    list.classList.toggle("above",up);
    list.style.maxHeight = Math.min(300,Math.max(0,up ? above : below)) + "px";
    list.style.top = (up ? box.top - list.offsetHeight - 6 : box.bottom + 6) + "px";
  }
  function render(index) {
    list.innerHTML = options.map((item,i) =>
      `<div role="option" id="${list.id}-${i}" aria-selected="${item.selected}" data-index="${i}"><span>${esc(item.label)}</span>${icon("check")}</div>`
    ).join("");
    place();
    mark(index);
  }
  function sync() {
    const previous = options?.[active]?.value;
    options = Array.from(select.options).filter(item => !item.disabled && !item.hidden);
    button.disabled = select.disabled || !options.length;
    button.firstElementChild.textContent = select.selectedOptions[0]?.label || "";
    if (button.disabled) {
      close();
      list.replaceChildren();
    } else if (open()) {
      render(Math.max(0,options.findIndex(item => item.value === previous)));
    }
  }
  function show() {
    list.showPopover();
    button.setAttribute("aria-expanded","true");
    render(Math.max(0,options.findIndex(item => item.selected)));
  }
  function close() {
    if (open()) list.hidePopover();
  }
  function choose(index) {
    const item = options[index];
    close();
    button.focus({preventScroll:true});
    if (!item || item.selected) return;
    select.selectedIndex = item.index;
    select.dispatchEvent(new Event("change",{bubbles:true}));
  }
  list.addEventListener("beforetoggle",event => {
    if (event.newState === "closed") {
      prefix = "";
      button.setAttribute("aria-expanded","false");
      button.removeAttribute("aria-activedescendant");
    }
  });
  button.onclick = event => {
    event.preventDefault();
    if (open()) close();
    else show();
  };
  list.onmousedown = event => {
    if (event.target.closest("[role=option]")) event.preventDefault();
  };
  list.onclick = event => {
    const item = event.target.closest("[role=option]");
    if (item) choose(Number(item.dataset.index));
  };
  button.onkeydown = event => {
    const key = event.key;
    if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
    if (key === "Tab") return close();
    if (key === "Escape" && !open()) return;
    const type = key.length === 1 && key !== " " && key.toLowerCase() !== "p";
    if (!type && !["ArrowDown","ArrowUp","Home","End","Enter"," ","Escape"].includes(key)) return;
    event.preventDefault();
    if (key === "Escape") return close();
    if (key === " " || key === "Enter") {
      if (!event.repeat) open() ? choose(active) : show();
      return;
    }
    if (!open()) show();
    const last = options.length - 1;
    if (type) {
      const char = key.toLowerCase();
      prefix = event.timeStamp - lastKey > 700 || prefix === char ? char : prefix + char;
      lastKey = event.timeStamp;
      const start = prefix.length === 1 ? active + 1 : active;
      for (let i = 0; i < options.length; i++) {
        const index = (start + i) % options.length;
        if (options[index].label.toLowerCase().startsWith(prefix)) return mark(index);
      }
    } else {
      mark({ArrowDown:Math.min(last,active + 1),ArrowUp:Math.max(0,active - 1),Home:0,End:last}[key]);
    }
  };
  select.addEventListener("change",sync);
  select.form?.addEventListener("reset",() => queueMicrotask(sync));
  new MutationObserver(sync).observe(select,{childList:true});
  sync();
  return {sync,close,place};
}
