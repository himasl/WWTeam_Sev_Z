import { expect, test, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

function credential(organization: string, role: string) {
  const directory = process.env.ZAVOZ_TEST_DIR;
  if (!directory) throw new Error('ZAVOZ_TEST_DIR is required for local test credentials');
  const bindings = JSON.parse(readFileSync(join(directory, 'roles.json'), 'utf8')) as Record<string, [string, string, string]>;
  const token = Object.entries(bindings).find(([, [org, , assignedRole]]) => org === organization && assignedRole === role)?.[0];
  if (!token) throw new Error('Scoped test credential unavailable');
  return token;
}

async function login(page: Page, organization: string, role: string) {
  await page.goto('/');
  const input = page.getByLabel('Локальный токен');
  await expect(input).toBeVisible();
  await input.fill(credential(organization, role));
  await page.getByRole('button', {name: 'Войти', exact: true}).click();
  await expect(page.getByRole('heading', {name: 'Оперативный центр', exact: true})).toBeVisible();
}

async function navigate(page: Page, section: string) {
  await page.getByRole('navigation', {name: 'Разделы приложения'}).getByRole('link', {name: section, exact: true}).click();
}

test('demo carrier uses backend economics, verified recipient volumes and scoped sources', async ({page}) => {
  await login(page, 'demo_river_b', 'dispatcher');
  await navigate(page, 'Экономика');
  await expect(page.getByRole('heading', {name: 'Экономика перевозок'})).toBeVisible();
  await expect(page.locator('.sec-net strong')).toHaveText(/[-−]800\s*₽/);
  const expense = page.getByLabel('Дополнительные операционные расходы');
  await expense.fill(String(Number(await expense.inputValue()) + 100));
  const recalculation = page.waitForResponse((response) => response.url().endsWith('/economics/calculate') && response.request().method() === 'POST');
  await page.getByRole('button', {name: 'Пересчитать', exact: true}).click();
  const computed = await recalculation;
  expect(computed.status()).toBe(200);
  expect((await computed.json()).scenarios.base.pilot.net_effect_rub).toBe(-900);
  await expect(page.locator('.sec-net strong')).toHaveText(/[-−]900\s*₽/);

  await navigate(page, 'Сценарии');
  const started = page.waitForResponse((response) => response.url().endsWith('/runs') && response.request().method() === 'POST');
  await page.getByRole('button', {name: 'Запустить расчёт'}).click();
  expect((await started).status()).toBe(202);
  await expect(page.getByText('Независимо проверен', {exact: true})).toBeVisible();
  await navigate(page, 'Флот и рейсы');
  await page.getByRole('button', {name: 'b-feeder', exact: true}).click();
  await expect(page.getByRole('heading', {name: 'Ресурс b-feeder'})).toBeVisible();
  await expect(page.getByRole('region', {name: 'Плановые плечи ресурса'}).getByText(/92\s*см\s*\/\s*113\s*см/)).toBeVisible();
  await page.getByRole('button', {name: 'Расписание', exact: true}).click();
  await page.getByLabel('Показывать').selectOption('excluded');
  const slots = page.getByRole('region', {name: 'Шкала помодельного расписания'});
  await expect(slots.getByRole('rowheader', {name: /^regular-lower\b/})).toBeVisible();
  await expect(slots.getByRole('rowheader', {name: /^b-feeder\b/})).toHaveCount(0);
  await page.getByRole('button', {name: 'Получатели', exact: true}).click();
  await page.getByLabel('Найти получателя').fill('b2');
  const recipients = page.getByRole('region', {name: 'Получатели снабжения'});
  await expect(recipients.getByText('b1', {exact: true})).toHaveCount(0);
  await recipients.getByRole('button', {name: 'b2', exact: true}).click();
  await expect(page.getByRole('region', {name: 'Посуточная обеспеченность'})).toBeVisible();
  await expect(page.locator('dd').getByText(/^6\s*т$/).first()).toBeVisible();

  await navigate(page, 'Источники данных');
  const stations = page.getByRole('region', {name: 'Доступные гидропосты'});
  const privateStation = stations.getByRole('row').filter({hasText: 'private-gauge'});
  await expect(privateStation.getByText('Только организация')).toBeVisible();
  await navigate(page, 'История');
  await expect(page.getByRole('heading', {name: 'Журнал аудита организации'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Ретроспектива', exact: true}).click();
  await expect(page.getByText('Исторический продукт для этого коридора отсутствует.')).toBeVisible();
});

test('LORP history separates dated publications from model outcomes and opens the actual replay case', async ({page}) => {
  await login(page, 'lorp', 'admin');
  await navigate(page, 'История');
  await expect(page.getByRole('heading', {name: 'Журнал аудита организации'})).toBeVisible();
  await expect(page.getByRole('region', {name: 'События аудита'}).getByText('Создан снимок').first()).toBeVisible();
  await page.getByRole('button', {name: 'Ретроспектива', exact: true}).click();
  const publications = page.getByRole('region', {name: 'Документированные события'}).first();
  await expect(publications.getByText('Опубликован внешний гидрологический прогноз')).toBeVisible();
  await expect(publications.getByText('Опубликовано предупреждение о льде')).toHaveCount(0);
  await page.getByRole('button', {name: 'Следующий срез'}).click();
  await expect(publications.getByText('Опубликовано предупреждение о льде')).toBeVisible();
  await page.getByRole('button', {name: 'Предыдущий срез'}).click();
  const comparison = page.getByRole('region', {name: 'Ранняя и поздняя реакция'});
  await expect(comparison.getByText(/^316\s*000\s*₽$/)).toBeVisible();
  await expect(comparison.getByText(/^192\s*000\s*₽$/)).toBeVisible();
  const policies = page.getByRole('region', {name: 'Проверка политик в ретроспективе'}).first();
  await policies.getByRole('row').filter({hasText: 'Сохранение уровня'}).getByRole('button', {name: 'Открыть снимок'}).click();
  await expect(page).toHaveURL(/\/planning$/);
  await expect(page.getByRole('combobox', {name: 'Сценарий коридора'})).toHaveValue('stage5-2026-09-21-persistence');
});

test('a rejected alternative with simulated KPI stays out of verified selectors', async ({page, request}) => {
  const headers = {Authorization: 'Bearer ' + credential('lorp', 'dispatcher')};
  const profiles = await request.get('/api/v1/profiles', {headers});
  const scoped = (await profiles.json()).items[0].api_base as string;
  const original = await request.get(scoped+'/corridor/early', {headers});
  const snapshot = await request.get(scoped+'/snapshots/'+(await original.json()).snapshot_id, {headers});
  const fixture = (await snapshot.json()).payload;
  const site = fixture.problem.sites.find((row: {id: string}) => row.id === 'ust-kuiga');
  site.mandatory = 14;
  fixture.problem.version = 'stage6-verified-alternatives';
  const imported = await request.post(scoped+'/snapshots', {headers, data: fixture});
  expect(imported.status()).toBe(201);

  await login(page, 'lorp', 'dispatcher');
  await page.getByLabel('Сценарий коридора').selectOption('imported');
  await navigate(page, 'Сценарии');
  await page.getByRole('button', {name: 'Запустить расчёт'}).click();
  await expect(page.getByText('Независимо проверен', {exact: true})).toBeVisible();
  const run = await page.getByTestId('run-id').innerText();
  const alternatives = await request.get(scoped+'/runs/'+run+'/alternatives', {headers});
  const items = (await alternatives.json()).items as {id: string; status: string; plan: unknown; kpis: unknown}[];
  const fixed = items.find((item) => item.id === 'fixed');
  expect(fixed).toMatchObject({status: 'rejected', plan: null});
  expect(fixed?.kpis).toBeTruthy();

  await navigate(page, 'Экономика');
  await expect(page.getByRole('columnheader', {name: 'Исходный план · отклонён'})).toBeVisible();
  await expect(page.getByLabel('Вариант').locator('option[value="fixed"]')).toHaveCount(0);
  await navigate(page, 'Флот и рейсы');
  await expect(page.getByRole('region', {name: 'Модельная загрузка флота'})).toBeVisible();
  await expect(page.getByLabel('Вариант').locator('option[value="fixed"]')).toHaveCount(0);
  await page.getByRole('button', {name: 'Получатели', exact: true}).click();
  await expect(page.getByRole('region', {name: 'Посуточная обеспеченность'})).toBeVisible();
  await expect(page.getByLabel('Вариант').locator('option[value="fixed"]')).toHaveCount(0);
});
