'use strict';
// 浏览器体验版的隔离回归；覆盖交互、数据一致性与桌面布局，不连接真实桌面或局域网服务。
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const {pathToFileURL} = require('node:url');
const args = process.argv.slice(2);
const option = name => { const i=args.indexOf(name); return i<0?null:args[i+1]; };
const group = args[0] || 'all';
const {chromium} = require(option('--playwright') || 'playwright');
const output = path.resolve(option('--out') || path.join(__dirname,'phase4-results',new Date().toISOString().replace(/[:.]/g,'-')));
fs.mkdirSync(output,{recursive:true});
const temp = path.join(output,'temp');
fs.mkdirSync(temp,{recursive:true});
process.env.TEMP=temp; process.env.TMP=temp;
const product = path.resolve(__dirname,'../docs/index.html');
const url = pathToFileURL(product).href;
const report = {group,source:product,cases:[],pageErrors:[],consoleErrors:[],externalRequests:[],contextsOpened:0,contextsClosed:0};
const sourceHash=()=>crypto.createHash('sha256').update(fs.readFileSync(product)).digest('hex');
report.sourceSha256=sourceHash();
const groups = {};
let browser;
async function state(page) {
  return page.evaluate(()=>({auth:appState.phone.auth,frequency:appState.phone.frequency,generation:appState.phone.generation,serviceTimers:lifecycle.service.timers.size,phoneTimers:lifecycle.phone.timers.size,polls:appState.phone.polls,authorized:phoneAuthorized(),toggleDisabled:$('phone-toggle').disabled,screenDisabled:$('phone-screen-btn').disabled}));
}
async function fresh(label,options={}) {
  const context=await browser.newContext({viewport:{width:1440,height:1100},deviceScaleFactor:1,locale:'zh-CN',timezoneId:'Asia/Shanghai',serviceWorkers:'block',...options});
  report.contextsOpened++;
  await context.route('**/*',async route=>{
    const requestUrl=route.request().url();
    if(/^(file:|data:|blob:)/.test(requestUrl))await route.continue();
    else { report.externalRequests.push({label,url:requestUrl}); await route.abort(); }
  });
  await context.addInitScript(()=>{window.__copies=[];Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.__copies.push(String(text));}}});});
  const page=await context.newPage();
  page.setDefaultTimeout(10000);
  page.on('pageerror',error=>report.pageErrors.push({label,message:error.message}));
  page.on('console',message=>{if(message.type()==='error')report.consoleErrors.push({label,message:message.text()});});
  page.on('dialog',dialog=>dialog.accept());
  await page.goto(url,{waitUntil:'load'});
  await page.waitForFunction(()=>!!window.GameAutoDemo);
  return {context,page};
}
async function test(name,fn,options) {
  let fixture; const item={name,status:'failed'};
  try { fixture=await fresh(name,options); item.evidence=await fn(fixture.page,fixture.context);item.status='passed'; }
  catch(error){item.error=error.stack;process.exitCode=1;}
  finally {if(fixture){await fixture.context.close();report.contextsClosed++;}report.cases.push(item);fs.writeFileSync(path.join(output,'results.json'),JSON.stringify(report,null,2),'utf8');console.log(JSON.stringify({name,status:item.status,error:item.error}));}
}
async function setupRemote(page) {
  await page.locator('#nav-remote').click();await page.locator('#service-enabled').check();await page.locator('#use-current-token').click();
}
async function connect(page) {await setupRemote(page);await page.locator('#submit-token').click();await page.waitForFunction(()=>phoneAuthorized());}
function settledPhone(actual,auth,timers) {
  assert.equal(actual.auth,auth);assert.equal(actual.serviceTimers,0);assert.equal(actual.phoneTimers,timers);assert.equal(actual.authorized,auth==='connected');
  assert.equal(actual.toggleDisabled,auth!=='connected');assert.equal(actual.screenDisabled,auth!=='connected');
}
async function renameFirst(page,name) {
  const input=page.locator('#task-list input[data-field="name"]').first();
  const id=await input.evaluate(el=>el.closest('[data-task-id]').dataset.taskId);await input.fill(name);return id;
}
const copyOriginal=(page,id)=>page.locator(`[data-task-id="${id}"] [data-action="copy"]`).click();
async function assertNamesAndStart(page) {
  const names=await page.evaluate(()=>({names:appState.tasks.map(t=>t.name),invalid:[...nameIssues()]}));
  assert.equal(names.invalid.length,0);assert.equal(new Set(names.names.map(n=>n.trim())).size,names.names.length);
  for(const name of names.names){assert.ok(name.trim().length<=50);assert.ok(name.trim().length>0);}
  await page.locator('#engine-toggle').click();await page.waitForFunction(()=>appState.engine.running);
  await page.locator('#engine-toggle').click();return names;
}
groups.names=async()=>{
  for(const length of [47,48,49,50])for(const emoji of [false,true])await test(`P4-02 UTF-16 ${length} emoji ${emoji}`,async page=>{
    const input='审'.repeat(length-(emoji?2:0))+(emoji?'😀':'');assert.equal(input.length,length);
    const id=await renameFirst(page,input);for(let i=0;i<11;i++)await copyOriginal(page,id);
    const result=await assertNamesAndStart(page);assert.ok(result.names.some(n=>n.endsWith('(12)')));
    for(const name of result.names.slice(1,12)){assert.match(name,/\(\d+\)$/);assert.ok(!/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(name));}
    return {inputLength:input.length,names:result.names};
  });
  for(const name of ['任务1',' 任务1','  奖励任务','任务1 ','  任务1  ','审'.repeat(47)+'(2)','任务1(9)  ','(2)'])await test(`P4-05 normalized original ${JSON.stringify(name)}`,async page=>{
    const id=await renameFirst(page,name);await copyOriginal(page,id);await copyOriginal(page,id);
    const result=await assertNamesAndStart(page);assert.notEqual(result.names[1],result.names[2]);
    assert.ok(result.names.slice(1,3).every(n=>n===n.trim()));
    if(name.endsWith('(2)')&&name.length===50){assert.ok(result.names.includes('审'.repeat(47)+'(3)'));assert.ok(result.names.includes('审'.repeat(47)+'(4)'));}
    return result;
  });
  await test('P4-02 P4-05 collisions after stem truncation and copy of copy',async page=>{
    const id=await renameFirst(page,'审'.repeat(50));
    await page.evaluate(()=>{const task=appState.tasks[1];task.name='  '+'审'.repeat(47)+'(2)'+'  ';renderTasks();});
    await copyOriginal(page,id);const copyId=await page.locator('#task-list [data-task-id]').nth(1).getAttribute('data-task-id');
    await copyOriginal(page,copyId);const result=await assertNamesAndStart(page);assert.ok(result.names.includes('审'.repeat(47)+'(3)'));assert.ok(result.names.includes('审'.repeat(47)+'(4)'));return result;
  });
};
async function shot(page,name) {const file=path.join(output,name+'.png');await page.screenshot({path:file,fullPage:true});return file;}
groups.layout=async()=>{
  for(const length of [44,50])await test(`P4-04 long option ${length}`,async page=>{
    const longName=length===44?'长名称边界验收'.repeat(6)+'边界':'审'.repeat(50);const id=await renameFirst(page,longName);
    const ids=await page.evaluate(()=>appState.tasks.map(t=>t.id));
    await page.locator('#nav-stop').click();await page.locator('#stop-enabled').check();await page.locator('#stop-count-enabled').check();
    const results=[];
    for(const width of [600,800,1440]){
      await page.setViewportSize({width,height:1100});
      const measure=()=>page.locator('#stop-task').evaluate(el=>{const s=el.getBoundingClientRect(),c=el.closest('.card').getBoundingClientRect();return {left:s.left,right:s.right,width:s.width,cardLeft:c.left,cardRight:c.right,arrowHit:document.elementFromPoint(s.right-8,s.top+s.height/2)===el,disabled:el.disabled,selected:el.value};});
      for(const selected of [id,ids[1]]){await page.locator('#stop-task').selectOption(selected);const m=await measure();assert.ok(m.left>=m.cardLeft&&m.right<=m.cardRight);assert.ok(m.arrowHit);results.push({width,selected,...m});}
      const box=await page.locator('#stop-task').boundingBox();
      await page.locator('#stop-task').click({position:{x:box.width-8,y:box.height/2}});await page.keyboard.press('Home');await page.keyboard.press('ArrowDown');await page.keyboard.press('Enter');
      assert.equal(await page.locator('#stop-task').inputValue(),id);
      await page.locator('#stop-task').focus();await page.keyboard.press('ArrowDown');assert.equal(await page.locator('#stop-task').inputValue(),ids[1]);
      await page.locator('#stop-count-enabled').uncheck();const disabled=await measure();assert.ok(disabled.disabled);assert.ok(disabled.right<=disabled.cardRight);
      await page.locator('#stop-count-enabled').check();await page.locator('#stop-task').selectOption(id);
      await shot(page,`select-${length}-${width}`);
    }return results;
  });
};
async function configureRun(page) {
  await page.evaluate(()=>{appState.tasks.forEach((t,i)=>{t.enabled=i===0;t.delayMin=0;t.delayMax=0;t.cooldownMin=0;t.cooldownMax=0;t.clicks=2;});Object.assign(appState.stop,{enabled:true,countEnabled:true,taskId:appState.tasks[0].id,count:2});appState.settings.moveSpeed=2;renderTasks();renderStop();persistConfig();});
}
async function canvasMetrics(page) {return page.evaluate(()=>{const rect=gameCanvas.getBoundingClientRect(),t=gameContext.getTransform();return {logical:canvasSize(),dom:{w:rect.width,h:rect.height},bitmap:{w:gameCanvas.width,h:gameCanvas.height},dpr:devicePixelRatio,transform:{a:t.a,d:t.d},pointer:{...appState.game.pointer},motion:!!appState.game.motion};});}
function validBitmap(m) {assert.ok(m.logical.w>0&&m.logical.h>0);assert.equal(m.bitmap.w,Math.round(m.logical.w*m.dpr));assert.equal(m.bitmap.h,Math.round(m.logical.h*m.dpr));assert.equal(m.transform.a,m.dpr);assert.equal(m.transform.d,m.dpr);}
groups.canvas=async()=>{
  for(const entry of ['desktop','phone'])for(const mode of ['visible','hidden','reveal'])await test(`P4-06 actual engine ${entry} ${mode}`,async page=>{
    await configureRun(page);await connect(page);if(mode!=='visible')await page.locator('#show-game').click();
    await page.locator('#phone-screen-btn').click();
    const before=await page.evaluate(()=>({data:appState.phone.screen.data,pointer:{...appState.game.pointer},at:appState.phone.screen.at}));
    await page.evaluate(()=>{window.__motionSamples=[];window.__sampleMotion=true;function sample(){if(!window.__sampleMotion)return;if(appState.game.motion)window.__motionSamples.push({x:appState.game.pointer.x,y:appState.game.pointer.y,visible:gameCanvas.getBoundingClientRect().width>0});requestAnimationFrame(sample);}requestAnimationFrame(sample);});
    await page.locator(entry==='phone'?'#phone-toggle':'#engine-toggle').click();
    if(mode==='hidden')await page.evaluate(()=>{appState.game.ripples.push({x:0,y:0,at:performance.now()-1000,expired:true});});
    if(mode==='reveal'){await page.waitForFunction(()=>!!appState.game.motion);await page.locator('#show-game').click();}
    await page.waitForFunction(()=>!appState.engine.running&&appState.engine.runTriggers===2,null,{timeout:15000});
    if(mode==='hidden')assert.equal(await page.evaluate(()=>appState.game.ripples.some(r=>r.expired)),false);
    await page.locator('#phone-screen-btn').click();
    const after=await page.evaluate(()=>{window.__sampleMotion=false;return {data:appState.phone.screen.data,at:appState.phone.screen.at,pointer:{...appState.game.pointer},trace:appState.game.trace,clicks:appState.engine.runClicks,triggers:appState.engine.runTriggers,samples:window.__motionSamples,engineTimers:lifecycle.engine.timers.size,engineFrames:lifecycle.engine.frames.size,stats:statsTotals(appState.stats.session)};});
    assert.notEqual(after.data,before.data);assert.notDeepEqual(after.pointer,before.pointer);assert.ok(after.at>before.at);assert.equal(after.clicks,4);assert.equal(after.triggers,2);assert.equal(after.stats.clicks,4);assert.equal(after.stats.matches,2);assert.equal(after.engineTimers,0);assert.equal(after.engineFrames,0);assert.ok(after.samples.length>5);
    assert.ok(after.samples.every(p=>Number.isFinite(p.x)&&Number.isFinite(p.y)&&p.x>=0&&p.x<=1&&p.y>=0&&p.y<=1));
    if(mode==='hidden'){assert.ok(after.samples.every(p=>!p.visible));validBitmap(await canvasMetrics(page));}
    const rendering=await page.evaluate(()=>{const old=performance.now,now=old.call(performance);Object.defineProperty(performance,'now',{configurable:true,value:()=>now});try{capturePhoneScreen();const actual=appState.phone.screen.data;drawGame(now);return {current:actual===gameCanvas.toDataURL('image/png'),hasTrace:appState.game.trace.length>1};}finally{Object.defineProperty(performance,'now',{configurable:true,value:old});}});
    assert.ok(rendering.current&&rendering.hasTrace);
    fs.writeFileSync(path.join(output,`hidden-${entry}-${mode}.png`),Buffer.from(after.data.split(',')[1],'base64'));
    if(mode==='hidden')await page.locator('#show-game').click();validBitmap(await canvasMetrics(page));
    await shot(page,`engine-${entry}-${mode}`);return {...after,data:undefined,rendering};
  });
  let reference;
  for(const mode of ['visible','hidden','reveal'])await test(`P4-06 seeded motion ${mode}`,async page=>{
    if(mode!=='visible')await page.locator('#show-game').click();
    const result=await page.evaluate(async mode=>{
      let seed=12345;const oldRandom=Math.random;Math.random=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296;};
      const e=appState.engine;e.running=true;e.generation++;e.deadline=Infinity;e.startedAt=performance.now();let done=false,revealed=false;const samples=[];
      try{return await new Promise(resolve=>{
        animateMotion(e.generation,{x:.08,y:.27,w:.38,h:.23},()=>{done=true;resolve({samples,final:{...appState.game.pointer},signature});});
        const m=appState.game.motion,signature={points:m.points,duration:m.duration};
        function sample(now){if(done)return;if(mode==='reveal'&&!revealed&&now-m.startedAt>80){$('show-game').click();revealed=true;}samples.push({...appState.game.pointer,visible:gameCanvas.getBoundingClientRect().width>0});requestAnimationFrame(sample);}requestAnimationFrame(sample);
      });}finally{Math.random=oldRandom;e.running=false;e.generation++;clearOwner('engine');}
    },mode);
    assert.ok(result.samples.length>5);assert.ok(result.samples.every(p=>p.x>=0&&p.x<=1&&p.y>=0&&p.y<=1));
    assert.ok(result.final.x>=.08&&result.final.x<=.46&&result.final.y>=.27&&result.final.y<=.5);
    if(reference)assert.deepEqual(result.signature,reference);else reference=result.signature;
    if(mode==='reveal')assert.ok(result.samples.some(p=>p.visible)&&result.samples.some(p=>!p.visible));return result;
  });
  for(const dpr of [1,1.25,1.5,2])await test(`P4-06 hidden resize DPR ${dpr}`,async(page,context)=>{
    const initial=await canvasMetrics(page);validBitmap(initial);await connect(page);await page.locator('#show-game').click();await page.setViewportSize({width:800,height:1100});
    await page.locator('#phone-screen-btn').click();const hidden=await canvasMetrics(page);validBitmap(hidden);assert.deepEqual(hidden.logical,initial.logical);assert.equal(hidden.dom.w,0);
    const cdp=await context.newCDPSession(page),changedDpr=dpr===2?1.5:2;
    await cdp.send('Emulation.setDeviceMetricsOverride',{width:800,height:1100,deviceScaleFactor:changedDpr,mobile:false});
    await page.waitForFunction(value=>lifecycle.canvas.dpr===value,changedDpr);
    await page.locator('#phone-screen-btn').click();const changed=await canvasMetrics(page);validBitmap(changed);assert.equal(changed.dpr,changedDpr);assert.deepEqual(changed.logical,initial.logical);
    await page.locator('#show-game').click();await page.waitForFunction(()=>gameCanvas.width===Math.round(gameCanvas.getBoundingClientRect().width*devicePixelRatio));
    const shown=await canvasMetrics(page);validBitmap(shown);assert.equal(shown.logical.w,shown.dom.w);
    await page.locator('#nav-tasks').click();await page.locator('[data-action="region"]').first().click();await page.locator('#game-canvas').scrollIntoViewIfNeeded();
    const box=await page.locator('#game-canvas').boundingBox();await page.mouse.move(box.x+box.width*.12,box.y+box.height*.3);await page.mouse.down();await page.mouse.move(box.x+box.width*.32,box.y+box.height*.5,{steps:8});await page.mouse.up();
    const region=await page.evaluate(()=>appState.tasks[0].region);assert.ok(Math.abs(region.x-.12)<.01&&Math.abs(region.y-.3)<.01&&Math.abs(region.w-.2)<.01&&Math.abs(region.h-.2)<.01);
    await page.locator('#nav-dashboard').click();await page.locator('#expand-scatter').click();
    const scatter=await page.evaluate(()=>{const canvas=$('scatter-large'),rect=canvas.getBoundingClientRect(),plot=scatterPlotRect(rect.width,rect.height);return {w:rect.width,h:rect.height,bw:canvas.width,bh:canvas.height,ratio:plot.w/plot.h,game:canvasSize(),inside:scatterHit({x:100+7.9,y:100},{x:100,y:100,w:200,h:200},[{x:0,y:0}])!==null,outside:scatterHit({x:100+8.1,y:100},{x:100,y:100,w:200,h:200},[{x:0,y:0}])===null};});
    assert.equal(scatter.bw,Math.round(scatter.w*changedDpr));assert.equal(scatter.bh,Math.round(scatter.h*changedDpr));assert.ok(Math.abs(scatter.ratio-scatter.game.w/scatter.game.h)<1e-9);assert.ok(scatter.inside&&scatter.outside);
    const target=await page.evaluate(()=>{const rect=$('scatter-large').getBoundingClientRect(),plot=scatterPlotRect(rect.width,rect.height);activeStatsScope().points=[{x:.4,y:.5,taskId:'hover-target',name:'悬停坐标回归',at:Date.now()}];drawScatter('scatter-large');return {x:rect.x+plot.x+.4*plot.w,y:rect.y+plot.y+.5*plot.h,localX:plot.x+.4*plot.w,localY:plot.y+.5*plot.h};});
    const hoverState=()=>page.evaluate(()=>{const rect=$('scatter-large').getBoundingClientRect(),plot=scatterPlotRect(rect.width,rect.height),hover=appState.stats.hover;return {hover,hit:scatterHit(hover,plot,activeStatsScope().points)?.taskId||null};});
    await page.mouse.move(target.x+6,target.y);const near=await hoverState();assert.equal(near.hit,'hover-target');assert.ok(Math.abs(near.hover.x-target.localX-6)<1&&Math.abs(near.hover.y-target.localY)<1);
    await shot(page,`scatter-dpr-${dpr}`);await page.mouse.move(target.x+10,target.y);const far=await hoverState();assert.equal(far.hit,null);
    await page.locator('[data-close="scatter-dialog"]').click();await cdp.detach();return {initial,hidden,changed,shown,region,scatter,near,far};
  },{deviceScaleFactor:dpr});
};
const statsRow=(id,matches,clicks,totalScore,name=id)=>({taskId:id,name,matches,clicks,totalScore});
async function makeBackup(page) {return page.evaluate(()=>({format:'GameAutoLite browser demo',version:1,exportedAt:new Date().toISOString(),config:configSnapshot(),stats:statsEnvelope()}));}
async function showHistory(page) {await page.locator('#nav-dashboard').click();await page.locator('[data-mode="history"]').click();}
async function storedState(page) {return page.evaluate(()=>({config:configSnapshot(),stats:statsEnvelope(),configRaw:localStorage.getItem(STORAGE_KEY),statsRaw:localStorage.getItem(STATS_KEY)}));}
async function seedStatsAndReload(page,stats) {
  // 在新文档启动前注入，使统计恢复用例与上一页的状态独立。
  await page.addInitScript(()=>{const seed=sessionStorage.getItem('phase4-stats-seed');if(seed!==null){localStorage.setItem('gameautolite.demo.stats.v1',seed);sessionStorage.removeItem('phase4-stats-seed');}});
  await page.evaluate(raw=>sessionStorage.setItem('phase4-stats-seed',raw),JSON.stringify(stats));await page.reload();
}
async function importObject(page,data,label,success=true) {
  return importSource(page,{name:label+'.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(data),'utf8')},success);
}
async function importSource(page,source,success=true) {
  const previous=await page.evaluate(()=>{cancelUI('toast');$('toast').textContent='';return lifecycle.backup.generation;});
  await page.locator('#backup-file').setInputFiles(source);
  await page.waitForFunction(({previous,prefix})=>lifecycle.backup.generation>previous&&$('backup-file').value===''&&$('toast').textContent.startsWith(prefix),{previous,prefix:success?'演示备份已恢复。':'恢复失败：'});
  return page.locator('#toast').textContent();
}
groups.data=async()=>{
  await test('an interrupted group remains accessible in dashboard details without a match',async page=>{
    await page.locator('#nav-dashboard').click();
    const result=await page.evaluate(()=>{
      startEngine();
      const taskId=appState.tasks[0].id,render=renderDashboard;
      let rebuilds=0;renderDashboard=()=>{rebuilds++;return render();};
      emitEngineEvent('match',{taskId});emitEngineEvent('pointerdown',{taskId});
      const savedNow=Date.now;
      const nextMinute=lifecycle.dashboard.trendMinute+1;
      try{Date.now=()=>nextMinute*60000;renderRuntime(true);renderRuntime();}
      finally{Date.now=savedNow;renderDashboard=render;}
      const advanced=lifecycle.dashboard.trendMinute===nextMinute;
      emitEngineEvent('click',{taskId,point:{x:.2,y:.3}});stopEngine();
      return {advanced,rebuilds,totals:statsTotals()};
    });
    assert.equal(result.rebuilds,0);assert.ok(result.advanced);
    assert.deepEqual(result.totals,{matches:0,clicks:1,totalScore:0});
    assert.equal(await page.locator('#all-matches').textContent(),'查看全部 (1)');
    await page.locator('#all-matches').click();
    assert.equal(await page.locator('#stats-rows tr').count(),1);
    assert.equal(await page.locator('#stats-rows td').nth(2).textContent(),'0');
    assert.equal(await page.locator('#stats-rows td').nth(5).textContent(),'1');
  });
  await test('backup retention limits are disclosed before confirmation and cancellation is lossless',async page=>{
    const before=await storedState(page),backup=await makeBackup(page);
    backup.stats.history.logs=Array.from({length:51},(_,i)=>({at:i,text:String(i)}));
    const prompt=await page.evaluate(async data=>{
      const confirm=window.confirm;let message='';window.confirm=text=>{message=text;return false;};
      try{await importBackup(new File([JSON.stringify(data)],'backup.json'));return message;}
      finally{window.confirm=confirm;}
    },backup);
    assert.match(prompt,/2000.*50/);assert.deepEqual(await storedState(page),before);
    await importObject(page,backup,'accepted-limits');
    assert.deepEqual((await storedState(page)).stats.history.logs,backup.stats.history.logs.slice(1));
  });
  await test('unmatched scans persist periodically without rebuilding hidden dashboard',async page=>{
    await page.evaluate(()=>{
      appState.tasks.forEach(task=>{task.threshold=99;});appState.settings.scanInterval=20;
      startEngine();window.__renders=0;
      const render=renderDashboard;renderDashboard=()=>{window.__renders++;return render();};
    });
    await page.waitForFunction(()=>JSON.parse(localStorage.getItem(STATS_KEY)).session.scans>0,null,{timeout:5000});
    const state=await page.evaluate(()=>{
      const result={renders:window.__renders,scans:appState.stats.session.scans,clicks:appState.engine.runClicks,running:appState.engine.running};
      stopEngine();result.pending=lifecycle.ui.has('stats-save');result.saved=JSON.parse(localStorage.getItem(STATS_KEY)).session.scans;
      return result;
    });
    assert.ok(state.running && state.scans>0);assert.equal(state.clicks,0);assert.equal(state.renders,0);
    assert.equal(state.pending,false);assert.equal(state.saved,state.scans);return state;
  });
  await test('unreadable browser storage survives bootstrap and editing until confirmed recovery',async page=>{
    const backup=await makeBackup(page);
    for(const raw of ['{broken',JSON.stringify({version:2}),JSON.stringify({version:1,tasks:{},history:[],session:[]})]){
      await page.evaluate(value=>{localStorage.setItem(STORAGE_KEY,value);localStorage.setItem(STATS_KEY,value);},raw);
      await page.reload();
      await renameFirst(page,'临时编辑');
      const protectedState=await page.evaluate(()=>{
        persistStats();return {config:localStorage.getItem(STORAGE_KEY),stats:localStorage.getItem(STATS_KEY),
          notices:[$('storage-indicator').textContent,$('stats-storage').textContent]};
      });
      assert.equal(protectedState.config,raw);assert.equal(protectedState.stats,raw);
      for(const notice of protectedState.notices)assert.match(notice,/保留原数据/);
    }
    await importObject(page,backup,'recover-original');
    const restored=await storedState(page);
    assert.deepEqual(JSON.parse(restored.configRaw),backup.config);assert.deepEqual(JSON.parse(restored.statsRaw),backup.stats);
  });
  await test('malformed nested containers preserve the original data and recover usable rows',async page=>{
    const backup=await makeBackup(page);
    backup.stats.history.tasks.old=statsRow('old',1,2,96);
    for(const field of ['tasks','settings','stop']){
      const {config,stats}=structuredClone(backup);
      if(field==='tasks'){config.tasks.push(null);stats.session.tasks=[];}
      if(field==='settings'){config.settings=[];stats.session.logs={};}
      if(field==='stop'){config.stop=[];stats.trendBuckets=[];}
      config.tasks[0].clicks={toString:null};stats.session.scans={toString:null};
      const raw={config:JSON.stringify(config),stats:JSON.stringify(stats)};
      await page.evaluate(raw=>{localStorage.setItem(STORAGE_KEY,raw.config);localStorage.setItem(STATS_KEY,raw.stats);},raw);
      await page.reload();await renameFirst(page,'仅临时修改');
      const actual=await storedState(page);
      assert.equal(actual.configRaw,raw.config);assert.equal(actual.statsRaw,raw.stats);
      assert.equal(actual.config.tasks.length,3);assert.equal(actual.config.tasks[0].clicks,1);
      assert.equal(actual.stats.session.scans,0);assert.deepEqual(actual.stats.history.tasks.old,backup.stats.history.tasks.old);
    }
  });
  await test('confirmed clear and restore retry storage after a temporary write failure',async page=>{
    const backup=await makeBackup(page);
    const failed=await page.evaluate(()=>{
      appState.stats.history.tasks.old={taskId:'old',name:'旧任务',matches:1,clicks:2,totalScore:96};persistStats();
      const write=Storage.prototype.setItem;
      Storage.prototype.setItem=function(key,value){
        if(key===STORAGE_KEY || key===STATS_KEY)throw new DOMException('测试写入受限','QuotaExceededError');
        return write.call(this,key,value);
      };
      try{
        persistConfig();persistStats();clearStats();
        return {notice:$('toast').textContent,raw:JSON.parse(localStorage.getItem(STATS_KEY)).history.tasks.old};
      }finally{Storage.prototype.setItem=write;}
    });
    assert.equal(failed.raw.clicks,2);assert.match(failed.notice,/刷新|未能保存/);
    await page.evaluate(()=>clearStats());
    assert.deepEqual(JSON.parse((await storedState(page)).statsRaw).history.tasks,{});
    backup.config.tasks[0].name='重试恢复';await importObject(page,backup,'retry-save');
    const restored=await storedState(page);
    assert.deepEqual(JSON.parse(restored.configRaw),backup.config);assert.deepEqual(JSON.parse(restored.statsRaw),backup.stats);
  });
  await test('P4-03 business invariants both scopes and unchanged rejected imports',async page=>{
    const base=await makeBackup(page),results=[];
    const cases=[
      ['zero',0,0,0,true],['partial',0,2,0,true],['normal',1,1,98.2,true],['partial plus completed',2,5,196.4,true],
      ['ceiling',3,3,300,true],['roundoff',3,3,300.00000000000006,true],['tiny roundoff',1,1,100.0000000000001,true],
      ['over score',1,1,1000,false],['beyond tolerance',1,1,100.0000000001,false],['zero matches with score',0,2,.01,false],
      ['matches exceed clicks',2,1,100,false],['negative score',1,1,-1,false],['fraction matches',1.5,2,50,false],
      ['string score',1,1,'98.2',false],['string matches','1',2,98.2,false],['boolean clicks',0,true,0,false],['unsafe counts',Number.MAX_SAFE_INTEGER+1,Number.MAX_SAFE_INTEGER+1,0,false]
    ];
    for(const scope of ['history','session'])for(const [label,matches,clicks,totalScore,accepted] of cases){
      const backup=structuredClone(base);backup.stats[scope].tasks={'deleted-task':statsRow('deleted-task',matches,clicks,totalScore,'已删除任务的历史')};
      const before=await storedState(page),toast=await importObject(page,backup,label,accepted);
      if(accepted){const after=await page.evaluate(scope=>GameAutoDemo.getStatsSnapshot()[scope].tasks['deleted-task'],scope);assert.equal(after.matches,matches);assert.equal(after.clicks,clicks);assert.equal(after.totalScore,totalScore);}
      else assert.deepEqual(await storedState(page),before);results.push({scope,label,accepted,toast});
    }return results;
  });
  await test('P4-03 aggregate safe boundary overflow rejection and runtime capacity',async page=>{
    const base=await makeBackup(page),max=Number.MAX_SAFE_INTEGER,results=[];
    for(const scope of ['history','session'])for(const metric of ['counts','score'])for(const accepted of [true,false]){
      const backup=structuredClone(base);
      const count=metric==='score'||accepted?2:3;
      backup.stats[scope].tasks={a:statsRow('a',max-2,max-2,metric==='score'?max-100:0),b:statsRow('b',count,count,metric==='score'?(accepted?100:101):0)};
      const before=await storedState(page);await importObject(page,backup,`aggregate-${scope}-${metric}-${accepted}`,accepted);
      if(!accepted)assert.deepEqual(await storedState(page),before);
      else {const total=await page.evaluate(scope=>statsTotals(appState.stats[scope]),scope);assert.equal(total.matches,max);assert.equal(total.clicks,max);if(metric==='score')assert.equal(total.totalScore,max);results.push({scope,metric,total});}
    }
    const full=structuredClone(base);full.stats.history.tasks={a:statsRow('a',max,max,0)};await importObject(page,full,'full-history');
    await page.locator('#engine-toggle').click();await page.waitForFunction(()=>!appState.engine.running&&$('toast').textContent.includes('安全数值上限'));
    const stopped=await page.evaluate(()=>({totals:statsTotals(appState.stats.history),clicks:appState.engine.runClicks,triggers:appState.engine.runTriggers,timers:lifecycle.engine.timers.size,frames:lifecycle.engine.frames.size}));
    assert.equal(stopped.totals.matches,max);assert.equal(stopped.totals.clicks,max);assert.equal(stopped.clicks,0);assert.equal(stopped.triggers,0);assert.equal(stopped.timers,0);assert.equal(stopped.frames,0);return {results,stopped};
  });
  await test('P4-03 runtime boundary retains partial click and completed score',async page=>{
    const base=await makeBackup(page),max=Number.MAX_SAFE_INTEGER,results=[];
    for(const metric of ['clicks','score']){
      const backup=structuredClone(base);backup.stats.history.tasks={old:metric==='clicks'?statsRow('old',0,max-1,0):statsRow('old',Math.ceil((max-100)/100),Math.ceil((max-100)/100),max-100)};
      await importObject(page,backup,'capacity-'+metric);await configureRun(page);
      if(metric==='score')await page.evaluate(()=>{appState.tasks[0].clicks=1;renderTasks();});
      await page.locator('#engine-toggle').click();await page.waitForFunction(()=>!appState.engine.running&&$('toast').textContent.includes('安全数值上限'));
      const result=await page.evaluate(()=>({session:appState.stats.session,totals:statsTotals(appState.stats.history),pointerDown:appState.game.pointer.down,clicks:appState.engine.runClicks,triggers:appState.engine.runTriggers}));
      assert.equal(result.clicks,1);assert.equal(result.pointerDown,false);
      if(metric==='clicks'){assert.equal(result.totals.clicks,max);assert.equal(result.triggers,0);assert.equal(Object.values(result.session.tasks)[0].totalScore,0);}
      else {assert.equal(result.triggers,1);assert.equal(Object.values(result.session.tasks)[0].totalScore,98.2);assert.equal(result.totals.totalScore,(max-100)+98.2);assert.ok(result.totals.totalScore<=max);}
      results.push({metric,...result});
    }return results;
  });
  await test('P4-03 all historical rows ranking denominators sort search and reload',async page=>{
    const backup=await makeBackup(page);backup.stats.history.tasks={};
    const expected=[];for(let i=0;i<150;i++){const row=statsRow('old-'+i,i+1,(i+1)*(i%4+1),(i+1)*(50+i%49),'历史'+String(i).padStart(3,'0'));backup.stats.history.tasks[row.taskId]=row;expected.push(row);}
    Object.defineProperty(backup.stats.history.tasks,'__proto__',{enumerable:true,value:statsRow('__proto__',1,1,98.2,'原型键历史')});
    await importObject(page,backup,'history-151');await showHistory(page);
    const total=await page.evaluate(()=>({totals:statsTotals(),ranking:rankedDisplayRows(activeStatsScope(),'matches'),polluted:({}).matches}));
    assert.equal(total.polluted,undefined);assert.equal(total.ranking.rows.length,6);assert.equal(total.ranking.all.length,151);
    assert.equal(total.totals.matches,expected.reduce((n,r)=>n+r.matches,1));assert.equal(total.totals.clicks,expected.reduce((n,r)=>n+r.clicks,1));
    assert.equal(total.ranking.rows[5].matches,expected.slice(0,145).reduce((n,r)=>n+r.matches,1));
    await page.locator('#all-matches').click();assert.equal(await page.locator('#stats-rows tr').count(),151);
    const sortEvidence=[];
    for(const sort of ['matches','clicks','score','ratio']){
      await page.locator('#stats-sort').selectOption(sort);
      const ordered=await page.locator('#stats-rows tr').evaluateAll(els=>els.map(el=>el.dataset.taskId));
      const source=Object.values(backup.stats.history.tasks).map(r=>({...r,score:r.totalScore/r.matches,ratio:r.clicks/r.matches}));
      const keys={matches:['matches','totalScore'],clicks:['clicks','matches'],score:['score','matches','clicks'],ratio:['ratio','clicks','matches']}[sort];
      source.sort((a,b)=>{for(const k of keys)if(a[k]!==b[k])return b[k]-a[k];return a.taskId.localeCompare(b.taskId);});
      assert.deepEqual(ordered,source.map(r=>r.taskId));await page.locator('#stats-search').fill('历史149');
      assert.equal(await page.locator('#stats-rows tr').count(),1);assert.equal((await page.locator('#stats-rows tr td').first().innerText()).trim(),String(source.findIndex(r=>r.taskId==='old-149')+1));
      sortEvidence.push({sort,first:ordered[0],searchRank:source.findIndex(r=>r.taskId==='old-149')+1});await page.locator('#stats-search').fill('');
    }
    await shot(page,'history-151');await page.locator('[data-close="stats-dialog"]').click();await page.reload();
    const reloaded=JSON.parse(await page.evaluate(()=>JSON.stringify({tasks:appState.stats.history.tasks,totals:statsTotals(appState.stats.history)})));assert.equal(Object.keys(reloaded.tasks).length,151);assert.deepEqual(reloaded.tasks,backup.stats.history.tasks);assert.deepEqual(reloaded.totals,total.totals);return {totals:total.totals,sortEvidence,count:151};
  });
  await test('P4-03 P4-07 corrupted storage retains valid deleted history and dates',async page=>{
    const backup=await makeBackup(page),scope=backup.stats.history;
    scope.tasks={deleted:statsRow('deleted',2,5,196.4,'已删除任务'),partial:statsRow('partial',0,3,0),bad:statsRow('bad',1,1,1000),bad2:statsRow('bad2',0,2,.1)};
    scope.logs=[{at:0,text:'零时间'},{at:8640000000000000,text:'合法上界'},{at:8640000000000001,text:'非法日期'},{at:'1700000000000',text:'错误类型'},{text:'缺失时间'}];
    scope.points=scope.logs.map(log=>({x:.2,y:.3,taskId:'deleted',name:'已删除任务',at:log.at}));
    await seedStatsAndReload(page,backup.stats);
    const loaded=await page.evaluate(()=>({history:appState.stats.history,raw:JSON.parse(localStorage.getItem(STATS_KEY))}));
    assert.deepEqual(Object.keys(loaded.history.tasks),['deleted','partial']);assert.deepEqual(loaded.history.tasks.deleted,scope.tasks.deleted);assert.deepEqual(loaded.history.tasks.partial,scope.tasks.partial);
    assert.deepEqual(loaded.history.logs.map(l=>l.at),[0,8640000000000000]);assert.equal(loaded.history.points.length,2);assert.equal(loaded.raw.history.logs.length,2);
    const overflow=structuredClone(backup.stats);overflow.history.tasks={deleted:statsRow('deleted',2,5,196.4),overflow:statsRow('overflow',Number.MAX_SAFE_INTEGER,Number.MAX_SAFE_INTEGER,0)};
    await seedStatsAndReload(page,overflow);
    const safe=await page.evaluate(()=>({tasks:appState.stats.history.tasks,totals:statsTotals(appState.stats.history)}));assert.deepEqual(Object.keys(safe.tasks),['deleted']);assert.equal(safe.totals.matches,2);assert.equal(safe.totals.clicks,5);return {loaded:loaded.history,safe};
  });
  await test('P4-07 Date boundaries import reject preserve and real reload',async page=>{
    const base=await makeBackup(page),results=[];
    for(const kind of ['logs','points'])for(const scope of ['history','session'])for(const at of [0,.5,1700000000000,8640000000000000,8640000000000001,Number.MAX_SAFE_INTEGER,-1,'1700000000000',null]){
      const backup=structuredClone(base),accepted=typeof at==='number'&&at>=0&&at<=8640000000000000;
      backup.stats[scope][kind]=kind==='logs'?[{at:1700000000000,text:'正常前置流水'},{at,text:'日期边界'}]:[{at,x:.2,y:.3,taskId:'deleted',name:'历史点位'}];
      const before=await storedState(page);await importObject(page,backup,`date-${kind}-${scope}`,accepted);
      if(!accepted)assert.deepEqual(await storedState(page),before);
      else {await page.reload();const saved=await page.evaluate(({scope,kind})=>GameAutoDemo.getStatsSnapshot()[scope][kind],{scope,kind});assert.ok(saved.some(row=>row.at===at));
        if(kind==='logs'){await page.locator('#nav-dashboard').click();await page.locator(`[data-mode="${scope==='history'?'history':'session'}"]`).click();await page.locator('#copy-logs').click();const copied=await page.evaluate(()=>window.__copies.at(-1));assert.ok(copied.includes(new Date(at).toISOString()));assert.ok(copied.includes('正常前置流水'));}}
      results.push({kind,scope,at,accepted});
    }return results;
  });
  await test('P4-07 invalid in-memory log does not block whole display or copy',async page=>{
    await showHistory(page);await page.evaluate(()=>{appState.stats.history.logs=[{at:1700000000000,text:'正常日志'},{at:8640000000000001,text:'坏日期仍保留文本'},{at:NaN,text:'非数字日期文本'}];renderDashboard();});
    const display=await page.locator('#dashboard-logs').innerText();assert.ok(!display.includes('Invalid Date'));assert.ok(display.includes('[时间无效]')&&display.includes('坏日期仍保留文本'));
    await page.locator('#copy-logs').click();const copied=await page.evaluate(()=>window.__copies.at(-1));assert.equal(copied.split('\n').length,3);assert.ok(copied.includes('2023-11-14T22:13:20.000Z 正常日志'));assert.ok(copied.includes('[时间无效] 坏日期仍保留文本'));await shot(page,'date-output-defense');return {display,copied};
  });
};
async function fillNumber(locator,value) {await locator.fill(String(value));await locator.press('Tab');}
async function dragRegion(page,rect) {
  await page.locator('#game-canvas').scrollIntoViewIfNeeded();const box=await page.locator('#game-canvas').boundingBox();
  await page.mouse.move(box.x+box.width*rect.x,box.y+box.height*rect.y);await page.mouse.down();await page.mouse.move(box.x+box.width*(rect.x+rect.w),box.y+box.height*(rect.y+rect.h),{steps:8});await page.mouse.up();
}
groups.integration=async()=>{
  await test('deleting the only stop target requires confirmation to run without limits',async page=>{
    const result=await page.evaluate(()=>{
      const id=appState.tasks[0].id,confirm=window.confirm,prompts=[];
      Object.assign(appState.stop,{enabled:true,countEnabled:true,taskId:id});taskAction('delete',id);
      window.confirm=message=>{prompts.push(message);return prompts.length===2;};
      try{
        const canceled=startEngine(),running=appState.engine.running,accepted=startEngine();
        stopEngine();appState.stop.countEnabled=true;
        const invalid=startEngine();
        return {prompts,canceled,running,accepted,invalid,phase:appState.engine.phase};
      }finally{window.confirm=confirm;}
    });
    assert.equal(result.prompts.length,2);assert.match(result.prompts[0],/无停止条件/);
    assert.equal(result.canceled,false);assert.equal(result.running,false);assert.equal(result.accepted,true);
    assert.equal(result.invalid,false);assert.equal(result.phase,'invalid-stop');
  });
  await test('integration configuration remote count stop statistics real download restore reload',async page=>{
    const id=await renameFirst(page,'集成验收任务');const card=page.locator(`[data-task-id="${id}"]`);
    const ids=await page.evaluate(()=>appState.tasks.slice(1).map(t=>t.id));for(const otherId of ids)await page.locator(`[data-task-id="${otherId}"] [data-field="enabled"]`).uncheck();
    await card.locator('[data-field="threshold"]').focus();await page.keyboard.press('End');await card.locator('[data-action="test"]').click();assert.ok(await card.locator('[data-action="test"]').evaluate(el=>el.classList.contains('fail')));
    await card.locator('[data-field="threshold"]').focus();await page.keyboard.press('ArrowLeft');await card.locator('[data-action="test"]').click();assert.ok(await card.locator('[data-action="test"]').evaluate(el=>el.classList.contains('pass')));
    await card.locator('[data-action="roi"]').click();await dragRegion(page,{x:.04,y:.2,w:.46,h:.35});
    const roi=await page.evaluate(id=>({enabled:taskById(id).roiEnabled,rect:taskById(id).roi}),id);assert.equal(roi.enabled,true);assert.ok(Math.abs(roi.rect.x-.04)<.01&&Math.abs(roi.rect.y-.2)<.01&&Math.abs(roi.rect.w-.46)<.01&&Math.abs(roi.rect.h-.35)<.01);
    await card.locator('[data-action="region"]').click();await dragRegion(page,{x:.12,y:.31,w:.25,h:.14});
    for(const key of ['delayMin','delayMax','cooldownMin','cooldownMax'])await fillNumber(card.locator(`[data-field="${key}"]`),0);await fillNumber(card.locator('[data-field="clicks"]'),2);
    await copyOriginal(page,id);const copyId=await page.locator('#task-list [data-task-id]').nth(1).getAttribute('data-task-id');await page.locator(`[data-task-id="${copyId}"] [data-field="enabled"]`).uncheck();
    await page.locator('#nav-stop').click();await page.locator('#stop-enabled').check();await page.locator('#stop-count-enabled').check();await page.locator('#stop-task').selectOption(id);await fillNumber(page.locator('#stop-count'),2);
    await page.locator('#nav-settings').click();await page.locator('#move-speed').selectOption({label:'2.0X'});await page.locator('#click-speed').selectOption({label:'2.0X'});await fillNumber(page.locator('#scan-interval'),0);
    const config=await page.evaluate(()=>configSnapshot());await page.reload();assert.deepEqual(await page.evaluate(()=>configSnapshot()),config);
    await connect(page);assert.equal(await page.evaluate(()=>'trendBaseline' in appState.stats),false);
    await page.evaluate(()=>{window.__engineEvents=[];GameAutoDemo.subscribe(event=>window.__engineEvents.push(event.type));});
    await page.locator('#phone-toggle').click();
    const running=await page.evaluate(()=>({locked:$('add-task').disabled&&[...document.querySelectorAll('[data-field]')].every(el=>el.disabled),lines:$('status-panel').children.length,nav:[...document.querySelectorAll('[data-page]')].every(el=>!el.disabled)}));assert.ok(running.locked&&running.nav);assert.equal(running.lines,3);
    for(const nav of ['tasks','stop','settings','remote','dashboard'])await page.locator('#nav-'+nav).click();
    await page.waitForFunction(()=>appState.engine.phase==='stopped-count');
    const complete=await page.evaluate(()=>({runtime:getRuntimeSnapshot(),phone:appState.phone.snapshot,session:statsTotals(appState.stats.session),history:statsTotals(appState.stats.history),events:window.__engineEvents,phoneTimers:lifecycle.phone.timers.size,engineTimers:lifecycle.engine.timers.size,engineFrames:lifecycle.engine.frames.size,unlocked:!$('add-task').disabled,stopCard:!$('stop-card').hidden}));
    assert.equal(complete.runtime.clicks,4);assert.equal(complete.runtime.triggers,2);assert.deepEqual(complete.session,{matches:2,clicks:4,totalScore:196.4});assert.deepEqual(complete.history,complete.session);assert.equal(complete.phone.triggers,2);assert.equal(complete.phone.clicks,4);assert.equal(complete.phoneTimers,1);assert.equal(complete.engineTimers,0);assert.equal(complete.engineFrames,0);assert.ok(complete.unlocked&&complete.stopCard);assert.equal(complete.events.filter(e=>e==='click').length,4);assert.equal(complete.events.filter(e=>e==='task-complete').length,2);
    await page.locator('#phone-screen-btn').click();assert.ok(await page.locator('#phone-screen').isVisible());
    await showHistory(page);await page.locator('#copy-logs').click();assert.ok((await page.evaluate(()=>window.__copies.at(-1))).includes('完整触发 2 击'));
    const expected=await makeBackup(page),downloadPromise=page.waitForEvent('download');await page.locator('#export-backup').click();const download=await downloadPromise;assert.equal(await download.failure(),null);
    const backupPath=path.join(output,'integration-backup.json');await download.saveAs(backupPath);const disk=JSON.parse(fs.readFileSync(backupPath,'utf8'));assert.equal(disk.format,expected.format);assert.equal(disk.version,expected.version);assert.ok(Number.isFinite(Date.parse(disk.exportedAt)));assert.deepEqual(disk.config,expected.config);assert.deepEqual(disk.stats,expected.stats);
    await page.locator('#phone-toggle').click();await page.waitForFunction(()=>appState.engine.runTriggers>=1);await page.locator('#phone-toggle').click();await page.waitForFunction(()=>!appState.engine.running);
    await page.locator('#nav-tasks').click();await renameFirst(page,'待恢复临时名称');await importSource(page,backupPath);
    assert.deepEqual(await page.evaluate(()=>configSnapshot()),expected.config);assert.deepEqual(await page.evaluate(()=>statsEnvelope()),expected.stats);await page.reload();
    assert.deepEqual(await page.evaluate(()=>configSnapshot()),expected.config);assert.deepEqual(await page.evaluate(()=>statsEnvelope()),expected.stats);
    await showHistory(page);await shot(page,'integration-restored');return {running,complete,download:{file:backupPath,bytes:fs.statSync(backupPath).size},restored:true};
  });
  await test('integration timed stop auto minimize F8 and remote manual cancellation',async page=>{
    const card=page.locator('#task-list [data-task-id]').first();await fillNumber(card.locator('[data-field="delayMin"]'),3000);await fillNumber(card.locator('[data-field="delayMax"]'),3000);
    await page.locator('#nav-stop').click();await page.locator('#stop-enabled').check();await page.locator('#stop-time-enabled').check();await fillNumber(page.locator('#stop-minutes'),.01);
    await page.locator('#nav-settings').click();await page.locator('#auto-minimize').check();await page.locator('#auto-minimize').blur();
    await page.keyboard.press('F8');assert.ok(await page.locator('#app-window').evaluate(el=>el.classList.contains('minimized')));
    await page.waitForFunction(()=>appState.engine.phase==='stopped-time');assert.ok(!(await page.locator('#app-window').evaluate(el=>el.classList.contains('minimized'))));
    const timed=await page.evaluate(()=>({runtime:getRuntimeSnapshot(),totals:statsTotals(appState.stats.session),timers:lifecycle.engine.timers.size,frames:lifecycle.engine.frames.size}));assert.equal(timed.runtime.clicks,0);assert.equal(timed.runtime.triggers,0);assert.equal(timed.timers,0);assert.equal(timed.frames,0);
    await page.locator('#nav-stop').click();await page.locator('#stop-enabled').uncheck();await connect(page);await page.locator('#phone-toggle').click();await page.locator('#phone-toggle').click();
    const stopped=await page.evaluate(()=>({running:appState.engine.running,timers:lifecycle.engine.timers.size,frames:lifecycle.engine.frames.size,down:appState.game.pointer.down,unlocked:!$('add-task').disabled}));assert.deepEqual(stopped,{running:false,timers:0,frames:0,down:false,unlocked:true});
    await page.waitForTimeout(450);assert.equal(await page.evaluate(()=>appState.engine.runClicks),0);return {timed,stopped};
  });
  await test('integration hover colors floating mutex test-btn focus rename stats sync and modal keys',async page=>{
    await page.locator('#engine-toggle').hover();
    assert.equal(await page.locator('#engine-toggle').evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(67, 160, 71)');
    await page.locator('[data-action="test"]').first().click();
    const nameInput=page.locator('#task-list input[data-field="name"]').first();
    await nameInput.focus();await page.waitForTimeout(2150);
    assert.equal(await page.evaluate(()=>document.activeElement?.dataset?.field),'name');
    assert.equal((await page.locator('[data-action="test"]').first().innerText()).trim(),'测试识别');
    await page.locator('#nav-settings').click();
    assert.equal(await page.locator('#floating-always').isDisabled(),false);
    await page.locator('#floating-always').check();
    assert.equal(await page.locator('#floating-enabled').isChecked(),false);
    assert.equal(await page.locator('#floating-panel').isHidden(),false);
    await configureRun(page);await page.locator('#engine-toggle').click();
    await page.locator('#engine-toggle').hover();
    assert.equal(await page.locator('#engine-toggle').evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(239, 83, 80)');
    await page.waitForFunction(()=>appState.engine.phase==='stopped-count');
    await page.locator('#nav-tasks').click();await renameFirst(page,'改名后同步看板');
    await page.locator('#nav-dashboard').click();
    assert.ok((await page.locator('#rank-matches').innerText()).includes('改名后同步看板'));
    await page.locator('#nav-tasks').click();await page.locator('[data-action="region"]').first().click();
    assert.ok(await page.locator('#import-backup').isDisabled());
    await page.locator('#nav-dashboard').click();await page.locator('#expand-scatter').click();
    assert.equal(await page.evaluate(()=>$('scatter-dialog').open),true);
    await page.keyboard.press('F8');assert.equal(await page.evaluate(()=>appState.engine.running),false);
    await page.keyboard.press('Escape');
    assert.deepEqual(await page.evaluate(()=>({dialog:$('scatter-dialog').open,selecting:!!appState.ui.selection})),{dialog:false,selecting:true});
    await page.keyboard.press('Escape');assert.equal(await page.evaluate(()=>!!appState.ui.selection),false);
    assert.ok(await page.locator('#import-backup').isEnabled());
    return {ok:true};
  });
  await test('integration clear stats resets both scopes and empty trend and persists',async page=>{
    await configureRun(page);await connect(page);await page.locator('#engine-toggle').click();
    await page.locator('#nav-dashboard').click();assert.equal(await page.locator('#clear-stats').isDisabled(),true);
    assert.ok(await page.locator('#import-backup').isDisabled());
    await page.waitForFunction(()=>appState.engine.phase==='stopped-count');
    assert.ok(await page.locator('#import-backup').isEnabled());
    assert.equal(await page.evaluate(()=>{
      drawTrend();const canvas=$('trend-canvas'),before=canvas.toDataURL(),clock=Date.now;
      try{Date.now=()=>clock()+3600000;drawTrend();return before===canvas.toDataURL();}finally{Date.now=clock;}
    }),true);
    assert.equal(await page.locator('#clear-stats').isDisabled(),false);
    assert.equal(await page.evaluate(()=>'trendBaseline' in appState.stats),false);
    await page.locator('#clear-stats').click();
    const after=await page.evaluate(()=>({session:statsTotals(appState.stats.session),history:statsTotals(appState.stats.history),buckets:appState.stats.trendBuckets,phoneTriggers:$('phone-triggers').textContent}));
    assert.deepEqual(after.session,{matches:0,clicks:0,totalScore:0});assert.deepEqual(after.history,{matches:0,clicks:0,totalScore:0});
    assert.deepEqual(after.buckets,{});assert.equal(after.phoneTriggers,'0');
    await page.reload();const reloaded=await page.evaluate(()=>({session:statsTotals(appState.stats.session),history:statsTotals(appState.stats.history)}));
    assert.deepEqual(reloaded.session,{matches:0,clicks:0,totalScore:0});assert.deepEqual(reloaded.history,{matches:0,clicks:0,totalScore:0});
    return after;
  });
  await test('integration reset demo restores default tasks settings and stats and persists across reload',async page=>{
    await configureRun(page);await page.locator('#engine-toggle').click();
    await page.waitForFunction(()=>appState.engine.phase==='stopped-count');
    await page.locator('#nav-tasks').click();
    for(let i=0;i<3;i++)await page.locator('[data-action="delete"]').first().click();
    await page.locator('#nav-settings').click();
    await page.locator('#scan-interval').fill('555');await page.locator('#scan-interval').press('Tab');
    await page.reload();
    const dirty=await page.evaluate(()=>({tasks:appState.tasks.length,scan:appState.settings.scanInterval,history:statsTotals(appState.stats.history)}));
    assert.equal(dirty.tasks,0);assert.equal(dirty.scan,555);assert.ok(dirty.history.matches>0);
    await page.evaluate(()=>{window.__origConfirm=window.confirm;window.confirm=()=>false;});
    await page.locator('#reset-demo').click();
    const canceled=await page.evaluate(()=>({tasks:appState.tasks.length,scan:appState.settings.scanInterval,matches:statsTotals(appState.stats.history).matches}));
    assert.deepEqual(canceled,{tasks:0,scan:555,matches:dirty.history.matches});
    await page.evaluate(()=>{window.confirm=window.__origConfirm;});
    await page.locator('#reset-demo').click();
    const reset=await page.evaluate(()=>({names:appState.tasks.map(t=>t.name),scan:appState.settings.scanInterval,stopTaskId:appState.stop.taskId,firstId:appState.tasks[0]?.id,session:statsTotals(appState.stats.session),history:statsTotals(appState.stats.history)}));
    assert.deepEqual(reset.names,['任务1','任务2','任务3']);assert.equal(reset.scan,200);assert.equal(reset.stopTaskId,reset.firstId);
    assert.deepEqual(reset.session,{matches:0,clicks:0,totalScore:0});assert.deepEqual(reset.history,{matches:0,clicks:0,totalScore:0});
    await page.locator('#engine-toggle').click();await page.waitForFunction(()=>appState.engine.running);
    assert.equal(await page.locator('#reset-demo').isDisabled(),true);
    await page.locator('#engine-toggle').click();await page.waitForFunction(()=>!appState.engine.running);
    assert.equal(await page.locator('#reset-demo').isDisabled(),false);
    await page.reload();
    const reloaded=await page.evaluate(()=>({names:appState.tasks.map(t=>t.name),scan:appState.settings.scanInterval,stopTaskId:appState.stop.taskId,firstId:appState.tasks[0]?.id}));
    assert.deepEqual(reloaded.names,['任务1','任务2','任务3']);assert.equal(reloaded.scan,200);assert.equal(reloaded.stopTaskId,reloaded.firstId);
    return {dirty,canceled,reset,reloaded};
  });
};
groups.experience=async()=>{
  await test('a deadline reached during final click bookkeeping preserves the completed trigger',async page=>{
    await page.evaluate(()=>{
      appState.settings.scanInterval=10000;Object.assign(appState.stop,{enabled:true,timeEnabled:true});
      startEngine();const task=appState.tasks[0];
      GameAutoDemo.subscribe(event=>{if(event.type==='click')appState.engine.deadline=0;});
      performClick(appState.engine.generation,task,task.region,{score:96},0);
    });
    await page.waitForFunction(()=>!appState.engine.running);
    const result=await page.evaluate(()=>({phase:appState.engine.phase,totals:statsTotals(),saved:JSON.parse(localStorage.getItem(STATS_KEY)).session}));
    assert.equal(result.phase,'stopped-time');assert.deepEqual(result.totals,{matches:1,clicks:1,totalScore:96});
    assert.equal(result.saved.settled,true);assert.equal(Object.values(result.saved.tasks)[0].matches,1);
  });
  for(const prefix of ['delay','cooldown'])await test(`experience sequential ${prefix} input keeps the untouched minimum`,async page=>{
    await page.evaluate(prefix=>{const task=appState.tasks[0];task[prefix+'Min']=prefix==='delay'?200:400;task[prefix+'Max']=prefix==='delay'?500:800;renderTasks();},prefix);
    const expectedMin=prefix==='delay'?200:400,card=page.locator('#task-list [data-task-id]').first(),maximum=card.locator(`[data-field="${prefix}Max"]`),minimum=card.locator(`[data-field="${prefix}Min"]`);
    await maximum.fill('');const checkpoints=[];
    for(const character of '1500'){await maximum.pressSequentially(character);const value=await minimum.inputValue();assert.equal(value,String(expectedMin),'a draft keystroke must not edit the paired field');checkpoints.push({typed:await maximum.inputValue(),minimum:value});}
    await maximum.press('Tab');
    const committed=await page.evaluate(prefix=>({min:appState.tasks[0][prefix+'Min'],max:appState.tasks[0][prefix+'Max']}),prefix);
    assert.deepEqual(committed,{min:expectedMin,max:1500});assert.equal(await minimum.inputValue(),String(expectedMin));
    await minimum.fill('');await minimum.pressSequentially('1600');await minimum.press('F8');await page.waitForFunction(()=>appState.engine.running);
    const started=await page.evaluate(prefix=>({min:appState.tasks[0][prefix+'Min'],max:appState.tasks[0][prefix+'Max']}),prefix);
    assert.deepEqual(started,{min:1600,max:1600},'F8 must commit and normalize the active numeric field before starting');
    await page.keyboard.press('F8');await page.waitForFunction(()=>!appState.engine.running);return {checkpoints,committed,started};
  });
  await test('experience successful click uses cooldown without an extra scan interval',async page=>{
    const result=await page.evaluate(()=>{
      const saved={engineLater,engineIsCurrent,emitEngineEvent,renderRuntime,scanNext,randomBetween},queue=[],events=[],delays=[];
      try{
        engineLater=(generation,delay,callback)=>{delays.push(delay);queue.push(callback);return queue.length;};engineIsCurrent=()=>true;renderRuntime=()=>{};randomBetween=(min,max)=>min;
        emitEngineEvent=type=>events.push(type);scanNext=()=>events.push('next-scan');
        const task=appState.tasks[0];Object.assign(task,{clicks:1,cooldownMin:0,cooldownMax:0});appState.settings.scanInterval=10000;appState.stop.enabled=false;
        Object.assign(appState.engine,{running:true,generation:1,runClicks:0,runTriggers:0,taskCounts:{}});
        performClick(1,task,task.region,{score:98.2},0);let callbacks=0;while(queue.length&&callbacks++<10)queue.shift()();
        return {delays,events,clicks:appState.engine.runClicks,triggers:appState.engine.runTriggers,pending:queue.length};
      }finally{appState.engine.running=false;({engineLater,engineIsCurrent,emitEngineEvent,renderRuntime,scanNext,randomBetween}=saved);}
    });
    assert.equal(result.clicks,1);assert.equal(result.triggers,1);assert.deepEqual(result.events,['pointerdown','click','task-complete','next-scan']);assert.equal(result.pending,0);
    assert.ok(result.delays.length>=2);assert.ok(result.delays.every(delay=>delay<10000));assert.ok(result.delays.slice(1).every(delay=>delay<=16),'only the configured zero cooldown and a browser scheduling yield may follow a click');return result;
  });
  await test('experience a fresh run clears real trend buckets and has no invented baseline',async page=>{
    await page.evaluate(()=>{appState.stats.trendBuckets={[Math.floor(Date.now()/60000)]:7};appState.settings.scanInterval=10000;renderSettings();});
    assert.equal(await page.evaluate(()=>'trendBaseline' in appState.stats),false);
    await page.locator('#engine-toggle').click();await page.waitForFunction(()=>appState.engine.running);
    const started=await page.evaluate(()=>({totals:statsTotals(appState.stats.session),buckets:{...appState.stats.trendBuckets}}));
    assert.deepEqual(started.totals,{matches:0,clicks:0,totalScore:0});assert.deepEqual(started.buckets,{});
    await page.locator('#engine-toggle').click();return started;
  });
  await test('experience backup restore and reload keep dashboard sandbox and phone in one session',async page=>{
    const backup=await makeBackup(page),id=backup.config.tasks[0].id,name=backup.config.tasks[0].name,at=Date.now();
    for(const scope of [backup.stats.session,backup.stats.history])Object.assign(scope,{id:'run-restored-experience',tasks:{[id]:statsRow(id,84,108,8248.8,name)},runMs:60000,scans:120,costMs:2232,runs:1,lastSequence:4,settled:true,points:[],logs:[{at,text:'已保存会话'}]});
    backup.stats.trendBuckets={[Math.floor(at/60000)]:84};await connect(page);
    await page.evaluate(()=>{Object.assign(appState.engine,{runTriggers:3,runClicks:5,elapsedMs:9000,phase:'stopped-count',detail:{name:'旧会话',count:3},stopReason:{type:'count',text:'旧会话已停止'}});renderRuntime();refreshPhone();});
    const read=()=>page.evaluate(()=>({runtime:getRuntimeSnapshot(),totals:statsTotals(appState.stats.session),phone:appState.phone.snapshot,kpi:{duration:$('kpi-duration').textContent,matches:$('kpi-matches').textContent,clicks:$('kpi-clicks').textContent},live:{duration:$('live-duration').textContent,triggers:$('live-triggers').textContent,clicks:$('live-clicks').textContent},phoneDuration:$('phone-duration').textContent,phoneTriggers:$('phone-triggers').textContent,stopCard:!$('stop-card').hidden}));
    const verify=result=>{assert.equal(result.runtime.triggers,84);assert.equal(result.runtime.clicks,108);assert.equal(result.runtime.elapsedMs,60000);assert.equal(result.runtime.stopReason,null);assert.equal(result.totals.matches,84);assert.equal(result.totals.clicks,108);assert.deepEqual(result.kpi,{duration:'00:01:00',matches:'84 次',clicks:'108 次'});assert.deepEqual(result.live,{duration:'01:00',triggers:'84',clicks:'108'});assert.equal(result.phone.triggers,84);assert.equal(result.phone.clicks,108);assert.equal(result.phone.elapsedMs,60000);assert.equal(result.phoneDuration,'00:01:00');assert.equal(result.phoneTriggers,'84');assert.equal(result.stopCard,false);};
    await importObject(page,backup,'restored-session');const restored=await read();verify(restored);
    await page.reload();await connect(page);const reloaded=await read();verify(reloaded);return {restored,reloaded};
  });
  await test('experience historical view offers the same chart availability as desktop',async page=>{
    await page.locator('#nav-dashboard').click();assert.ok(await page.locator('#scatter-card').isVisible());assert.ok(await page.locator('#trend-card').isVisible());
    await page.locator('[data-mode="history"]').click();assert.ok(await page.locator('#scatter-card').isHidden());assert.ok(await page.locator('#trend-card').isHidden());assert.ok(await page.locator('#history-click-card').isVisible());assert.ok(await page.locator('#backup-card').isVisible());assert.equal(await page.evaluate(()=>$('scatter-dialog').open),false);
    await page.locator('[data-mode="session"]').click();assert.ok(await page.locator('#scatter-card').isVisible());assert.ok(await page.locator('#trend-card').isVisible());assert.ok(await page.locator('#history-click-card').isHidden());return {historyChartsHidden:true,sessionChartsRestored:true};
  });
  await test('experience task controls dashboard order and narrow viewports match the product',async page=>{
    const toolbar=page.locator('#task-list [data-task-id]').first().locator('.image-toolbar');
    const buttons=await toolbar.locator('[data-action="upload"],[data-action="capture"],[data-action="test"]').evaluateAll(elements=>elements.map(el=>{const r=el.getBoundingClientRect();return {action:el.dataset.action,top:r.top,bottom:r.bottom};}));
    assert.equal(buttons.length,3);assert.ok(Math.max(...buttons.map(b=>b.top))-Math.min(...buttons.map(b=>b.top))<3);
    assert.ok(await page.evaluate(()=>!!($('task-list').compareDocumentPosition($('add-task'))&Node.DOCUMENT_POSITION_FOLLOWING)));
    await page.locator('#nav-dashboard').click();
    const dashboard=await page.evaluate(()=>{const rank=$('rank-matches').closest('.card').getBoundingClientRect(),trend=$('trend-card').getBoundingClientRect(),scatter=$('scatter-card').getBoundingClientRect();return {rankBottom:rank.bottom,trendTop:trend.top,scatterTop:scatter.top,trendRight:trend.right,scatterLeft:scatter.left};});
    assert.ok(dashboard.rankBottom<=dashboard.trendTop);assert.ok(Math.abs(dashboard.trendTop-dashboard.scatterTop)<3);assert.ok(dashboard.trendRight<=dashboard.scatterLeft);
    const viewports=[];for(const width of [1440,800,550,390]){await page.setViewportSize({width,height:1100});for(const tab of ['tasks','dashboard','remote']){await page.locator('#nav-'+tab).click();const measured=await page.evaluate(()=>({viewport:document.documentElement.clientWidth,page:document.documentElement.scrollWidth,content:$('page-scroll').clientWidth,contentScroll:$('page-scroll').scrollWidth}));assert.ok(measured.page<=measured.viewport+1,`${width}px ${tab}: page overflow`);assert.ok(measured.contentScroll<=measured.content+1,`${width}px ${tab}: content overflow`);viewports.push({width,tab,...measured});}}
    return {buttons,dashboard,viewports};
  });
  await test('experience image picker uses built-in samples and cancellation preserves the task',async page=>{
    await page.locator('#add-task').click();const card=page.locator('#task-list [data-task-id]').last(),id=await card.getAttribute('data-task-id');
    const initial=await page.evaluate(id=>JSON.parse(JSON.stringify(taskById(id))),id);assert.equal(initial.targetId,'');assert.equal(initial.region,null);
    await card.locator('[data-action="upload"]').click();assert.equal(await page.locator('#image-samples [data-image-target]').count(),3);assert.ok((await page.locator('#image-dialog').innerText()).includes('内置图片'));
    await page.keyboard.press('F8');assert.equal(await page.evaluate(()=>appState.engine.running),false);await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(()=>$('image-dialog').open),false);assert.deepEqual(await page.evaluate(id=>taskById(id),id),initial);
    await card.locator('[data-action="upload"]').click();await page.locator('#image-samples [data-image-target="dungeon"]').click();
    const chosen=await page.evaluate(id=>({targetId:taskById(id).targetId,region:taskById(id).region,expected:targetById('dungeon').rect,configured:isConfigured(taskById(id))}),id);
    assert.equal(await page.evaluate(()=>$('image-dialog').open),false);assert.equal(chosen.targetId,'dungeon');assert.deepEqual(chosen.region,chosen.expected);assert.equal(chosen.configured,true);assert.equal(await card.locator('.target-thumb').getAttribute('title'),'日常副本');
    await card.locator('[data-action="test"]').click();assert.ok((await card.locator('[data-action="test"]').innerText()).includes('95.4%'));
    const saved=await page.evaluate(id=>JSON.parse(JSON.stringify(taskById(id))),id);await page.reload();assert.deepEqual(await page.evaluate(id=>taskById(id),id),saved);return {initial,chosen,saved};
  });
  await test('experience screenshot capture retries incomplete targets and cancels without replacing an image',async page=>{
    const card=page.locator('#task-list [data-task-id]').first(),id=await card.getAttribute('data-task-id'),before=await page.evaluate(id=>JSON.parse(JSON.stringify(taskById(id))),id);
    await card.locator('[data-action="capture"]').click();await dragRegion(page,{x:.12,y:.31,w:.13,h:.08});
    const incomplete=await page.evaluate(id=>({kind:appState.ui.selection?.kind,start:appState.ui.selection?.start,pointerId:appState.ui.selection?.pointerId,task:taskById(id),toast:$('toast').textContent}),id);
    assert.equal(incomplete.kind,'capture');assert.equal(incomplete.start,null);assert.equal(incomplete.pointerId,null);assert.ok(incomplete.toast.includes('完整框住'));assert.deepEqual(incomplete.task,before);
    await page.keyboard.press('Escape');assert.equal(await page.evaluate(()=>appState.ui.selection),null);assert.deepEqual(await page.evaluate(id=>taskById(id),id),before);
    await card.locator('[data-action="capture"]').click();await dragRegion(page,{x:.12,y:.31,w:.13,h:.08});assert.equal(await page.evaluate(()=>appState.ui.selection?.kind),'capture');
    await dragRegion(page,{x:.52,y:.23,w:.44,h:.32});
    const captured=await page.evaluate(id=>({selection:appState.ui.selection,target:taskById(id).targetId,region:taskById(id).region,locked:$('add-task').disabled}),id);
    assert.equal(captured.selection,null);assert.equal(captured.target,'dungeon');assert.deepEqual(captured.region,before.region);assert.equal(captured.locked,false);assert.equal(await card.locator('.target-thumb').getAttribute('title'),'日常副本');return {incomplete,captured};
  });
  await test('experience task toolbar exports and restores a real browser backup',async page=>{
    await renameFirst(page,'工具栏备份任务');const expected=await makeBackup(page),downloadPromise=page.waitForEvent('download');await page.locator('#export-scheme').click();const download=await downloadPromise;
    assert.equal(download.suggestedFilename(),'GameAutoLite-demo-backup.json');assert.equal(await download.failure(),null);const backupPath=path.join(output,'experience-toolbar-backup.json');await download.saveAs(backupPath);
    const disk=JSON.parse(fs.readFileSync(backupPath,'utf8'));assert.equal(disk.format,'GameAutoLite browser demo');assert.deepEqual(disk.config,expected.config);assert.deepEqual(disk.stats,expected.stats);
    await renameFirst(page,'导入前的临时任务');const previous=await page.evaluate(()=>{cancelUI('toast');$('toast').textContent='';return lifecycle.backup.generation;});
    const chooseFile=page.waitForEvent('filechooser');await page.locator('#import-scheme').click();const chooser=await chooseFile;await chooser.setFiles(backupPath);
    await page.waitForFunction(previous=>lifecycle.backup.generation>previous&&$('backup-file').value===''&&$('toast').textContent==='演示备份已恢复。',previous);
    assert.deepEqual(await page.evaluate(()=>configSnapshot()),expected.config);assert.deepEqual(await page.evaluate(()=>statsEnvelope()),expected.stats);return {name:download.suggestedFilename(),file:backupPath,restored:true};
  });
  await test('experience selection keeps a frozen original inside the red frame and cancels safely',async page=>{
    const previous=await page.evaluate(()=>({...appState.tasks[0].region}));
    await page.locator('[data-action="region"]').first().click();await page.locator('#game-canvas').scrollIntoViewIfNeeded();const box=await page.locator('#game-canvas').boundingBox();
    await page.mouse.move(box.x+box.width*.12,box.y+box.height*.31);await page.mouse.down();await page.mouse.move(box.x+box.width*.33,box.y+box.height*.46,{steps:8});
    const selected=await page.evaluate(()=>{const selection=appState.ui.selection,frame=selection.frozenFrame;drawGame(performance.now()+10000);const at=(ctx,x,y)=>Array.from(ctx.getImageData(Math.round(x*gameCanvas.width),Math.round(y*gameCanvas.height),1,1).data),edge=gameContext.getImageData(Math.round((selection.start.x+selection.end.x)/2*gameCanvas.width)-1,Math.round(Math.min(selection.start.y,selection.end.y)*gameCanvas.height)-2,3,5).data;let redFrame=false;for(let i=0;i<edge.length;i+=4)if(edge[i]>200&&edge[i+1]<100&&edge[i+2]<100)redFrame=true;return {frozen:!!frame,size:{w:frame.width,h:frame.height,bw:gameCanvas.width,bh:gameCanvas.height},cursor:selection.cursor,redFrame,inside:at(gameContext,.2,.4),originalInside:at(frame.getContext('2d'),.2,.4),outside:at(gameContext,.03,.8),originalOutside:at(frame.getContext('2d'),.03,.8)};});
    assert.ok(selected.frozen&&selected.redFrame);assert.equal(selected.size.w,selected.size.bw);assert.equal(selected.size.h,selected.size.bh);assert.deepEqual(selected.inside,selected.originalInside);assert.ok(selected.outside.slice(0,3).reduce((a,b)=>a+b,0)<selected.originalOutside.slice(0,3).reduce((a,b)=>a+b,0));assert.ok(Math.abs(selected.cursor.x-.33)<.02&&Math.abs(selected.cursor.y-.46)<.02);
    await page.keyboard.press('Escape');await page.mouse.up();assert.equal(await page.evaluate(()=>appState.ui.selection),null);assert.deepEqual(await page.evaluate(()=>appState.tasks[0].region),previous);return selected;
  });
};

groups.auth=async()=>{
  await test('a stale phone start button cannot stop a desktop run before the next poll',async page=>{
    await connect(page);
    const result=await page.evaluate(()=>{
      startEngine();const id=appState.engine.sessionId,button=$('phone-toggle'),caption=button.textContent;
      button.click();const afterStart={running:appState.engine.running,same:appState.engine.sessionId===id,caption:button.textContent};
      button.click();return {caption,afterStart,stopped:!appState.engine.running};
    });
    assert.equal(result.caption,'开始');assert.deepEqual(result.afterStart,{running:true,same:true,caption:'停止'});
    assert.equal(result.stopped,true);
  });
  for(const frequency of [1000,2000,5000])for(const valid of [true,false])await test(`P4-01 checking frequency ${frequency} ${valid?'success':'failure'}`,async page=>{
    await setupRemote(page);if(!valid)await page.locator('#token-input').fill('invalid-token');
    await page.locator('#submit-token').click();assert.equal((await state(page)).auth,'checking');
    await page.locator(`[data-frequency="${frequency}"]`).click();
    const during=await state(page);assert.equal(during.auth,'checking');assert.equal(during.serviceTimers,1);assert.equal(during.phoneTimers,0);
    await page.waitForTimeout(450);const after=await state(page);settledPhone(after,valid?'connected':'idle',valid?1:0);assert.equal(after.frequency,frequency);
    if(valid){await page.waitForTimeout(frequency+80);const polled=await state(page);assert.ok(polled.polls>after.polls);settledPhone(polled,'connected',1);}
    return {during,after};
  });
  await test('P4-01 repeated current frequency and rapid switching',async page=>{
    await setupRemote(page);await page.locator('#submit-token').click();
    await page.evaluate(()=>{for(const f of [2000,2000,1000,5000,2000])document.querySelector(`[data-frequency="${f}"]`).click();});
    const during=await state(page);assert.equal(during.serviceTimers,1);assert.equal(during.phoneTimers,0);
    await page.waitForTimeout(450);settledPhone(await state(page),'connected',1);
    for(const f of [1000,1000,5000,2000]){await page.locator(`[data-frequency="${f}"]`).click();settledPhone(await state(page),'connected',1);}
    return {during,after:await state(page)};
  });
  for(const lastValid of [true,false])await test(`P4-01 latest submission wins ${lastValid}`,async page=>{
    await setupRemote(page);const token=await page.locator('#token-input').inputValue();
    await page.locator('#token-input').fill(lastValid?'invalid-token':token);await page.locator('#token-input').press('Enter');
    await page.locator('#token-input').fill(lastValid?token:'invalid-token');await page.locator('#token-input').press('Enter');
    await page.locator('[data-frequency="1000"]').click();const during=await state(page);assert.equal(during.serviceTimers,1);
    await page.waitForTimeout(500);const after=await state(page);settledPhone(after,lastValid?'connected':'idle',lastValid?1:0);return {during,after};
  });
  for(const field of ['ip','port','token','service','disconnect'])await test(`P4-01 cancel authentication ${field}`,async page=>{
    await setupRemote(page);await page.locator('#submit-token').click();
    if(field==='ip')await page.locator('#remote-ip').selectOption('100.80.10.20');
    else if(field==='port'||field==='token'){if(!await page.locator('#demo-settings').evaluate(el=>el.open))await page.locator('#demo-settings > summary').click();const input=page.locator(field==='port'?'#debug-port':'#debug-token');await input.fill(field==='port'?'9090':'new-token');await input.press('Tab');}
    else if(field==='service')await page.locator('#service-enabled').uncheck();
    else await page.evaluate(()=>invalidatePhone());
    await page.waitForTimeout(500);const after=await state(page);settledPhone(after,'idle',0);return after;
  });
  await test('P4-01 connected disconnect and service restart',async page=>{
    await connect(page);await page.locator('#disconnect-phone').click();settledPhone(await state(page),'idle',0);
    await page.locator('#submit-token').click();await page.waitForFunction(()=>phoneAuthorized());
    await page.locator('#service-enabled').uncheck();settledPhone(await state(page),'idle',0);
    await page.locator('#service-enabled').check();await page.locator('#use-current-token').click();await page.locator('#submit-token').click();
    await page.waitForFunction(()=>phoneAuthorized());const after=await state(page);settledPhone(after,'connected',1);return after;
  });
};
function findBrowserExecutable() {
  const explicit=option('--browser') || process.env.PLAYWRIGHT_BROWSER_PATH;
  if(explicit) return explicit;
  const candidates=[
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    process.env.LOCALAPPDATA?path.join(process.env.LOCALAPPDATA,'Microsoft/Edge/Application/msedge.exe'):'',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'
  ].filter(Boolean);
  for(const candidate of candidates)if(fs.existsSync(candidate))return candidate;
  return undefined;
}
(async()=>{
  try{
    const html=fs.readFileSync(product,'utf8');
    let scripts=0;for(const match of html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)){new vm.Script(match[1],{filename:product});scripts++;}assert.equal(scripts,1,'必须实际校验一个内联脚本');
    report.syntax='passed';
    browser=await chromium.launch({executablePath:findBrowserExecutable(),headless:true,args:['--no-first-run','--no-default-browser-check','--disable-background-networking']});
    report.browser=browser.version();
    const selected=group==='all'?Object.keys(groups):[group];
    for(const name of selected){assert.ok(groups[name],`未知回归组：${name}`);await groups[name]();}
    assert.equal(report.pageErrors.length,0,'存在未捕获浏览器异常');assert.equal(report.consoleErrors.length,0,'存在控制台错误');assert.equal(report.externalRequests.length,0,'发生外部网络请求');
  }catch(error){report.fatal=error.stack;process.exitCode=1;}
  finally{if(browser)await browser.close();report.sourceUnchanged=sourceHash()===report.sourceSha256;report.passed=report.cases.filter(c=>c.status==='passed').length;report.failed=report.cases.filter(c=>c.status==='failed').length;if(!report.sourceUnchanged||report.contextsOpened!==report.contextsClosed)process.exitCode=1;fs.writeFileSync(path.join(output,'results.json'),JSON.stringify(report,null,2),'utf8');console.log(JSON.stringify({output,passed:report.passed,failed:report.failed,fatal:report.fatal||null,sourceUnchanged:report.sourceUnchanged}));}
})();
