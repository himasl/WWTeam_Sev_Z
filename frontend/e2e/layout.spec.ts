import {expect, test} from '@playwright/test';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';

const sections = [
  ['Оперативный центр','Оперативный центр'], ['Карта','Карта коридора'],
  ['Флот и рейсы','Флот и рейсы'], ['Прогнозы','Прогнозы и риски'],
  ['Сценарии','Сценарии и согласование'], ['Экономика','Экономика перевозок'],
  ['История','История'], ['Источники данных','Источники и качество данных'],
];
const widths = [320,390,768,1024,1440,1920];

test('рабочие экраны помещаются, шкала текста не меняется с шириной', async ({page}) => {
  const dir = process.env.ZAVOZ_TEST_DIR!;
  const credentials = JSON.parse(await readFile(join(dir,'roles.json'),'utf8')) as Record<string,[string,string,string]>;
  const account = Object.entries(credentials).find(([,role]) => role[0] === 'lorp' && role[2] === 'admin');
  if (!account) throw new Error('Missing LORP admin demo account');
  const [token] = account;

  await page.setViewportSize({width:320,height:850});
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'Вход в рабочую область'})).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await page.getByLabel('Локальный токен').fill(token);
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Оперативный центр'})).toBeVisible();

  const nav=page.getByRole('navigation',{name:'Разделы приложения'});
  const mobileNav=page.getByRole('navigation',{name:'Быстрая навигация'});
  const main=page.getByRole('main');
  const desktopStyles = new Map<string,string[][]>();
  const screenshots = process.env.ZAVOZ_SCREENSHOTS;
  for (const width of [...widths].reverse()) {
    await page.setViewportSize({width,height:900});
    for (const [section,heading] of sections) {
      if (width<=550) {
        if (['Флот и рейсы','Экономика','История','Источники данных'].includes(section)) {
          await mobileNav.getByRole('button',{name:'Ещё',exact:true}).click();
          await page.getByRole('dialog',{name:'Дополнительные разделы'}).getByRole('link',{name:section,exact:true}).click();
        } else {
          await mobileNav.getByRole('link',{name:section==='Оперативный центр'?'Главная':section,exact:true}).click();
        }
      } else {
        await nav.getByRole('link',{name:section,exact:true}).click();
      }
      await expect(main.getByRole('heading',{level:1,name:heading,exact:true})).toBeVisible();
      const hasSubtitle = section !== 'Карта';
      if (hasSubtitle) await expect(main.getByRole('heading',{level:2}).first()).toBeVisible();
      const label = section+' at '+width;
      const result = await main.evaluate((node,subtitle) => {
        const types = ['h1', ...(subtitle ? ['h2'] : [])].map(tag => {
          const heading = node.querySelector(tag)!;
          const style=getComputedStyle(heading);
          return [style.fontFamily,style.fontSize,style.lineHeight];
        });
        return {
          types,
          overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth,
          tables:[...node.querySelectorAll('.table-wrap,.sec-table-wrap,.hydro-table')]
            .filter(table=>table.scrollWidth>table.clientWidth+1)
            .every(table=>['auto','scroll'].includes(getComputedStyle(table).overflowX)),
        };
      },hasSubtitle);
      if (width===1920) desktopStyles.set(section,result.types);
      expect(result.types,label).toEqual(desktopStyles.get(section));
      expect(result.overflow,label).toBeLessThanOrEqual(1);
      expect(result.tables,label).toBe(true);
      if (screenshots && section==='Оперативный центр' && (width===390 || width===1440)) {
        await expect(page.getByTestId('corridor-map')).toBeVisible();
        await page.screenshot({path:join(screenshots,'layout-overview-'+width+'.png')});
      }
    }
  }
  await page.setViewportSize({width:768,height:900});
  await page.evaluate(() => { document.documentElement.style.fontSize='200%'; });
  await nav.getByRole('link',{name:'Сценарии',exact:true}).click();
  await expect(page.getByRole('button',{name:'Запустить расчёт'})).toBeVisible();
  expect(await main.evaluate(node => parseFloat(getComputedStyle(node.querySelector('h1')!).fontSize))).toBe(52);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(768);
});
