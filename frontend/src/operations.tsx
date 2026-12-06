import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, CircleCheck, Clock3, Crosshair, Layers3, Ship, TriangleAlert, Truck } from 'lucide-react';
import { formatDate, formatNumber, number, object, string, url } from './api';
import type {Schema} from './api';
import { useApiQuery, useWorkspace } from './workspace';
import { CriticalSupplies } from './final-validation';
import { CorridorMap } from './geo';
import { Forecasts } from './forecasts';
import { Comparison, statValue, useRunView } from './planning';
import { Empty, Panel, Status } from './ui';

function total(rows:Record<string,Record<string,unknown>>, key:string) {
  const values=Object.values(rows).map(row=>number(row[key]));
  return values.length && values.every(value=>value!==null) ? values.reduce<number>((sum,value)=>sum+(value??0),0) : null;
}

function reasonLabel(value:string) {
  return ({closed:'Закрытие слота',unknown:'Доступность не подтверждена',forecast:'Ограничение по сценарию',
    closed_in_all_scenarios:'Слот закрыт во всех ветвях', outside_season:'Вне сезона',booking_closed:'Бронирование закрыто',
    cargo_or_draft_incompatible:'Ограничение по грузу или осадке'} as Record<string,string>)[value]??'Ограничение по сценарию';
}

export function Operations() {
  const {corridor,caseId,runId}=useWorkspace();
  const view=useRunView();
  const variant=view.match&&view.run.data?.status==='verified' ? view.items?.milp : null;
  const snapshot=useApiQuery<Schema['SnapshotDetail']>('/snapshots/'+url(corridor.snapshot_id));
  const map=useApiQuery<Schema['CorridorMap']>('/corridor/'+url(caseId)+'/map');
  const diagnosis=useApiQuery<Schema['Diagnosis']>(variant&&view.base?view.base+'/diagnosis':null);
  const [picked,setPicked]=useState<{snapshot:string;edge:string;event:string}|null>(null);
  const names:Record<string,string>={};
  if(map.data?.snapshot_id===corridor.snapshot_id) {
    const features=object(map.data.geojson).features;
    if(Array.isArray(features))for(const item of features) {
      const row=object(item);
      const properties=object(row.properties);
      if(string(row.id)&&string(properties.label))names[string(row.id)]=string(properties.label);
    }
  }
  const scope=snapshot.data?.id===corridor.snapshot_id ? object(snapshot.data.context) : {};
  const mapping=object(scope.leg_to_display_edge);
  const forecastSignal=object(corridor.forecast_scenario?.signal);
  const forecastSlot=string(forecastSignal.affected_slot);
  const reference=corridor.preflight.reference_supply;
  const probabilities=Object.values(reference).map(row=>number(row.probability_deficit));
  const risk=probabilities.some(value=>value!==null&&value>0);
  const referenceKnown=probabilities.length>0&&probabilities.every(value=>value!==null);
  const onTime=variant?statValue(variant,'on_time_t'):total(reference,'expected_tonnes_on_time');
  const shortage=variant?statValue(variant,'shortage_t'):total(reference,'expected_shortage_t');
  const load=statValue(variant,'fleet_load_factor');
  const limit=string(corridor.preflight.action_window?.latest_calendar);
  const dispatchEvents=corridor.restrictions.filter(item=>item.data.status!=='confirmed'||item.data.capacity===0).map(item=>{
    const slot=item.id.split(':').at(-1)??'';
    const affected=corridor.preflight.affected.filter(row=>String(row.route).split(/[:/]/).includes(slot));
    return {id:item.id,key:slot,edge:string(mapping[slot]),title:reasonLabel(string(item.data.status)),
      body:affected.length>0 ? [...new Set(affected.map(row=>names[string(row.receiver)]||string(row.receiver)))].join(', ') : slot};
  });
  if(forecastSlot && !dispatchEvents.some(event=>event.key===forecastSlot)) {
    dispatchEvents.unshift({id:forecastSlot,key:forecastSlot,edge:string(mapping[forecastSlot]),
      title:'Сигнал по навигационному участку',body:forecastSlot});
  }
  const current=picked?.snapshot===corridor.snapshot_id ? picked : null;
  const changed=diagnosis.data?.changes?.find(row=>number(row.after_t)!==null&&Number(row.after_t)>Number(row.before_t));
  const kpis=[
    {label:'Риск поставки',value:risk?'Есть риск':referenceKnown?'Без дефицита':'Не оценён',note:risk||referenceKnown?'По сценарным весам':'Нет подтверждённых данных',Icon:TriangleAlert,tone:risk?'warn':referenceKnown?'good':'neutral'},
    {label:'В срок',value:onTime===null?'—':formatNumber(onTime,'т'),note:variant?'Проверенный план':'Исходный план',Icon:Truck,tone:'good'},
    {label:'Недоотпуск',value:shortage===null?'—':formatNumber(shortage,'т'),note:variant?'Проверенный план':'Оценка',Icon:Layers3,tone:'info'},
    {label:'Загрузка активной мощности',value:load===null?'—':formatNumber(load*100,'%'),note:load!==null?'Проверенный расчёт':'Нет данных',Icon:Ship,tone:'good'},
  ];
  return <>
    <div className="page-heading ops-heading">
      <div>
        <h1>Оперативный центр</h1>
        <p className="ops-purpose">Прогнозируем глубину рек и предлагаем корректировки перевозок, чтобы населённые пункты вовремя получали топливо.</p>
      </div>
      {corridor.provenance==='SYNTHETIC' && <Status tone="neutral">Модельные данные</Status>}
    </div>
    <div className="kpi-grid">
      {kpis.map(({label,value,note,Icon,tone})=><section className={`kpi-card kpi-${tone}`} key={label} aria-label={label}>
        <div className={`kpi-symbol tone-${tone}`}><Icon size={24} strokeWidth={1.8}/></div>
        <div className="kpi-main"><div className="kpi-label">{label}</div><b data-kpi={label}>{value}</b><small>{note}</small></div>
      </section>)}
    </div>
    <CriticalSupplies data={scope.priority} labels={names}/>
    <div className="operations-grid">
      <CorridorMap compact selectedEdge={current?.edge} runId={view.match?runId??undefined:undefined}/>
      <div className="operations-aside">
        <Panel title="Критические события" icon={<TriangleAlert size={18}/>}
          actions={<Status tone={dispatchEvents.length?'warn':'good'}>{dispatchEvents.length}</Status>}>
          <div className="event-list">
            {dispatchEvents.length===0 && <div className="event-row tone-good"><CircleCheck size={18}/><span><b>В выбранном срезе критических ограничений нет</b></span></div>}
            {dispatchEvents.slice(0,3).map((event,index)=><button type="button" key={event.id} className={`event-row tone-${index===0?'bad':'warn'}`}
              aria-pressed={current?.event===event.id} onClick={()=>setPicked({snapshot:corridor.snapshot_id,edge:event.edge,event:event.id})}>
              <TriangleAlert size={18}/><span><b>{event.title}</b><small>{event.body}</small></span><ArrowRight size={15}/>
            </button>)}
            {limit&&<div className="event-row tone-warn"><Clock3 size={18}/><span><b>Крайний срок реакции</b><small>{formatDate(limit)} · модельный</small></span></div>}
          </div>
          {current&&<p className="event-detail">
            {current.edge?'Связанный участок выделен на карте.':'Для события нет участка на карте.'}
            {' '}<Link to="/sources">Источники среза</Link>
          </p>}
        </Panel>
        <Panel title="Рекомендация" icon={<Crosshair size={19}/>} className="recommendation">
          {changed ? <div className="recommendation-note"><b>Перераспределить объём</b><p>{names[string(changed.site)]||string(changed.site)} · {formatNumber(changed.before_t,'т')} → {formatNumber(changed.after_t,'т')}</p></div> :
           variant ? <div className="recommendation-note">{shortage&&shortage>0?'Дефицит сохраняется. Проверьте резерв.':'Сравните проверенные варианты.'}</div> :
           <div className="recommendation-note">{risk?'Сравните, сколько груза прибудет в срок.':'Рассчитайте варианты для этого сценария.'}</div>}
          <Link className="button primary wide" to="/planning"><Layers3 size={17}/>Рассчитать варианты<ArrowRight size={16}/></Link>
        </Panel>
      </div>
    </div>
    <div className="operations-bottom">
      <Forecasts compact/>
      <Panel title="Сравнение сценариев" icon={<Layers3 size={19}/>}>
        {variant ? <Comparison baseline={view.items?.fixed} variant={variant} compact/> :
          <Empty title="Нет расчёта для этого сценария"/>}
      </Panel>
    </div>
  </>;
}
