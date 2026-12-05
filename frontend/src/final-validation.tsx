import {useRef,useState} from 'react';
import {useQueryClient} from '@tanstack/react-query';
import {CalendarClock,Coins,Flag,WalletCards} from 'lucide-react';
import {Link} from 'react-router-dom';
import {canWrite,formatDate,formatNumber,number,object,string,url} from './api';
import type {Schema} from './api';
import {useApi,useApiQuery,useScope,useWorkspace} from './workspace';
import {Empty,ErrorState,InfoNote,Load,Panel,Status} from './ui';

const reasons:Record<string,string>={
  first_day_shortage:'Нехватка в первые модельные сутки',
  shortage_before_candidate:'Запас иссякает до ближайшего доступного слота',
  candidate_after_due_day:'Ближайший слот позже срока обязательства',
  no_confirmed_candidate:'Подтверждённая альтернатива отсутствует',
  shortage_without_candidate:'В горизонте будет дефицит, подтверждённого слота нет',
};
const variantNames:Record<string,string>={
  fixed:'Исходный план', reactive:'После события', stock:'По остаткам', strong:'Сильная эвристика', milp:'Оптимизация MILP',
};
const resultStatus:Record<string,string>={
  optimal:'Оптимум доказан для заданной модели',feasible:'Допустимый план без доказательства оптимума',
  infeasible:'Допустимый план отсутствует',fallback:'Проверенный резервный план',
  limit:'Достигнут предел времени',numerical:'Численное решение не подтверждено',
};

export function PriorityBudget() {
  const {setCaseId,caseId,profile,corridor}=useWorkspace();
  const {session}=useScope();
  const api=useApi();
  const cache=useQueryClient();
  const grid=useApiQuery<Schema['PriorityGrid']>('/priority/cases');
  const [selected,setSelected]=useState<number|null>(null);
  const [pending,setPending]=useState(false);
  const [error,setError]=useState<unknown>(null);
  const lock=useRef(false);
  const choices=grid.data?.schema==='zavoz.priority-case-grid.v1'&&Array.isArray(grid.data.budgets_rub)?grid.data.budgets_rub:[];
  const budget=selected??grid.data?.demo_budget_rub??null;
  const writable=canWrite(profile.role);
  async function prepare() {
    if(lock.current||budget===null||!writable||!choices.includes(budget))return;
    lock.current=true;
    setPending(true);
    setError(null);
    const snapshot=corridor.snapshot_id;
    try {
      const row=await api<Schema['PriorityPrepared']>('/priority/cases/'+url(String(budget)),{method:'POST'});
      await cache.invalidateQueries({predicate:q=>q.queryKey.at(-1)==='/corridors'});
      if(!session.controller.signal.aborted&&row.case.startsWith('stage7-criticality-v1-')) {
        setCaseId(row.case,snapshot);
      }
    } catch (issue) {
      if(!session.controller.signal.aborted)setError(issue);
    } finally {lock.current=false;setPending(false);}
  }
  return <Panel className="stage7-panel" title="Бюджет и критичность" icon={<WalletCards size={18}/>}
    actions={<Status tone="info">Синтетический сценарий</Status>}>
    {grid.isError ? <ErrorState error={grid.error} retry={()=>void grid.refetch()}/> : grid.isPending ? <Load/> : !choices.length ?
      <Empty title="Нет доступных лимитов"/> :
      <>
        <p className="muted">Лимит действует в каждой ветви. Сохраняется отдельный сценарий.</p>
        <div className="panel-controls stage7-controls">
          <label className="field">Лимит перевозок, ₽
            <select value={budget??''} onChange={event=>setSelected(Number(event.target.value))}>
              {choices.map(value=><option key={value} value={value}>{formatNumber(value,'₽')}</option>)}
            </select>
          </label>
          {writable&&<button type="button" className="button" disabled={pending||budget===null} onClick={()=>void prepare()}>
            {pending?'Подготовка снимка…':'Подготовить бюджетный сценарий'}
          </button>}
          {caseId.startsWith('stage7-criticality-v1-')&&<Status tone="good">Бюджетный снимок выбран</Status>}
        </div>
      </>}
    {error!=null&&<ErrorState error={error}/>}
  </Panel>;
}

export function CriticalSupplies({data,labels={}}:{data:unknown;labels?:Record<string,string>}) {
  const policy=object(data);
  if(policy.policy!=='criticality_v1')return null;
  const sites=Object.entries(object(policy.sites));
  return <Panel className="stage7-panel" title="Критические поставки" icon={<Flag size={18}/>}
    actions={<Status tone="warn">Приоритет по запасам · модель</Status>}>
    <div className="stage7-summary">
      <div><small>Доступный бюджет перевозок</small><strong data-testid="priority-budget">{formatNumber(policy.budget_rub,'₽')}</strong></div>
      <div><small>Ранее понесённые расходы</small><strong>{formatNumber(policy.sunk_rub,'₽')}</strong></div>
      <div><small>Категория груза</small><strong>Требует подтверждения</strong></div>
    </div>
    <div className="stage7-receivers">{sites.map(([id,value])=>{
      const row=object(value);
      const listed=Array.isArray(row.alternatives)?row.alternatives.map(object):[];
      const explanations=Array.isArray(row.reasons)?row.reasons.map(reason=>reasons[string(reason)]).filter(Boolean):[];
      const rates=Array.isArray(row.demand_t_by_day)?row.demand_t_by_day.map(number).filter((entry):entry is number=>entry!==null):[];
      const daily=rates.length===0?'Нет данных':rates.every(value=>value===rates[0])?formatNumber(rates[0],'т/сут'):
        rates.map(value=>formatNumber(value)).join(' · ')+' т по дням';
      return <article className="stage7-receiver" key={id} data-recipient-priority={string(row.class)}>
        <header><h3>{labels[id]??id}</h3><Status tone={row.class==='critical'?'warn':'neutral'}>{row.class==='critical'?'Критический':'Стандартный'}</Status></header>
        <div>Запас {formatNumber(row.stock_t,'т')} · Потребность {daily}</div>
        <div>Запас покрывает {row.cover_reaches_horizon?'горизонт':row.days_of_cover===null?'не применимо':formatNumber(row.days_of_cover,'сут.')}</div>
        <div><CalendarClock size={15}/> Модельная нехватка {row.first_deficit_date?formatDate(row.first_deficit_date):
          row.first_deficit_day==null?'в горизонте не выявлена':formatNumber(row.first_deficit_day,'день')}</div>
        <p className="muted">{explanations.length?explanations.join(' · '):'Для этого расчёта причина не указана.'}</p>
        {row.deficit_before_candidate_t!==null&&<div>До ближайшего слота {formatNumber(row.deficit_before_candidate_t,'т')} недоотпуска без поступлений</div>}
        {listed.length>0&&<details><summary>Доступные кандидатные маршруты ({listed.length})</summary>
          <ul>{listed.map(route=><li key={string(route.route_id)}>{string(route.route_id)} · тик {formatNumber(route.arrival_tick_latest)}
            {' · '}{formatNumber(route.variable_rub_per_t,'₽/т')} + {formatNumber(route.activation_rub,'₽')}</li>)}</ul>
        </details>}
      </article>;
    })}</div>
    <p className="muted">Слоты, резерв и бюджет проверяются при расчёте.</p>
    <div className="stage7-links"><Link to="/planning">К сравнению вариантов</Link><Link to="/sources">Источники снимка</Link></div>
  </Panel>;
}

export function BudgetResult({runId,selected,branch}:{runId:string|null;selected:string;branch:string}) {
  const {corridor}=useWorkspace();
  const query=useApiQuery<Schema['PriorityRun']>(runId?'/runs/'+url(runId)+'/priority':null,{retry:false});
  if(!runId)return null;
  if(query.isError)return <ErrorState error={query.error} retry={()=>void query.refetch()}/>;
  if(query.isPending)return <Load label="Сверяем расходы по ветвям"/>;
  const report=query.data;
  if(report?.schema!=='zavoz.priority-run.v1'||report.run_id!==runId||report.snapshot_id!==corridor.snapshot_id||report.forecast_id!==corridor.forecast_id)return null;
  const candidates=report.alternatives??[];
  const choice=candidates.find(row=>row.id===selected);
  const scenarios=Object.entries(object(choice?.branches)).filter(([key])=>!branch||branch===key);
  return <Panel className="stage7-panel" title="Дефицит и бюджет по ветвям" icon={<WalletCards size={18}/>}>
    <p className="muted">{resultStatus[string(report.solver.status)]??'Статус решателя уточняется'}. Веса ветвей условные.</p>
    {scenarios.length===0&&<Empty title={choice?.status==='rejected'?'Вариант отклонён':'Нет проверенных расходов'}>{string(choice?.reason)}</Empty>}
    {scenarios.map(([name,raw])=>{
      const current=object(raw);
      return <section className="stage7-branch" key={name}>
        <h3>Ветвь {name} <small>· сценарный вес {formatNumber(current.weight)}</small></h3>
        <div className="stage7-summary">
          <div><small>Контролируемые расходы</small><strong data-testid="priority-spent">{formatNumber(current.controllable_rub,'₽')}</strong></div>
          <div><small>Остаток бюджета</small><strong>{formatNumber(current.unused_rub,'₽')}</strong></div>
          <div><small>Критический недоотпуск</small><strong>{formatNumber(current.critical_shortage_t,'т')}</strong></div>
        </div>
        <p className="muted">Переменные расходы {formatNumber(current.variable_rub,'₽')} · активация плеч {formatNumber(current.activation_rub,'₽')}.</p>
        <div className="table-wrap"><table aria-label="Обеспечение по точкам">
          <thead><tr><th>Точка</th><th>В срок</th><th>Недоотпуск</th><th>Минимальный остаток</th><th>Договорный разрыв</th></tr></thead>
          <tbody>{Object.entries(object(current.receivers)).map(([id,input])=>{
            const row=object(input);
            return <tr key={id}><th>{id}</th><td>{formatNumber(row.on_time_t,'т')}</td><td>{formatNumber(row.shortage_t,'т')}</td>
              <td>{formatNumber(row.minimum_stock_t,'т')}</td><td>{formatNumber(row.contract_gap_t,'т')}</td></tr>;
          })}</tbody></table></div>
      </section>;
    })}
  </Panel>;
}

export function RunEconomics({runId,alternative,verifiedIds}:{runId:string;alternative:string;verifiedIds:string[]}) {
  const [baselineChoice,setBaseline]=useState('fixed');
  const options=verifiedIds.filter(id=>id!==alternative);
  const baseline=options.includes(baselineChoice)?baselineChoice:options[0];
  const ready=!!baseline&&verifiedIds.includes(alternative);
  const query=useApiQuery<Schema['RunEconomicV2']>(ready?'/runs/'+url(runId)+'/economics/v2?baseline='+url(baseline)+'&alternative='+url(alternative):null,
    {retry:false});
  const data=query.data;
  const modes:Record<string,string>={
    matched_service_cost_comparison:'Одинаковый уровень доставки',
    planned_reliability_tradeoff:'Доплата за модельную надёжность',
    service_changed_no_savings_claim:'Уровень доставки изменился · экономия не подтверждена',
  };
  return <details className="stage7-details" open={!!data}>
    <summary>Экономика проверенных вариантов</summary>
    <label className="field">База оценки<select value={baseline} onChange={event=>setBaseline(event.target.value)}>
      {options.map(id=><option key={id} value={id}>{variantNames[id]??id}</option>)}
    </select></label>
    {!ready?<p className="muted">Для сравнения нужны два проверенных варианта.</p>:query.isError?
      <ErrorState error={query.error} retry={()=>void query.refetch()}/>:!data?<Load/>:
      <><Status tone="info">{modes[data.comparison_mode]??data.comparison_mode}</Status>
        <p>Изменение плановых расходов {formatNumber(data.delta.controllable_transport_cost_rub,'₽')}.
          {' '}Предотвращённый недоотпуск {formatNumber(data.break_even.prevented_shortage_t,'т')}.</p>
        <p>В выбранном варианте переменные расходы {formatNumber(data.alternative.variable_transport_cost_rub,'₽')}.
          {' '}Активация плеч {formatNumber(data.alternative.activated_leg_fixed_cost_rub,'₽')}.</p>
        <p>Доплата за тонну закрытого дефицита {formatNumber(data.break_even.cost_per_prevented_shortage_t_rub,'₽/т')}.</p>
        <p className="muted">Учтены затраты перевозчика.</p></>}
  </details>;
}

const phaseNames={before:'До пилота',pilot:'Пилот',scale:'Масштабирование'};
const components:Record<string,string>={
  avoided_incremental_carrier_cost_rub:'Предотвращённые расходы',
  avoided_contract_losses_rub:'Предотвращённые потери по договорам',
  incremental_contribution_margin_rub:'Дополнительная маржа',
  incremental_transport_cost_rub:'Дополнительная перевозка',
  implementation_cost_rub:'Внедрение',
  recurring_cost_rub:'Эксплуатация',
  other_incremental_cost_rub:'Прочие расходы',
};

const sensitivityNames:Record<string,string>={
  waiting_rate:'Ставка ожидания', emergency_rate:'Ставка экстренной доставки',
  reserve_rate:'Ставка рейса резерва', qualifying_event_count:'Число подходящих событий',
  implementation_multiplier:'Множитель стоимости внедрения', recurring_multiplier:'Множитель стоимости эксплуатации',
  paid_margin_per_t:'Маржа за тонну',available_programme_budget:'Доступный бюджет программы',
  avoided_pool_fraction:'Доля предотвратимого пула',
};
const sensitivityUnits:Record<string,string>={
  'RUB/hour':'₽/ч','RUB/event':'₽/событие','RUB/tonne':'₽/т','RUB':'₽','factor':'×','fraction':'доля',
};

function Sensitivity({data}:{data:unknown}) {
  const rows=Array.isArray(data)?data.map(object):[];
  const factors=[...new Set(rows.map(row=>string(row.dimension)).filter(Boolean))];
  const [picked,setPicked]=useState('');
  const factor=factors.includes(picked)?picked:factors[0];
  if(!factor)return null;
  return <section className="stage7-details" aria-label="Чувствительность базового пилота">
    <h3>Чувствительность базового пилота</h3>
    <p className="muted">Меняется один параметр. Остальные условия одинаковы.</p>
    <label className="field">Параметр чувствительности<select value={factor} onChange={event=>setPicked(event.target.value)}>
      {factors.map(id=><option key={id} value={id}>{sensitivityNames[id]??id}</option>)}
    </select></label>
    <div className="table-wrap"><table aria-label="Результаты чувствительности"><thead><tr><th>Значение</th><th>Чистый эффект</th><th>Область</th></tr></thead><tbody>
      {rows.filter(row=>row.dimension===factor).map((row,idx)=><tr key={idx}>
        <td>{formatNumber(row.parameter_value,sensitivityUnits[string(row.parameter_unit)]??string(row.parameter_unit))}</td>
        <td>{row.effect_rub===null?'Неприменимо':formatNumber(row.effect_rub,'₽')}</td>
        <td>{({negative:'Отрицательная',zero:'Нулевая',positive:'Положительная',unavailable:'Недоступна'} as Record<string,string>)[string(row.region)]??'Условная'}</td>
      </tr>)}
    </tbody></table></div>
  </section>;
}

export function EconomicsV2() {
  const query=useApiQuery<Schema['EconomicV2']>('/economics/v2');
  const [choice,choose]=useState('base');
  const [phase,setPhase]=useState('pilot');
  const row=object(query.data?.scenarios?.[choice]?.[phase]);
  const threshold=object(row.break_even);
  const fraction=number(threshold.required_avoided_fraction);
  const assumptions=Array.isArray(row.line_items)?row.line_items.map(object):[];
  return <Panel className="stage7-panel" title="Экономика пилота" icon={<Coins size={18}/>}
    actions={<Status tone="warn">Сценарные допущения</Status>}>
    {query.isError?<ErrorState error={query.error} retry={()=>void query.refetch()}/>:query.isPending?<Load/>:
      query.data?.schema!=='zavoz.economics.v2'?<Empty title="Версия расчёта недоступна"/>:<>
        <div className="panel-controls stage7-controls">
          <label className="field">Сценарий оценки<select value={choice} onChange={event=>choose(event.target.value)}>
            <option value="cautious">Осторожный</option><option value="base">Базовый</option>
          </select></label>
          <label className="field">Период оценки<select value={phase} onChange={event=>setPhase(event.target.value)}>
            {Object.entries(phaseNames).map(([id,label])=><option key={id} value={id}>{label}</option>)}
          </select></label>
          <Status>Горизонт {formatNumber(query.data.period_days,'дн.')}</Status>
        </div>
        <div className="stage7-summary">
          <div><small>Модельный чистый эффект</small><strong data-testid="economics-v2-net"
            className={(number(row.net_effect_rub)??0)<0?'stage7-negative':''}>{formatNumber(row.net_effect_rub,'₽')}</strong></div>
          <div><small>Расходы к предотвращению</small><strong>{formatNumber(threshold.required_avoided_expenses_rub,'₽')}</strong></div>
          <div><small>Доля для безубыточности</small><strong>{fraction===null?'Не применимо':formatNumber(fraction*100,'%')}</strong></div>
        </div>
        {row.conditional_net_effect_rub!=null&&<p>Условный эффект при высвобожденной мощности и оплачиваемом спросе {formatNumber(row.conditional_net_effect_rub,'₽')}.</p>}
        {threshold.achievable_from_pool===false&&<InfoNote>Предотвратимого пула на этих условиях для безубыточности недостаточно.</InfoNote>}
        <div className="table-wrap"><table aria-label="Разложение чистого эффекта"><tbody>
          {Object.entries(object(row.breakdown)).map(([id,value])=><tr key={id}><th>{components[id]??id}</th><td>{formatNumber(value,'₽')}</td></tr>)}
        </tbody></table></div>
        {!!assumptions.length&&<details className="stage7-details"><summary>Допущения и источники</summary>
          <ul>{assumptions.map(item=><li key={string(item.id)}>{string(item.label)} · {string(object(item.evidence).status)} · {string(object(item.evidence).source)}</li>)}</ul>
        </details>}
        <Sensitivity data={query.data.sensitivity}/>
        <p className="muted">Фактические платежи и окупаемость неизвестны.</p>
      </>}
  </Panel>;
}
