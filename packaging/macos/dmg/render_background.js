// node render_background.js  ->  background.png (660x400) and background@2x.png (1320x800), next to this file.
const path = require('path');
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  for (const [scale, name] of [[1, 'background.png'], [2, 'background@2x.png']]) {
    const page = await browser.newPage({ viewport: { width: 660, height: 400 }, deviceScaleFactor: scale });
    await page.goto('file://' + path.join(__dirname, 'background.html'));
    await page.screenshot({ path: path.join(__dirname, name) });
    await page.close();
  }
  await browser.close();
})();
