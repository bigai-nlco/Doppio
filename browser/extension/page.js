// This function executes in Chrome's isolated world. All arguments are data.
export function inspect(phase, id, request) {
  const failure = reason => ({reason});
  const key = '__doppioBinding';
  const prior = globalThis[key];
  const normalize = s => String(s || '').replace(/\s+/g,' ').trim();
  const name = el => normalize(el.getAttribute('aria-label') ||
    (el.matches(control) && !el.isContentEditable && el.innerText) || el.title || el.alt || el.labels?.[0]?.innerText).slice(0,512);
  const control = 'a,button,summary,input,textarea,select,[role="button"],[role="link"],[role="checkbox"],[role="tab"],[contenteditable="true"]';
  const hit = (x,y) => {
    let node=document.elementFromPoint(x,y);
    while(node?.shadowRoot?.elementFromPoint(x,y) && node.shadowRoot.elementFromPoint(x,y)!==node)
      node=node.shadowRoot.elementFromPoint(x,y);
    return node?.closest(control) || node?.closest('label')?.control || node;
  };
  const field = el => el.matches('input:not([type]),input[type=text],input[type=search],textarea');
  const unsafe = el => el.matches(':disabled,[aria-disabled=true],input[type=password],input[type=file],input[type=hidden],input[type=submit]') ||
    el.closest('[inert],[aria-hidden=true]') ||
    /password|one-time-code|cc-|credit-card/i.test(el.autocomplete || '') ||
    el.matches('iframe,embed,object') ||
    (el.href && !/^https?:\/\//i.test(el.href));
  function container(el) {
    while(el && el!==document.documentElement) {
      if (/(auto|scroll)/.test(getComputedStyle(el).overflowY) && el.scrollHeight>el.clientHeight+1) return el;
      el=el.parentElement;
    }
    return document.scrollingElement;
  }
  if(phase==='clear'){
    if(prior?.id===id){prior.cleanup?.();delete globalThis[key]}
    return {};
  }
  if(phase==='typing'){
    const el=prior?.el;
    return {editable:prior?.id===id && !prior.missed && field(el) && !unsafe(el) &&
      el.value==='' && document.activeElement===el && document.hasFocus() && !el.readOnly};
  }
  if(phase==='read'){
    if(prior?.id!==id)return failure('stale');
    const {el,scroll,top,checked,expanded,selected,pressed,focus,href}=prior;
    if(prior.missed)return failure('intercepted');
    if(request.op==='scroll'){
      if(scroll?.isConnected && (scroll.scrollTop-top)*request.lines<0)return {effect:'scroll'};
    }else if(request.op==='fill'||request.op==='type'){
      if(el.isConnected && el.value===request.text)return {effect:'value'};
    }else if(prior.clicked){
      if(href && location.href===href && location.href!==request.url)return {effect:'route'};
      if(!el.isConnected)return {};
      if(checked!=null && el.checked!==checked)return {effect:'checked'};
      if(expanded!=null && el.getAttribute('aria-expanded')!==expanded)return {effect:'expanded'};
      if(selected!=null && el.getAttribute('aria-selected')!==selected)return {effect:'selected'};
      if(pressed!=null && el.getAttribute('aria-pressed')!==pressed)return {effect:'selected'};
      if(field(el)&&focus!==el && document.activeElement===el)return {effect:'focus'};
    }
    return {};
  }
  if(document.visibilityState!=='visible'||!document.hasFocus()||location.href!==request.url)
    return failure('stale');
  let x=request.x*innerWidth, y=request.y*innerHeight;
  let el=request.op==='type'?document.activeElement:hit(x,y);
  const match = node => node && (!request.href || node.href===request.href) &&
    (!request.name || name(node)===normalize(request.name));
  if(request.op==='press' && !match(el)){
    const candidates=[...document.querySelectorAll(control)].filter(c=>match(c) && c.checkVisibility());
    if(candidates.length!==1)return failure('target');
    el=candidates[0];
    const rects=Array.from(el.getClientRects()).slice(0,24);
    for(const rect of rects){
      x=rect.left+rect.width/2;y=rect.top+rect.height/2;
      if(hit(x,y)===el)break;
    }
  }
  if(request.bounds){
    const [left,top,right,bottom]=request.bounds;
    if(x/innerWidth<left || x/innerWidth>right || y/innerHeight<top || y/innerHeight>bottom)
      return failure('target');
  }
  if(!el||!match(el)||unsafe(el)||(request.field&&!field(el)))return failure('protected');
  if(request.op!=='type'&&hit(x,y)!==el)return failure('obscured');
  if(request.op==='press'&&!el.matches(control))return failure('target');
  if(['fill','type'].includes(request.op) && (!field(el)||el.readOnly||el.value!==''))return failure('protected');
  if(request.op==='key' && document.activeElement?.matches('input,textarea,[contenteditable=true]') && request.key!=='Tab')
    return failure('protected');
  const scroll=container(el);
  if(request.op==='scroll' && (request.lines>0 ? scroll.scrollTop<=0 :
     scroll.scrollTop+scroll.clientHeight>=scroll.scrollHeight-1))return failure('boundary');
  if(phase==='prepare'){
    prior?.cleanup?.();
    globalThis[key]={id,el,x,y,scroll,top:scroll.scrollTop,name:name(el),href:el.href,
      role:el.getAttribute('role'),type:el.type,owner:el.form,container:el.parentElement,
      empty:field(el) && el.value==='',
      expanded:el.getAttribute('aria-expanded'),selected:el.getAttribute('aria-selected'),
      focus:document.activeElement,checked:el.checked,pressed:el.getAttribute('aria-pressed')};
    return {x,y,href:el.href||null};
  }
  if(prior?.id!==id || prior.el!==el || prior.scroll!==scroll || prior.href!==el.href ||
      prior.name!==name(el) || Math.abs(prior.x-x)>1 || Math.abs(prior.y-y)>1)
    return failure('stale');
  // A stable point can acquire a different effect while the host is reviewing.
  // Keep only local node references and boolean state, never field contents.
  if(['press','click','fill','type'].includes(request.op) &&
     (prior.role!==el.getAttribute('role') || prior.type!==el.type || prior.owner!==el.form ||
      prior.container!==el.parentElement || prior.empty!==(field(el) && el.value==='') ||
      prior.checked!==el.checked || prior.pressed!==el.getAttribute('aria-pressed') ||
      prior.selected!==el.getAttribute('aria-selected') || prior.expanded!==el.getAttribute('aria-expanded')))
    return failure('stale');
  if(['press','click','fill'].includes(request.op)){
    const events=['pointerdown','mousedown','mouseup','click'];
    function check(e){
      if(!e.isTrusted)return;
      const path=e.composedPath();
      const label=[...(el.labels||[])].some(l=>path.includes(l));
      if ((!path.includes(el)&&!label) || !el.isConnected || unsafe(el) ||
          name(el)!==prior.name || prior.href!==el.href || hit(e.clientX,e.clientY)!==el) {
        prior.missed=true;
        e.preventDefault();
        e.stopImmediatePropagation();
      }else if(e.type==='click'){
        prior.clicked=true;
        prior.cleanup();
      }
    }
    prior.cleanup=()=>events.forEach(k=>removeEventListener(k,check,true));
    for(const k of events)addEventListener(k,check,true);
    setTimeout(prior.cleanup,450);
  }
  return {x,y,lineHeight:Math.min(50,Math.max(1,Math.floor(innerHeight/12)))};
}
