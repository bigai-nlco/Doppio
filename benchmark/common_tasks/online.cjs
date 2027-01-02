// Explicit network check only. Disposable Chrome, fixed public documentation,
// no user profile, no arbitrary model-generated URLs or form submissions.
const {createRequire} = require("node:module");
const {realpathSync} = require("node:fs");
const {chromium} = createRequire(realpathSync(process.argv[2]))("playwright");
const assert = require("node:assert/strict");

async function run() {
  const browser = await chromium.launch({channel:"chrome", chromiumSandbox:true, headless:true,
    args:["--disable-background-networking"]});
  try {
    const context = await browser.newContext({serviceWorkers:"block", acceptDownloads:false, viewport:{width:1280,height:820}});
    const origin = "https://docs.python.org";
    await context.route("**/*", route => {
      const request = route.request();
      return new URL(request.url()).origin === origin && request.method() === "GET" ?
        route.continue() : route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    for (const topic of ["pathlib", "datetime"]) {
      const started = Date.now();
      const response = await page.goto(origin + "/3/search.html?q=" + topic, {waitUntil:"domcontentloaded"});
      assert(response.ok());
      const result = page.locator('#search-results a[href*="library/' + topic + '.html"]').first();
      await result.scrollIntoViewIfNeeded();
      const bounds = await result.boundingBox();
      assert(bounds && bounds.width > 0);
      await Promise.all([page.waitForURL(url => url.origin === origin && url.pathname.endsWith("/library/" + topic + ".html")),
        page.mouse.click(bounds.x+4, bounds.y+6)]);
      await page.locator("h1").first().waitFor();
      assert((await page.title()).toLowerCase().includes(topic));
      await page.mouse.move(640,500);
      const before = await page.evaluate(() => scrollY);
      await page.mouse.wheel(0,160);
      await page.waitForFunction(y => window.scrollY > y, before);
      assert.equal(context.pages().length,1);
      console.log(JSON.stringify({topic, searches:1, clicks:1, scrolled:true, elapsed_ms:Date.now()-started}));
    }
  } finally {
    await browser.close();
  }
}
run().catch(error => {
  console.error(error.name, error.message.split("\n")[0].slice(0,125));
  process.exitCode=1;
});
