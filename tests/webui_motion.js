async page => {
  // playwright-cli run-code --filename=tests/webui_motion.js with the library open.
  // Only request the app shell. All media, reads, and writes use the fixture below.
  const context = await page.context().browser().newContext({
    viewport:{width:1280,height:800},reducedMotion:"no-preference",serviceWorkers:"block",
  });
  const ui = await context.newPage();
  const errors = [];
  const assert = (ok,message) => { if (!ok) throw new Error(message); };
  const click = s => ui.locator(s).click();
  const wait = s => ui.waitForSelector(s);
  const key = k => ui.keyboard.press(k);
  const settle = () => ui.waitForFunction(() => document.getAnimations().every(a => !a.pending && a.playState !== "running"));
  const items = Array.from({length:49},(_,i) => ({
    item_key:String(i),asset_id:String(i),filename:`圖像${i}.png`,tags:[],
    media_type:"image",platform:"local",size_bytes:1024,preview_kind:"image",
    media_url:`/api/original.svg?item=${i}`,thumbnail_url:"/api/thumb.svg",
  }));
  const originals = [];
  let releaseImage;
  const original = new Promise(resolve => { releaseImage = resolve; });
  let rejectSave;
  const pending = new Promise(resolve => { rejectSave = resolve; });
  ui.setDefaultTimeout(5000);
  ui.on("pageerror",e => errors.push(e.message));
  try {
    await ui.route("**/*",async route => {
      const request = route.request();
      if (request.isNavigationRequest() && request.frame() === ui.mainFrame()) return route.continue();
      const path = request.url().split("?")[0].split("/api/")[1];
      const ok = json => route.fulfill({json});
      if (path === "status") return ok({worker_running:true,revision:"test",jobs:{pending:0,running:0}});
      if (path === "original.svg") {
        originals.push(request.url().split("item=")[1]);
        if (originals.length === 1) await original;
      }
      if (path === "thumb.svg" || path === "original.svg") return route.fulfill({
        contentType:"image/svg+xml",
        body:'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="32"><rect width="48" height="32" fill="navy"/></svg>',
      });
      if (path === "assets" || path === "assets/search") {
        const tag = request.postDataJSON()?.tag;
        const assets = items.filter(a => !tag || a.tags.includes(tag));
        const {limit,offset} = request.postDataJSON() || Object.fromEntries(new URL(request.url()).searchParams);
        const batch = assets.slice(Number(offset),Number(offset) + Number(limit));
        return ok({assets:batch,total:assets.length,count:batch.length,facets:{platforms:["local"],media_types:["image"]}});
      }
      if (request.method() === "PATCH" && request.postDataJSON().add?.includes("收藏")) {
        if (path === "assets/0/tags") {
          items[0].tags = ["收藏"];
          return ok({metadata:{tags:items[0].tags}});
        }
        if (path === "assets/1/tags") {
          await pending;
          return route.fulfill({status:503,json:{detail:{code:"database_busy"}}});
        }
      }
      errors.push("Unexpected request " + request.method() + " " + path);
      return route.abort();
    });
    await ui.goto(page.url().split("#")[0] + "#library");
    await wait('[data-item="0"]');
    await settle();

    await wait("#assets.mosaic");
    const featured = await ui.locator('[data-item="0"]').boundingBox();
    const single = await ui.locator('[data-item="1"]').boundingBox();
    assert(featured.height > 2 * single.height,"Featured image did not span both rows");
    await ui.locator('[data-item="3"]').press("ArrowLeft");
    await wait('[data-item="0"]:focus');
    await key("Enter");
    await wait("#reel button[aria-current=true]");
    await wait("#reel [aria-current] img");
    assert(await ui.locator("#player img").evaluate(node => node.style.backgroundImage.includes("thumb.svg")),
      "No thumbnail while the original is loading");
    releaseImage();
    await ui.waitForFunction(() => {
      const img = document.querySelector("#player img");
      return img.naturalWidth > 0 && !img.style.backgroundImage;
    });
    assert(originals.join() === "0","Filmstrip fetched adjacent originals");
    await click('#reel [data-index="4"]');
    await wait('#player img[alt="圖像4.png"]');
    await key("ArrowRight");
    await wait('#reel [data-index="5"][aria-current=true]:focus');
    await click("#asset-lightbox [data-close]");
    await ui.waitForSelector("#reel:empty",{state:"attached"});
    await wait('[data-item="5"]:focus');

    // Last page contains only one item. Keep keyboard navigation inside the viewer.
    await click('[data-item="47"]');
    await ui.locator('#reel [aria-current=true]').press("ArrowRight");
    await wait('#player img[alt="圖像48.png"]');
    await wait("#asset-lightbox [data-close]:focus");
    await ui.waitForSelector("#reel:empty",{state:"attached"});
    await key("ArrowLeft");
    await wait('#player img[alt="圖像47.png"]');
    await key("Escape");
    await wait('[data-item="47"]:focus');
    await ui.evaluate(() => window.scrollTo(0,0));

    // One frame per action interrupts in-flight transitions without Playwright's stability waits.
    await ui.evaluate(async () => {
      const press = async selector => {
        document.querySelector(selector).click();
        await new Promise(resolve => requestAnimationFrame(resolve));
      };
      for (const layout of ["compact","list","grid","compact","list"]) {
        await press(`#views [data-layout="${layout}"]`);
      }
      await press("#multi");
      for (const i of [0,1,0,2,2]) await press(`[data-item="${i}"]`);
    });
    await settle();
    await wait('#views [data-layout="list"][aria-pressed=true]');
    const selected = await ui.locator("#assets.list [data-item][aria-pressed=true]").evaluateAll(
      nodes => nodes.map(n => n.dataset.item));
    assert(selected.join() === "1","Selection lost during layout changes");
    await click("#clear");
    await settle();
    assert(await ui.locator("[data-item]").count() === 48 && !await ui.isVisible("#batch"),
      "Stale controls after deselection");

    await click('[data-key="0"] .like');
    await wait('[data-key="0"] .like[aria-pressed=true]');
    await click('[data-key="1"] .like');
    await wait('[data-key="1"] .like[aria-pressed=true]');
    rejectSave();
    await wait("#notice");
    await wait('[data-key="1"] .like[aria-pressed=false]');
    await ui.waitForSelector(".celebrate",{state:"detached"});
    await click('[data-value="liked"]');
    await ui.waitForFunction(() => document.querySelectorAll("[data-item]").length === 1);
    await wait('[data-key="0"] .like[aria-pressed=true]');
    await click('#views [data-layout="mosaic"]');
    await settle();
    const only = await ui.locator('[data-key="0"] .open').boundingBox();
    assert(only.height > 44,"Filtered result collapsed");
    await click('#asset-type-seg [data-value=""]');
    await ui.waitForFunction(n => document.querySelectorAll("[data-item]").length === n,48);

    await click('#views [data-layout="grid"]');
    await click('[data-item="0"]');
    await key("p");
    await wait("#curtain[open]");
    await settle();
    assert(await ui.evaluate(() => document.title === "Mediagent" &&
      document.elementFromPoint(innerWidth/2,innerHeight/2).closest("#curtain") !== null),
      "Preview escaped the privacy screen");
    await key("p");
    await wait("#asset-lightbox[open]");
    await key("ArrowRight");
    await wait('#player img[alt="圖像1.png"]');
    await key("Escape");
    await wait('[data-item="1"]:focus');
    await key("ArrowRight");
    await wait('[data-item="2"]:focus');
    await ui.mouse.move(2,2);
    await settle();

    // Detect perpetual JS frame loops in addition to animations reported by the browser.
    const idle = await ui.evaluate(async () => {
      const frame = window.requestAnimationFrame;
      let calls = 0;
      try {
        window.requestAnimationFrame = callback => { calls++; return frame.call(window,callback); };
        for (let i=0;i<8;i++) await new Promise(resolve => frame.call(window,resolve));
        return calls;
      } finally { window.requestAnimationFrame = frame; }
    });
    assert(idle < 8,"Animation frames continuously scheduled while idle");

    await ui.emulateMedia({reducedMotion:"reduce"});
    await ui.waitForFunction(() => matchMedia("(prefers-reduced-motion: reduce)").matches);
    await click('#views [data-layout="compact"]');
    await wait("#assets.compact");
    await click('[data-item="2"]');
    await wait("#asset-lightbox[open]");
    assert(await ui.evaluate(() => document.getAnimations().every(a =>
      !a.effect.getKeyframes().some(frame => ["transform","scale","translate","rotate"].some(key => key in frame)))),
      "Spatial motion remains with reduced motion enabled");
    await click("#asset-lightbox [data-close]");
    await wait('[data-item="2"]:focus');
    await settle();
    assert(!errors.length,errors.join("\n"));
    return "Motion, interruption, rollback, privacy and keyboard checks passed";
  } finally {
    releaseImage();
    rejectSave();
    await context.close();
  }
}
