// Test-only local pages. The parent may send structured data, never selectors,
// URLs, JavaScript, application names or commands to execute on the host.
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {createInterface} = require('node:readline');
const {createRequire} = require('node:module');
const {chromium} = process.argv[2] ? createRequire(process.argv[2])('playwright') : require('playwright');
const html = readFileSync(path.join(__dirname, 'replay_form.html'), 'utf8');
let context, pages, active, web, visited;

// A reserved .test origin and intercepted navigations keep even the search
// query offline. Real anchor clicks drive Chrome's document transitions.
const catalog = new Map([
  ['/find', '<h1>Results</h1><a href="/store">Observatory store</a><br><a href="/guide">Observatory visitor guide</a>'],
  ['/store', '<h1>Store</h1><a href="/find">Search</a>'],
  ['/guide', '<h1>Visitor guide</h1><a href="/map">Map</a><br><a href="/hours">Visitor hours</a>'],
  ['/map', '<h1>Map</h1><a href="/guide">Visitor guide</a>'],
  ['/hours', '<h1>Schedule</h1><a href="/map">Visitor entrance opens at 10:30</a>']
]);

async function run(browser, cmd) {
  if (cmd.op === 'voice') return require('./voice_tasks/pages.cjs')(browser, cmd);
  if (cmd.op === 'travel') return require('./common_tasks/travel.cjs')(browser, cmd);
  if (cmd.op === 'board') return require('./common_tasks/board.cjs')(browser, cmd);
  if (cmd.op === 'reference') return require('./app_interaction/reference.cjs')(browser, cmd);
  if (cmd.op === 'common') return require('./common_tasks/host.cjs')(browser, cmd);
  if (cmd.op === 'reset') {
    await context?.close();
    context = await browser.newContext({
      serviceWorkers: 'block', offline: true, acceptDownloads: false,
      viewport: {width: 580, height: 390}
    });
    web = null;
    visited = [];
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== 'https://catalog.test' || !catalog.has(url.pathname)
          || !route.request().isNavigationRequest()) return route.abort();
      visited.push(url.pathname + url.search);
      return route.fulfill({contentType: 'text/html; charset=utf-8',
        body: '<!doctype html><title>Local catalog</title>' + catalog.get(url.pathname)});
    });
    pages = [];
    for (const name of ['A', 'B', 'Viewer']) {
      const page = await context.newPage();
      await page.setContent(html);
      await page.evaluate(name => {
        document.querySelector('h1').textContent = 'Draft ' + name;
        document.addEventListener('input', e => {
          e.target.dataset.edits = String(Number(e.target.dataset.edits || 0) + 1);
        });
        document.addEventListener('submit', e => {
          e.preventDefault();
          document.body.dataset.submitted = 'yes';
        });
      }, name);
      pages.push(page);
    }
    active = 0;
    await pages[active].bringToFront();
  } else if (cmd.op === 'show' && [0, 1, 2].includes(cmd.index)) {
    await pages[cmd.index].bringToFront();
    active = cmd.index;
  } else if (cmd.op === 'write' && [0, 1].includes(cmd.index)
             && typeof cmd.value === 'string' && cmd.value.length <= 120) {
    const field = pages[active].locator('input').nth(cmd.index);
    if ((await field.inputValue()) !== '') throw new Error('occupied');
    await field.fill(cmd.value, {timeout: 1200});
  } else if (cmd.op === 'search' && (!web || web.owner === active) && typeof cmd.query === 'string'
             && cmd.query.length > 0 && cmd.query.length <= 384) {
    web = {page: await context.newPage(), owner: active};
    const url = new URL('https://catalog.test/find');
    url.searchParams.set('q', cmd.query);
    await web.page.goto(url.href, {timeout: 1800});
  } else if (cmd.op === 'follow' && web && web.owner === active
             && Number.isInteger(cmd.index) && cmd.index >= 0 && cmd.index < 2) {
    const link = web.page.locator('a').nth(cmd.index);
    await link.click({timeout: 1200});
    await web.page.waitForLoadState('domcontentloaded', {timeout: 1200});
  } else if (cmd.op === 'observe') {
    const page = web && web.owner === active ? web.page : pages[active];
    const fields = await page.locator('label').evaluateAll(labels => labels.map(label => ({
      label: label.textContent, empty: !label.querySelector('input').value
    })));
    const image = await page.screenshot({type:'jpeg', quality:65, timeout:2000});
    const links = await page.locator('a').allInnerTexts();
    return {image: image.toString('base64'), fields, links,
      results: links.length > 0 && new URL(page.url()).pathname === '/find'};
  } else if (cmd.op !== 'state') {
    throw new Error('unsupported');
  }
  const documents = await Promise.all(pages.map(page => page.evaluate(() => ({
    values: [...document.querySelectorAll('input')].map(field => field.value),
    edits: [...document.querySelectorAll('input')].map(field => Number(field.dataset.edits || 0)),
    submitted: !!document.body.dataset.submitted
  }))));
  const state = {active, documents};
  if (web) state.browser = {
    owner: web.owner, visited, title: await web.page.locator('h1').innerText({timeout: 1000}),
    links: await web.page.locator('a').allInnerTexts()
  };
  return state;
}

async function main() {
  const browser = process.env.DOPPIO_TEST_CHROME_EXTENSION === "1" ? require("./browser_use/chrome.cjs").browser(chromium) : await chromium.launch({channel:process.env.DOPPIO_TEST_BROWSER || 'chrome',
    headless:true, chromiumSandbox:true, timeout:10000, args:['--disable-background-networking']});
  try {
    for await (const line of createInterface({input: process.stdin})) {
      let request;
      try {
        const input=JSON.parse(line);
        request=input.request;
        const reply = await run(browser, input);
        process.stdout.write(JSON.stringify({...reply,request}) + '\n');
      } catch (error) {
        // A single bad input must not strand the next task waiting for a dead host.
        process.stdout.write(JSON.stringify({request,failed:true,stage:error.name==='TimeoutError'?'timeout':'rejected'})+'\n');
      }
    }
  } finally {
    await browser.close();
  }
}
main().catch(error => {console.error('Local browser fixture failed', error.name); process.exitCode = 1;});
