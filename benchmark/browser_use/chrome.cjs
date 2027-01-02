// Test host only. The browser input writer is the shipping extension.
const fs = require('node:fs');
const path = require('node:path');

const net = require('node:net');
const readline = require('node:readline');
const {spawnSync} = require('node:child_process');
const root = path.resolve(__dirname, '../..');
const bridges = new WeakMap();

async function launch(chromium, options={}, client=process.execPath) {
  const dir = fs.mkdtempSync(path.join(process.env.DOPPIO_BROWSER_TMP || '/private/tmp', 'doppio-browser-'));
  const socket = path.join(dir,'state','commands.sock');
  let ctx;
  const cleanup=()=>fs.rmSync(dir,{recursive:true,force:true});
  try {
    const install = spawnSync(path.join(root,'.venv/bin/python'),[
      path.join(root,'browser/install.py'),'--profile-root',dir,'--client',client,'--state',path.dirname(socket)
    ]);
    if(install.status!==0) throw Error('installer');
    ctx=await chromium.launchPersistentContext(dir,{...options,headless:process.env.DOPPIO_TEST_HEADFUL!=='1',channel:'chrome',
      timeout:10000, chromiumSandbox:true, ignoreDefaultArgs:['--disable-extensions'],
      args:['--enable-unsafe-extension-debugging','--disable-background-networking']});
    const cdp=await ctx.browser().newBrowserCDPSession();
    await cdp.send('Extensions.loadUnpacked',{path:path.join(root,'browser/extension')});
    await cdp.detach();
    const deadline=performance.now()+5000;
    while(!fs.existsSync(socket) && performance.now()<deadline) await new Promise(resolve=>setTimeout(resolve,30));
    if(!fs.existsSync(socket))throw Error('native unavailable');
    bridges.set(ctx,socket);
    ctx.setDefaultTimeout(3500);
    const close=ctx.close.bind(ctx);
    let closing;
    ctx.close=()=>closing??=(async()=>{try{await close()}finally{cleanup()}})();
    return ctx;
  }catch(e){await ctx?.close();cleanup();throw e}
}

async function action(page, data, before, abort=false) {
  const file=bridges.get(page.context());
  if(!file)throw Error('missing browser transport');
  const start=performance.now();
  const client=net.createConnection(file);
  client.setTimeout(6000,()=>client.destroy(Error('deadline')));
  const lines=readline.createInterface({input:client})[Symbol.asyncIterator]();
  async function exchange(cmd){
    client.write(JSON.stringify(cmd)+'\n');
    const result=await lines.next();
    if(result.done)throw Error('closed');
    return JSON.parse(result.value);
  }
  let result;
  try{
    const ready=await exchange({phase:'prepare',url:page.url(),...data});
    if(ready.status==='ready'){
      if(before)await before();
      result=await exchange({phase:abort?'abort':'commit',ticket:ready.ticket});
    }else result=ready;
    return {status:result.status,effect:result.effect,reason:result.reason,ms:+(performance.now()-start).toFixed(2)};
  }finally{client.destroy()}
}
function browser(chromium) {
  const contexts=new Set();
  return {
    async newContext(options) {
      await this.close();
      const ctx=await launch(chromium,options);
      contexts.add(ctx);
      ctx.once('close',()=>contexts.delete(ctx));
      let initial=ctx.pages()[0];
      const create=ctx.newPage.bind(ctx);
      ctx.newPage=async()=>{
        if(!initial)return create();
        const first=initial;
        initial=null;
        return first;
      };
      return ctx;
    },
    async close() { await Promise.all([...contexts].map(ctx=>ctx.close())) }
  };
}
async function input(page, data, fallback) {
  if(!bridges.has(page.context()))return fallback();
  const result=await action(page,data);
  if(process.env.DOPPIO_BROWSER_METRICS){
    fs.appendFileSync(process.env.DOPPIO_BROWSER_METRICS,JSON.stringify({op:data.op,...result})+'\n',{mode:0o600});
  }
  if(result.status==='refused')throw Error('browser refused');
  return result;
}
module.exports={launch,action,input,browser,profile:ctx=>path.dirname(path.dirname(bridges.get(ctx)))};
