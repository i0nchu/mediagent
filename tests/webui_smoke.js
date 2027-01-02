async page => {
  // playwright-cli run-code --filename=tests/webui_smoke.js with the library open.
  // Read only the HTML. All API data and media are local fixtures in a fresh context.
  const context = await page.context().browser().newContext({ reducedMotion:"reduce" });
  const ui = await context.newPage();
  const errors = [];
  const assert = (ok,message) => { if (!ok) throw new Error(message); };
  const count = n => ui.waitForFunction(n => document.querySelectorAll(".tile").length === n,n);
  const click = selector => ui.locator(selector).click();
  const assets = Array.from({length:20},(_,i) => ({
    item_key:String(i), asset_id:String(i), tags:i === 0 ? ["收藏"] : [],
    filename:"測試".repeat(i ? 1 : 120) + i + ".png", media_type:"image",
    platform:"local", size_bytes:1024, preview_kind:"image", media_url:"/api/fixture.svg",
  }));
  ui.setDefaultTimeout(5000);
  ui.on("pageerror",e => errors.push(e.message));
  try {
    await ui.route("**/api/**",route => {
      const request = route.request();
      const path = request.url().split("?")[0].split("/api/")[1];
      if (path === "fixture.svg") return route.fulfill({
        contentType:"image/svg+xml",body:'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>',
      });
      if (path === "status") return route.fulfill({json:{
        worker_running:true, revision:"test", jobs:{pending:0,running:0},
      }});
      if (path !== "assets" && path !== "assets/search") return route.abort();
      const term = request.postDataJSON()?.query || "";
      const items = assets.filter(a => a.filename.includes(term));
      return route.fulfill({json:{
        assets:items,total:items.length,count:items.length,
        facets:{platforms:["local"],media_types:["image","video"]},
      }});
    });
    await ui.goto(page.url().split("#")[0] + "#library");
    await count(20);
    await ui.waitForSelector("body.collapsed");
    await click("#rail");
    assert(await ui.locator("#rail").getAttribute("aria-pressed") === "false","Could not expand sidebar");
    await ui.reload();
    await count(20);
    assert(await ui.locator("#rail").getAttribute("aria-pressed") === "false","Sidebar layout lost on reload");
    await click("#rail");
    for (const width of [1440,901,768,390,320]) {
      await ui.setViewportSize({width,height:640});
      await ui.waitForSelector(width > 900 ? "#views" : "#find");
      const fits = await ui.evaluate(() => {
        const tabs = document.querySelector("#asset-type-seg");
        return tabs.clientWidth > 0 && tabs.scrollWidth === tabs.clientWidth &&
          document.documentElement.scrollWidth <= innerWidth;
      });
      assert(fits,"Clipped controls at " + width);
    }
    await click("#find");
    await ui.locator("#query").fill("19.png");
    await count(1);
    await ui.setViewportSize({width:1024,height:768});
    await ui.waitForSelector("#views");
    assert(await ui.locator("#query").inputValue() === "19.png","Search lost on resize");
    await click('#views [data-layout="list"]');
    await ui.setViewportSize({width:320,height:568});
    await click("#close-search");
    await count(20);
    await click("#filter");
    await click('#layout [data-layout="grid"]');
    await ui.waitForSelector("#assets.grid");
    await click("#multi");
    await click("#choose-all");
    assert(await ui.locator(".open[aria-pressed=true]").count() === 20,"Incomplete selection");
    await ui.evaluate(() => window.scrollTo(0,document.body.scrollHeight));
    const last = await ui.locator(".tile").last().boundingBox();
    assert(last.y + last.height < (await ui.locator("#batch").boundingBox()).y,"Batch covers last row");
    await click("#clear");
    await click('[data-item="0"]');
    await ui.keyboard.press("ArrowRight");
    await ui.keyboard.press("p");
    await ui.waitForSelector("#curtain[open]");
    await ui.keyboard.press("p");
    await ui.keyboard.press("Escape");
    await ui.waitForSelector('[data-item="1"]:focus');
    assert(!errors.length,errors.join("\n"));
    return "Responsive workspace passed";
  } finally {
    await context.close();
  }
}
