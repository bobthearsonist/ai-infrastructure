// Print the Neko browser's amazon.com cookies and User-Agent as JSON. The output is a live
// session: only ever pipe it into import-session.py, never to a terminal or log.
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const cookies = await browser.contexts()[0].cookies('https://www.amazon.com');
  const { userAgent } = await (await browser.newBrowserCDPSession()).send('Browser.getVersion');
  // Exit rather than browser.close(), so the shared browser is left alone.
  process.stdout.write(JSON.stringify({ userAgent, cookies }), () => process.exit(0));
})().catch((e) => {
  console.error(`export: ${e.message}`);
  process.exit(1);
});
