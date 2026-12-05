import { useRef, useState } from 'react';
import { ApiError, object, terminal, type Schema } from './api';
import { formatNumber, useApi, useApiQuery } from './workspace';
import type { VesselClass } from './stage93-replay';

export type DepthInput = {date:string;station:string;depth_cm:number};
export type IceInput = {date:string;station:string;air_temperature_c:number|null;ice_state:'open_water'|'drifting_ice'|'freeze_up'|'ice_cover'|'breakup'|null};
type IceScenario = {status:string;reason:string;points:{horizon_days:number;target_date:string;scenario_state:string;air_temperature_assumption_c:number}[]};
const iceStates:Record<string,string> = {open_water:'Открытая вода',drifting_ice:'Дрейфующий лёд',freeze_up:'Ледостав',ice_cover:'Ледяной покров',breakup:'Ледоход'};
const iceStations:Record<string,string> = {nizhneyansk:'Нижнеянск',severny:'Северный','ust-kuiga':'Усть-Куйга'};
type Restriction = {leg:string;status:string;capacity_t:number;reason:string;draft_limit_cm?:number|null};
type Prepared = {snapshot_id:string;constraint_mode:'dated_slots'|'static_minimum';restrictions:Restriction[];snapshot:Record<string,unknown>;original_plan:Record<string,number>|null;ice_trajectories?:Record<string,IceScenario>};
type Job = {id:string;status:string;error?:string|null};

const reasons: Record<string,string> = {
  prior_closure_or_incompatibility:'Исходное закрытие или несовместимость',
  unknown_depth_or_ice_for_transit:'Нет глубины или подтверждённого состояния льда',
  no_data_beyond_forecast_horizon:'Нет данных за горизонтом прогноза',
  ice_outside_vessel_envelope:'Лёд вне допуска судна',
  prior_draft_gate:'Исходный допуск осадки неизвестен',
  depth_envelope:'Глубина и запас под килем',
  insufficient_depth:'Глубины недостаточно',
  road_gross_weight:'Ограничение полной массы автомобиля',
  road_approval_unconfirmed:'Автомобильное окно не подтверждено',
};

const metrics = [
  ['delivered_t','Доставлено','т'], ['shortage_t','Дефицит потребления','т'],
  ['transport_cost_rub','Расходы','₽'],
] as const;

export function DepthRun({cut,horizon,model,readings,iceReadings,snapshotId,vesselClass}:{
  cut:string;horizon:number;model:string;readings:DepthInput[];iceReadings:IceInput[];snapshotId:string;
  vesselClass:VesselClass;
}) {
  const api=useApi();
  const [ice,setIce]=useState('unknown');
  const [network,setNetwork]=useState('selected');
  const [staticScenario,setStaticScenario]=useState(false);
  const [roadAvailability,setRoadAvailability]=useState('road');
  const [clearance,setClearance]=useState('10');
  const [prepared,setPrepared]=useState<Prepared|null>(null);
  const [run,setRun]=useState<Job|null>(null);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const command=useRef(false);
  const job=useApiQuery<Job>(run ? '/runs/'+run.id : null,{
    refetchInterval:query=>terminal(query.state.data?.status) ? false : 700,
  });
  const status=job.data?.status ?? run?.status;
  const result=useApiQuery<Schema['RunKPIs']>(run && status==='verified' ? '/runs/'+run.id+'/kpis' : null);
  const plan=useApiQuery<Record<string,unknown>>(run && status==='verified' ? '/runs/'+run.id+'/result' : null);

  function reset() {
    setPrepared(null); setRun(null); setError('');
  }

  async function execute(action:'prepare'|'run') {
    if (command.current) return;
    command.current=true; setBusy(true); setError('');
    try {
      if(action==='prepare') {
        reset();
        setPrepared(await api<Prepared>('/stage91/prepare',{method:'POST',body:{
          base_snapshot_id:snapshotId, network, cut, horizon_days:horizon, model,
          static_scenario:staticScenario, ice, clearance_cm:Number(clearance), readings,
          ...(ice==='temperature_scenario'?{ice_readings:iceReadings}:{}), road_availability:roadAvailability,
        }}));
      } else if(prepared) {
        setRun(await api<Job>('/runs',{method:'POST',body:{snapshot_id:prepared.snapshot_id,budget_seconds:12}}));
      }
    } catch(issue) {
      setError(issue instanceof ApiError ? issue.message : 'Не удалось выполнить расчёт.');
    } finally {
      command.current=false; setBusy(false);
    }
  }

  function download() {
    if(!prepared) return;
    const link=document.createElement('a');
    link.href=URL.createObjectURL(new Blob([JSON.stringify(prepared.snapshot,null,2)],{type:'application/json'}));
    link.download='yana-depth-'+cut+'-'+horizon+'d.json';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }

  const reference=result.data?.items.fixed?.expected;
  const improved=result.data?.items.milp?.expected;
  const report=object(plan.data?.report);
  const changes=Array.isArray(report.changes) ? report.changes.map(object) : [];
  return <article className="hydro-evidence-card" aria-label="Корректировка по прогнозу">
    <h3>Корректировка по прогнозу</h3>
    <p>{staticScenario
      ? 'Из прогноза берём минимум глубины на обоих концах плеча и применяем его ко всем слотам (сравнительный статический режим).'
      : 'Для каждого календарного слота используем прогноз глубины на соответствующий день; за горизонтом 3 суток слот закрывается как «нет данных».'}</p>
    <p>Суда и их осадки модельные. Температурный сценарий не является валидированным прогнозом льда или допуском к движению. Исходный план сохраняется.</p>
    <div className="hydro-filters">
      <label className="field">Транспортный сценарий<select value={network} disabled={busy}
        onChange={e=>{setNetwork(e.target.value);reset();}}>
        <option value="selected">Выбранный сценарий Яны</option>
        <option value="multimodal">Модельный сценарий с автоперевозкой (отдельный план 10 т)</option>
      </select></label>
      <label className="field">Лёд в сценарии<select value={ice} disabled={busy} onChange={e=>{setIce(e.target.value);reset();}}>
        <option value="unknown">Неизвестно · закрыть реку</option>
        <option value="open_water">Открытая вода · допущение</option>
        <option value="freeze_up">Ледостав · допущение</option>
        <option value="temperature_scenario">По температуре и наблюдению льда · сценарий</option>
      </select></label>
      {network==='multimodal' && <label className="field">Автомобильное плечо (модельное допущение)<select value={roadAvailability} disabled={busy}
        onChange={e=>{setRoadAvailability(e.target.value);reset();}}>
        <option value="road">Обычная дорога доступна</option>
        <option value="winter">Зимник доступен</option>
        <option value="closed">Все дороги закрыты</option>
      </select></label>}
      <label className="field">Запас под килем, см<input type="number" min="1" max="1000" step="1"
        value={clearance} disabled={busy} onChange={e=>{setClearance(e.target.value);reset();}} /></label>
      <label className="field"><input type="checkbox" checked={staticScenario} disabled={busy}
        onChange={e=>{setStaticScenario(e.target.checked);reset();}} />
        Сравнительный статический режим (старое поведение)</label>
    </div>
    <p className="hydro-note">{staticScenario
      ? 'Сравнительный режим: минимум глубины прогноза применяется ко всем слотам.'
      : 'Календарный режим: для каждого дня берётся прогноз соответствующего горизонта; за горизонтом 3 суток слот закрывается как «нет данных».'}</p>
    {ice==='temperature_scenario' && <p className="hydro-note">Для каждого конца плеча нужны 14 ежедневных значений air_temperature_c и ice_state на дату среза. В будущем повторяем последнюю температуру; пороги 15/24 °C·сут — допущения. Нет данных — река закрыта в сценарии. Зимник не открывается автоматически.</p>}
    <div className="hydro-panel-actions">
      <button className="button" type="button" disabled={busy||vesselClass!=='demo-main'||!readings.length||!cut||!/^\d+$/.test(clearance)||
        Number(clearance)<1||Number(clearance)>1000} onClick={()=>void execute('prepare')}>Рассчитать ограничения</button>
      {prepared && <>
        <button className="button" type="button" onClick={download}>Скачать снимок для MILP</button>
        <button className="button primary" type="button" disabled={busy||!!run && !terminal(status)}
          onClick={()=>void execute('run')}>Запустить MILP по прогнозу</button>
      </>}
    </div>
    {vesselClass!=='demo-main' && <p className="hydro-note">
      Для ориентиров ТЗ нет профиля осадки по грузу, поэтому расчёт допустимой загрузки и MILP-пересчёт недоступны; выше показана только проверка порога по фактическим бюллетеням.
    </p>}
    {error && <p className="notice tone-bad" role="alert">{error}</p>}
    {prepared && Object.keys(prepared.ice_trajectories??{}).length>0 && <div className="hydro-table"><table aria-label="Температурный сценарий льда">
      <thead><tr><th>Пост</th><th>Дата</th><th>Состояние (сценарий)</th><th>Температура, °C</th></tr></thead>
      <tbody>{Object.entries(prepared.ice_trajectories??{}).flatMap(([station,row])=>row.points.length ? row.points.map(point=><tr key={station+point.target_date}>
        <th scope="row">{iceStations[station]??station}</th><td>{point.target_date}</td><td>{iceStates[point.scenario_state]??point.scenario_state}</td><td>{formatNumber(point.air_temperature_assumption_c,'°C')}</td>
      </tr>) : [<tr key={station}><th scope="row">{iceStations[station]??station}</th><td>—</td><td>Недостаточно данных</td><td>—</td></tr>])}</tbody>
    </table></div>}
    {prepared && <div className="hydro-table"><table aria-label="Ограничения по выбранному прогнозу">
      <thead><tr><th>Плечо</th><th>Допустимый объём</th><th>Предельная осадка</th><th>Основание</th></tr></thead>
      <tbody>{prepared.restrictions.map(row=><tr key={row.leg}><th scope="row">{row.leg}</th>
        <td>{formatNumber(row.capacity_t,'т')}</td><td>{formatNumber(row.draft_limit_cm,'см')}</td>
        <td>{reasons[row.reason]??row.reason}</td></tr>)}</tbody>
    </table></div>}
    {prepared && <p className="hydro-note">Режим ограничений: {prepared.constraint_mode === 'dated_slots'
      ? 'календарные слоты' : 'статический минимум (сравнительный)'}</p>}
    {run && !terminal(status) && <p className="hydro-note" role="status">MILP рассчитывает и проверяет план…</p>}
    {job.isError && <p className="notice tone-bad" role="alert">Статус расчёта недоступен. Запись сохранена в истории.</p>}
    {run && terminal(status) && status!=='verified' && <p className="notice tone-bad" role="alert">
      {status==='infeasible'?'Допустимый план не найден.':status==='timed_out'?'Истекло время на расчёт.':'Проверенный план недоступен.'}
    </p>}
    {status==='verified' && <p className="hydro-note" role="status">План проверен независимым симулятором.</p>}
    {result.isError && <p className="notice tone-bad" role="alert">Не удалось загрузить показатели плана.</p>}
    {improved && <div className="hydro-table"><table aria-label="Сравнение с первоначальным планом">
      <thead><tr><th>Показатель</th><th>Исходный по расписанию</th><th>Исходный с ограничениями</th><th>MILP</th></tr></thead>
      <tbody>{metrics.map(([key,label,unit])=><tr key={key}><th scope="row">{label}</th>
        <td>{formatNumber(prepared?.original_plan?.[key],unit)}</td>
        <td>{formatNumber(reference?.[key]?.value,unit)}</td>
        <td>{formatNumber(improved[key]?.value,unit)}</td></tr>)}</tbody>
    </table></div>}
    {changes.length>0 && <div className="hydro-table"><table aria-label="Корректировки маршрутов">
      <thead><tr><th>Маршрут</th><th>Плечи</th><th>Было</th><th>Стало</th></tr></thead>
      <tbody>{changes.map(row=><tr key={String(row.scenario)+'/'+String(row.route)}>
        <th scope="row">{String(row.route)}</th><td>{Array.isArray(row.future_legs)?row.future_legs.join(' → '):'—'}</td>
        <td>{formatNumber(row.before_t,'т')}</td><td>{formatNumber(row.after_t,'т')}</td>
      </tr>)}</tbody>
    </table></div>}
    {status==='verified' && changes.length>0 && <section aria-label="Почему рекомендации">
      {changes.map(change=>{
        const explanation=object(change.stage91_explanation);
        const trigger=object(explanation.trigger);
        const calculation=object(explanation.calculation);
        const action=object(explanation.action);
        const rejected=object(explanation.rejected_alternative);
        const counterfactual=object(rejected.counterfactual);
        return <article className="hydro-evidence-card" key={String(change.scenario)+'/'+String(change.route)}>
          <h4>Почему: {String(change.route)}</h4>
          {explanation.status!=='available' ? <p className="hydro-note">
            Причина не установлена: {String(explanation.reason??'недостаточно данных для объяснения')}.
          </p> : <>
            <p className="hydro-note">
              Триггер: {String(trigger.date??'нет данных')}, глубина {formatNumber(trigger.depth_cm,'см')}
              {' '}({String(trigger.depth_source)}), порог {formatNumber(trigger.threshold_depth_cm,'см')}
              {' '}({String(trigger.threshold_source)}).
            </p>
            <p className="hydro-note">
              Расчёт: допустимая загрузка {formatNumber(calculation.allowed_load_t,'т')}
              {' '}({String(calculation.source)}).
            </p>
            <p className="hydro-note">
              Действие: {String(action.route)} — {formatNumber(action.before_t,'т')} → {formatNumber(action.after_t,'т')}
              {' '}({String(action.source)}). Отклонённая альтернатива: {String(rejected.route??'нет данных')};
              {' '}причина — {reasons[String(rejected.reason)]??String(rejected.reason??'нет данных')}.
            </p>
            <p className="hydro-note">
              Контрфакт: MILP повторно рассчитан со снятием только ограничения глубины.
              {' '}Статус — {String(counterfactual.status??'нет данных')}; дефицит
              {' '}{formatNumber(counterfactual.shortage_t,'т')} ({String(counterfactual.type??'модель')});
              {' '}в исходном плане — {formatNumber(rejected.baseline_shortage_t,'т')} (модель).
            </p>
          </>}
        </article>
      })}
    </section>}
  </article>;
}
