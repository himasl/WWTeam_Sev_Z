import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { tmpdir } from 'node:os';

const project = fileURLToPath(new URL('../', import.meta.url));
const require = createRequire(join(project, 'frontend/package.json'));
const { chromium } = require('playwright');
const output = resolve(process.env.DEMO_ASSETS ?? join(tmpdir(), 'zavoz-video-work', 'assets'));
const base = process.env.DEMO_URL ?? 'http://127.0.0.1:19373';
const rolesFile = process.env.DEMO_ROLES ?? join(tmpdir(), 'zavoz-video-work', 'roles.json');
const replayPath = '/stage9/multimodal-replay';

assert(['localhost', '127.0.0.1'].includes(new URL(base).hostname), 'Local demo server required');
await mkdir(output, { recursive: true });
const roles = JSON.parse(await readFile(rolesFile, 'utf8'));
const token = Object.entries(roles).find(([, role]) => role[0] === 'lorp' && role[2] === 'dispatcher')?.[0];
assert(token, 'Temporary dispatcher credential missing');

const browser = await chromium.launch({
  executablePath: process.env.ZAVOZ_CHROMIUM || undefined,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
});
const context = await browser.newContext({
  viewport: { width: 1440, height: 1000 },
  deviceScaleFactor: 2,
  colorScheme: 'light',
  reducedMotion: 'reduce',
  serviceWorkers: 'block',
});
const page = await context.newPage();
const clips = {};
const nav = name => page.getByRole('navigation', { name: 'Разделы приложения' }).getByRole('link', { name, exact: true });
const response = (path, params = {}) => page.waitForResponse(item => {
  const url = new URL(item.url());
  return url.pathname.endsWith(path) && Object.entries(params).every(([key, value]) => url.searchParams.get(key) === value);
});
const ready = async pending => {
  const result = await pending;
  assert.equal(result.status(), 200, new URL(result.url()).pathname);
  return result.json();
};

async function shot(name, first, last = first, marks = {}) {
  await first.waitFor();
  await last.waitFor();
  await first.evaluate(element => element.scrollIntoView({ block: 'center', behavior: 'instant' }));
  await page.evaluate(async () => {
    document.activeElement?.blur();
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  const a = await first.boundingBox();
  const b = await last.boundingBox();
  const scrollY = await page.evaluate(() => window.scrollY);
  const x = Math.max(0, Math.floor(Math.min(a.x, b.x) - 6));
  const y = Math.max(0, Math.floor(Math.min(a.y, b.y) + scrollY - 5));
  const width = Math.min(1440 - x, Math.ceil(Math.max(a.x + a.width, b.x + b.width) + 6 - x));
  const height = Math.ceil(Math.max(a.y + a.height, b.y + b.height) + scrollY + 5 - y);
  const marked = {};
  for (const [key, locator] of Object.entries(marks)) {
    const box = await locator.boundingBox();
    assert(box, 'Missing highlight for ' + key);
    marked[key] = { x: box.x - x, y: box.y + scrollY - y, width: box.width, height: box.height };
  }
  await page.screenshot({ path: join(output, name + '.png'), animations: 'disabled', fullPage: true,
    clip: { x, y, width, height }, timeout: 30000 });
  clips[name] = { width, height, marks: marked };
  console.log(name, width, height);
}

try {
  await context.route('**/*', route => {
    return new URL(route.request().url()).origin === base ? route.continue() : route.abort();
  });
  await page.goto(base);
  await page.getByLabel('Локальный токен').fill(token);
  await page.getByRole('button', { name: 'Войти', exact: true }).click();
  await page.addStyleTag({ content: '* { cursor: none !important }' });
  await page.getByRole('heading', { name: 'Оперативный центр' }).waitFor();

  const mapPanel = page.locator('.operations-grid .geo-panel');
  await mapPanel.locator('.maplibregl-canvas').waitFor();
  await mapPanel.getByText('Усть-Куйга', { exact: true }).first().waitFor();
  await page.waitForTimeout(600);
  for (const name of ['Нижнеянск', 'Северный', 'Усть-Куйга']) {
    await mapPanel.getByText(name, { exact: true }).first().waitFor();
  }
  await shot('operations', page.locator('.ops-heading'), mapPanel, {
    map: mapPanel,
  });

  await nav('Прогнозы').click();
  const archive = page.getByRole('region', { name: 'Публичный архив Яны' });
  const horizon = archive.getByLabel('Горизонт архива');
  const table = archive.getByRole('table', { name: 'Прогноз глубины по суткам' });
  await archive.getByLabel('Показатель архива').selectOption('depth');
  await horizon.selectOption('1');
  await archive.getByLabel('Дата архива').fill('2026-09-25');
  await archive.getByLabel('Модель архива').selectOption('ridge_ar');
  await table.getByText('Архивный расчёт').first().waitFor();
  const details = archive.locator('.geo-panel-heading');
  const chart = archive.locator('.hydro-chart-frame');
  const forecasts = table.locator('tbody tr');
  await shot('forecast-1', details, table, { horizon, chart });
  const loaded = response('/stage9/trajectory', { horizon_days: '3', as_of: '2026-09-25' });
  await horizon.selectOption('3');
  const trajectory = await ready(loaded);
  await forecasts.nth(2).waitFor();
  const forecastValues = await forecasts.evaluateAll(rows => rows.map(row => {
    const [date, depth, status] = Array.from(row.cells, cell => cell.textContent.trim());
    return { date, depth, status };
  }));
  assert.equal(forecastValues.length, 3);
  assert(trajectory.depth_points.some(point => point.model_version.startsWith('ridge_ar.')));
  await shot('forecast-3', details, table, { horizon, chart, values: table.locator('tbody'),
    ridge: chart.locator('.recharts-line-dots').last() });

  const replay = page.getByRole('region', { name: 'Реплей глубины РЕЧ-22' });
  const date = replay.getByLabel('Сегодня = дата D');
  const historic = replay.getByRole('table', { name: 'Ограничения по бюллетеням не позже D' });
  const depthLoaded = response('/stage93/rolling-replay', { decision_date: '2026-09-25', vessel_class: 'demo-main' });
  await date.press('Home');
  for (let day = 15; day < 25; day++) await date.press('ArrowRight');
  const depth = await ready(depthLoaded);
  assert(depth.rows.some(row => row.capacity_t > 0) && depth.rows.some(row => row.status === 'closed'));
  await historic.getByText('закрыто', { exact: true }).last().waitFor();
  await shot('restrictions', historic, historic, {
    limited: historic.getByRole('row', {name: /2026-09-24/}),
    closed: historic.getByRole('row', {name: /2026-09-25/}),
  });

  await nav('Сценарии').click();
  const summary = page.getByText('Яна 2026 · сравнение реки и автоперевозки', { exact: true });
  const panel = summary.locator('..');
  await shot('scenario-closed', page.getByRole('heading', { name: 'Сценарии и согласование' }), summary, { summary });
  const loadedScenario = response(replayPath);
  await summary.click();
  const scenario = await ready(loadedScenario);
  const result = scenario.corrected_replay.solution;
  assert.deepEqual([result.tonnes_received, result.shortage_t, result.transport_spend_rub, result.verified], [8, 2, 55200, true]);
  assert.deepEqual(result.assignments.flatMap(row => row.legs.map(leg => leg.mode)), ['transfer', 'road']);
  const compare = panel.getByRole('table', { name: 'Сравнение планов Яны' });
  const route = panel.getByRole('table', { name: 'Маршрут и перевалка' });
  const verification = panel.getByText('Модельный план проверен независимым симулятором.');
  const corrected = compare.getByRole('row', { name: /Корректировка с перевалкой/ });
  assert.match((await corrected.innerText()).replace(/\s/g, ' '), /8 т.*2 т.*55 200 ₽/);
  await verification.waitFor();
  await shot('scenario', summary, route, { corrected, route: route.locator('tbody') });
  await shot('results', compare, route, { corrected, route: route.locator('tbody') });
  await shot('verified', route, verification, { verification });

  await writeFile(join(output, 'shots.json'), JSON.stringify(clips, null, 2));
  await writeFile(join(output, 'evidence.json'), JSON.stringify({
    forecast: forecastValues,
    restrictions: depth.rows.map(row => ({
      date: row.bulletin_date, depth: row.corridor_depth_cm, cargo: row.capacity_t, status: row.status,
    })),
    result: { delivered: result.tonnes_received, shortage: result.shortage_t, cost: result.transport_spend_rub,
      independentlyVerified: result.verified, assignments: result.assignments },
  }, null, 2));
} finally {
  await browser.close();
}
