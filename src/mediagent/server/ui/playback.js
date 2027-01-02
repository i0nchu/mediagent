Object.assign(paths,{
  play:"M7 4l13 8-13 8Z", pause:"M6 4h4v16H6zM14 4h4v16h-4z",
  volume:"M3 9h4l5-4v14l-5-4H3zM16 9q3 3 0 6M19 6q6 6 0 12",
  silent:"M3 9h4l5-4v14l-5-4H3zM16 10l5 5m0-5-5 5",
  expand:"M3 9V4h5m8 0h5v5m0 6v5h-5M8 20H3v-5",
  shrink:"M8 4v5H3m18 0h-5V4m0 16v-5h5M3 15h5v5",
  pip:"M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM11 11h7v6h-7Z",
});

let playback;
function concealPlayback() {
  playback?.conceal();
}
function disposePlayback() {
  playback?.dispose();
  playback = null;
}
function playbackTime(seconds) {
  if (!Number.isFinite(seconds)) return "–:––";
  const h = Math.floor(seconds/3600), m = Math.floor(seconds/60)%60;
  const pad = n => String(n).padStart(2,"0");
  return (h ? h + ":" + pad(m) : m) + ":" + pad(Math.floor(seconds%60));
}
function mountPlayback(media) {
  const player = media.parentElement, video = media.matches("video");
  const lifetime = new AbortController();
  const on = (node,type,fn) => node.addEventListener(type,fn,{signal:lifetime.signal});
  const bar = document.createElement("div");
  bar.className = "playback-controls";
  bar.setAttribute("role","group");
  bar.setAttribute("aria-label","播放控制");
  bar.innerHTML = `
    <button type="button" data-play aria-label="播放"></button>
    <span class="playback-time"></span>
    <input type="range" data-seek aria-label="播放進度" min="0" step="0.01" value="0" disabled>
    <button type="button" data-mute aria-label="靜音"></button>
    <input type="range" data-volume aria-label="音量" min="0" max="100" value="100">
    <button type="button" data-rate popovertarget="playback-rates"></button>
    <div id="playback-rates" popover role="group" aria-label="播放速度">
      ${[.25,.5,.75,1,1.25,1.5,1.75,2].map(v =>
        `<button type="button" data-speed="${v}">${v}×</button>`).join("")}
    </div>
    <button type="button" data-pip aria-label="子母畫面">${icon("pip")}</button>
    <button type="button" data-fullscreen aria-label="全螢幕"></button>
    <span class="playback-message" role="status"></span>`;
  player.append(bar);
  if (!video) bar.insertAdjacentHTML("beforebegin",`<span class="audio-art">${icon("audio")}</span>`);
  const control = name => bar.querySelector(`[data-${name}]`);
  const play = control("play"), seek = control("seek"), time = bar.querySelector(".playback-time");
  const mute = control("mute"), volume = control("volume"), rate = control("rate");
  const rates = bar.querySelector("#playback-rates"), message = bar.querySelector(".playback-message");
  const pip = control("pip"), full = control("fullscreen");
  const fullscreen = () => document.fullscreenElement === player;
  const floating = () => document.pictureInPictureElement === media;
  const concealed = () => lifetime.signal.aborted || !preview.open || curtain.open;
  let timer, frame;
  function conceal() {
    media.pause();
    if (rates.matches(":popover-open")) rates.hidePopover();
    if (floating()) document.exitPictureInPicture().catch(() => {});
    if (fullscreen() && player.firstElementChild === media) document.exitFullscreen().catch(() => {});
  }
  playback = {conceal,dispose() {
    lifetime.abort();
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    conceal();
  }};
  function label(button,name,text) {
    if (button.dataset.tip === text) return;
    button.innerHTML = icon(name);
    button.dataset.tip = text;
    button.setAttribute("aria-label",text);
  }
  function drawTime() {
    const current = media.currentTime, total = media.duration;
    const value = playbackTime(current) + " / " + playbackTime(total);
    if (value !== time.textContent) {
      time.textContent = value;
      seek.setAttribute("aria-valuetext",value);
    }
    if (seek.disabled || !Number.isFinite(total) || total <= 0) return;
    seek.value = current;
    seek.style.setProperty("--amount",100 * current / total + "%");
  }
  function tick() {
    frame = null;
    if (media.paused || media.readyState < 3 || document.hidden || bar.classList.contains("idle")) return;
    drawTime();
    frame = requestAnimationFrame(tick);
  }
  function wake() {
    bar.classList.remove("idle");
    clearTimeout(timer);
    if (media.paused) return;
    if (!frame) tick();
    if (video) timer = setTimeout(() => {
      if (bar.matches(":has(:focus-visible),:has(:active),:has(:popover-open)")) return;
      if (matchMedia("(hover:hover) and (pointer:fine)").matches && bar.matches(":hover")) return;
      bar.classList.add("idle");
    },2500);
  }
  function updatePlay() {
    if (concealed() && !media.paused) media.pause();
    label(play,media.paused ? "play" : "pause",media.paused ? "播放" : "暫停");
    message.textContent = "";
    wake();
  }
  function updateDuration() {
    seek.disabled = !(Number.isFinite(media.duration) && media.duration > 0);
    if (!seek.disabled) seek.max = media.duration;
    drawTime();
  }
  function updateVolume() {
    const silent = media.muted || !media.volume;
    label(mute,silent ? "silent" : "volume",silent ? "取消靜音" : "靜音");
    volume.value = media.muted ? 0 : media.volume * 100;
    volume.style.setProperty("--amount",volume.value + "%");
    volume.setAttribute("aria-valuetext",volume.value + "%");
  }
  function updateRate() {
    rate.textContent = media.playbackRate + "×";
    rate.dataset.tip = "播放速度";
    rate.setAttribute("aria-label","播放速度 " + rate.textContent);
    for (const b of rates.children) b.setAttribute("aria-pressed",String(+b.dataset.speed === media.playbackRate));
  }
  function updateScreen() {
    if (concealed() && (floating() || fullscreen())) conceal();
    label(full,fullscreen() ? "shrink" : "expand",fullscreen() ? "離開全螢幕" : "全螢幕");
    pip.dataset.tip = floating() ? "退出子母畫面" : "子母畫面";
    pip.setAttribute("aria-pressed",String(floating()));
    wake();
  }
  async function perform(action,error) {
    try {
      message.textContent = "";
      await action();
      if (concealed()) conceal();
    } catch (e) {
      if (!concealed() && e.name !== "AbortError") message.textContent = error;
    }
  }

  play.onclick = () => media.paused ? perform(() => media.play(),"無法播放，請重試") : media.pause();
  on(media,"click",() => {
    if (didDrag) return;
    if (bar.classList.contains("idle")) return wake();
    play.focus({preventScroll:true});
    play.click();
  });
  seek.oninput = () => { media.currentTime = seek.valueAsNumber; drawTime(); };
  seek.onkeydown = e => {
    if (!["ArrowLeft","ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    media.currentTime = Math.min(media.duration,Math.max(0,media.currentTime + (e.key === "ArrowRight" ? 5 : -5)));
  };
  mute.onclick = () => {
    if (!media.volume) { media.volume = 1; media.muted = false; }
    else media.muted = !media.muted;
  };
  volume.oninput = () => { media.muted = false; media.volume = volume.valueAsNumber / 100; updateVolume(); };
  rates.onbeforetoggle = e => {
    if (e.newState !== "open") return;
    const rect = rate.getBoundingClientRect();
    rates.style.right = Math.max(8,Math.min(innerWidth - 238,innerWidth - rect.right)) + "px";
    rates.style.bottom = Math.max(8,Math.min(innerHeight - 110,innerHeight - rect.top + 8)) + "px";
  };
  on(rates,"toggle",wake);
  rates.onclick = e => {
    const speed = e.target.dataset.speed;
    if (!speed) return;
    media.playbackRate = Number(speed);
    rates.hidePopover();
    rate.focus();
  };
  full.hidden = !video || !document.fullscreenEnabled;
  pip.hidden = !video || !document.pictureInPictureEnabled || !media.requestPictureInPicture;
  full.onclick = () => perform(() => fullscreen() ? document.exitFullscreen() : player.requestFullscreen(),"無法切換全螢幕");
  pip.onclick = () => perform(() => floating() ? document.exitPictureInPicture() : media.requestPictureInPicture(),"無法切換子母畫面");
  on(player,"pointermove",wake);
  on(bar,"pointerleave",wake);
  on(bar,"focusin",wake);
  on(bar,"focusout",wake);
  on(bar,"click",wake);
  on(document,"visibilitychange",wake);
  on(window,"resize",() => { if (rates.matches(":popover-open")) rates.hidePopover(); });
  on(player,"fullscreenchange",updateScreen);
  on(media,"enterpictureinpicture",updateScreen);
  on(media,"leavepictureinpicture",updateScreen);
  on(media,"durationchange",updateDuration);
  on(media,"timeupdate",drawTime);
  on(media,"volumechange",updateVolume);
  on(media,"ratechange",updateRate);
  for (const type of ["play","playing","pause","ended"]) on(media,type,updatePlay);
  on(media,"waiting",() => { if (!media.paused) message.textContent = "載入中…"; });
  label(play,"play","播放");
  label(full,"expand","全螢幕");
  pip.dataset.tip = "子母畫面";
  updateDuration();
  updateVolume();
  updateRate();
}
