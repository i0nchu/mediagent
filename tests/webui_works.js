async page => {
  // playwright-cli run-code --filename=tests/webui_works.js with the WebUI open.
  // Only the HTML comes from the server. Intercept every read, image and mutation.
  const context = await page.context().browser().newContext({
    viewport:{width:1366,height:860},reducedMotion:"reduce",serviceWorkers:"block",
  });
  const ui = await context.newPage();
  ui.setDefaultTimeout(5000);
  const errors = [], plans = [], writes = [];
  ui.on("pageerror",e => errors.push(e.message));
  const assert = (ok,msg) => { if (!ok) throw Error(msg); };
  const click = s => ui.locator(s).click();
  const wait = s => ui.waitForSelector(s);
  const tile = id => `[data-key="${id}"]`;
  const open = id => tile(id)+" .open";
  const button = unit => `#unit-switch [data-unit="${unit}"]`;
  const back = () => ui.keyboard.press("Escape");
  const checkBounds = async () => {
    await ui.evaluate(() => { document.querySelector("#total").textContent = "100,000"; });
    for (const width of [1100,901,768,390,375,320,1366]) {
      await ui.setViewportSize({width,height:780});
      await wait(width <= 900 ? ".heading .utilities" : ".heading #search");
      assert(await ui.evaluate(() => {
        const titles = [...document.querySelectorAll(".heading #unit-switch button,.heading #total")];
        const next = document.querySelector(innerWidth <= 900 ? ".heading .utilities" : ".heading #search");
        return document.documentElement.scrollWidth <= innerWidth &&
          titles.every(el => el.getBoundingClientRect().right <= next.getBoundingClientRect().left);
      }),"Title overflow at "+width);
    }
    await ui.evaluate(() => { document.querySelector("#total").textContent = "200"; });
  };
  let stale = false, reject = false, holdPlan = false, releasePlan;
  const images = [];
  const work = i => ({
    item_key:`w${i}`,work_id:`w${i}`,member_id:null,asset_id:`a${i}`,media_type:i === 1 ? "comic" : "image",
    mode:i === 0 ? "parts" : "whole",member_count:i === 0 ? 3 : 1,matched_count:i === 0 ? 3 : 1,
    revision:7,review:i === 2,has_favorites:i === 0,filename:`作品 ${i}.png`,
    size_bytes:1000,platform:"local",preview_kind:i === 1 ? "comic" : "image",
    thumbnail_url:`/api/t.svg?id=${i}`,media_url:`/api/full.svg?id=${i}`,tags:["風景"],inherited_tags:[],
  });
  const works = Array.from({length:200},(_,i) => work(i));
  const members = Array.from({length:3},(_,i) => ({
    ...work(0),item_key:`m${i}`,member_id:`m${i}`,filename:`項目 ${i}.png`,
    tags:i === 0 ? ["收藏"] : [],inherited_tags:["風景"],
  }));
  try {
    await ui.route("**/*",route => {
      const request = route.request();
      if (request.isNavigationRequest() && request.frame() === ui.mainFrame()) return route.continue();
      const path = request.url().split("?")[0].split("/api/")[1];
      const ok = json => route.fulfill({json});
      const conflict = code => route.fulfill({status:409,json:{detail:{code}}});
      if (path === "status") return ok({worker_running:true,revision:"test",jobs:{pending:0,running:0},works_enabled:true});
      if (["full.svg","t.svg"].includes(path)) {
        if (path === "full.svg") images.push(request.url());
        return route.fulfill({contentType:"image/svg+xml",
          body:'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="60"><rect width="100" height="60" fill="#425da0"/></svg>'});
      }
      const body = request.postDataJSON();
      if (path === "works/query" && request.method() === "POST") {
        if (stale && body.cursor) { stale = false; return conflict("stale_cursor"); }
        const source = body.view === "works" ? works : body.work_id === "w0" ? members : members.concat({...work(1),item_key:"c0",member_id:"c0"});
        const favorites = members.filter(m => m.tags.includes("收藏"));
        const all = body.query ? source.filter(row => row.filename.includes(body.query))
          : body.tag === "收藏" ? body.view === "works" ? [{...works[0],matched_count:favorites.length}] : favorites
          : body.state === "removed" ? source.map(row => ({...row,work_removed:true})) : source;
        const offset = body.anchor_id ? all.findIndex(a => a.item_key === body.anchor_id) :
          body.cursor?.startsWith("p") ? Math.max(0,Number(body.cursor.slice(1))-body.limit) : Number(body.cursor?.slice(1) || 0);
        if (offset < 0) return conflict("stale_cursor");
        const assets = all.slice(offset,offset+body.limit);
        const more = offset+assets.length < all.length;
        return ok({offset,count:assets.length,total:body.query ? null : all.length,assets,
          has_more:more,next_cursor:more ? `n${offset+assets.length}` : null,prev_cursor:offset ? `p${offset}` : null,
          facets:{platforms:["local"],media_types:["image","comic"]}});
      }
      if (path === "works/actions" && request.method() === "POST") {
        if (body.dry_run) {
          plans.push(body);
          const preview = () => ok({ok:true,members_changed:2,shared_entries:1,paths_moved:1,purged_members:body.action === "restore" ? 1 : 0});
          if (holdPlan) return new Promise(resolve => { releasePlan = () => resolve(preview()); });
          return preview();
        }
        writes.push(body);
        if (reject) { reject = false; return conflict("revision_conflict"); }
        const results = body.targets.map(t => {
          const row = works.find(w => w.work_id === t.work_id);
          row.revision++;
          if (row.work_id === "w0") for (const m of members) m.revision = row.revision;
          const member_tags = {};
          if (body.action === "tag") {
            const targets = t.scope === "members" ? members.filter(m => t.member_ids.includes(m.member_id)) : [row];
            for (const target of targets) {
              target.tags = target.tags.filter(tag => !(body.remove_tags || []).includes(tag)).concat(body.add_tags || []);
              if (target.member_id) member_tags[target.member_id] = target.tags;
            }
          }
          return {ok:true,work_id:row.work_id,revision:row.revision,tags:row.tags,member_tags};
        });
        return ok({ok:true,results,operation_id:body.operation_id});
      }
      errors.push("Unexpected "+request.method()+" "+path);
      return route.abort();
    });
    await ui.goto(page.url().split("#")[0]+"#library");
    await wait(open("w0"));
    await checkBounds();
    assert(!images.length,"Prefetched originals");
    assert(await ui.locator(tile("w2")+" .like").isHidden(),"Review edit enabled");
    await click(open("w0"));
    await click("#show-members");
    await wait(open("m0"));
    await ui.locator("#query").fill("不存在的項目");
    await ui.keyboard.press("Enter");
    await click("#assets [data-reset]");
    await wait("#work-back");
    await wait(open("m0"));
    await click(open("m1"));
    await wait("#tags .inherited");
    await click("#love");
    await wait("#love[aria-pressed=true]");
    await ui.waitForFunction(() => editing.size === 0);
    assert(writes[0].targets[0].member_ids.join() === "m1","Wrong member targeted");
    assert(writes[0].targets[0].expected_revision === 7 && !works[0].tags.includes("收藏"),"Work favorite leaked");
    await back();
    await click("#multi");
    await click(open("m0"));
    holdPlan = true;
    const pending = ui.waitForRequest(r => r.url().endsWith("/works/actions"));
    await click("#batch-change");
    await pending;
    await click(open("m2"));
    await click(open("m0"));
    holdPlan = false;
    releasePlan();
    await ui.waitForFunction(() => !changing || document.querySelector("#confirm").open);
    assert(await ui.locator("#confirm").isHidden(),"Stale selection reached confirmation");
    await click(open("m0"));
    await click("#batch-change");
    await wait("#confirm[open]");
    assert((await ui.locator("#confirm p").textContent()).includes("1 個共用檔案"),"Missing shared impact");
    await click('#confirm [value=cancel]');
    assert(writes.length === 1,"Cancelled dry-run wrote to server");
    await click("#batch-change");
    await wait("#confirm[open]");
    await click('#confirm [value=ok]');
    await wait("#toast button");
    const target = writes.at(-1).targets;
    assert(target.length === 1 && target[0].member_ids.join() === "m0,m2" && target[0].expected_revision === 8,
      "Lost grouping or revision");
    assert(writes.at(-1).operation_id === plans.at(-1).operation_id,"Operation changed after confirmation");
    await click("#toast button");
    await ui.waitForFunction(() => document.querySelector("#toast").textContent.includes("已復原"));
    assert(writes.at(-1).undo_id === plans.at(-1).operation_id,"Undo widened operation");
    await click("#work-back");
    await wait(open("w0"));
    await click('#asset-type-seg [data-value="liked"]');
    await ui.waitForFunction(() => document.querySelector(".stack")?.textContent.includes("符合 2 項"));
    await click(".stack");
    await wait(open("m1"));
    assert(!await ui.locator(open("m2")).count(),"Drilling into favorites lost the match filter");
    await click("#work-back");
    await wait(open("w0"));
    await click('#asset-type-seg [data-value=""]');
    await wait(open("w3"));
    await click(button("members"));
    await wait(open("c0"));
    await click(open("c0"));
    await click("#love");
    await ui.waitForFunction(() => editing.size === 0);
    assert(writes.at(-1).targets[0].scope === "work","Comic accepted member mutation");
    await back();
    await click('a[href="#trash"]');
    await wait(open("m0")+"[aria-label]");
    await wait(tile("m0")+" .item-state");
    await click("#multi");
    await click("#choose-all");
    assert(await ui.locator("#selected b").textContent() === "1","Whole restoration leaked into a member selection");
    await click("#clear");
    await click(open("m0"));
    assert(await ui.locator("#file-actions button").textContent() === "還原整件作品","Missing scope for whole restore");
    await click("#file-actions button");
    await wait("#confirm[open]");
    assert((await ui.locator("#confirm p").textContent()).includes("已永久清除"),"Missing purged impact");
    assert(plans.at(-1).targets[0].scope === "work" && !plans.at(-1).targets[0].member_ids.length,"Partial whole restoration");
    await click('#confirm [value=ok]');
    await ui.waitForFunction(() => !changing);
    await click('nav a[href="#library"]');
    await click(button("works"));
    await wait(open("w0"));
    reject = true;
    await click(open("w0"));
    await click("#love");
    await wait("#asset-lightbox .error");
    await wait("#love[aria-pressed=false]");
    await back();
    const size = await ui.locator(".tile").count();
    assert(size === 48 || size === 24,"Unexpected batch size");
    stale = true;
    await ui.locator(open("w"+(size-1))).evaluate(button => button.click());
    await click("#next");
    await ui.waitForFunction(n => document.querySelector("#file-title").textContent === "作品 "+n+".png",size);
    await back();
    for (let i=2;i<=3;i++) {
      await ui.evaluate(() => window.scrollTo(0,document.body.scrollHeight));
      await wait(open("w"+(i*size)));
      assert(await ui.locator(".tile").count() <= 2*size,"Unbounded DOM");
    }
    await ui.evaluate(() => window.scrollTo(0,0));
    await wait(open("w"+size));
    await ui.evaluate(() => {
      Object.defineProperty(navigator,"connection",{value:{saveData:true},configurable:true});
      document.querySelector("[data-unit=members]").click();
    });
    await wait(open("m0"));
    await click(button("works"));
    await wait(open("w0"));
    await ui.evaluate(() => window.scrollTo(0,document.body.scrollHeight));
    await ui.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    assert(await ui.locator(".tile").count() === 24 && await ui.evaluate(() => !pendingRead),"Metered auto-load");
    await click("#multi");
    await click(open("w23"));
    assert(await ui.locator('#pages [data-step="1"]').isDisabled(),"Paging could discard selected IDs");
    await click("#clear");
    await click('#pages [data-step="1"]');
    await wait(open("w24"));
    assert(!errors.length,errors.join("\n"));
    return "Work, scoped favorites, shared removal and cursor window passed";
  } finally { await context.close(); }
}
