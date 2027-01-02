// A disposable window in the same headless browser as local_replay. No native input.
const browserInput=require('../browser_use/chrome.cjs').input;
const origin = 'https://catalog.test';
const pages = new Map([
  ['/home', '<h1>Chrome</h1><p>New tab</p>'],
  ['/search', '<h1>Results</h1><p id="terms"></p><a href="/shop">Harbor gift shop</a>' +
    '<a href="/guide">Harbor Museum visitor guide</a>'],
  // The first DOM link is offscreen. The second is below the third on screen.
  ['/guide', '<h1>Visitor guide · HB-47</h1><p>Harbor Museum</p>' +
    '<a style="top:740px" href="/map">Map</a><a style="top:310px" href="/shop">Gift shop</a>' +
    '<a style="top:220px" href="/hours">Opening hours</a>'],
  ['/hours', '<h1>Opening hours</h1><p>Doors open at 09:45.</p><a href="/map">Map</a>'],
  ['/gallery', '<h1>Exhibits</h1><div style="display:flex;gap:20px">' +
    '<figure style="margin:0;padding:24px;background:#d4edff">LM-31<p>Starts 10:20</p></figure>' +
    '<figure style="margin:0;padding:24px;background:#ffdabb">KV-62<p>Starts 14:35</p></figure></div>'],
  ['/shop', '<h1>Gift shop · GS-29</h1><p>Pick up your order at the museum.</p>' +
    '<a style="top:410px" href="/pickup">Pickup instructions</a><div style="height:500px"></div>'],
  ['/pickup', '<h1>Pickup instructions</h1><p>Pickup deadline: 16:25</p>'],
  ['/map', '<h1>Museum map</h1>']
]);
const style = '<style>body{margin:24px;font:18px system-ui}a,button{display:block;width:360px;' +
  'padding:12px;margin:6px;background:#eff5ff;font:inherit;text-align:left}a[style]{position:absolute}' +
  '</style>';
let context, page, visits, pointers, opened, scrolls;

async function reset(browser) {
  await context?.close();
  context = await browser.newContext({offline:true, serviceWorkers:'block', acceptDownloads:false,
    viewport:{width:580,height:390}});
  visits = [];
  pointers = [];
  opened = [];
  scrolls = [];
  page = null;
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin || !pages.has(url.pathname) || !route.request().isNavigationRequest())
      return route.abort();
    visits.push(url.pathname + url.search);
    return route.fulfill({contentType:'text/html; charset=utf-8',
      body:'<!doctype html>' + style + pages.get(url.pathname)});
  });
  // Only the scorer consumes this evidence. Count misses and extra clicks too.
  await context.exposeBinding('recordPointer', (_, path) => pointers.push(path));
  await context.addInitScript(() => {
    document.addEventListener('click', e => {
      if (location.protocol === 'https:' && e.isTrusted && e.pointerType === 'mouse')
        window.recordPointer(e.target.closest('a')?.pathname ?? '');
    }, true);
  });
}

async function browse(query) {
  page = await context.newPage();
  const url = new URL(query === undefined ? '/home' : '/search', origin);
  if (query !== undefined) url.searchParams.set('q', query);
  await page.goto(url.href, {timeout:2000});
  if (query !== undefined) await page.locator('#terms').evaluate((el, q) => {el.textContent = q;}, query);
}

async function finder(names) {
  page = await context.newPage();
  await page.setContent('<!doctype html>' + style + '<h1>Desktop</h1>');
  await page.evaluate(names => {
    for (const name of names) {
      const button = document.createElement('button');
      button.textContent = name;
      button.ondblclick = () => {
        const title = document.createElement('h1');
        title.textContent = name;
        document.body.replaceChildren(title);
        document.body.dataset.folder = name;
      };
      document.body.append(button);
    }
  }, names);
}

async function visible() {
  return page.locator('a,button').evaluateAll(items => items.flatMap(el => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    return document.elementFromPoint(x,y) === el
      ? [{label:el.textContent, x:x / innerWidth, y:y / innerHeight}] : [];
  }));
}

module.exports = async function common(browser, cmd) {
  let observation;
  switch (cmd.action) {
    case 'reset':
      await reset(browser);
      break;
    case 'browse':
      await browse(cmd.query);
      break;
    case 'gallery':
      page = await context.newPage();
      await page.goto(origin + '/gallery', {timeout:2000});
      break;
    case 'close':
      if (!page || page.context() !== context) throw new Error('missing fixture page');
      await page.close();
      if (!page.isClosed() || context.pages().includes(page)) throw new Error('window remained');
      page = null;
      break;
    case 'repaint':
      await page.evaluate(() => { document.body.style.background = '#f9f8f4'; });
      break;
    case 'application':
      page = await context.newPage();
      await page.setContent('<h1>Orchid Studio</h1>');
      break;
    case 'finder':
      await finder(cmd.names);
      break;
    case 'view':
      return {document:visits.length.toString(16).padStart(16,'0'),items:await visible(), results:new URL(page.url()).pathname === '/search',
        image:(await page.screenshot({type:'jpeg',quality:75,timeout:2000})).toString('base64')};
    case 'scroll': {
      const from = await page.evaluate(() => window.scrollY);
      observation=await browserInput(page,{op:'scroll',x:cmd.x??0.5,y:cmd.y??0.5,lines:cmd.lines},
        ()=>page.evaluate(lines => window.scrollBy(0, -32 * lines), cmd.lines));
      scrolls.push({path:new URL(page.url()).pathname, from,
        to:await page.evaluate(() => window.scrollY), clicks:pointers.length});
      break;
    }
    case 'point': {
      const x = cmd.x * 580, y = cmd.y * 390;
      const link = await page.evaluate(([x,y]) =>
        document.elementFromPoint(x,y)?.closest('a')?.href, [x,y]);
      if (cmd.unchanged) {
        await page.evaluate(() => {
          for (const name of ['mousedown', 'click']) {
            document.addEventListener(name, e => e.preventDefault(), {once:true, capture:true});
          }
        });
      }
      const native=()=>page.mouse.click(x, y, {clickCount:cmd.double ? 2 : 1});
      if(page.url()==='about:blank'||cmd.double)await native();
      else observation=await browserInput(page,{op:cmd.name?'press':'click',name:cmd.name,x:cmd.x,y:cmd.y},native);
      if (link && !cmd.unchanged) {
        await page.waitForURL(link, {timeout:1500});
        await page.waitForLoadState('domcontentloaded', {timeout:1500});
      } else if (page.url() === 'about:blank') {
        const folder = await page.evaluate(() => document.body.dataset.folder);
        if (folder) opened.push(folder);
      }
      break;
    }
    case 'state':
      break;
    default:
      throw new Error('unsupported fixture action');
  }
  return {observation,visits, pointers, opened, scrolls, path:page ? new URL(page.url()).pathname : '',
    offset:page ? await page.evaluate(() => window.scrollY) : 0};
};
