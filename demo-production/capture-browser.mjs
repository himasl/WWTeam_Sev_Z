import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';

const { chromium } = createRequire(new URL('../frontend/package.json', import.meta.url))('playwright');
const base = process.env.DEMO_URL;
assert(base && ['localhost', '127.0.0.1'].includes(new URL(base).hostname), 'Local demo server required');
const output = resolve(process.env.DEMO_ASSETS);
const directory = join(output, 'viewport');
await mkdir(output, { recursive: true });
await mkdir(directory);
const roles = JSON.parse(await readFile(process.env.DEMO_ROLES, 'utf8'));
const token = Object.entries(roles).find(([, role]) => role[0] === 'lorp' && role[2] === 'dispatcher')?.[0];
assert(token, 'Temporary dispatcher credential missing');

const browser = await chromium.launch({
  executablePath: process.env.ZAVOZ_CHROMIUM || undefined,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
});
const context = await browser.newContext({
  viewport: { width: 1536, height: 864 },
  deviceScaleFactor: 1.25,
  locale: 'ru-RU',
  colorScheme: 'light',
  serviceWorkers: 'block',
});
const page = await context.newPage();
const nav = name => page.getByRole('navigation', { name: 'Разделы приложения' })
  .getByRole('link', { name, exact: true });
const hasText = async (target, pattern) => {
  await target.getByText(pattern, { exact: typeof pattern === 'string' }).first().waitFor();
};
const response = (path, params = {}) => page.waitForResponse(item => {
  const url = new URL(item.url());
  return url.pathname.endsWith(path)
    && Object.entries(params).every(([key, value]) => url.searchParams.get(key) === value);
});
const ready = async pending => {
  const result = await pending;
  assert.equal(result.status(), 200, new URL(result.url()).pathname);
  return result.json();
};
const mark = (locator, ms = 1300) => locator.evaluate((element, duration) => {
  element.setAttribute('data-demo-highlight', '');
  setTimeout(() => element.removeAttribute('data-demo-highlight'), duration);
}, ms);
const scroll = (locator, ms = 540, inset = 24) => locator.evaluate((element, options) => {
  const from = window.scrollY;
  const to = Math.max(0, from + element.getBoundingClientRect().top - options.inset);
  const started = performance.now();
  return new Promise(resolve => {
    function tick(now) {
      const t = Math.min(1, (now - started) / options.ms);
      const eased = t * t * (3 - 2 * t);
      window.scrollTo(0, from + (to - from) * eased);
      if (t < 1) requestAnimationFrame(tick);
      else resolve();
    }
    requestAnimationFrame(tick);
  });
}, { ms, inset });
const blur = () => page.evaluate(() => document.activeElement?.blur());

try {
  await context.route('**/*', route =>
    new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  await page.goto(base);
  await page.getByLabel('Локальный токен').fill(token);
  await page.getByRole('button', { name: 'Войти', exact: true }).click();
  await page.getByRole('heading', { name: 'Оперативный центр' }).waitFor();
  await page.addStyleTag({ content: `
    * { cursor: none !important }
    [data-demo-highlight] {
      outline: 2px solid #009c91 !important;
      outline-offset: -2px;
      box-shadow: inset 0 0 0 1px #0e948435, 0 0 12px #00897b38;
      animation: demo-highlight 180ms ease-out both;
    }
    [data-demo-highlight] > :is(td, th) { background-color: #e2f5ee !important }
    [data-demo-highlight] > td { font-weight: 700; color: #15574e }
    @keyframes demo-highlight {
      from { outline-color: #009c9100; }
      to { outline-color: #009c91; }
    }
  ` });

  const map = page.locator('.operations-grid .geo-panel');
  await map.locator('.maplibregl-canvas').waitFor();
  for (const town of ['Нижнеянск', 'Северный', 'Усть-Куйга']) await hasText(map, town);
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(500);

  const cdp = await context.newCDPSession(page);
  const frames = [];
  let firstFrame;
  const initialFrame = new Promise(resolve => { firstFrame = resolve; });
  cdp.on('Page.screencastFrame', ({ data, metadata, sessionId }) => {
    void cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {});
    if (!metadata.timestamp) return;
    const filename = String(frames.length).padStart(6, '0') + '.jpg';
    frames.push({ filename, timestamp: metadata.timestamp, write: writeFile(join(directory, filename), data, 'base64') });
    if (frames.length === 1) firstFrame();
  });
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 95, maxWidth: 1920, maxHeight: 1080, everyNthFrame: 1 });
  await initialFrame;
  const start = performance.now();
  const at = async seconds => {
    const delay = seconds * 1000 - (performance.now() - start);
    if (delay > 0) await page.waitForTimeout(delay);
  };
  console.log('Recording browser viewport');

  await at(0.65);
  await mark(map, 1900);
  await at(3.2);
  await mark(nav('Прогнозы'), 800);
  await at(3.7);
  await nav('Прогнозы').click();

  const archive = page.getByRole('region', { name: 'Публичный архив Яны' });
  await scroll(archive, 500);
  const horizon = archive.getByLabel('Горизонт архива');
  const date = archive.getByLabel('Дата архива');
  const metric = archive.getByLabel('Показатель архива');
  const model = archive.getByLabel('Модель архива');
  const table = archive.getByRole('table', { name: 'Прогноз глубины по суткам' });
  await at(4.5);
  await mark(metric, 850);
  await metric.selectOption('depth');
  await date.fill('2026-09-25');
  await horizon.selectOption('1');
  await model.selectOption('ridge_ar');
  await blur();
  await table.getByText('Архивный расчёт', { exact: true }).first().waitFor();

  await at(6.7);
  await mark(horizon, 950);
  const trajectory = response('/stage9/trajectory', { horizon_days: '3', as_of: '2026-09-25' });
  await horizon.selectOption('3');
  await ready(trajectory);
  await table.locator('tbody tr').nth(2).waitFor();
  const values = await table.locator('tbody td:nth-child(2)').allTextContents();
  assert.deepEqual(values.map(value => value.replace(/\s/g, ' ')), ['102,98 см', '103,92 см', '95,27 см']);
  await at(7.7);
  await mark(archive.locator('.recharts-line-dots').last(), 1900);
  await mark(table.locator('tbody'), 2200);

  const replay = page.getByRole('region', { name: 'Реплей глубины РЕЧ-22' });
  const slider = replay.getByLabel('Сегодня = дата D');
  const restrictions = replay.getByRole('table', { name: 'Ограничения по бюллетеням не позже D' });
  await at(9.8);
  await scroll(replay, 780);
  await at(10.8);
  await mark(slider, 2300);
  const limited = response('/stage93/rolling-replay', { decision_date: '2026-09-24', vessel_class: 'demo-main' });
  for (let day = 20; day < 24; day++) {
    await slider.press('ArrowRight');
    await page.waitForTimeout(75);
  }
  const limits = await ready(limited);
  assert.deepEqual([limits.current.depth_cm, limits.current.allowed_load_t], [135, 16]);
  await mark(restrictions.getByRole('row', { name: /2026-09-24/ }), 2300);
  await at(13.45);
  const closed = response('/stage93/rolling-replay', { decision_date: '2026-09-25', vessel_class: 'demo-main' });
  await slider.press('ArrowRight');
  const closure = await ready(closed);
  assert.deepEqual([closure.current.depth_cm, closure.current.status], [105, 'closed']);
  await blur();
  await mark(restrictions.getByRole('row', { name: /2026-09-25/ }), 2400);
  await at(15.15);
  await mark(nav('Сценарии'), 800);
  await at(15.7);
  await nav('Сценарии').click();

  const summary = page.getByText('Яна 2026 · сравнение реки и автоперевозки', { exact: true });
  const panel = summary.locator('..');
  await at(16.55);
  await mark(summary, 1200);
  const loaded = response('/stage9/multimodal-replay');
  await at(17.25);
  await summary.click();
  const replayResult = (await ready(loaded)).corrected_replay.solution;
  assert.deepEqual([replayResult.tonnes_received, replayResult.shortage_t,
    replayResult.transport_spend_rub, replayResult.verified], [8, 2, 55200, true]);
  assert.deepEqual(replayResult.assignments.flatMap(row => row.legs.map(leg => leg.mode)), ['transfer', 'road']);
  const compare = panel.getByRole('table', { name: 'Сравнение планов Яны' });
  const route = panel.getByRole('table', { name: 'Маршрут и перевалка' });
  const verification = panel.getByText('Модельный план проверен независимым симулятором.');
  const corrected = compare.getByRole('row', { name: /Корректировка с перевалкой/ });
  await verification.waitFor();
  await scroll(panel, 400, 68);

  await at(19.2);
  await mark(corrected, 2800);
  await at(22);
  await mark(route.locator('tbody'), 2750);
  await at(25.3);
  await mark(verification, 5100);
  await mark(corrected, 5100);
  await at(30.3);
  await cdp.send('Page.stopScreencast');
  await Promise.all(frames.map(frame => frame.write));
  assert(frames.length >= 100, 'Too few screen frames to show motion');
  const first = frames[0].timestamp;
  const timeline = frames.map(({ filename, timestamp }) => ({ filename, seconds: timestamp - first }));
  assert(timeline.at(-1).seconds >= 25, 'Recording ended before the final highlight');
  await writeFile(join(output, 'browser-frames.json'), JSON.stringify(timeline));
  console.log(`Captured ${frames.length} viewport frames`);
} finally {
  await browser.close();
}
