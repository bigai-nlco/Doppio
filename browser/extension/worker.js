import {inspect} from './page.js';

const refuse = reason => ({status:'refused',reason});
const unknown = reason => ({status:'unknown',reason});
const verified = effect => ({status:'verified',effect});
const sleep = ms => new Promise(resolve=>setTimeout(resolve,ms));
const keys = {ArrowLeft:37,ArrowUp:38,ArrowRight:39,ArrowDown:40,Tab:9};
let binding, attached, idle, port;
const send = (tabId,method,params={}) => chrome.debugger.sendCommand({tabId},method,params);

async function detach(){
  clearTimeout(idle);
  const tabId=attached;
  attached=undefined;
  if(tabId!=null)await chrome.debugger.detach({tabId}).catch(()=>{});
}
chrome.debugger.onDetach.addListener(({tabId})=>{
  if(attached===tabId){attached=undefined;binding=null}
});
async function attach(tabId){
  clearTimeout(idle);
  if(attached!==tabId){
    await detach();
    await chrome.debugger.attach({tabId},'1.3');
    attached=tabId;
  }
  idle=setTimeout(detach,12000);
}

function valid(a){
  if(!['click','press','fill','scroll','type','key'].includes(a.op))return false;
  if(typeof a.url!=='string'||!/^https?:\/\//.test(a.url)||a.url.length>8192)return false;
  if(![a.x,a.y].every(v=>Number.isFinite(v)&&v>=0&&v<1))return false;
  if(a.window && (!Array.isArray(a.window)||a.window.length!==4||!a.window.every(Number.isFinite)))return false;
  if(a.bounds && (!Array.isArray(a.bounds)||a.bounds.length!==4||!a.bounds.every(Number.isFinite)))return false;
  if(a.op==='press' && !a.name&&!a.href)return false;
  if(a.op==='scroll' && (!Number.isInteger(a.lines)||!a.lines||Math.abs(a.lines)>12))return false;
  if(a.op==='key'&&!Object.hasOwn(keys,a.key))return false;
  if(['fill','type'].includes(a.op)&&(typeof a.text!=='string'||!a.text.length||a.text.length>2048||/[\u0000-\u001f]/.test(a.text)))return false;
  return true;
}
async function active(a, expected){
  const w=await chrome.windows.getLastFocused({windowTypes:['normal']});
  if(!w.focused || w.state==='minimized' || (a.window && [w.left,w.top,w.width,w.height].some((v,i)=>Math.abs(v-a.window[i])>3)))return;
  const [tab]=await chrome.tabs.query({active:true,windowId:w.id});
  if(!tab||tab.discarded||tab.url!==a.url||tab.pendingUrl||expected && (tab.id!==expected.tabId || w.id!==expected.windowId))return;
  return tab;
}
async function dom(b,phase){
  const target=b.documentId?{tabId:b.tabId,documentIds:[b.documentId]}:{tabId:b.tabId,frameIds:[0]};
  const [result]=await chrome.scripting.executeScript({target,world:'ISOLATED',func:inspect,args:[phase,b.ticket,b.data],injectImmediately:true});
  if(!result?.result || b.documentId && result.documentId!==b.documentId)throw Error();
  b.documentId=result.documentId;
  return result.result;
}
async function clear(b){
  if(!b)return;
  if(binding===b)binding=null;
  clearTimeout(b.timer);
  await dom(b,'clear').catch(()=>{});
}
async function prepare(a){
  await clear(binding);
  if(!valid(a))return refuse('invalid');
  const tab=await active(a);
  if(!tab)return refuse('foreground');
  await attach(tab.id);
  const b={tabId:tab.id,windowId:tab.windowId,data:a,ticket:crypto.randomUUID()};
  const point=await dom(b,'prepare');
  if(point.reason)return refuse(point.reason);
  b.href=point.href;
  b.until=performance.now()+1500;
  b.timer=setTimeout(()=>clear(b),1600);
  binding=b;
  return {status:'ready',ticket:b.ticket};
}
async function landed(id, href) {
  const frame=await chrome.webNavigation.getFrame({tabId:id,frameId:0}).catch(()=>null);
  if(!frame||frame.errorOccurred||frame.url!==href)return;
  const [view]=await chrome.scripting.executeScript({
    target:{tabId:id,documentIds:[frame.documentId]},world:'ISOLATED',
    func:()=>document.visibilityState==='visible' && document.hasFocus() &&
      document.readyState!=='loading' && !!document.body?.childElementCount
  }).catch(()=>[]);
  if(view?.result)return frame;
}
async function commit(a){
  const b=binding;
  if(!b||a.ticket!==b.ticket)return refuse('stale');
  binding=null;clearTimeout(b.timer);
  let posted=false;
  const {tabId,data}=b;
  const created=new Set();
  const opened=({sourceTabId,tabId:child})=>{if(sourceTabId===tabId)created.add(child)};
  const popup=t=>{if(t.openerTabId===tabId)created.add(t.id)};
  chrome.webNavigation.onCreatedNavigationTarget.addListener(opened);
  chrome.tabs.onCreated.addListener(popup);
  try{
    if(a.phase!=='commit'||performance.now()>=b.until||!await active(data,b))return refuse('revoked');
    const point=await dom(b,'commit');
    if(point.reason)return refuse(point.reason);
    const {x,y}=point;
    if(!await active(data,b)||attached!==tabId || !port || performance.now()>=b.until)return refuse('stale');
    const mouse=(type,fields={})=>send(tabId,'Input.dispatchMouseEvent',{type,x,y,...fields});
    posted=true;
    if(data.op==='scroll'){
      await mouse('mouseWheel',{deltaY:-point.lineHeight*data.lines,deltaX:0});
    }else if(data.op==='key'){
      const ev={key:data.key,code:data.key,windowsVirtualKeyCode:keys[data.key]};
      try{await send(tabId,'Input.dispatchKeyEvent',{type:'rawKeyDown',...ev})}
      finally{await send(tabId,'Input.dispatchKeyEvent',{type:'keyUp',...ev})}
      return unknown('posted');
    }else{
      if(data.op!=='type'){
        try{await mouse('mousePressed',{button:'left',buttons:1,clickCount:1})}
        finally{await mouse('mouseReleased',{button:'left',buttons:0,clickCount:1})}
      }
      if(data.op==='type'||data.op==='fill'){
        if(!await active(data,b)||!(await dom(b,'typing')).editable)return unknown('focus');
        await send(tabId,'Input.insertText',{text:data.text});
      }
    }
    const until=performance.now()+(b.href?1400:320);
    for (let backoff=8;performance.now()<until;backoff=Math.min(65,backoff*2)){
      if(b.href){
        for(const id of created){
          const child=await chrome.tabs.get(id).catch(()=>null);
          if(child?.url===b.href && child.active && !child.pendingUrl && await landed(id,b.href))
            return verified('popup');
        }
        const tab=await chrome.tabs.get(tabId);
        if(tab.active && tab.url===b.href && !tab.pendingUrl && tab.url!==data.url){
          const frame=await landed(tabId,b.href);
          if(frame)
            return verified(frame.documentId===b.documentId?'route':'navigation');
        }
      }
      const proof=await dom(b,'read').catch(()=>null);
      if(proof?.reason)return unknown(proof.reason);
      if(proof?.effect)return verified(proof.effect);
      if(!proof && !b.href)break;
      await sleep(backoff);
    }
    return unknown('unconfirmed');
  }catch{return posted?unknown('interrupted'):refuse('stale')}
  finally{
    chrome.webNavigation.onCreatedNavigationTarget.removeListener(opened);
    chrome.tabs.onCreated.removeListener(popup);
    await clear(b);
  }
}
function connect(){
  const conn=chrome.runtime.connectNative('dev.doppio.browser');
  port=conn;
  conn.onMessage.addListener(async msg=>{
    let value;
    try{value=await (msg.phase==='prepare'?prepare(msg):commit(msg))}
    catch{value=msg.phase==='commit'?unknown('bridge'):refuse('unavailable')}
    if(port===conn)conn.postMessage({...value,request:msg.request});
  });
  conn.onDisconnect.addListener(()=>{
    void chrome.runtime.lastError;
    if(port===conn){port=null;clear(binding);detach();setTimeout(connect,3000)}
  });
}
connect();
