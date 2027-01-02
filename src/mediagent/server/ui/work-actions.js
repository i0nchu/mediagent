// Only explicit IDs cross the API boundary. Never turn an empty selection into a work operation.
function workTargets(items,restoreWhole) {
  const grouped = new Map();
  for (const item of items) {
    if (item.review) throw new Error(errors.needs_review);
    const nested = preview.open && memberPage && item === previewItem() &&
      item.work_id === previewCard().work_id;
    if (Boolean(item.member_id) !== Boolean(inMembers() || nested) || !["whole","parts"].includes(item.mode))
      throw new Error(errors.scope_conflict);
    if (requiresWorkRestore(item) && !restoreWhole) throw new Error(errors.work_removed);
    const scope = memberScope(item) && !restoreWhole ? "members" : "work";
    const target = grouped.get(item.work_id) || {
      work_id:item.work_id,expected_revision:item.revision,scope,member_ids:[],
    };
    if (!item.work_id || target.scope !== scope || target.expected_revision !== item.revision)
      throw new Error(errors.revision_conflict);
    if (scope === "members") target.member_ids.push(item.member_id);
    grouped.set(item.work_id,target);
  }
  return [...grouped.values()];
}

function workRequest(action,items,changes = {},restoreWhole = false) {
  if (restoreWhole && !(action === "restore" && items.length === 1 && requiresWorkRestore(items[0])))
    throw new Error(errors.scope_conflict);
  // getRandomValues also works on a self-hosted HTTP origin without randomUUID.
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),n => n.toString(16).padStart(2,"0")).join("");
  return {operation_id:id,action,targets:workTargets(items,restoreWhole),...changes};
}
const submitWork = body => api("/api/works/actions","POST",body);

function updateWorkRows(item,tags,revision) {
  const current = memberPage && previewCard()?.work_id === item.work_id;
  for (const row of [...state.items,...(memberPage?.assets || [])]) {
    if (row.work_id !== item.work_id) continue;
    if (revision != null) row.revision = revision;
    if (row.item_key === item.item_key) row.tags = tags;
    if (current && !item.member_id && row.member_id) row.inherited_tags = tags.filter(t => t !== favorite);
  }
  if (current && item.member_id) {
    const any = memberPage.assets.some(liked);
    if (any || memberPage.assets.length === memberPage.total) previewCard().has_favorites = any;
    else dirty = true;
  }
  state.items.forEach((row,index) => {
    if (row.work_id === item.work_id) paintTile($("#assets").children[index],row,index);
  });
  if (preview.open && previewItem()?.work_id === item.work_id) paintTags(actionItem());
}
async function editWorkTags(item,changes,optimistic) {
  const id = item.work_id;
  if (editing.has(id) || changing || item.review) return;
  const request = workRequest("tag",[item],{add_tags:changes.add||[],remove_tags:changes.remove||[]});
  const before = item.tags;
  editing.add(id);
  if (optimistic) updateWorkRows(item,optimistic);
  try {
    const result = await submitWork(request);
    const row = result.results?.find(r => r.work_id === id);
    if (!row?.ok) throw new Error(errors[row?.code] || "未能儲存變更。");
    const tags = memberScope(item) ? row.member_tags[item.member_id] : row.tags;
    updateWorkRows(item,tags,row.revision);
    if (!state.items.includes(item) && !memberPage?.assets.includes(item)) dirty = true;
  } catch (error) {
    if (optimistic) updateWorkRows(item,before);
    if (error.code === "revision_conflict") dirty = true;
    throw error;
  } finally { editing.delete(id); }
  if (!preview.open && libraryView() && (state.kind === "liked" || state.query)) await refresh(true);
}

async function workBatch(action,items,tag,restoreWhole = false) {
  if (changing || !items.length) return;
  const request = workRequest(action,items,tag ? {add_tags:[tag]} : {},restoreWhole);
  const label = {tag:"加標籤",remove:"移除",restore:"還原"}[action];
  const view = state.view, epoch = session;
  const opened = preview.open;
  const displayed = opened && previewItem();
  // While the dry run was in flight the user could change the selection, switch
  // scopes or move to another preview. Consent only applies to the original set.
  const stillTargeted = () => epoch === session && !curtain.open && !document.hidden && view === state.view &&
    !$("#assets").inert && opened === preview.open &&
    (opened ? displayed === previewItem() && actionItem() === items[0] :
      state.selecting && items.every(a => state.items.includes(a)) && items.length === state.selected.size &&
      items.every(a => state.selected.has(a.item_key)));
  changing = true;
  $("#batch").inert = true;
  try {
    if (action !== "tag") {
      const info = await submitWork({...request,dry_run:true});
      if (!stillTargeted()) return;
      if (!info.ok) throw new Error(errors[info.results?.find(r => !r.ok)?.code] || "無法確認影響範圍，操作已取消。");
      const works = request.targets.filter(t => t.scope === "work").length;
      const members = items.length-works;
      const scope = [works && `${works} 件完整作品`,members && `${members} 個項目`].filter(Boolean).join("與 ");
      const impact = `涉及 ${info.members_changed} 個項目，${action === "remove" ? "移入回收區" : "取回"} ${info.paths_moved} 個檔案。`;
      const shared = info.shared_entries ? `另有 ${info.shared_entries} 個共用檔案會保留。` : "";
      const purged = info.purged_members ? `${info.purged_members} 個項目已永久清除，無法還原。` : "";
      const sync = works && (restoreWhole || items.some(canExpand)) ? action === "remove"
        ? "整件移除後，該作品會停止收錄新項目。" : "整件還原會恢復該作品的同步。" : "";
      if (!await ask(`${label} ${scope}？`,impact+shared+purged+sync,label)) return;
    }
    if (!stillTargeted()) return;
    const response = await submitWork(request);
    const failed = response.results.filter(result => !result.ok);
    const succeeded = response.results.length-failed.length;
    if (opened && succeeded) {
      if (displayed === previewItem() && actionItem() === items[0]) preview.close();
      else dirty = true;
    }
    if (libraryView() && state.view === view && !preview.open) {
      endSelection();
      await refresh();
      if (failed.length) {
        const failedIds = new Set(failed.map(result => result.work_id));
        const keep = new Set(items.filter(item => failedIds.has(item.work_id)).map(item => item.item_key));
        state.selected = new Set(state.items.filter(item => keep.has(item.item_key)).map(item => item.item_key));
        state.selecting = state.selected.size > 0;
        syncSelection();
      }
    }
    if (failed.length) report(new Error(`${label}有 ${failed.length} 件作品失敗。${errors[failed[0].code] || "請重新整理。"}`));
    if (succeeded) toast(`已${label}`,action === "remove" ? () => undoWork(response.operation_id) : null);
  } finally { changing = false; $("#batch").inert = false; }
}
async function undoWork(id) {
  const response = await submitWork(workRequest("undo",[],{undo_id:id}));
  if (libraryView()) await refresh();
  if (!response.ok) throw new Error("部分內容無法復原，請查看「已移除」。");
  toast("已復原這次移除");
}
