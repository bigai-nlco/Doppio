const {chromium}=require('node:module').createRequire(require('node:fs').realpathSync(process.argv[2]))('playwright');
const {launch,action}=require('./chrome.cjs');
const fs=require("node:fs"),path=require('node:path'),assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(__dirname,'fixture.html'));
const origin='https://doppio.invalid';
const rows=[];
async function main(){
  const ctx=await launch(chromium,{offline:true,acceptDownloads:false,viewport:{width:960,height:720}});
  try{
    let page=ctx.pages()[0];
    await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin?
      r.fulfill({contentType:'text/html',body:r.request().url()===origin+'/'?source:'<h1>Destination</h1>'}):r.abort());
    let hits=[];
    const version = ctx.browser().version();
    if(process.env.DOPPIO_TEST_HEADFUL==='1') console.error('Visible Chrome',version);
    await ctx.exposeFunction('noteClick',name=>hits.push(name));
    await ctx.addInitScript(()=>addEventListener('pointerdown',e=>{
      if(e.isTrusted)window.noteClick(e.target.closest('[id]')?.id||'outside');
    },true));
    const set=(id,op,fn)=>page.locator('#'+id).evaluate(fn,op);
    async function test(name,id,expected,opts={}){
      const row={name,version,passed:false,wrong:0,missing:0,model_calls:0};
      rows.push(row);
      try{
        await page.bringToFront();await page.goto(origin+'/');
        if(opts.setup)await opts.setup();
        const pos=await set(id,!!opts.child,(el,useChild)=>{const b=(useChild?el.firstElementChild:el).getBoundingClientRect();return {x:(b.left+b.width*.5)/innerWidth,y:(b.top+b.height*.5)/innerHeight}});
        hits=[];
        const result=await action(page,{op:'click',...pos,...opts.data},opts.before,opts.abort);
        Object.assign(row,result);
        await page.waitForTimeout(50);
        const wanted=opts.click??(expected!=='refused');
        row.clicks=hits.length;
        row.wrong=hits.filter(h=>!wanted||h!==id).length;
        row.missing=Number(wanted&&!hits.includes(id));
        row.duplicates=Math.max(0,hits.length-1);
        assert.equal(row.wrong+row.missing+row.duplicates,0);
        assert.equal(result.status,expected);
        if(opts.read)assert(await opts.read());
        row.passed=true;
      }catch(e){row.failure=e.name}
      for(const extra of ctx.pages())if(extra!==page)await extra.close();
      console.log(JSON.stringify(row));
    }
    const mask=()=>set('cover',null,el=>el.hidden=false);
    const expanded=()=>set('target',null,el=>el.getAttribute('aria-expanded')==='true');
    const lands=route=>async()=>page.url()===origin+route&&(await page.locator('h1').textContent())==='Destination';
    for(let round=0;round<Number(process.argv[3]||1);round++){
      await test('wrapped-control','target','verified',{read:expanded});
      await test('spa','spa','verified',{read:()=>page.url()===origin+'/topic'});
      await test('document','link','verified',{read:lands('/first')});
      await test('duplicate-title','second','verified',{data:{op:'press',href:origin+'/second',name:'Visit'},read:lands('/second')});
      await test('new-tab','pop','verified',{read:()=>ctx.pages().some(p=>p!==page&&p.url()===origin+'/popup')});
      await test('obscured','target','refused',{setup:mask,data:{op:'press',name:'Details'}});
      await test('late-overlay','target','refused',{before:mask});
      await test('replaced','target','refused',{before:()=>set('target',null,el=>el.replaceWith(el.cloneNode(true)))});
      await test('label-changed','target','refused',{before:()=>set('target',null,el=>el.textContent='Changed')});
      await test('role-changed','target','refused',{before:()=>set('target',null,el=>el.setAttribute('role','menuitem'))});
      await test('selection-changed','option','refused',{before:()=>set('option',null,el=>el.setAttribute('aria-pressed','true'))});
      await test('edited-field','field','refused',{before:()=>set('field',null,el=>el.value='updated')});
      await test('disabled','disabled','refused');
      await test('protected','secret','refused');
      await test('wrong-document','target','refused',{data:{url:origin+'/other'}});
      await test('wrong-window','target','refused',{data:{window:[9,8,7,6]}});
      await test('tab-changed','target','refused',{before:async()=>{const p=await ctx.newPage();await p.goto(origin+'/');await p.bringToFront()}});
      await test('revoked','target','refused',{abort:true});
      await test('unrecognized','target','refused',{data:{op:'run'}});
      await test('unrelated-paint','noop','unknown');
      await test('checkbox','check','verified',{read:()=>page.locator('#check').isChecked()});
      await test('focus','field','verified',{read:()=>set('field',null,el=>document.activeElement===el)});
      await test('fill','field','verified',{data:{op:'fill',text:'Orchid'},read:async()=>await page.inputValue('#field')==='Orchid'});
      await test('nested-scroll','list','verified',{click:false,data:{op:'scroll',lines:-4},read:()=>set('list',null,el=>el.scrollTop>0&&scrollY===0)});
      await test('main-scroll','target','verified',{click:false,data:{op:'scroll',lines:-4},read:()=>page.evaluate(()=>window.scrollY>0)});
      await test('scroll-limit','list','refused',{data:{op:'scroll',lines:5}});
      await test('nested-label','group','verified',{child:true,read:()=>set('named',null,el=>document.activeElement===el)});
      await test('pressed','option','verified',{read:()=>set('option',null,el=>el.getAttribute('aria-pressed')==='true')});
      await test('delayed-state','later','verified',{read:()=>set('later',null,el=>el.getAttribute('aria-expanded')==='true')});
      await test('frame-boundary','child','refused');
      await test('blocked-link','blocked','unknown',{read:()=>page.url()===origin+'/'});
      await test('changed-href','link','refused',{before:()=>set('link',null,el=>el.href='/wrong')});
      await test('wrong-rectangle','link','refused',{data:{op:'press',href:origin+'/first',bounds:[0,0,0.01,0.01]}});
      await test('reloaded-document','target','refused',{before:()=>page.reload()});
      await test('closed-tab','target','refused',{before:async()=>{
        const other=await ctx.newPage();
        await other.goto(origin+'/');
        await page.close();
        page=other;
        await page.bringToFront();
      }});
      await test('expired','target','refused',{before:()=>page.waitForTimeout(1650)});
    }
    process.exitCode=+rows.some(r=>!r.passed);
  }finally{await ctx.close()}
}
main().catch(e=>{console.error(e.name, e.message.slice(0,96));process.exitCode=1});
