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
  await page.getByLabel('Горизонт').selectOption('3');
  await expect(page.getByText('21.09.2026').first()).toBeVisible();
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
  await page.getByRole('button',{name:'Меню разделов'}).click();
  await nav(page,'Карта').focus();
  await expect(nav(page,'Карта')).toBeFocused();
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
