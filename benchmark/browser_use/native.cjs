'use strict';
// Signed diagnostic build only. The app rechecks the child PID independently.
const {createRequire}=require('node:module');
const {chromium}=createRequire(require('node:fs').realpathSync(process.argv[2]))('playwright');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {launch,profile}=require('./chrome.cjs');
const client=path.resolve(__dirname,'../../.build/browser-check/Doppio Live.app/Contents/MacOS/Doppio Live');

(async()=>{
  process.env.DOPPIO_TEST_HEADFUL='1';
  const ctx=await launch(chromium,{offline:true,viewport:null},client);
  try{
    const page=ctx.pages()[0];
    const url='https://doppio.invalid/';
    const session=await ctx.browser().newBrowserCDPSession();
    const {processInfo}=await session.send('SystemInfo.getProcessInfo');
    const pid=processInfo.find(p=>p.type==='browser').id;
    await session.detach();
    await ctx.route('**/*',r=>r.request().url()===url?r.fulfill({contentType:'text/html',body:
      '<!doctype html><title>Browser check</title><style>body{display:grid;place-items:center;margin:0;height:100vh}button{padding:32px;font-size:25px}</style><button aria-expanded="false">Toggle</button><script>window.hits=[];document.addEventListener("click",e=>{if(e.isTrusted)window.hits.push(e.target.tagName)},true);document.querySelector("button").onclick=e=>e.target.setAttribute("aria-expanded","true")</script>'}):r.abort());
    await page.goto(url);
    await page.bringToFront();
    const fs=require('node:fs');
    const result=path.join(profile(ctx),'native-check.log');
    fs.writeFileSync(result,'',{mode:0o600});
    const bundle=path.resolve(path.dirname(client),'../..');
    const child=spawn('/usr/bin/open',['-ngW','--stdout',result,bundle,'--args','--browser-check',profile(ctx),String(pid)],{timeout:13000});
    child.stderr.resume();
    const code=await new Promise((resolve,reject)=>{child.once('close',resolve);child.once('error',reject)});
    const output=fs.readFileSync(result,'utf8');
    const hits=await page.evaluate(()=>window.hits);
    const expanded=await page.locator('button').getAttribute('aria-expanded');
    const stage=output.match(/BROWSER_CHECK (\w+)/)?.[1]||'launch';
    const passed=code===0 && stage==="verified" && hits.length===1 && hits[0]==='BUTTON' && expanded==='true';
    console.log(JSON.stringify({stage,passed,clicks:hits.length,wrong:hits.filter(h=>h!=='BUTTON').length}));
    process.exitCode=+!passed;
  }finally{await ctx.close()}
})().catch(e=>{console.error(e.name);process.exitCode=1});
