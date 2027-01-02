'use strict';
const browserInput=require('../browser_use/chrome.cjs').input;
// Online-only evaluator. Never expose telemetry, element handles or game state to policy.
const index = 'https://games.test';
const game = 'https://2048game.com';
const  results = `<!doctype html><style>
body{margin:60px;font:24px system-ui}a{display:block;margin:40px 0}</style>
<h1>Search results</h1>
<a href="${game}/">2048 — Play the number puzzle online</a>
<a href="/about">History of number puzzles</a>`;
let context, page, counters;
async function reset(browser, cmd) {
  await context?.close();
  context = await browser.newContext({viewport:{width:960,height:880},serviceWorkers:'block',
    acceptDownloads:false,permissions:[]});
  counters = {searches:0, clicks:0, restarts:0, keys:0, changed:0, score:0};
  await context.route('**/*', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() !== 'GET') return route.abort();
    if (url.origin === index && req.isNavigationRequest())
      return route.fulfill({contentType:'text/html; charset=utf-8',body:url.pathname === '/find'
        ? (cmd.deep ? results.replace('<a href=', '<div style="height:940px">News about puzzles</div><a href=') : results) : '<h1>Games</h1>'});
    if (url.origin === game && (!req.isNavigationRequest() || url.pathname === '/'))
      return route.continue();
    return route.abort();
  });
  page = await context.newPage();
  page.setDefaultTimeout(8500);
  await page.exposeBinding('recordTrustedInput', ({frame}, kind) => {
    if (frame === page.mainFrame() && ['clicks','keys'].includes(kind)) counters[kind]++;
  });
  await page.addInitScript(() => {
    document.addEventListener('click', e => {
      if (e.isTrusted && e.pointerType === 'mouse') window.recordTrustedInput('clicks');
    }, true);
    document.addEventListener('keydown', e => {
      if (e.isTrusted && /^Arrow/.test(e.key)) window.recordTrustedInput('keys');
    }, true);
  });
  await page.goto(index);
}
async function position() {
  return page.evaluate(() => {
    const cells = {};
    for (const tile of document.querySelectorAll('.game-container .tile')) {
      const xy = tile.className.match(/tile-position-(\d+-\d+)/)?.[1];
      const value = Number(tile.className.match(/tile-(\d+)\b/)?.[1]);
      if (xy && value) cells[xy] = Math.max(cells[xy] || 0, value);
    }
    const score = parseInt(document.querySelector('.score-container')?.innerText.match(/\d+/)?.[0],10);
    return {count:Object.keys(cells).length,sum:Object.values(cells).reduce((a,b)=>a+b,0),
      score,grid:JSON.stringify(Object.entries(cells).sort())};
  });
}
async function run(browser, cmd) {
  let observation;
  if (cmd.action === 'reset') await reset(browser,cmd);
  else if (cmd.action === 'browse' && counters.searches === 0 && /2048/.test(cmd.query)) {
    await page.goto(index+'/find');
    counters.searches++;
  } else if(cmd.action==='scroll' && page.url()===index+'/find'){
    const start=await page.evaluate(()=>scrollY);
    observation=await browserInput(page,{op:'scroll',x:350/960,y:400/880,lines:cmd.lines},async()=>{
      await page.mouse.move(350,400);await page.mouse.wheel(0,-58*cmd.lines);
    });await page.waitForTimeout(100);
    counters.scrollPx=(counters.scrollPx||0)+(await page.evaluate(()=>scrollY))-start;
  } else if (cmd.action === 'view') {
    const items = await page.locator('a,button').evaluateAll(nodes=>nodes.flatMap(el=>{
      const r = el.getBoundingClientRect(), x = r.left+r.width/2, y = r.top+r.height/2;
      const label = el.innerText.trim();
      return label && label.length<=90 && el.contains(document.elementFromPoint(x,y))
        ? [{x:x/innerWidth,y:y/innerHeight,label,role:el.matches('button,.restart-button')
          ? 'AXButton':'AXLink'}] : [];
    }));
    const image = (await page.screenshot({type:'jpeg',quality:76})).toString('base64');
    return {image,items,document:(counters.searches+(page.url()===game+'/'?2:1)).toString(16).padStart(16,'0'),results:false,...(page.url()===index+'/find'?await page.evaluate(()=>({above:scrollY>0,below:scrollY+innerHeight<document.documentElement.scrollHeight})): {})};
  } else if (cmd.action === 'point' && !cmd.double && counters.clicks < 2) {
    const start = page.url();
    const first = start === index+'/find';
    if (!(first || start === game+'/')) throw Error('origin');
    if (!first) {
      const restart = await page.evaluate(([x,y]) => {
        const el = document.elementFromPoint(x*innerWidth,y*innerHeight);
        window.originalTile = document.querySelector('.game-container .tile');
        return !!el?.closest('.restart-button');
      }, [cmd.x,cmd.y]);
      if (!restart) throw Error('wrong button');
    }
    const clicks = counters.clicks;
    observation=await browserInput(page,{op:cmd.name?'press':'click',name:cmd.name,x:cmd.x,y:cmd.y},()=>page.mouse.click(cmd.x*960,cmd.y*880));
    if (first) await page.waitForURL(game+'/', {waitUntil:'domcontentloaded'});
    else await page.waitForFunction(()=>!window.originalTile?.isConnected);
    await page.locator('.game-container .tile').first().waitFor();
    await page.waitForTimeout(380);
    const now = await position();
    if (counters.clicks !== clicks+1 || now.count!==2 || now.score!==0) throw Error('click');
    if (!first) counters.restarts++;
  } else if (cmd.action === 'move' && counters.restarts === 1 &&
             ['up','down','left','right'].includes(cmd.direction) && page.url()===game+'/') {
    const before = await position(), keys = counters.keys;
    const key='Arrow'+cmd.direction[0].toUpperCase()+cmd.direction.slice(1);
    await browserInput(page,{op:'key',x:.5,y:.5,key},()=>page.keyboard.press(key));
    // Let the transition finish, then sample the rendered grid rather than sleeping a fixed interval.
    await page.evaluate(async()=>{
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
      const animations=document.querySelector('.game-container')?.getAnimations({subtree:true})||[];
      await Promise.race([Promise.allSettled(animations.map(a=>a.finished)),new Promise(r=>setTimeout(r,380))]);
    });
    const after = await position();
    if (counters.keys !== keys+1 || !after.count || after.score < before.score) throw Error('key');
    if (before.grid !== after.grid) {
      if (![2,4].includes(after.sum-before.sum)) throw Error('grid');
      counters.changed++;
    }
    counters.score = after.score;
  } else if (cmd.action !== 'state') throw Error('unsupported');
  return {observation,...counters,ready:page.url()===game+'/'};
}
module.exports = async (browser,cmd) => {
  try { return await run(browser,cmd); }
  catch { return {failed:true}; }
};
