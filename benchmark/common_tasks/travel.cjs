'use strict';
const browserInput=require('../browser_use/chrome.cjs').input;
// Browser boundary for a local, disconnected travel form. No booking or account endpoints.
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const html=readFileSync(join(__dirname,'travel.html'),'utf8');
const origin='https://journey.test';
const results='<!doctype html><style>body{margin:58px;font:22px system-ui}a{display:block;padding:20px}</style>'+
  '<h1>搜索结果</h1><a href="/guide">出行指南</a><a href="/home">携程旅行网 · 酒店、机票、火车票预订查询</a>';
let context, page, query, empty, visits, pointers, edits;
const W=1280,H=800;
async function reset(browser,cmd){
  await context?.close();
  empty=cmd.empty;query='';visits=[];pointers=[];edits=[];
  context=await browser.newContext({offline:true,serviceWorkers:'block',acceptDownloads:false,viewport:{width:W,height:H}});
  await context.route('**/*',r=>{
    const u=new URL(r.request().url());
    if(u.origin!==origin||!r.request().isNavigationRequest()||r.request().method()!=='GET')return r.abort();
    visits.push(u.pathname);
    return r.fulfill({contentType:'text/html; charset=utf-8',
      body:u.pathname==='/home'?html:u.pathname==='/find'?results.replace('/home','/home'+(empty?'#empty':cmd.focus?'#focus':'')):'<h1>Chrome</h1>'});
  });
  page=await context.newPage();
  page.setDefaultTimeout(2500);
  await page.exposeBinding('recordEvent',(_,kind,id)=>(kind==='input'?edits:pointers).push(id));
  await page.addInitScript(()=>{
    // A physical label press also triggers a browser-generated click on its
    // control. Count the original trusted pointer, including real misses.
    document.addEventListener('pointerdown',e=>{
      if(!e.isTrusted||e.pointerType!=='mouse')return;
      const el=e.target.closest('a,button,input')||e.target.closest('label')?.control;
      window.recordEvent('click',el?.dataset.act||el?.pathname||'miss');
    },true);
    document.addEventListener('input',e=>{
      if(e.isTrusted)window.recordEvent('input',e.target.id);
    },true);
  });
}
async function view(){
  const items=await page.locator('a,button:enabled,input[data-act]').evaluateAll(nodes=>nodes.flatMap(el=>{
    const r=el.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;
    if (!r.width||!r.height||!el.contains(document.elementFromPoint(x,y)))return [];
    const role=el.matches('a')?'AXSearchResult':el.matches('input')?
      (el.value?'AXTextField':'AXEmptyField'):'AXButton';
    const label=(el.getAttribute('aria-label')||el.innerText).trim().replace(/\s+/g,' ');
    return label?[{label,role,x:x/innerWidth,y:y/innerHeight}]:[];
  }));
  return {document:visits.length.toString(16).padStart(16,'0'),items:items.slice(0,50),results:new URL(page.url()).pathname==='/find',
    image:(await page.screenshot({type:'jpeg',quality:82})).toString('base64')};
}
async function status(){
  const form=await page.evaluate(()=>{
    const el=id=>document.getElementById(id);
    if(!el('flight')||el('flight').hidden)return {};
    return {from:el('from').value,to:el('to').value,one:el('one').getAttribute('aria-pressed')==='true'&&el('back').hidden,
      focused:document.activeElement?.dataset?.act==='depart' && document.activeElement.matches('input'),
      date:el('depart').lastElementChild.value||el('depart').lastElementChild.textContent,
      title:el('results').querySelector('h2')?.innerText||'',
      rows:[...document.querySelectorAll('#results .route')].filter(x=>x.checkVisibility()).map(x=>x.innerText)};
  });
  return {visits,pointers,edits,form,site:/携程|ctrip/i.test(query),offset:0,opened:[],scrolls:[],
    path:form.rows?.length?'/results':new URL(page.url()).pathname};
}
module.exports=async(browser,cmd)=>{
  let observation;
  if(cmd.action==='reset')await reset(browser,cmd);
  else if(cmd.action==='browse'){
    query=cmd.query||'';
    await page.goto(origin+(query?'/find':'/blank'));
  }else if(cmd.action==='view')return view();
  else if(cmd.action==='point'&&!cmd.double){
    const link=await page.evaluate(([x,y])=>document.elementFromPoint(x,y)?.closest('a')?.href,[cmd.x*W,cmd.y*H]);
    observation=await browserInput(page,{op:cmd.name?'press':'click',name:cmd.name,x:cmd.x,y:cmd.y},()=>page.mouse.click(cmd.x*W,cmd.y*H));
    if(link)await page.waitForURL(link,{waitUntil:'domcontentloaded'});
  }else if(cmd.action==='fill'){
    for(const item of cmd.fields){
      const field=page.getByLabel(item.label,{exact:true});
      if(!['出发地','目的地'].includes(item.label)||!(await field.isVisible())||await field.inputValue())return {failed:true};
      const r=await field.boundingBox();
      await browserInput(page,{op:'fill',name:item.label,x:(r.x+r.width/2)/W,y:(r.y+r.height/2)/H,text:item.text},async()=>{
        await field.focus();
        await page.keyboard.insertText(item.text);
      });
      if(await field.inputValue()!==item.text)return {failed:true};
      await browserInput(page,{op:'key',x:.5,y:.5,key:'Tab'},()=>page.keyboard.press('Tab'));
    }
  }else if(cmd.action==='type'){
    if(!await page.evaluate(()=>['from','to'].includes(document.activeElement.id)))return {failed:true};
    await browserInput(page,{op:'type',x:.5,y:.5,text:cmd.text},()=>page.keyboard.insertText(cmd.text));
  }else if(cmd.action!=='state')return {failed:true};
  return {...await status(),observation};
};
