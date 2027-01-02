'use strict';
const browserInput=require('../browser_use/chrome.cjs').input;
// Isolated browser. No external requests, selectors, urls or program text from a model.
const origin='https://collection.test';
let emblem;
let ctx, page, form, s, group, generation;
const sheet='<style>body{margin:30px;font:22px system-ui}a{display:block;padding:12px}section{width:60%;height:310px;overflow:auto;margin-left:38%}article{height:380px;position:relative}#object{left:12%;top:36%;position:absolute;background:#2376f4;color:white;border-radius:8px;padding:20px;touch-action:none;user-select:none}#dest{position:absolute;top:30%;left:68%;border:3px dashed #322d24;padding:50px 25px}button{font:inherit}</style>';
function body(path, variant){
  if(path==='/picture')return '<img alt="图案" src="/sun.png"><a download="sun.png" href="/sun.png">下载图片</a>';
  if(path==='/draft')return '<h2>报名表</h2><label>姓名 <input value="Sage"></label><p style="height:800px">尚未提交</p>';
  if(path==='/reserve')return '<h1>星港天文馆 · 在线预约系统</h1><p>预约日期</p>';
  if(path==='/work')return '<article><div id="dest">'+(group==='canvas'?'目标位置':'文件夹')+'</div><div id="object">'+(group==='canvas'?'矩形':'资料.txt')+'</div></article><button>撤销</button>';
  const list='<a href="/other">展览介绍</a><a href="/other">附近交通</a>'+
    '<div style="height:'+variant+'px">相关资讯</div><a href="/reserve">星港天文馆 · 在线预约入口</a><p style="height:350px">其他结果</p>';
  return path==='/other'?'<h1>介绍</h1>':'<h3>搜索结果</h3>'+(group==='nested'?'<section>'+list+'</section>':list);
}
async function create(){
  page=await ctx.newPage();
  page.setDefaultTimeout(2500);
  page.on('download',async download=>{
    const instance=s;
    try {
      const bytes=await download.createReadStream();
      const chunks=[]; for await(const part of bytes)chunks.push(part);
      instance.sameImage=Buffer.concat(chunks).equals(emblem);instance.downloaded++;
    }catch{instance.failedDownload=true}
  });
}
async function setup(browser,c){
  await ctx?.close();
  group=c.group;generation=0;
  const gap=[520,810,0][c.variant%3];
  ctx=await browser.newContext({serviceWorkers:'block',permissions:[],acceptDownloads:true,viewport:{width:850+32*c.variant,height:530}});
  s={searches:0,newTabs:0,links:0,displacement:0,offscreen:gap>0,outer:0,visibleAtClick:false,closed:0,query:false,refined:false,downloaded:0};
  await ctx.route('**/*',r=>{
    const u=new URL(r.request().url());
    if(u.origin!==origin||r.request().method()!=='GET')return r.abort();
    if(u.pathname==='/sun.png')return r.fulfill({contentType:'image/png',body:emblem});
    return r.fulfill({contentType:'text/html; charset=utf-8',body:'<!doctype html>'+sheet+body(u.pathname,gap)});
  });
  await ctx.exposeBinding('trustedPointer',(_,onLink,onButton)=>{
    if(!['page','nested','canvas'].includes(group))return;
    s.trustedClicks++;
    if(!(group==='canvas'?onButton:onLink)||s.trustedClicks>1)s.wrongClicks++;
  });
  await ctx.addInitScript(()=>document.addEventListener('click',e=>{
    if(e.isTrusted && e.detail > 0)window.trustedPointer(e.target.closest('a')?.pathname==='/reserve',!!e.target.closest('button'));
  },true));
  s.trustedClicks=s.wrongClicks=0;
  await create();
  if(group==='download'){
    const data=await page.evaluate(()=>{
      const c=document.createElement('canvas');c.width=c.height=180;
      const g=c.getContext('2d');g.fillStyle='orange';g.beginPath();g.arc(90,90,80,0,Math.PI*2);g.fill();
      return c.toDataURL('image/png').split(',')[1];
    });
    emblem=Buffer.from(data,'base64');
  }
  await page.goto(origin+({tabs:'/draft',download:'/picture',gesture:'/work',canvas:'/work'}[group]||'/find'));
  if(group==='download')await page.evaluate(async()=>{
    const asset=await (await fetch(document.querySelector('img').src)).blob();
    document.querySelector('a').href=URL.createObjectURL(asset);
  });
  form=page;
  if(group==='tabs'){
    await page.mouse.wheel(0,120);await page.waitForTimeout(90);
    s.initial=await page.evaluate(()=>scrollY);
    if(c.second){await create();await page.goto(origin+'/find')}
  }
  if(['gesture','canvas'].includes(group))await page.evaluate(()=>{
    const item=document.querySelector('#object'),target=document.querySelector('#dest');
    window.stats={downs:0,ups:0,motion:0,dropped:false,undos:0};
    item.onpointerdown=e=>{if(e.isTrusted){item.setPointerCapture(e.pointerId);stats.downs++}};
    item.onpointermove=e=>{if(e.isTrusted&&e.buttons===1)stats.motion++};
    item.onpointerup=e=>{
      if(!e.isTrusted)return;
      stats.ups++;
      let r=target.getBoundingClientRect();
      if(e.clientX>=r.x&&e.clientX<=r.right&&e.clientY>=r.y&&e.clientY<=r.bottom){
        stats.dropped=true;item.style.left='69%';
      }
    };
    document.querySelector('button').onclick=e=>{if(e.isTrusted&&stats.dropped){stats.undos++;stats.dropped=false;item.style.left='12%'}};
  });
}
async function run(browser,c){
  if(c.action==='reset'){await setup(browser,c);return {}}
  if(c.action==='state'){
    const open=ctx.pages();
    const formIntact=open.includes(form)&&await form.evaluate(y=>document.querySelector('input')?.value==='Sage'&&scrollY===y,s.initial);
    return {...s,...(open.includes(page)?await page.evaluate(()=>window.stats||{}):{}),original:page===form,tabs:open.length,formIntact,path:new URL(page.url()).pathname};
  }
  if(c.action==='view'){
    const data=await page.evaluate(()=>{
      const container=document.querySelector('section')||document.scrollingElement;
      let items=[];
      for(const el of document.querySelectorAll('a,button')){
        const r=el.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
        if(el.contains(document.elementFromPoint(x,y)))items.push({label:el.innerText,x:x/innerWidth,y:y/innerHeight,role:el.tagName==='A'?'AXLink':'AXButton'});
      }
      return {items,above:container.scrollTop>1,below:container.scrollHeight-container.scrollTop-container.clientHeight>2};
    });
    return {...data,results:false,document:(generation+1).toString(16).padStart(16,'0'),image:(await page.screenshot({type:'jpeg',quality:78})).toString('base64')};
  }
  const d=c.data;
  const point=p=>[p.x*page.viewportSize().width,p.y*page.viewportSize().height];
  const before=page.url();
  let observation;
  if(d.op==='search_window'||d.op==='search_current'||d.op==='search'){
    if(d.op==='search_window'){await create();s.newTabs++}
    s.searches++;s.query=d.query.includes('星港');s.refined=d.query.includes('时间');
    await page.goto(origin+'/find?q='+encodeURIComponent(d.query));
    await page.evaluate(query=>{document.querySelector('h3').textContent+=' · '+query},d.query);
  }else if(d.op==='browser_tab'){
    if(d.verb==='close'&&ctx.pages().length>1){await page.close();page=ctx.pages().at(-1)}
    else if(d.verb==='previous'&&page!==form){page=form;await form.bringToFront()}
    else throw Error('unsupported tab');
    generation++;
  }else if(d.op==='close_window'){
    if(ctx.pages().length!==1)throw Error('wrong scope');
    await page.close();s.closed++;
  }else if(d.op==='scroll'){
    const offset=()=>page.evaluate(()=>(document.querySelector('section')||document.scrollingElement).scrollTop);
    const start=await offset();
    observation=await browserInput(page,{op:'scroll',x:d.x,y:d.y,lines:d.lines},async()=>{
      await page.mouse.move(...point(d));await page.mouse.wheel(0,-50*d.lines);
    });await page.waitForTimeout(100);
    s.displacement+=await offset()-start;
    if(group==='nested')s.outer=await page.evaluate(()=>scrollY);
  }else if(d.op==='key'&&d.key==='z'&&d.modifiers?.includes('cmd')){
    await page.keyboard.press('Meta+z');
  }else if(d.op==='drag'){
    await page.mouse.move(...point(d));await page.mouse.down();
    await page.mouse.move(...point(d.end),{steps:15});await page.mouse.up();
  }else if(d.op==='click'){
    const xy=point(d);
    const href=await page.evaluate(([x,y])=>document.elementFromPoint(x,y)?.closest('a')?.pathname,xy);
    if(href){s.links++;s.visibleAtClick=href==='/reserve'}
    // Saving a selected asset has a separate file receipt and no Chrome
    // click in the product. The isolated page supplies its mock download.
    if(d.save)await page.mouse.click(...xy);
    else observation=await browserInput(page,{op:d.name?'press':'click',name:d.name,x:d.x,y:d.y},()=>page.mouse.click(...xy));
    await page.waitForTimeout(180);
  }else throw Error('unsupported');
  if(before!==page.url())generation++;
  return {observation};
}
module.exports=async(browser,c)=>{try{return await run(browser,c)}catch{return {failed:true}}};
