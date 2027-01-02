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
  const previewing = title => ui.waitForFunction(s => document.querySelector("#asset-lightbox").open &&
    document.querySelector("#file-title").textContent === s,title);
  // Click fractions of the rendered photo, including portrait photos on a wide stage.
  const photoPoint = async fraction => {
    const image = ui.locator("#player img");
    return image.evaluate(async (img,x) => {
      await img.decode();
      const frame = img.parentElement.getBoundingClientRect();
      const width = Math.min(frame.width,frame.height*img.naturalWidth/img.naturalHeight);
      return [frame.left+frame.width/2+(x-.5)*width,frame.top+frame.height/2];
    },fraction);
  };
  const photo = async fraction => ui.mouse.click(...await photoPoint(fraction));
  const checkHint = async (expected = "") => {
    const hints = await ui.locator(".turn-hint").evaluateAll(nodes => nodes.filter(node => {
      const style = getComputedStyle(node);
      return style.display !== "none" && style.opacity !== "0";
    }).map(node => getComputedStyle(node).pointerEvents === "none" ? node.dataset.icon : "blocking"));
    assert(hints.join() === expected,"Unexpected photo navigation hint: "+hints.join());
  };
  const hoverPhoto = async (fraction,expected) => {
    await ui.mouse.move(...await photoPoint(fraction));
    await checkHint(expected);
  };
  const closePreview = async () => {
    await click("#preview-back");
    await ui.waitForSelector("#asset-lightbox",{state:"hidden"});
  };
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
  let stale = false, reject = false, holdPlan = false, releasePlan, holdMembers = false, releaseMembers;
  const images = [], previews = [], renames = [];
  const sizes = {0:3,3:1,4:2,5:101,6:2};
  const partID = (i,n) => i ? `m${i}-${n}` : `m${n}`;
  const work = i => ({
    item_key:`w${i}`,work_id:`w${i}`,member_id:null,asset_id:`a${i}`,entry_id:`e${i}-0`,media_type:i === 1 ? "comic" : "image",
    cover_member_id:partID(i,0),mode:sizes[i] ? "parts" : "whole",member_count:sizes[i] || 1,matched_count:sizes[i] || 1,
    revision:7,review:i === 2,has_favorites:i === 0,filename:`作品 ${i}.png`,
    size_bytes:1000,platform:"local",preview_kind:i === 1 ? "comic" : "image",
    thumbnail_url:`/api/t.svg?id=${i}`,media_url:`/api/full.svg?id=${i}`,tags:["風景"],inherited_tags:[],
  });
  const works = Array.from({length:200},(_,i) => work(i));
  const byWork = new Map(works.map((w,i) => [w.work_id,Array.from({length:w.member_count},(_,j) => {
    const id = partID(i,j);
    return {...w,item_key:id,member_id:id,references:i === 6 && j === 1 ? 2 : 1,entry_id:`e${i}-${j}`,filename:i ? `作品 ${i} · ${j}.png` : `項目 ${j}.png`,
      thumbnail_url:j ? "/api/t.svg?id="+id : w.thumbnail_url,media_url:j ? "/api/full.svg?id="+id : w.media_url,
      tags:!i && !j ? ["收藏"] : [],inherited_tags:["風景"]};
  })]));
  const members = byWork.get("w0");
  const checkRename = async () => {
    const stem = ui.locator("#rename-stem");
    const start = async value => {
      await click("#details-name");
      await wait("#rename-form #rename-stem:focus");
      assert(await stem.evaluate(input => input.selectionStart === 0 && input.selectionEnd === input.value.length),
        "Clicking the filename did not select its stem");
      assert((await ui.locator("#rename-suffix").textContent()).trim() === ".png","Missing locked extension");
      assert(!await ui.locator("#rename-form button").count(),"Rename added separate action buttons");
      await stem.fill(value);
    };
    await click(open("w6"));
    await previewing("作品 6 · 0.png");
    await click("#info");
    const name = ui.locator("#details-name");
    const appearance = () => name.evaluate(button => {
      const style = getComputedStyle(button);
      return [style.color,style.backgroundColor,style.textDecorationLine,style.boxShadow].join();
    });
    const idle = await appearance();
    await name.hover();
    assert(await appearance() === idle && await name.evaluate(button =>
      !button.matches("[title],[data-tip]") && hintTarget !== button),
      "Hover changed the filename or scheduled a tooltip");
    await start("取消");
    await back();
    await wait("#details-name");
    assert(await ui.locator("#rename-form").isHidden(),"Escape did not end editing");
    await start("失去焦點");
    await stem.blur();
    await wait("#details-name");
    assert(await ui.locator("#rename-form").isHidden() && !renames.length,"Cancelled rename sent a request");
    await start("夏日.傍晚");
    await stem.evaluate(input => {
      input.dispatchEvent(new CompositionEvent("compositionstart",{bubbles:true}));
      input.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",isComposing:true,bubbles:true,cancelable:true}));
      input.dispatchEvent(new CompositionEvent("compositionend",{bubbles:true}));
    });
    assert(await stem.isVisible() && !renames.length,"IME conversion committed a filename");
    await stem.press("Enter");
    await previewing("夏日.傍晚.png");
    assert(renames.length === 1 && renames[0].dry_run === false &&
      renames[0].expected_references === 1 && renames.every(r => r.name === "夏日.傍晚.png" &&
        r.expected_revision === 7 && r.entry_id === "e6-0"),"Incorrect single-file rename");
    await click("#details-close");
    await photo(.75);
    await previewing("作品 6 · 1.png");
    await click("#info");
    await start("同一份檔案");
    assert((await ui.locator("#rename-impact").innerText()).includes("2 個項目"),"Missing inline shared-file notice");
    await stem.press("Enter");
    await previewing("同一份檔案.png");
    assert(renames.length === 2 && renames[1].dry_run === false && renames[1].expected_references === 2 &&
      renames[1].expected_revision === 8 && renames[1].entry_id === "e6-1","Shared rename lost its scope");
    await closePreview();
  };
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
        const width = new URL(request.url()).searchParams.get("id") === "m1" ? 40 : 100;
        return route.fulfill({contentType:"image/svg+xml",
          body:`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="60"><rect width="100" height="60" fill="#425da0"/></svg>`});
      }
      const body = request.postDataJSON();
      if (/^works\/w6\/members\/m6-[01]\/rename$/.test(path) && request.method() === "POST") {
        const item = byWork.get("w6").find(m => m.member_id === path.split("/")[3]);
        const references = item.member_id === "m6-1" ? 2 : 1;
        renames.push(body);
        if (body.entry_id !== item.entry_id || body.expected_revision !== item.revision ||
            (!body.dry_run && body.expected_references !== references)) return conflict("revision_conflict");
        if (!body.dry_run) {
          item.filename = body.name;
          if (item.member_id === works[6].cover_member_id) works[6].filename = body.name;
          works[6].revision++;
          for (const sibling of byWork.get("w6")) sibling.revision = works[6].revision;
        }
        return ok({filename:body.name,references,revision:item.revision});
      }
      if (path === "works/query" && request.method() === "POST") {
        if (body.work_id && body.sort === "position") previews.push(body);
        if (stale && body.cursor) { stale = false; return conflict("stale_cursor"); }
        const source = body.view === "works" ? works : body.work_id ? byWork.get(body.work_id)
          : members.concat({...work(1),item_key:"c0",member_id:"c0"});
        const favorites = members.filter(m => m.tags.includes("收藏"));
        const all = body.query ? source.filter(row => row.filename.includes(body.query))
          : body.tag === "收藏" ? body.view === "works" ? [{...works[0],matched_count:favorites.length}] : favorites
          : body.state === "removed" ? source.map(row => ({...row,work_removed:true})) : source;
        const offset = body.anchor_id ? all.findIndex(a => a.item_key === body.anchor_id) :
          body.cursor?.startsWith("p") ? Math.max(0,Number(body.cursor.slice(1))-body.limit) : Number(body.cursor?.slice(1) || 0);
        if (offset < 0) return conflict("stale_cursor");
        const assets = all.slice(offset,offset+body.limit);
        const more = offset+assets.length < all.length;
        const send = () => ok({offset,count:assets.length,total:body.query ? null : all.length,assets,
          has_more:more,next_cursor:more ? `n${offset+assets.length}` : null,prev_cursor:offset ? `p${offset}` : null,
          facets:{platforms:["local"],media_types:["image","comic"]}});
        if (holdMembers && body.work_id === "w4") {
          return new Promise(resolve => { releaseMembers = () => resolve(send()); });
        }
        return send();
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
          const siblings = byWork.get(row.work_id);
          for (const m of siblings) m.revision = row.revision;
          const member_tags = {};
          if (body.action === "tag") {
            const targets = t.scope === "members" ? siblings.filter(m => t.member_ids.includes(m.member_id)) : [row];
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
    await previewing("項目 0.png");
    await wait("#reel [aria-current]");
    assert(previews[0]?.work_id === "w0" && previews[0].view === "members","Missing member query");
    assert(await ui.locator("#reel button").count() === 3,"Reel leaked other works");
    assert(await ui.locator(".details").isHidden(),"Details should start collapsed");
    assert((await ui.locator("#work-position").textContent()).includes("1 / 200"),"Work position missing");
    assert(!images.some(url => url.includes("id=m")),"Adjacent originals prefetched");
    await hoverPhoto(.2);
    await hoverPhoto(.8,"right");
    await ui.mouse.move(20,20);
    await checkHint();
    await photo(.25);
    await previewing("項目 0.png");
    await photo(.75);
    await previewing("項目 1.png");
    assert(!await ui.locator("#prev:visible,#next:visible").count(),"Navigation arrows cover the image");
    await hoverPhoto(.25,"left");
    await hoverPhoto(.5);
    await hoverPhoto(.75,"right");
    await photo(.5);
    await wait("#player.zoomed");
    await hoverPhoto(.2);
    await photo(.75);
    await previewing("項目 1.png");
    if (await ui.locator("#player.zoomed").count()) await click("#zoom");
    await photo(.30);
    await previewing("項目 0.png");
    await ui.keyboard.press("ArrowRight");
    await previewing("項目 1.png");
    await photo(.70);
    await previewing("項目 2.png");
    await hoverPhoto(.8);
    await hoverPhoto(.2,"left");
    await photo(.75);
    await previewing("項目 2.png");
    await ui.keyboard.press("ArrowLeft");
    await previewing("項目 1.png");
    await ui.keyboard.press("ArrowRight");
    await previewing("項目 2.png");
    await ui.keyboard.press("ArrowRight");
    await previewing("項目 2.png");
    assert((await ui.locator("#position").textContent()).includes("3 / 3"),"Missing member position");
    await click("#info");
    await wait("#tags .inherited");
    assert((await ui.locator("#file-actions a").getAttribute("href")).includes("id=m2"),"Downloaded cover instead of item");
    await click("#file-actions button");
    await wait("#confirm[open]");
    assert(plans.at(-1).targets[0].member_ids.join() === "m2","Remove widened to the full work");
    await click('#confirm [value=cancel]');
    await ui.waitForFunction(() => !changing);
    await click("#scope-work");
    await wait("#work-love");
    await click("#file-actions button");
    await wait("#confirm[open]");
    assert(plans.at(-1).targets[0].scope === "work" && !plans.at(-1).targets[0].member_ids.length,
      "Explicit whole-work scope lost");
    await click('#confirm [value=cancel]');
    await ui.waitForFunction(() => !changing);
    await click("#scope-item");
    await wait("#tags .inherited");
    await click("#details-close");
    await wait("#info:focus");
    await click("#work-next");
    await previewing("作品 1.png");
    assert(await ui.locator("#reel").isHidden(),"Comic exposed internal navigation");
    await hoverPhoto(.75);
    await photo(.75);
    await previewing("作品 1.png");
    assert(!previews.some(p => p.work_id === "w1"),"Comic requested internal pages");
    await click("#work-prev");
    await previewing("項目 2.png");
    await ui.locator("#reel button").first().click();
    await previewing("項目 0.png");

    // A horizontal swipe is local to this work, even when the work itself has siblings.
    if (context.browser().browserType().name() === "chromium") {
      await ui.setViewportSize({width:390,height:844});
      const session = await context.newCDPSession(ui);
      await session.send("Emulation.setTouchEmulationEnabled",{enabled:true});
      const box = await ui.locator("#player img").boundingBox();
      const touch = (type,x) => session.send("Input.dispatchTouchEvent",{type,
        touchPoints:x == null ? [] : [{x:box.x+box.width*x,y:box.y+box.height/2}]});
      await touch("touchStart",.8);
      for (const x of [.7,.6,.5,.4,.3,.2]) await touch("touchMove",x);
      await touch("touchEnd");
      await previewing("項目 1.png");
      await checkHint();
      await touch("touchStart",.8);
      await touch("touchEnd");
      await previewing("項目 2.png");
      await session.send("Emulation.setTouchEmulationEnabled",{enabled:false});
      await session.detach();
      await ui.setViewportSize({width:1366,height:860});
    }
    const remembered = await ui.locator("#file-title").textContent();
    await click("#show-members");
    await wait(open("m0"));
    await click("#resume-preview");
    await previewing(remembered);
    await click("#show-members");
    await wait(open("m0"));
    await ui.locator("#query").fill("不存在的項目");
    await ui.keyboard.press("Enter");
    await click("#assets [data-reset]");
    await wait("#work-back");
    await wait(open("m0"));
    await click(open("m1"));
    assert(await ui.locator("#work-nav").isHidden(),"Flat results exposed nested work navigation");
    await click("#info");
    await wait("#tags .inherited");
    await click("#details-close");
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
    await click(open("w3"));
    await previewing("作品 3 · 0.png");
    assert(await ui.locator("#reel").isHidden(),"Single remaining member exposed phantom siblings");
    await photo(.75);
    await previewing("作品 3 · 0.png");
    await click("#love");
    await ui.waitForFunction(() => !editing.size);
    assert(writes.at(-1).targets[0].member_ids.join() === "m3-0","Single remaining member became a whole work");
    await click("#info");
    await ui.locator("#tag-form input").fill("單張");
    await ui.locator("#tag-form input").press("Enter");
    await wait('#tags [data-tag="單張"]');
    assert(writes.at(-1).targets[0].member_ids.join() === "m3-0" && !works[3].tags.includes("單張"),
      "Member tag was applied to the work");
    await ui.locator("#tag-form input").fill("山景");
    const plus = ui.locator("#tag-form").getByRole("button",{name:/(加入|新增)標籤/});
    assert(await plus.locator("svg").isVisible() && !(await plus.innerText()).trim(),"Missing icon-only add-tag button");
    await plus.click();
    await wait('#tags [data-tag="山景"]');
    assert(writes.at(-1).targets[0].member_ids.join() === "m3-0" && !works[3].tags.includes("山景"),
      "Tag button escaped the selected item");
    await closePreview();

    // A request from a closed lightbox must not retarget a newer preview.
    holdMembers = true;
    const reading = ui.waitForRequest(r => r.url().endsWith("/works/query") && r.postDataJSON().work_id === "w4");
    await click(open("w4"));
    await reading;
    await closePreview();
    holdMembers = false;
    await click(open("w1"));
    await previewing("作品 1.png");
    await releaseMembers();
    await ui.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    assert(await ui.locator("#file-title").textContent() === "作品 1.png","Stale member query replaced the new work");
    await closePreview();

    // Opening a work changed in another tab must refresh the exact card before acting.
    works[4].revision++;
    works[4].cover_member_id = "m4-1";
    for (const row of byWork.get("w4")) row.revision = works[4].revision;
    await click(open("w4"));
    await previewing("作品 4 · 1.png");
    assert(await ui.evaluate(() => previewCard().revision === previewItem().revision),"Stale work kept selectable");
    await closePreview();
    await ui.waitForFunction(() => !pendingRead);

    // Cursor navigation must not advance the underlying 200-work gallery.
    await click(open("w5"));
    await previewing("作品 5 · 0.png");
    const limit = previews.find(p => p.work_id === "w5").limit;
    assert(limit <= 48,"Unbounded member request");
    await ui.locator("#reel button").last().click();
    await previewing("作品 5 · "+(limit-1)+".png");
    await photo(.75);
    await previewing("作品 5 · "+limit+".png");
    assert(previews.some(p => p.work_id === "w5" && p.cursor),"No scoped cursor on next item");
    await photo(.25);
    await previewing("作品 5 · "+(limit-1)+".png");
    await closePreview();
    await ui.waitForFunction(() => !pendingRead);
    await click(open("w5"));
    await previewing("作品 5 · "+(limit-1)+".png");
    await click("#show-members");
    await wait(open("m5-2"));
    await click(open("m5-2"));
    await previewing("作品 5 · 2.png");
    await closePreview();
    await click("#resume-preview");
    await previewing("作品 5 · 2.png");
    await wait("#work-nav");
    await closePreview();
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
    await click("#info");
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
    await wait("#reel [aria-current]");
    const previousLike = await ui.locator("#love").getAttribute("aria-pressed");
    await click("#love");
    await wait("#asset-lightbox .error");
    await wait(`#love[aria-pressed=${previousLike}]`);
    await back();
    const size = await ui.locator(".tile").count();
    assert(size === 48 || size === 24,"Unexpected batch size");
    stale = true;
    await ui.locator(open("w"+(size-1))).evaluate(button => button.click());
    await click("#work-next");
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
    await checkRename();
    await ui.evaluate(() => lock());
    await wait("#login[open]");
    assert(!await ui.locator("#details-name").getAttribute("aria-label") &&
      !await ui.locator("#rename-stem").inputValue() && !await ui.evaluate(() => visitPositions.size),
      "Logout retained filename or reading history");
    assert(!errors.length,errors.join("\n"));
    return "Photo taps, swipes, scoped actions, cursor window and inline rename passed";
  } finally { await context.close(); }
}
