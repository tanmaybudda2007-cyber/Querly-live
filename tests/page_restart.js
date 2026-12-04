// Browser test: three sessions in a row on the real page, without reloading.
// The server is faked inside the browser (routeWebSocket), so no keys are needed.
//   npm i -D playwright && npx playwright install chromium   (once)
//   node tests/page_restart.js            -> prints PASS/FAIL, exit code 1 on failure
// Guards the v11.3 fix: before it, the mic button did nothing after the first stop.
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const path = require('path');
  const html = fs.readFileSync(process.argv[2] || path.join(__dirname, '..', 'static', 'index.html'), 'utf8');
  const b = await chromium.launch({ args: ['--use-fake-ui-for-media-stream',
                                           '--use-fake-device-for-media-stream'] });
  const ctx = await b.newContext({ viewport: { width: 1360, height: 900 } });
  await ctx.grantPermissions(['microphone'], { origin: 'http://localhost:8000' });
  const p = await ctx.newPage();
  const errors = [], log = [];
  p.on('pageerror', e => errors.push(String(e)));
  await p.route('http://localhost:8000/', r => r.fulfill({ contentType: 'text/html', body: html }));
  await p.route('http://localhost:8000/api/config', r => r.fulfill({ contentType: 'application/json',
     body: JSON.stringify({ has_key: true, web: { enabled: true }, retrieval: { enabled: false } }) }));
  let session = 0;
  await p.routeWebSocket('ws://localhost:8000/ws', ws => {
    const mine = ++session;
    ws.onMessage(msg => {
      if (typeof msg !== 'string') return;
      const m = JSON.parse(msg);
      log.push('s' + mine + ' client>' + m.type);
      if (m.type === 'start') {
        ws.send(JSON.stringify({ type: 'started', session: 's' + mine }));
        // same gen:idx keys in both sessions, exactly like the real server
        setTimeout(() => ws.send(JSON.stringify({ type: 'final', gen: 1, idx: 0,
          text: 'session ' + mine + ' line one' })), 200);
        setTimeout(() => ws.send(JSON.stringify({ type: 'final', gen: 1, idx: 1,
          text: 'session ' + mine + ' line two' })), 400);
      }
      if (m.type === 'stop') {
        ws.send(JSON.stringify({ type: 'closed', session: 's' + mine, seconds: 2,
                                 final_checks: mine === 1 }));
        if (mine === 1) {
          // session 1's last check arrives AFTER session 2 has started
          setTimeout(() => ws.send(JSON.stringify({ type: 'checks', items: [{
            claim: 'Session one claim', key: '1:1', verdict: 'not_searched',
            category: 'unverified', priority: 'high', question: 'q1', others: [] }] })), 2500);
          setTimeout(() => ws.send(JSON.stringify({ type: 'final_checks_done' })), 2700);
        }
      }
    });
  });
  await p.goto('http://localhost:8000/');
  await p.waitForTimeout(600);
  const status = () => p.textContent('#statusText');
  await p.click('#record');  await p.waitForTimeout(1200);
  const statusSession1 = await status();
  await p.click('#record');  await p.waitForTimeout(600);     // stop 1
  const statusAfterStop = await status();
  const enabled = await p.isEnabled('#record');
  await p.click('#record');  await p.waitForTimeout(1200);    // start 2
  const statusSession2 = await status();
  await p.waitForTimeout(2500);                                 // session 1's late check lands
  await p.click('#record');  await p.waitForTimeout(600);     // stop 2
  await p.click('#record');  await p.waitForTimeout(1200);    // start 3
  await p.click('#record');  await p.waitForTimeout(600);     // stop 3
  const lines = await p.evaluate(() => [...document.querySelectorAll('#lyrics .line')].map(l => l.className.replace('line', '').trim() + ' | ' + l.textContent));
  const want = ['session 1 line one', 'session 1 line two', 'session 2 line one',
                'session 2 line two', 'session 3 line one', 'session 3 line two'];
  const texts = lines.map(l => l.split(' | ')[1]);
  const results = [
    ['the mic starts again after stop, three times', log.filter(x => x.endsWith('>start')).length === 3],
    ['no session overwrites another session\'s lines', JSON.stringify(texts) === JSON.stringify(want)],
    ['a late check flags its own session\'s line only',
     (lines[1] || '').includes('flag-') && !(lines[3] || '').includes('flag-')],
    ['the status is not stuck after stop', statusSession2 !== statusAfterStop || statusSession2 === 'connecting to Sarvam\u2026'],
    ['no page errors', errors.length === 0],
  ];
  let failed = 0;
  results.forEach(([name, ok]) => { console.log((ok ? '  [PASS] ' : '  [FAIL] ') + name); if (!ok) failed++; });
  if (failed) console.log(JSON.stringify({ lines, log, errors }, null, 1));
  console.log(failed ? failed + ' FAILED' : 'ALL ' + results.length + ' PAGE CHECKS PASSED');
  await b.close();
  process.exit(failed ? 1 : 0);
})();
