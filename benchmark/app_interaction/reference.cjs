'use strict';

// A separate offline profile. Only a screenshot is exposed to the controller.
let page;
let original;
module.exports = async function reference(browser, cmd) {
  if (cmd.check) {
    const current = await page.screenshot({type: 'jpeg', quality: 90});
    return {unchanged: original.equals(current) && page.url() === 'about:blank'};
  }
  if (!page) {
    page = await browser.newPage({viewport: {width: 720, height: 640}, offline: true});
  }
  if (![2, 3, 4, 6].includes(cmd.ratio)) throw new Error('Invalid specimen');
  const height = cmd.ratio * 68;
  const y = 530 - height;
  await page.setContent(`<style>body{margin:0;background:#f0f3f7}</style>
    <svg width="720" height="640" xmlns="http://www.w3.org/2000/svg">
      <g stroke="#334155" stroke-width="2">
        <path fill="#c6d7e5" d="M320 530v-${height}l-68 -24v${height}Z"/>
        <path fill="#91abc7" d="M320 530v-${height}l68 -24v${height}Z"/>
        <path fill="white" d="M320 ${y}l-68 -24 68 -24 68 24Z"/>
        <path d="M419 530h14m-7 0V${y}m-7 0h14"/>
      </g>
      <g font-family="Arial" font-size="26" fill="#17293d">
        <text x="162" y="40">BUILDING MASSING · DIMENSIONS</text>
        <text x="447" y="${540-height/2}">Z = ${2*cmd.ratio} m</text>
        <text x="183" y="574">X = 2 m</text>
        <text x="348" y="574">Y = 2 m</text>
      </g>
    </svg>`);
  original = await page.screenshot({type: 'jpeg', quality: 90});
  return {image: original.toString('base64')};
};
