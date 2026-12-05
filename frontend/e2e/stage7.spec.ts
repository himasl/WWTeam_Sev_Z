import {expect,test} from '@playwright/test';
import type {Page,APIRequestContext} from '@playwright/test';
import {mkdir,readFile} from 'node:fs/promises';
import {join} from 'node:path';

type Org='lorp'|'demo_river_b';
type Role='dispatcher'|'approver';
type Scoped={token:string;base:string};
const sandbox=process.env.ZAVOZ_TEST_DIR!;
const screenDir=process.env.ZAVOZ_STAGE7_SCREENSHOTS;
const nav=(page:Page,name:string)=>page.getByRole('navigation',{name:'Разделы приложения'}).getByRole('link',{name,exact:true});

async function auth(request:APIRequestContext,org:Org,role:Role):Promise<Scoped> {
  const local=JSON.parse(await readFile(join(sandbox,'roles.json'),'utf8')) as Record<string,[Org,string,string]>;
  const match=Object.entries(local).find(([,who])=>who[0]===org&&who[2]===role);
  if(!match)throw new Error('test role missing');
  const token=match[0];
  const response=await request.get('/api/v1/profiles',{headers:{Authorization:'Bearer '+token}});
  expect(response.status()).toBe(200);
  const items=(await response.json()).items as {api_base:string;organization_id:Org;role:Role}[];
  expect(items.map(x=>[x.organization_id,x.role])).toEqual([[org,role]]);
  return {token,base:items[0].api_base};
}

async function login(page:Page,identity:Scoped) {
  await page.getByLabel('Локальный токен').fill(identity.token);
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('early');
}

async function get(request:APIRequestContext,identity:Scoped,path:string,status=200) {
  const response=await request.get(identity.base+path,{headers:{Authorization:'Bearer '+identity.token}});
  expect(response.status()).toBe(status);
  expect(response.headers()['cache-control']).toBe('private, no-store');
  return response.json();
}

async function capture(page:Page,name:string) {
  if(!screenDir)return;
  await mkdir(screenDir,{recursive:true});
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:join(screenDir,name+'.png'),fullPage:true,animations:'disabled'});
}
const ru=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2});
const money=(value:number)=>ru.format(value)+'\u00a0₽';

async function preparedRun(page:Page, budget:number) {
  await nav(page,'Сценарии').click();
  await page.getByLabel('Лимит перевозок, ₽').selectOption(String(budget));
  await page.getByRole('button',{name:'Подготовить бюджетный сценарий'}).click();
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('stage7-criticality-v1-'+budget);
  await expect(page.getByTestId('priority-budget')).toHaveText(money(budget));
  await page.getByRole('button',{name:'Запустить расчёт'}).click();
  await expect(page.locator('[data-run-status=verified]')).toBeVisible({timeout:20000});
  return (await page.getByTestId('run-id').innerText()).trim();
}

test('ЛОРП: ограниченный бюджет, объяснение, независимая экономика и отдельное согласование',async({page,request})=>{
  const dispatcher=await auth(request,'lorp','dispatcher');
  const approver=await auth(request,'lorp','approver');
  const second=await auth(request,'demo_river_b','dispatcher');
  await page.goto('/');
  await login(page,dispatcher);
  const run=await preparedRun(page,72000);
  await expect(page.locator('[data-recipient-priority=critical]')).toContainText('ust-kuiga');
  await expect(page.locator('[data-recipient-priority=critical]')).toContainText('Запас иссякает');
  const actual=await get(request,dispatcher,'/runs/'+run+'/priority');
  const cost=actual.alternatives.find((item:{id:string})=>item.id==='milp').branches.closed.controllable_rub;
  expect(cost).toBe(70500);
  await expect(page.getByTestId('priority-spent')).toHaveText(money(cost));
  await expect(page.getByRole('table',{name:'Обеспечение по точкам'}).getByRole('row',{name:/ust-kuiga/})).toContainText('18 т');
  const econ=await get(request,dispatcher,'/runs/'+run+'/economics/v2');
  expect(econ.alternative.controllable_transport_cost_rub).toBe(cost);
  await expect(page.getByText('Доплата за модельную надёжность')).toBeVisible();
  await capture(page,'02-priority-plan-lorp');

  await nav(page,'Оперативный центр').click();
  await expect(page.getByRole('heading',{name:'Критические поставки'})).toBeVisible();
  await expect(page.getByRole('heading',{name:'Усть-Куйга',exact:true})).toBeVisible();
  await capture(page,'01-critical-dashboard-lorp');
  await nav(page,'Экономика').click();
  const values=await get(request,dispatcher,'/economics/v2');
  expect(values.scenarios.base.pilot.net_effect_rub).toBe(-166000);
  await expect(page.getByTestId('economics-v2-net')).toHaveText(money(-166000));
  await expect(page.getByText('Предотвратимого пула на этих условиях для безубыточности недостаточно.')).toBeVisible();
  const sensitivity=page.getByLabel('Параметр чувствительности');
  await sensitivity.selectOption('reserve_rate');
  await expect(sensitivity).toHaveValue('reserve_rate');
  const expectedRows=values.sensitivity.filter((row:{dimension:string})=>row.dimension==='reserve_rate');
  expect(expectedRows.length).toBeGreaterThan(1);
  const table=page.getByRole('table',{name:'Результаты чувствительности'});
  await expect(table.getByRole('row')).toHaveCount(expectedRows.length+1);
  await expect(table).toContainText(money(expectedRows[0].effect_rub));
  await capture(page,'03-economics-v2');

  await nav(page,'Сценарии').click();
  await page.getByRole('button',{name:'Подготовить проект'}).click();
  await expect(page.locator('[data-draft-status=draft]')).toBeVisible();
  const draft=(await page.getByTestId('draft-id').innerText()).trim();
  await page.getByRole('button',{name:'Передать на согласование'}).click();
  await page.getByRole('button',{name:'Войти как согласующий'}).click();
  await login(page,approver);
  await page.getByRole('button',{name:'Согласовать',exact:true}).click();
  await page.getByLabel('Основание решения').fill('Отдельная демонстрационная проверка');
  await page.getByRole('button',{name:'Подтвердить решение'}).click();
  await expect(page.locator('[data-draft-status=prototype_approved]')).toBeVisible();
  await nav(page,'История').click();
  await page.getByLabel('Список записей').selectOption('drafts');
  await expect(page.getByRole('button',{name:'Открыть запись '+draft})).toBeVisible();
  await get(request,second,'/runs/'+run+'/priority',404);
  await get(request,second,'/drafts/'+draft,404);
});

test('переносимость на профиль Б, нулевой бюджет и мобильная геометрия',async({page,request})=>{
  const second=await auth(request,'demo_river_b','dispatcher');
  await page.goto('/');
  await login(page,second);
  const run=await preparedRun(page,4720);
  await expect(page.locator('[data-recipient-priority=critical]')).toContainText('b1');
  const actual=await get(request,second,'/runs/'+run+'/priority');
  expect(actual.priority.sites.b2.class).toBe('standard');
  await expect(page.getByTestId('priority-spent')).toHaveText(money(4720));
  await page.setViewportSize({width:390,height:844});
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth-innerWidth)).toBeLessThanOrEqual(0);
  await capture(page,'04-priority-mobile-b');
  await page.getByLabel('Лимит перевозок, ₽').selectOption('0');
  await page.getByRole('button',{name:'Подготовить бюджетный сценарий'}).click();
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('stage7-criticality-v1-0');
  await expect(page.getByTestId('run-id')).toHaveCount(0);
  await page.getByRole('button',{name:'Запустить расчёт'}).click();
  await expect(page.getByTestId('priority-spent')).toHaveText(money(0));
  await expect(page.getByRole('table',{name:'Обеспечение по точкам'}).getByRole('row',{name:/b1/})).toContainText('11 т');
});
