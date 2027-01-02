async page => {
  // playwright-cli run-code --filename=tests/webui_components.js with the library open.
  // Only load the page itself. Session, settings, media and all writes stay in this fixture.
  const context = await page.context().browser().newContext({reducedMotion:"reduce"});
  const ui = await context.newPage();
  const failures = [];
  const assert = (ok,message) => { if (!ok) throw new Error(message); };
  const click = s => ui.locator(s).click();
  const wait = s => ui.waitForSelector(s);
  const key = k => ui.keyboard.press(k);
  let signedIn = false, subscription, attempts = 0;
  const asset = {
    item_key:"a",asset_id:"a",filename:"安靜.wav",tags:[],media_type:"audio",
    platform:"local",size_bytes:16428,preview_kind:"audio",media_url:"/api/quiet.wav",
  };
  // One second of silent mono PCM at 8192 Hz, with an ASCII-safe RIFF header.
  const silence = "RIFF\x24\x40\0\0WAVEfmt \x10\0\0\0\x01\0\x01\0\0\x20\0\0\0\x40\0\0" +
    "\x02\0\x10\0data\0\x40\0\0" + "\0".repeat(16384);
  ui.setDefaultTimeout(4500);
  ui.on("pageerror",e => failures.push(e.message));
  try {
    const namingChanges = [];
    await ui.route("**/api/**",route => {
      const req = route.request();
      const path = req.url().split("?")[0].split("/api/")[1];
      const ok = json => route.fulfill({json});
      const denied = () => route.fulfill({status:401,json:{detail:{code:"invalid_token"}}});
      if (path === "auth/session") {
        signedIn = req.postDataJSON().token === "demo";
        return signedIn ? ok({}) : denied();
      }
      if (!signedIn) return denied();
      if (path === "status") return ok({worker_running:true,auth_required:true,revision:"1",jobs:{pending:0,running:0}});
      if (path === "assets") return ok({assets:[asset],total:1,count:1,facets:{platforms:["local"],media_types:["audio"]}});
      if (path === "quiet.wav") return route.fulfill({contentType:"audio/wav",body:silence});
      if (path === "naming") {
        if (req.method() === "POST") namingChanges.push(req.postDataJSON().enabled);
        return ok({supported:true,installed:namingChanges.length>0,enabled:!!namingChanges.at(-1),named:0,pending:0});
      }
      if (path === "health") return ok({setup:{data_dir:"data",library_dir:"library",data_dir_writable:true,library_dir_writable:true}});
      if (path === "providers") return ok({providers:[{
        enabled:true,available:true,provider_id:"instagram",display_name:"Instagram",subscription_targets:["account","favorites"],
      }]});
      if (path === "subscriptions") {
        if (req.method() === "POST") subscription = req.postDataJSON();
        return ok({subscriptions:[]});
      }
      if (path === "jobs") {
        attempts++;
        return route.fulfill({status:400,json:{detail:{code:"invalid_url",index:1}}});
      }
      failures.push("Unexpected request " + path);
      return route.abort();
    });
    await ui.goto(page.url().split("#")[0] + "#library");
    await ui.fill("#token","wrong");
    await click("#reveal");
    await wait('#token[type=text]');
    await click("#login button.primary");
    await wait('#token[type=password][aria-invalid=true]');
    await ui.fill("#token","demo");
    await click("#login button.primary");
    await wait(".tile");
    assert(!await ui.inputValue("#token"),"Token left in form after login");
    assert(await ui.locator("select:visible").count() === 0,"Unstyled select");

    await ui.locator("[data-open=setup]").press("Enter");
    await wait("#choices input:checked");
    await click("#shield");
    await click("#choices input");
    await click("#setup details:has(#storage) summary");
    await wait("#storage .ready");
    await click("#naming summary");
    await wait("#naming-on");
    assert(!namingChanges.length && (await ui.locator("#naming-status").innerText()).includes("310 MB"),
      "Settings installed a pack without consent or hid its size");
    assert((await ui.locator("#naming-status").innerText()).includes("使用短名"),"Missing default filename policy");
    await click("#naming-on");
    await wait("#naming-off");
    assert((await ui.locator("#naming-status").innerText()).includes("依內容命名"),"Missing model status");
    await click("#naming-off");
    await wait("#naming-on");
    assert((await ui.locator("#naming-status").innerText()).includes("使用短名"),"Disabling must return to short names");
    assert(namingChanges.join() === "true,false","Naming control changed other settings");
    await key("Escape");
    await wait("[data-open=setup]:focus");
    await click("#filter");
    await click("#sort-picker");
    await key("End");
    await key("Escape");
    await wait('#filters:popover-open #sort-picker[aria-expanded=false]');
    assert(await ui.inputValue("#sort") === "newest","Escape changed sort");
    await key("ArrowDown");
    await key("Enter");
    await wait("#filter-note");
    assert(await ui.inputValue("#sort") === "oldest","Keyboard selection lost");
    await click("#asset-platform-filter-picker");
    await click("#asset-platform-filter-options-1");
    await click("#filters [data-reset]");
    await wait(".tile");
    assert(await ui.locator("#sort-picker").innerText() === "最新加入","Stale sort after reset");

    await click("#new-job");
    const urls = "#add textarea";
    await ui.fill(urls,"  ");
    await click("#add button.primary");
    await wait("#add-form-issue");
    await ui.fill(urls,Array.from({length:101},(_,i) => String(i)).join("\n"));
    await click("#add button.primary");
    await wait("#url-count.blocked");
    assert(!attempts,"Invalid batch submitted");
    await ui.fill(urls,"bad\n bad \n\n");
    assert(await ui.innerText("#url-count") === "1 / 100","Wrong unique count");
    await click("#add button.primary");
    await wait("#add-form-issue");
    assert(attempts === 1 && (await ui.innerText("#add-form-issue")).includes("第 1 筆"),"Missing indexed failure");
    await click("#add [data-close]");

    await ui.setViewportSize({width:320,height:568});
    await click('nav a[href="#subscriptions"]');
    await click("#rows [data-open=subscribe]");
    await click("#subscribe button.primary");
    await wait("#subscribe-form-issue");
    await click("#source-picker");
    await click("#source-options-1");
    assert(await ui.isHidden("#target-label") && !await ui.isVisible("#subscribe-form-issue"),"Account error persisted");
    await click("#interval-picker");
    const bounds = await ui.locator("#interval-options").boundingBox();
    assert(bounds.y >= 0 && bounds.y + bounds.height <= 568,"Menu extends outside viewport");
    await click("#interval-options-3");
    await click("#subscribe button.primary");
    await wait("#toast");
    assert(subscription.target_kind === "favorites" && subscription.interval_seconds === 86400,"Wrong subscription values");

    await click('nav a[href="#library"]');
    await click(".open");
    await wait("[data-seek]:enabled");
    await click("[data-rate]");
    await click('[data-speed="0.5"]');
    await click("[data-mute]");
    await click("[data-play]");
    await ui.waitForFunction(() => document.querySelector("audio").currentTime > 0);
    await key("p");
    await wait("#curtain[open]");
    assert(await ui.locator("audio").evaluate(a => a.paused && a.muted && a.playbackRate === 0.5),"Playback privacy");
    await key("p");
    await click("#asset-lightbox [data-close]");
    await ui.waitForSelector(".playback-controls",{state:"detached"});
    assert(!failures.length,failures.join("\n"));
    return "Component interactions passed";
  } finally {
    await context.close();
  }
}
