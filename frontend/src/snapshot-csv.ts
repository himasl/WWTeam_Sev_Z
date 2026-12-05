import { ApiError, object } from './api';
import type { Schema } from './api';

type Payload = Schema['SnapshotPayload'];
type Row = {siteId:string; stock:number; demand:number|null; line:number};
const required = ['site_id','stock_t'];
const optional = 'demand_t_per_day';

function invalid(message:string):never {
  throw new ApiError(422,0,message);
}

function splitRow(line:string,separator:string,lineNumber:number) {
  const fields:string[]=[];
  let value='';
  let state:'plain'|'quoted'|'closed'='plain';
  for(let i=0;i<line.length;i++) {
    const char=line[i];
    if(state==='quoted') {
      if(char!=='"') value+=char;
      else if(line[i+1]==='"') { value+='"'; i++; }
      else state='closed';
    } else if(char===separator) {
      fields.push(value.trim());
      value='';
      state='plain';
    } else if(state==='closed') {
      if(char.trim()) invalid(`Строка ${lineNumber}: после кавычек ожидается разделитель.`);
    } else if(char==='"') {
      if(value.trim()) invalid(`Строка ${lineNumber}: проверьте кавычки.`);
      value='';
      state='quoted';
    } else value+=char;
  }
  if(state==='quoted') invalid(`Строка ${lineNumber}: незакрытая кавычка.`);
  fields.push(value.trim());
  return fields;
}

function safeSiteId(id:string) {
  return id.length>0&&id.length<=512&&id===id.trim()&&!/^[=+@-]|[\x00-\x1f]/.test(id);
}

function tonnes(value:string,line:number,column:string) {
  const number=Number(value);
  if(!/^\d+$/.test(value)||!Number.isSafeInteger(number)||number>1e12) {
    invalid(`Строка ${line}: ${column} должно быть целым числом от 0 до 1 трлн.`);
  }
  return number;
}

function readRows(source:string) {
  const lines=source.replace(/^\uFEFF/,'').split(/\r\n|\n|\r/)
    .map((text,index)=>({text,line:index+1})).filter(row=>row.text.trim());
  const [header,...records]=lines;
  if(!header||!records.length) invalid('В CSV нужны заголовки и хотя бы одна строка.');
  const separator=header.text.includes(';')?';':',';
  const columns=splitRow(header.text,separator,header.line);
  if(required.some(key=>!columns.includes(key))||new Set(columns).size!==columns.length
    || columns.some(key=>!required.includes(key)&&key!==optional)) {
    invalid('Столбцы CSV: site_id, stock_t и при необходимости demand_t_per_day.');
  }
  const seen=new Set<string>();
  return records.map(({text,line}):Row=>{
    const cells=splitRow(text,separator,line);
    if(cells.length!==columns.length) invalid(`Строка ${line}: число столбцов отличается от заголовка.`);
    const siteId=cells[columns.indexOf('site_id')];
    if(!safeSiteId(siteId)||seen.has(siteId)) invalid(`Строка ${line}: site_id пуст, недопустим или повторяется.`);
    seen.add(siteId);
    const rate=cells[columns.indexOf(optional)];
    return {siteId,line,stock:tonnes(cells[columns.indexOf('stock_t')],line,'stock_t'),
      demand:rate?tonnes(rate,line,optional):null};
  });
}

function baseSites(base:Payload) {
  const {sites,operational_policy,provenance}=base.problem;
  if(operational_policy!=null) invalid('Для CSV выберите обычный сценарий без бюджетной критичности.');
  if((provenance??'SYNTHETIC')!=='SYNTHETIC'||!Array.isArray(sites)) {
    invalid('CSV можно применить только к синтетическому снимку.');
  }
  return sites.map(object);
}

export function snapshotFromCsv(source:string,base:Payload) {
  const rows=readRows(source);
  const sites=baseSites(base);
  const {days,version,scenarios}=base.problem;
  if(typeof days!=='number'||!Number.isInteger(days)||days<1||days>90
    ||typeof version!=='string'||!Array.isArray(scenarios)) {
    invalid('В выбранном снимке не удалось прочитать условия расчёта.');
  }

  const updated=new Map(rows.map(row=>[row.siteId,row]));
  for(const row of rows) {
    const site=sites.find(item=>item.id===row.siteId);
    if(!site) invalid(`Строка ${row.line}: неизвестный site_id в выбранном сценарии.`);
    if(typeof site.capacity!=='number'||row.stock>site.capacity) {
      invalid(`Строка ${row.line}: остаток выше вместимости получателя.`);
    }
  }

  const rates=new Map<string,number[]>();
  const nextSites=sites.map(site=>{
    const row=updated.get(String(site.id));
    if(!row) return site;
    if(row.demand!==null) rates.set(row.siteId,Array<number>(days).fill(row.demand));
    return {...site,stock:row.stock,...(row.demand!==null?{demand:rates.get(row.siteId)}:{})};
  });
  const nextScenarios=scenarios.map(item=>{
    const scenario=object(item);
    const overrides=object(scenario.demand);
    const retained=Object.fromEntries(Object.entries(overrides).filter(([site])=>!rates.has(site)));
    return Object.keys(retained).length===Object.keys(overrides).length ? scenario : {...scenario,demand:retained};
  });
  const payload:Payload={...base,problem:{...base.problem,version:version.slice(0,508)+':csv',
    previous_version:version,sites:nextSites,scenarios:nextScenarios}};
  return {payload,rows:rows.length,updatedDemand:rates.size};
}

export function snapshotCsvTemplate(base:Payload) {
  const escape=(value:unknown)=>'"'+String(value).replaceAll('"','""')+'"';
  const rows=baseSites(base).map(site=>{
    if(typeof site.id!=='string'||!safeSiteId(site.id)||typeof site.stock!=='number') {
      invalid('У получателя некорректный идентификатор или остаток для шаблона CSV.');
    }
    return [escape(site.id),site.stock,''].join(';');
  });
  return '\uFEFF'+[[...required,optional].join(';'),...rows].join('\r\n')+'\r\n';
}
