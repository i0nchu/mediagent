// Installation is an explicit action independent of provider preferences.
const namingPanel = $("#naming"), namingStatus = $("#naming-status");
const namingOn = $("#naming-on"), namingOff = $("#naming-off");
const namingOpen = () => $("#setup").open && namingPanel.open && !document.hidden && !curtain.open;
let namingTimer, namingRequest = 0;
function namingMessage(data) {
  if (!data.supported) return "使用短名 · 此主機尚不支援本機模型";
  if (data.installing) return "正在安裝並驗證模型，可關閉設定。";
  if (data.error === "pack_unavailable") return "無法載入模型。請檢查連線、磁碟空間及檔案權限後重試。";
  if (data.error) return "命名已暫停，請重試。";
  if (!data.enabled) return data.installed ? "使用短名 · 模型已安裝" : "使用短名 · 首次下載約 310 MB · SmolVLM 256M";
  return "依內容命名 · 已命名 "+data.named+(data.pending ? " · 等待 "+data.pending : "")+
    (data.failed ? " · 保留原名 "+data.failed : "");
}
async function updateNaming(enabled) {
  clearTimeout(namingTimer);
  const request = ++namingRequest;
  if (enabled !== undefined) {
    namingOn.disabled = namingOff.disabled = true;
    namingStatus.textContent = enabled ? "正在準備本機模型…" : "正在停用…";
  }
  try {
    const data = enabled === undefined ? await api("/api/naming") : await api("/api/naming","POST",{enabled});
    if (request !== namingRequest || !namingOpen()) return;
    namingOff.hidden = !data.enabled && !data.installing;
    namingOff.textContent = data.installing ? "取消安裝" : "停用";
    namingOn.hidden = !data.supported || data.installing || (data.enabled && !data.error);
    namingOn.textContent = data.error ? "重試" : data.installed ? "啟用" : "下載並啟用";
    namingStatus.textContent = namingMessage(data);
    if (!data.error && (data.installing || data.pending)) namingTimer = setTimeout(checkNaming,2500);
  } finally {
    if (request === namingRequest) namingOn.disabled = namingOff.disabled = false;
  }
}
function checkNaming() {
  if (namingOpen()) run(() => updateNaming());
}
namingPanel.ontoggle = () => {
  clearTimeout(namingTimer);
  namingOn.hidden = namingOff.hidden = true;
  namingStatus.textContent = namingPanel.open ? "讀取中…" : "";
  checkNaming();
};
namingOn.onclick = () => run(() => updateNaming(true));
namingOff.onclick = () => run(() => updateNaming(false));
$("#setup").addEventListener("close",() => { namingPanel.open = false; });
document.addEventListener("visibilitychange",checkNaming);
curtain.addEventListener("close",checkNaming);
