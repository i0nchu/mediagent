// Inline filename editor. The suffix belongs to the managed file and is never editable.
const filenameButton = $("#details-name");
const nameField = $("#rename-stem");
const renameForm = $("#rename-form");
let renameTarget, composingName = false;

function paintFilename() {
  const item = actionItem();
  const editable = !wholeScope && !removed() && !item.review && item.media_url && item.entry_id &&
    item.work_id && item.references > 0 && (item.member_id || item.cover_member_id);
  filenameButton.textContent = item.filename;
  filenameButton.setAttribute("aria-disabled",String(!editable));
  filenameButton.setAttribute("aria-label",(editable ? "重新命名 " : "檔案名稱 ")+item.filename);
  filenameButton.tabIndex = editable ? 0 : -1;
  if (editable) filenameButton.dataset.tip = "點擊檔名重新命名";
  else delete filenameButton.dataset.tip;
}

function cancelRename(focus = false) {
  renameTarget = null;
  composingName = false;
  renameForm.hidden = true;
  nameField.readOnly = false;
  nameField.value = "";
  $("#rename-suffix").textContent = "";
  $("#rename-impact").textContent = "";
  clearFieldError(nameField);
  filenameButton.hidden = false;
  if (focus) filenameButton.focus({preventScroll:true});
}

filenameButton.onclick = () => {
  const item = previewItem();
  if (filenameButton.getAttribute("aria-disabled") === "true" || changing || editing.has(item.work_id)) return;
  hideHint();
  const dot = item.filename.lastIndexOf(".");
  const suffix = dot > 0 ? item.filename.slice(dot) : "";
  renameTarget = {item,suffix};
  const impact = $("#rename-impact");
  impact.hidden = !(item.references > 1);
  impact.textContent = impact.hidden ? "" : "這個檔案由 "+item.references+" 個項目共用。按 Enter 會一併改名。";
  $("#rename-suffix").textContent = suffix;
  nameField.value = item.filename.slice(0,item.filename.length-suffix.length);
  filenameButton.hidden = true;
  renameForm.hidden = false;
  nameField.focus();
  nameField.select();
};
nameField.oninput = () => clearFieldError(nameField);
nameField.oncompositionstart = () => { composingName = true; };
nameField.oncompositionend = () => { composingName = false; };
nameField.onkeydown = event => {
  if (composingName || event.isComposing || event.keyCode === 229) return;
  if (event.key === "Escape" && !nameField.readOnly) {
    event.preventDefault();
    cancelRename(true);
  }
  if (event.key === "Enter") {
    event.preventDefault();
    if (!event.repeat) renameForm.requestSubmit();
  }
};
nameField.onblur = () => { if (!nameField.readOnly) cancelRename(); };
renameForm.onsubmit = event => {
  event.preventDefault();
  if (!renameTarget || nameField.readOnly || composingName) return;
  run(() => submitFilename(renameTarget));
};

function applyFilename(item,result,stem) {
  // Several loaded cards can share this Entry. Update their labels without
  // reloading the current player or changing the library's order mid-preview.
  const rows = [...state.items,...(memberPage?.assets || [])];
  for (const row of rows) {
    row.revision = result.revisions?.[row.work_id] ?? (row.work_id === item.work_id ? result.revision : row.revision);
    if (row.entry_id === item.entry_id) {
      const extension = row.filename.lastIndexOf(".");
      const suffix = extension > 0 ? row.filename.slice(extension) : "";
      row.filename = row === item ? result.filename : stem+suffix;
    }
  }
  state.items.forEach((row,index) => {
    if (row.entry_id === item.entry_id) paintTile($("#assets").children[index],row,index);
  });
  if (state.parent?.id === item.work_id && item.member_id === item.cover_member_id)
    $("#work-label").textContent = state.parent.name = result.filename;
  dirty = true;
  const shown = previewItem();
  if (!preview.open || !shown) return;
  workHeader();
  $("#file-title").textContent = shown.filename;
  if (shown.preview_kind === "image" && $("#player img")) $("#player img").alt = shown.filename;
  paintFilename();
  for (const frame of reel.children) {
    const name = previewRows()[Number(frame.dataset.index)].filename;
    frame.dataset.tip = name;
    frame.setAttribute("aria-label","預覽 "+name);
  }
}

async function submitFilename(target) {
  const {item,suffix} = target;
  const stem = nameField.value.trim();
  if (!stem || /^\.+$/.test(stem) || /[\\/]/.test(stem)) return fieldError(nameField,errors.invalid_filename);
  const name = stem+suffix;
  if (name === item.filename) return cancelRename(true);
  const id = item.work_id, member = item.member_id || item.cover_member_id;
  if (editing.has(id) || changing) return;
  const endpoint = "/api/works/"+encodeURIComponent(id)+"/members/"+encodeURIComponent(member)+"/rename";
  const params = {name,entry_id:item.entry_id,expected_revision:item.revision};
  const current = () => preview.open && target === renameTarget && previewItem() === item && !curtain.open;
  nameField.readOnly = true;
  editing.add(id);
  try {
    // The shared-file impact is visible before submission. The server repeats
    // the reference check under its writer lock. A changed scope requires a new edit.
    const result = await api(endpoint,"POST",{...params,dry_run:false,expected_references:item.references});
    applyFilename(item,result,stem);
    if (current()) cancelRename(true);
    if (!preview.open && libraryView()) await refresh(true);
  } catch (error) {
    if (error.code === "revision_conflict" || error.code === "references_conflict") dirty = true;
    if (!current()) throw error;
    fieldError(nameField,error.message);
  } finally {
    editing.delete(id);
    if (renameTarget === target) nameField.readOnly = false;
  }
}
