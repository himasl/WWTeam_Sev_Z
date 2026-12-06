import { expect,test } from '@playwright/test';
import type {Page,APIRequestContext} from '@playwright/test';
import { readFile,mkdir,writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';

type Role='dispatcher'|'approver'|'analyst'|'admin';
type Org='lorp'|'demo_river_b';
type Auth={token:string;base:string};
type Kpi={items:{milp:{expected:Record<string,{value:number|null}>}}};
const dir=process.env.ZAVOZ_TEST_DIR!;
const artifacts=process.env.ZAVOZ_SCREENSHOTS;
const number=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2});
const shown=(value:number|null,unit:string)=>value===null?'—':number.format(value)+'\u00a0'+unit;

async function getAuth(request:APIRequestContext, org:Org, role:Role):Promise<Auth>{
  const credentials=JSON.parse(await readFile(join(dir,'roles.json'),'utf8')) as Record<string,[Org,string,Role]>;
  const match=Object.entries(credentials).find(([,who])=>who[0]===org&&who[2]===role);
  if(!match)throw new Error('test role missing');
  const token=match[0];
  const response=await request.get('/api/v1/profiles',{headers:{Authorization:'Bearer '+token}});
  expect(response.status()).toBe(200);
  const items=(await response.json()).items as {api_base:string;organization_id:Org;role:Role}[];
  expect(items.map(x=>[x.organization_id,x.role])).toEqual([[org,role]]);
  return {token,base:items[0].api_base};
}

async function api(request:APIRequestContext,auth:Auth,path:string,status=200) {
  const res=await request.get(auth.base+path,{headers:{Authorization:'Bearer '+auth.token}});
  expect(res.status()).toBe(status);
  return res.json();
}

async function login(page:Page,auth:Auth){
  await page.getByLabel('Локальный токен').fill(auth.token);
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('early');
}

async function capture(page:Page,name:string,fullPage=false){
  if(!artifacts)return;
  await mkdir(resolve(artifacts),{recursive:true});
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:join(artifacts,name+'.png'),fullPage,animations:'disabled'});
}
const nav=(page:Page,name:string)=>page.getByRole('navigation',{name:'Разделы приложения'}).getByRole('link',{name,exact:true});
const mobileNav=(page:Page,name:string)=>page.getByRole('navigation',{name:'Быстрая навигация'}).getByRole('link',{name,exact:true});

test('импорт гидрологии показывает наблюдения и локальный прогноз',async({page,request})=>{
  await page.goto('/');
  await login(page,await getAuth(request,'lorp','dispatcher'));
  await nav(page,'Прогнозы').click();
  await page.setViewportSize({width:390,height:844});
  const uploaded=page.getByRole('region',{name:'Данные из файла'});
  const choose=async(name:string,body:unknown)=>{
    const picker=page.waitForEvent('filechooser');
    await uploaded.getByRole('button',{name:'Загрузить данные по воде'}).click();
    await (await picker).setFiles({name,mimeType:'application/json',buffer:Buffer.from(JSON.stringify(body))});
  };
  await choose('snapshot.json',{schema:'zavoz.snapshot.v1',problem:{}});
  await expect(uploaded.getByRole('alert')).toContainText('yana_2025_input.json');
  await choose('yana_2025_input.json',{historical_hydrology:[
    {date:'2025-09-20',station:'Нижнеянск',water_level_cm:132,fairway_depth_cm:197},
    {date:'2025-09-19',station:'Нижнеянск',water_level_cm:134,fairway_depth_cm:199},
    {date:'2025-09-20',station:'Усть-Куйга',water_level_cm:368,fairway_depth_cm:165},
  ]});
  await expect(uploaded.getByText(/прогноз на 23.09.2025.*132/)).toBeVisible();
  await expect(uploaded.getByText('Уровень воды, см (датум файла)')).toBeVisible();
  await uploaded.getByLabel('Гидропост из файла').selectOption('Усть-Куйга');
  await expect(uploaded.getByText(/прогноз на 23.09.2025.*368/)).toBeVisible();
  await uploaded.getByLabel('Показатель из файла').selectOption('depth');
  await expect(uploaded.getByText('Глубина судового хода, см')).toBeVisible();
  await expect(uploaded.getByText(/Сохранение глубины: прогноз на 23.09.2025.*165/)).toBeVisible();
  expect(await page.locator('body').evaluate(body=>body.scrollWidth)).toBe(390);
  await uploaded.getByRole('button',{name:'Вернуть исходные данные'}).click();
  await expect(uploaded.getByLabel('Гидропост из файла')).toHaveCount(0);
  await expect(page.getByLabel('Дата среза')).toBeVisible();
});

test('расширенный архив управляет плечом, горизонтом и robust-оценкой',async({page,request})=>{
  await page.goto('/');
  await login(page,await getAuth(request,'lorp','analyst'));
  const archiveResponse=page.waitForResponse(response=>response.url().includes('/stage93/extended-depth-trajectory'));
  await nav(page,'Прогнозы').click();
  const payload=await (await archiveResponse).json() as {
    history:{bulletin_date:string;depth_relation:'='|'>'}[];
  };
  expect(payload.history[0].bulletin_date).toMatch(/^2026-06-/);
  expect(payload.history.at(-1)?.bulletin_date).toBe('2026-09-30');
  expect(payload.history.some(row=>row.depth_relation==='>')).toBe(true);
  const archive=page.getByRole('region',{name:'Глубины РЕЧ-22 за навигационный сезон'});
  await expect(archive.getByLabel('Дата решения D')).toHaveValue('2026-09-30');
  await expect(archive.getByRole('table',{name:'Метрики прогноза глубины за сезон'})).toContainText('MAE');
  await expect(archive).toContainText('official_rech22_bulletin');

  await archive.getByLabel('Горизонт прогноза').selectOption('1');
  const forecasts=archive.getByRole('table',{name:'Прогноз глубины и односторонний запас ошибки'});
  await expect(forecasts).toContainText('D+1');
  await expect(forecasts).not.toContainText('D+2');

  await archive.getByLabel('Robust: нижняя оценка').check();
  await expect(archive).toContainText('нижние планировочные оценки прогноза');
  await archive.getByLabel('Плечо РЕЧ-22').selectOption('severny-nizhneyansk');
  await expect(archive).toContainText('Северный — Нижнеянск');
  await expect(archive.locator('figure')).toContainText('Нижняя граница (> N см)');
  await archive.getByText('Последние опубликованные промеры и источники (до 14 строк)').click();
  await expect(archive.getByRole('link',{name:'PDF РЕЧ-22'}).first()).toBeVisible();
  await expect(archive.getByText(/SHA-256/).first()).toBeVisible();
});

test('Stage 9.1 запускает MILP по сохранённым глубинам без ручного импорта',async({page,request})=>{
  const auth=await getAuth(request,'lorp','dispatcher');
  const other=await getAuth(request,'demo_river_b','dispatcher');
  const writes:string[]=[];
  page.on('request',req=>{if(req.method()==='POST') writes.push(new URL(req.url()).pathname);});
  await page.goto('/');
  await login(page,auth);
  await nav(page,'Прогнозы').click();
  const region=page.getByRole('region',{name:'Данные из файла'});
  const picker=page.waitForEvent('filechooser');
  await region.getByRole('button',{name:'Загрузить данные по воде'}).click();
  const historical_hydrology=['Северный','Усть-Куйга'].flatMap(station=>
    [170,160,150].map((fairway_depth_cm,index)=>({station,date:`2026-09-${20+index}`,fairway_depth_cm})));
  await (await picker).setFiles({name:'deep-test.json',mimeType:'application/json',
    buffer:Buffer.from(JSON.stringify({historical_hydrology}))});
  await expect(region.getByRole('option',{name:/deep-test.json/})).toHaveCount(1);
  await nav(page,'Экономика').click();
  await nav(page,'Прогнозы').click();
  const saved=region.getByLabel('Сохранённый набор данных');
  await saved.selectOption({label:await saved.getByRole('option',{name:/deep-test.json/}).textContent() ?? ''});
  await region.getByLabel('Модель из файла').selectOption('local_drift');

  const screen=region.getByRole('article',{name:'Корректировка по прогнозу'});
  const replay=page.getByRole('region',{name:'Реплей глубины РЕЧ-22'});
  const classRestrictions=replay.getByRole('table',{name:'Ограничения по бюллетеням не позже D'});
  await expect(classRestrictions.getByRole('row').nth(1)).toContainText('2026-09-15');
  await expect(replay).toContainText('Ограничение загрузки демо-судна с 2026-09-20 (модель).');
  const replayRequest=page.waitForRequest(req=>
    req.url().includes('/stage93/rolling-replay?')&&req.url().includes('decision_date=2026-09-21'));
  await replay.getByLabel('Сегодня = дата D').press('ArrowRight');
  await replayRequest;
  await replay.getByLabel('Класс судна').selectOption('tz-empty');
  await expect(replay).toContainText('Закрытие подтверждено с 2026-09-15 (по данным не позже D)');
  await expect(screen.getByRole('button',{name:'Рассчитать ограничения'})).toBeDisabled();
  await replay.getByLabel('Класс судна').selectOption('demo-main');
  await screen.getByLabel('Транспортный сценарий').selectOption('multimodal');
  await screen.getByLabel('Лёд в сценарии').selectOption('open_water');
  await screen.getByRole('button',{name:'Рассчитать ограничения'}).click();
  const table=screen.getByRole('table',{name:'Ограничения по выбранному прогнозу'});
  await expect(table.getByRole('row',{name:/river/})).toContainText(/1\s*т/);
  await region.getByLabel('Горизонт из файла').selectOption('1');
  await screen.getByLabel('Транспортный сценарий').selectOption('multimodal');
  await screen.getByLabel('Лёд в сценарии').selectOption('open_water');
  await screen.getByRole('button',{name:'Рассчитать ограничения'}).click();
  await expect(table.getByRole('row',{name:/river/})).toContainText(/0\s*т/);
  await screen.getByLabel('Сравнительный статический режим (старое поведение)').check();
  await screen.getByRole('button',{name:'Рассчитать ограничения'}).click();
  await expect(table.getByRole('row',{name:/river/})).toContainText(/5\s*т/);
  await screen.getByLabel('Лёд в сценарии').selectOption('freeze_up');
  const savedResponse=page.waitForResponse(res=>res.url().endsWith('/stage91/prepare')&&res.status()===201);
  await screen.getByRole('button',{name:'Рассчитать ограничения'}).click();
  const snapshot=(await (await savedResponse).json()).snapshot_id as string;
  await api(request,other,'/snapshots/'+snapshot,404);
  const download=page.waitForEvent('download');
  await screen.getByRole('button',{name:'Скачать снимок для MILP'}).click();
  expect((await download).suggestedFilename()).toMatch(/yana-depth/);
  await screen.getByRole('button',{name:'Запустить MILP по прогнозу'}).click();
  await expect(screen.getByText('План проверен независимым симулятором.')).toBeVisible({timeout:18000});
  await expect(screen.getByRole('region',{name:'Почему рекомендации'})).toContainText('Контрфакт');
  await expect(screen.getByRole('table',{name:'Сравнение с первоначальным планом'})).toContainText(/55\s*200/);
  await expect(screen.getByRole('table',{name:'Корректировки маршрутов'})).toContainText('road_transfer');
  expect(writes.filter(path=>path.endsWith('/stage91/prepare'))).toHaveLength(4);
  expect(writes.filter(path=>path.endsWith('/runs'))).toHaveLength(1);
  expect(writes.filter(path=>path.endsWith('/snapshots'))).toHaveLength(0);
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('early');
});

test('этап 9: прогноз Яны, модельный план и экономика доступны только профилю Яны',async({page,request})=>{
  const auth=await getAuth(request,'lorp','dispatcher');
  const other=await getAuth(request,'demo_river_b','dispatcher');
  await api(request,other,'/stage9/trajectory',404);
  await api(request,other,'/stage9/economics',404);
  await api(request,other,'/stage9/multimodal-replay',404);
  await page.goto('/');
  await login(page,auth);
  await page.setViewportSize({width:390,height:844});
  await mobileNav(page,'Прогнозы').click();
  const forecastHorizon=page.getByLabel('Горизонт',{exact:true});
  await expect(forecastHorizon).toHaveValue('3');
  expect(await forecastHorizon.locator('option').evaluateAll(options=>options.map(option=>(option as HTMLOptionElement).value))).toEqual(['1','2','3']);
  const forecastSelection=page.waitForResponse(response=>
    new URL(response.url()).pathname.endsWith('/forecast-selection')
      && new URL(response.url()).searchParams.get('horizon_days')==='2');
  await forecastHorizon.selectOption('2');
  expect((await forecastSelection).status()).toBe(200);
  const archive=page.getByRole('region',{name:'Публичный архив Яны'});
  const archiveHorizon=archive.getByLabel('Горизонт архива');
  await expect(archiveHorizon).toHaveValue('3');
  expect(await archiveHorizon.locator('option').evaluateAll(options=>options.map(option=>(option as HTMLOptionElement).value))).toEqual(['1','2','3']);
  await archiveHorizon.selectOption('2');
  await archive.getByLabel('Модель архива').selectOption('local_drift');
  const trajectory=archive.getByRole('table',{name:'Прогноз по суткам'});
  await expect(trajectory.getByRole('row')).toHaveCount(3);
  await expect(trajectory).toContainText('434');
  for(const model of ['ridge_ar','hist_gradient_boosting']){
    await archive.getByLabel('Модель архива').selectOption(model);
    await expect(trajectory.getByText('Архивный расчёт')).toHaveCount(2);
  }
  await archive.getByLabel('Показатель архива').selectOption('depth');
  await expect(archive.getByLabel('Модель архива')).toHaveValue('persistence');
  await expect(archive.getByRole('table',{name:'Прогноз глубины по суткам'})).toContainText('160');
  await expect(archive.getByRole('table',{name:'Промеры глубины'})).toContainText('160');
  await archive.getByLabel('Дата архива').fill('2026-09-25');
  await archive.getByLabel('Модель архива').selectOption('ridge_ar');
  await expect(archive.getByRole('table',{name:'Прогноз глубины по суткам'}).getByText('Архивный расчёт')).toHaveCount(2);
  await archive.getByLabel('Модель архива').selectOption('hist_gradient_boosting');
  await expect(archive.getByText(/на этот срез не хватает промеров/)).toBeVisible();
  await archive.getByLabel('Показатель архива').selectOption('ice');
  await expect(archive.getByText(/Прогноз льда недоступен/)).toBeVisible();
  expect(await page.locator('body').evaluate(body=>body.scrollWidth)).toBe(390);
  await mobileNav(page,'Сценарии').click();
  await page.getByText('Яна 2026 · сравнение реки и автоперевозки',{exact:true}).click();
  await expect(page.getByRole('table',{name:'Сравнение планов Яны'})).toContainText(/55\s*200/);
  await page.getByRole('navigation',{name:'Быстрая навигация'}).getByRole('button',{name:'Ещё',exact:true}).click();
  await page.getByRole('dialog',{name:'Дополнительные разделы'}).getByRole('link',{name:'Экономика',exact:true}).click();
  await page.getByText('Пилот ЛОРП · 90 дней и 12 месяцев',{exact:true}).click();
  const economics=page.getByRole('table',{name:'Эффект пилота и годового внедрения'});
  await expect(economics).toContainText(/224\s*250/);
  await page.getByLabel('Доля ожидаемого эффекта, %').fill('0');
  await expect(economics).toContainText(/348\s*000/);
});

async function calculate(page:Page,request:APIRequestContext,auth:Auth,expected:[number,number,number]) {
  const start=Date.now();
  await page.getByRole('button',{name:'Запустить расчёт'}).click({clickCount:2,delay:5});
  await expect(page.locator('[data-run-status=verified]')).toBeVisible({timeout:20000});
  const run=(await page.getByTestId('run-id').innerText()).trim();
  const values=(await api(request,auth,'/runs/'+run+'/kpis') as Kpi).items.milp.expected;
  const triple=[values.on_time_t.value,values.shortage_t.value,values.transport_cost_rub.value];
  expect(triple).toEqual(expected);
  for(const [key,unit] of [['on_time_t','т'],['shortage_t','т'],['transport_cost_rub','₽']] as const){
    await expect(page.locator(`[data-metric=${key}]`)).toHaveText(shown(values[key].value,unit));
  }
  expect((await api(request,auth,'/runs/'+run+'/alternatives/milp/verification')).independent.physically_feasible).toBe(true);
  return {run,ms:Date.now()-start};
}

test('ЛОРП, карта, архивный прогноз, реальный расчёт и решение по проекту',async({page,request})=>{
  const dispatcher=await getAuth(request,'lorp','dispatcher');
  const approver=await getAuth(request,'lorp','approver');
  const second=await getAuth(request,'demo_river_b','dispatcher');
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  let enqueues=0;
  page.on('request',req=>{if(req.method()==='POST'&&req.url().endsWith('/runs'))enqueues++;});
  const began=Date.now();
  await page.goto('/');
  await login(page,dispatcher);
  await expect(page.getByRole('heading',{name:'Оперативный центр'})).toBeVisible();
  expect(await page.evaluate(()=>localStorage.length+sessionStorage.length)).toBe(0);
  await expect(page.locator('canvas.maplibregl-canvas')).toBeVisible();
  const initialLoadMs=Date.now()-began;

  await page.getByRole('button',{name:/Закрытие слота/}).first().click();
  await expect(page.getByLabel('Подробности объекта карты')).toContainText('regular-upper');
  await nav(page,'Карта').click();
  await page.getByRole('button',{name:/Северный.*Усть-Куйга/}).click();
  await expect(page.getByLabel('Подробности объекта карты')).toContainText('Слот закрыт');
  await page.getByRole('button',{name:'Показать весь коридор'}).click();
  await capture(page,'02-map-yana');
  await nav(page,'Прогнозы').click();
  await page.getByLabel('Дата среза').fill('2026-09-21');
  await page.getByLabel('Горизонт',{exact:true}).selectOption('3');
  await expect(page.getByLabel('Дата среза')).toHaveValue('2026-09-21');
  await expect(page.getByText(/действующ|разрешен|допуск/i).first()).toBeVisible();
  await capture(page,'03-forecast-yana',true);

  await nav(page,'Сценарии').click();
  const {run,ms}=await calculate(page,request,dispatcher,[40,0,316000]);
  expect(enqueues).toBe(1);
  await page.getByText('Назначения исходного плана').click();
  await expect(page.getByRole('table').last()).toContainText('regular-upper');
  await page.getByText('Назначения исходного плана').click();
  await capture(page,'04-verified-comparison',true);
  await nav(page,'Оперативный центр').click();
  await expect(page.locator('[data-kpi="В срок"]')).toHaveText(/40\s*т/);
  await capture(page,'00-dashboard-verified',true);
  await nav(page,'Сценарии').click();

  await page.getByRole('button',{name:'Подготовить проект'}).click();
  await expect(page.locator('[data-draft-status=draft]')).toBeVisible();
  const draft=await page.getByTestId('draft-id').textContent();
  if(!draft)throw new Error('project ID missing');
  await page.getByRole('button',{name:'Передать на согласование'}).click();
  await expect(page.locator('[data-draft-status=requires_approval]')).toBeVisible();
  await expect(page.getByRole('button',{name:'Согласовать',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'Войти как согласующий'}).click();
  await login(page,approver);
  await expect(page.getByRole('button',{name:'Запустить расчёт'})).toHaveCount(0);
  await expect(page.locator('[data-draft-status=requires_approval]')).toBeVisible();
  await page.getByRole('button',{name:'Согласовать',exact:true}).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.getByLabel('Основание решения').fill('Демонстрационная независимая проверка');
  await capture(page,'05-approval-dialog');
  await page.getByRole('button',{name:'Подтвердить решение'}).click();
  await expect(page.locator('[data-draft-status=prototype_approved]')).toBeVisible();
  const bound=await api(request,approver,'/drafts/'+draft);
  expect(bound.run_id).toBe(run);
  expect(bound.operationally_authorized).toBe(false);
  await expect(page.getByRole('button',{name:'Согласовать',exact:true})).toHaveCount(0);

  const first=await api(request,dispatcher,'/corridor/early');
  for(const path of ['/runs/'+run,'/drafts/'+draft,'/snapshots/'+first.snapshot_id,
    '/forecasts/'+first.forecast_id, '/runs/'+run+'/alternatives/milp/verification']){
    expect(await api(request,second,path,404)).toEqual({detail:'record not found'});
  }
  expect(errors).toEqual([]);
  if(artifacts)await writeFile(join(artifacts,'browser-timing.json'),JSON.stringify({
    browser:'Chromium', viewport:[1440,900], loginThroughMapMs:initialLoadMs,
    enqueueThroughVerifiedKpisMs:ms, browserPageErrors:errors.length},null,2)+'\n');
});

test('смена организации, частный ряд, закрытие слотов, запрет архивной истории',async({page,request})=>{
  const lorp=await getAuth(request,'lorp','dispatcher');
  const demo=await getAuth(request,'demo_river_b','dispatcher');
  // Hold a real request while the LORP session is discarded.
  await page.route('**/organizations/lorp/api/v1/corridor/early/map',async route=>{
    await new Promise(resolve=>setTimeout(resolve,1500));
    await route.continue().catch(()=>{});
  },{times:1});
  await page.goto('/');
  const postponed=page.waitForRequest(req=>req.url().includes('/lorp/api/v1/corridor/early/map'),{timeout:8000});
  await login(page,lorp);
  await postponed;
  await page.getByRole('button',{name:'Сменить токен'}).click();
  await login(page,demo);
  await expect(page.locator('.context-strip')).toContainText('Синтетический перевозчик');
  await expect(page.getByText('Нижнеянск — Северный — Усть-Куйга',{exact:true})).toHaveCount(0);
  await expect(page.locator('canvas.maplibregl-canvas')).toBeVisible();
  await capture(page,'07-synthetic-profile');
  await nav(page,'Прогнозы').click();
  await page.getByRole('combobox',{name:'Гидропост'}).selectOption('no-gauge-data');
  await expect(page.getByText(/Прогноз недоступен|Данных недостаточно/i).first()).toBeVisible();
  await page.getByRole('combobox',{name:'Гидропост'}).selectOption('private-gauge');
  await page.getByLabel('Дата среза').fill('2027-08-01');
  await expect(page.getByText(/Устарел|Устарев/i).first()).toBeVisible();
  await nav(page,'Сценарии').click();
  await calculate(page,request,demo,[14,0,13220]);
  await page.getByLabel('Сценарий коридора').selectOption('no_resources');
  await calculate(page,request,demo,[0,14,0]);
  await nav(page,'Карта').click();
  await expect(page.getByRole('button',{name:'Подложка OpenStreetMap'})).toHaveCount(0);
  const restricted=await api(request,demo,'/corridor/no_resources');
  expect(restricted.confirmed_slots).toEqual([]);
  await api(request,demo,'/retrospective/2026',404);
  await nav(page,'Экономика').click();
  await expect(page.getByRole('heading',{name:'Экономика перевозок',exact:true})).toBeVisible();
  await expect(page.getByText(/−800|-800/).first()).toBeVisible();
  await capture(page,'06-economics',true);
});

test('состояния ошибок и завершение polling',async({page,request})=>{
  const auth=await getAuth(request,'lorp','dispatcher');
  await page.goto('/');
  await page.getByLabel('Локальный токен').fill('invalid-local-token-for-browser-test');
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByRole('alert')).toContainText('Токен недействителен');
  await login(page,auth);
  await nav(page,'Сценарии').click();
  await page.getByLabel('Лимит времени, с').fill('0.05');
  await page.getByRole('button',{name:'Запустить расчёт'}).click();
  await expect(page.locator('[data-run-status=timed_out]')).toBeVisible();
  await expect(page.getByRole('button',{name:'Подготовить проект'})).toHaveCount(0);
  const timeoutId=(await page.getByTestId('run-id').innerText()).trim();
  let samePolls=0;
  const watcher=(req:{url():string})=>{if(req.url().endsWith('/runs/'+timeoutId))samePolls++};
  page.on('request',watcher);
  await page.waitForTimeout(1400);
  expect(samePolls).toBe(0);
  await page.route('**/organizations/lorp/api/v1/runs',route=>route.fulfill({
    status:429,contentType:'application/json',headers:{'Retry-After':'2'},body:JSON.stringify({detail:'busy'}),
  }),{times:1});
  await page.getByLabel('Лимит времени, с').fill('1');
  await page.getByRole('button',{name:'Запустить расчёт'}).click();
  await expect(page.getByRole('alert')).toContainText('Очередь расчётов заполнена');
  await expect(page.getByRole('button',{name:'Запустить расчёт'})).toBeDisabled();
  await expect(page.getByRole('button',{name:'Запустить расчёт'})).toBeEnabled({timeout:5000});

  await nav(page,'Карта').click();
  await page.route('https://tile.openstreetmap.org/**',route=>route.abort());
  await page.getByRole('button',{name:'Подложка OpenStreetMap'}).click();
  await expect(page.getByText('Подложка недоступна · геометрия сохранена')).toBeVisible({timeout:15000});
  await expect(page.locator('canvas.maplibregl-canvas')).toBeVisible();
  await nav(page,'Оперативный центр').click();
  await page.context().setOffline(true);
  await expect(page.getByText(/Браузер сообщает об отсутствии сети/)).toBeVisible();
  await page.context().setOffline(false);
});

test('визуальные размеры и клавиатура',async({page,request})=>{
  const auth=await getAuth(request,'lorp','dispatcher');
  await page.goto('/');
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Локальный токен')).toBeFocused();
  await login(page,auth);
  await expect(page.getByRole('heading',{name:'Оперативный центр'})).toBeVisible();
  await expect(page.locator('canvas.maplibregl-canvas')).toBeVisible();
  for(const [width,height] of [[1440,900],[1280,800],[1920,1080],[1024,768],[390,844],[375,812]]){
    await page.setViewportSize({width,height});
    await page.waitForTimeout(180);
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth-innerWidth)).toBeLessThanOrEqual(0);
    await capture(page,`01-dashboard-${width}`,width<600);
  }
  await mobileNav(page,'Карта').focus();
  await expect(mobileNav(page,'Карта')).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading',{name:'Карта коридора',exact:true})).toBeVisible();
});

test('устаревший черновик остаётся историей, а пустая геометрия показана явно',async({page,request})=>{
  const dispatcher=await getAuth(request,'lorp','dispatcher');
  const approver=await getAuth(request,'lorp','approver');
  const early=await api(request,dispatcher,'/corridor/early');
  const snapshot=await api(request,dispatcher,'/snapshots/'+early.snapshot_id);
  const post=async(auth:Auth,path:string,data:unknown,status:number)=>{
    const res=await request.post(auth.base+path,{data,headers:{Authorization:'Bearer '+auth.token}});
    expect(res.status()).toBe(status);
    return res.json();
  };
  const initial=snapshot.payload;
  const importVersion=(version:string)=>({...initial,problem:{...initial.problem,version}});
  await post(dispatcher,'/snapshots',importVersion('stage6-browser-stale-original'),201);
  await page.goto('/');
  await login(page,dispatcher);
  await page.getByLabel('Сценарий коридора').selectOption('imported');
  await nav(page,'Карта').click();
  await expect(page.getByText('Для этого снимка геометрия коридора отсутствует.')).toBeVisible();
  await nav(page,'Сценарии').click();
  await calculate(page,request,dispatcher,[40,0,316000]);
  await page.getByRole('button',{name:'Подготовить проект'}).click();
  await expect(page.locator('[data-draft-status=draft]')).toBeVisible();
  const id=(await page.getByTestId('draft-id').textContent())!.trim();
  await page.getByRole('button',{name:'Передать на согласование'}).click();
  await expect(page.locator('[data-draft-status=requires_approval]')).toBeVisible();
  await post(dispatcher,'/snapshots',importVersion('stage6-browser-stale-new'),201);
  await post(approver,'/drafts/'+id+'/decisions',{decision:'approve'},409);
  await page.getByRole('button',{name:'Войти как согласующий'}).click();
  await login(page,approver);
  await expect(page.locator('[data-draft-status=stale]')).toBeVisible();
  await expect(page.getByRole('button',{name:'Согласовать',exact:true})).toHaveCount(0);
});

test('без WebGL остаётся доступен список участков', async({page,request})=>{
  const dispatcher=await getAuth(request,'lorp','dispatcher');
  await page.addInitScript(()=>{
    const original=HTMLCanvasElement.prototype.getContext;
    Object.defineProperty(HTMLCanvasElement.prototype,'getContext',{configurable:true,value:
      function(this:HTMLCanvasElement,mode:string,...options:unknown[]){
        return mode.startsWith('webgl') || mode==='experimental-webgl'
          ? null : Reflect.apply(original,this,[mode,...options]);
      }});
  });
  await page.goto('/');
  await login(page,dispatcher);
  await nav(page,'Карта').click();
  await expect(page.getByText(/Графическая карта недоступна/)).toBeVisible();
  await page.getByRole('button',{name:/Северный.*Усть-Куйга/}).click();
  await expect(page.getByLabel('Подробности объекта карты')).toContainText('regular-upper');
});

test('отмена отправляет серверную команду и учитывает гонку завершения',async({page,request})=>{
  const auth=await getAuth(request,'lorp','dispatcher');
  await page.goto('/');
  await login(page,auth);
  await nav(page,'Сценарии').click();
  const post=page.waitForResponse(resp=>resp.url().endsWith('/runs')&&resp.request().method()==='POST');
  await page.getByRole('button',{name:'Запустить расчёт'}).click();
  const started=await post;
  expect(started.status()).toBe(202);
  const run=(await started.json()).id as string;
  // The job can complete before the button becomes visible on a very fast machine.
  const button=page.getByRole('button',{name:'Отменить расчёт'});
  const delayed=page.locator('[data-run-status=verified]');
  await expect(button.or(delayed).first()).toBeVisible({timeout:15000});
  if(await button.isVisible()){
    const response=page.waitForResponse(resp=>resp.url().endsWith('/runs/'+run+'/cancel')&&resp.request().method()==='POST');
    await button.click();
    const cancelled=await response;
    expect([200,409]).toContain(cancelled.status());
    if(cancelled.status()===200)await expect(page.locator('[data-run-status=cancelled]')).toBeVisible();
    else await expect(delayed).toBeVisible();
  } else {
    const cancel=await request.post(auth.base+'/runs/'+run+'/cancel',{headers:{Authorization:'Bearer '+auth.token}});
    expect(cancel.status()).toBe(409);
  }
  expect(['cancelled','verified']).toContain((await api(request,auth,'/runs/'+run)).status);
});

test('ответ запуска старого снимка не активируется в новом кейсе',async({page,request})=>{
  const auth=await getAuth(request,'lorp','dispatcher');
  let release:()=>void=()=>{};
  const gate=new Promise<void>(resolve=>{release=resolve});
  let accepted:()=>void=()=>{};
  const queued=new Promise<void>(resolve=>{accepted=resolve});
  await page.route('**/organizations/lorp/api/v1/runs',async route=>{
    const original=await route.fetch();
    accepted();
    await gate;
    await route.fulfill({response:original});
  },{times:1});
  await page.goto('/');
  await login(page,auth);
  await nav(page,'Сценарии').click();
  await page.getByRole('button',{name:'Запустить расчёт'}).click();
  await queued;
  await page.getByLabel('Сценарий коридора').selectOption('normal');
  await expect(page.getByText('Задание не выбрано',{exact:true})).toBeVisible();
  const response=page.waitForResponse(resp=>resp.url().endsWith('/runs')&&resp.request().method()==='POST');
  release();
  expect((await response).status()).toBe(202);
  await expect(page.getByRole('button',{name:'Запустить расчёт'})).toBeEnabled();
  await expect(page.getByTestId('run-id')).toHaveCount(0);
});

test('импорт JSON проверяет файл, открывает новый снимок и не возвращает архивную версию',async({page,request})=>{
  const dispatcher=await getAuth(request,'lorp','dispatcher');
  const second=await getAuth(request,'demo_river_b','dispatcher');
  const approver=await getAuth(request,'lorp','approver');
  const early=await api(request,dispatcher,'/corridor/early');
  const {payload}=await api(request,dispatcher,'/snapshots/'+early.snapshot_id);
  let uploads=0;
  page.on('request',req=>{if(req.method()==='POST'&&new URL(req.url()).pathname.endsWith('/snapshots')) uploads++;});
  await page.goto('/');
  await login(page,dispatcher);
  await nav(page,'Сценарии').click();
  const open=page.getByRole('button',{name:'Импортировать снимок'});
  const dialog=page.getByRole('dialog',{name:'Импортировать снимок'});
  const file=dialog.getByLabel('Файл JSON');
  const upload=dialog.getByRole('button',{name:'Загрузить JSON'});
  const choose=(value:string|Buffer)=>file.setInputFiles({name:'snapshot.json',mimeType:'application/json',buffer:Buffer.from(value)});
  const make=(version:string)=>JSON.stringify({...payload,problem:{...payload.problem,version}});

  await open.click();
  await choose(Buffer.alloc(512*1024+1,32));
  await expect(dialog.getByRole('alert')).toContainText('Файл больше 512 КиБ');
  await choose('{');
  await expect(dialog.getByRole('alert')).toContainText('Не удалось прочитать JSON');
  await choose('{}');
  await expect(dialog.getByRole('alert')).toContainText('Нужен снимок zavoz.snapshot.v1');
  await expect(upload).toBeDisabled();
  expect(uploads).toBe(0);

  await choose(JSON.stringify({...payload,problem:{...payload.problem,version:'broken-browser',scenarios:null}}));
  await expect(upload).toBeEnabled();
  await upload.click();
  await expect(dialog.getByRole('alert')).toContainText('Сервер отклонил снимок');
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('early');

  await choose(make('ui-import-first'));
  await expect(dialog.getByText(/Версия ui-import-first/)).toBeVisible();
  await upload.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('imported');
  const first=await api(request,dispatcher,'/corridor/imported');
  expect((await api(request,dispatcher,'/snapshots/'+first.snapshot_id)).version).toBe('ui-import-first');

  await open.click();
  await choose(make('ui-import-second'));
  await upload.click();
  await expect(dialog).toHaveCount(0);
  const current=await api(request,dispatcher,'/corridor/imported');
  expect(current.snapshot_id).not.toBe(first.snapshot_id);
  await open.click();
  await choose(make('ui-import-first'));
  await upload.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('status').filter({hasText:'Снимок сохранён в истории'})).toBeVisible();
  expect((await api(request,dispatcher,'/corridor/imported')).snapshot_id).toBe(current.snapshot_id);
  expect(uploads).toBe(4);
  await calculate(page,request,dispatcher,[40,0,316000]);

  await page.getByRole('button',{name:'Сменить токен'}).click();
  await login(page,approver);
  await nav(page,'Сценарии').click();
  await expect(open).toHaveCount(0);
  await page.getByRole('button',{name:'Сменить токен'}).click();
  await login(page,second);
  await nav(page,'Сценарии').click();
  await expect(open).toHaveCount(0);
});

test('импорт CSV скачивает шаблон и обновляет данные текущего сценария',async({page,request})=>{
  const dispatcher=await getAuth(request,'lorp','dispatcher');
  const early=await api(request,dispatcher,'/corridor/early');
  const {payload:base}=await api(request,dispatcher,'/snapshots/'+early.snapshot_id);
  await page.goto('/');
  await login(page,dispatcher);
  await nav(page,'Сценарии').click();
  await page.getByRole('button',{name:'Импортировать снимок'}).click();
  const dialog=page.getByRole('dialog',{name:'Импортировать снимок'});
  const downloadEvent=page.waitForEvent('download');
  await dialog.getByRole('button',{name:'Скачать шаблон CSV'}).click();
  const download=await downloadEvent;
  expect(download.suggestedFilename()).toBe('snapshot-stocks.csv');
  expect(await readFile((await download.path())!,'utf8')).toContain('"ust-kuiga"');
  const input=dialog.getByLabel('Файл JSON или CSV');
  await input.setInputFiles({name:'stocks.csv',mimeType:'text/csv',
    buffer:Buffer.from('site_id,stock_t\nunknown,25')});
  await expect(dialog.getByRole('alert')).toContainText('неизвестный site_id');
  await input.setInputFiles({name:'stocks.csv',mimeType:'text/csv',
    buffer:Buffer.from('site_id;stock_t;demand_t_per_day\nust-kuiga;25;6')});
  await expect(dialog.getByText(/Новая норма расхода применяется во всех ветвях/)).toBeVisible();
  await dialog.getByRole('button',{name:'Загрузить CSV'}).click();
  await expect(page.getByLabel('Сценарий коридора')).toHaveValue('imported');
  const active=await api(request,dispatcher,'/corridor/imported');
  const {payload}=await api(request,dispatcher,'/snapshots/'+active.snapshot_id);
  expect(payload.problem.sites.find((site:{id:string})=>site.id==='ust-kuiga')).toMatchObject({
    stock:25,demand:Array(base.problem.days).fill(6),
  });
  expect(payload.problem.legs).toEqual(base.problem.legs);
  expect(payload.problem.routes).toEqual(base.problem.routes);
  expect(payload.problem.scenarios.every((branch:{demand?:Record<string,unknown>})=>!branch.demand?.['ust-kuiga'])).toBe(true);
});

// Synthetic temperature sensitivity, not a validated ice forecast.
test('Stage 9.2: температурный сценарий из сохранённого файла меняет MILP',async({page,request})=>{
  await page.goto('/');
  await login(page,await getAuth(request,'lorp','dispatcher'));
  await nav(page,'Прогнозы').click();
  const region=page.getByRole('region',{name:'Данные из файла'});
  const picker=page.waitForEvent('filechooser');
  await region.getByRole('button',{name:'Загрузить данные по воде'}).click();
  const historical_hydrology=['Северный','Усть-Куйга'].flatMap(station=>Array.from({length:14},(_,i)=>({
    station,date:`2026-09-${String(i+9).padStart(2,'0')}`,fairway_depth_cm:180,
    air_temperature_c:i>=12?-4:2,ice_state:i===13?'open_water':null,
  })));
  await (await picker).setFiles({name:'synthetic-ice.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({historical_hydrology}))});
  await expect(region.getByRole('option',{name:/synthetic-ice.json/})).toHaveCount(1);
  await nav(page,'Экономика').click(); await nav(page,'Прогнозы').click();
  const saved=region.getByLabel('Сохранённый набор данных');
  await saved.selectOption({label:await saved.getByRole('option',{name:/synthetic-ice.json/}).textContent()??''});
  const screen=region.getByRole('article',{name:'Корректировка по прогнозу'});
  await screen.getByLabel('Транспортный сценарий').selectOption('multimodal');
  await screen.getByLabel('Лёд в сценарии').selectOption('temperature_scenario');
  await screen.getByRole('button',{name:'Рассчитать ограничения'}).click();
  await expect(screen.getByRole('table',{name:'Температурный сценарий льда'})).toContainText('Ледостав');
  await expect(screen.getByRole('table',{name:'Ограничения по выбранному прогнозу'}).getByRole('row',{name:/river/})).toContainText('Лёд вне допуска судна');
  await screen.getByRole('button',{name:'Запустить MILP по прогнозу'}).click();
  await expect(screen.getByText('План проверен независимым симулятором.')).toBeVisible({timeout:18000});
  await expect(screen.getByRole('table',{name:'Сравнение с первоначальным планом'})).toContainText(/55\s*200/);
  await screen.getByLabel('Автомобильное плечо (модельное допущение)').selectOption('closed');
  await screen.getByRole('button',{name:'Рассчитать ограничения'}).click();
  await expect(screen.getByRole('table',{name:'Ограничения по выбранному прогнозу'}).getByRole('row',{name:/^road/})).toContainText(/0\s*т/);
});
