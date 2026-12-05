import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowRight, Check, ClipboardCheck, Coins, GitCompare, Hourglass, Layers3, Play, ShieldCheck, Ship, TriangleAlert, Truck } from 'lucide-react';
import { ApiError, canWrite, formatDate, formatNumber, isRecordId, metricDelta, number, object, string, terminal, url } from './api';
import type {ApiOptions, Schema} from './api';
import { useApi, useApiQuery, useWorkspace } from './workspace';
import { BudgetResult, CriticalSupplies, PriorityBudget, RunEconomics } from './final-validation';
import { Empty, ErrorState, InfoNote, Load, Modal, Panel, Status } from './ui';
import { SnapshotImport } from './snapshot-import';
import { Stage9Replay } from './stage9';

export const strategyNames:Record<string,string> = {
  fixed:'Исходный план', reactive:'После события', stock:'По остаткам', strong:'Сильная эвристика', milp:'Оптимизация MILP',
};
const statusNames:Record<string,string> = {
  queued:'В очереди', running:'Выполняется', verified:'Проверен', infeasible:'Нет допустимого решения',
  failed:'Расчёт завершился ошибкой', timed_out:'Время истекло', cancelled:'Отменён', draft:'Черновик',
  requires_approval:'Ожидает согласования', prototype_approved:'Согласован внутри прототипа',
  rejected:'Отклонён', stale:'Снимок устарел',
};
const branchNames:Record<string,string> = {open:'Без ограничения',closed:'Закрытие',limited:'Ограничение',clear:'Обычные условия'};
export const runLabel=(value:unknown)=>statusNames[string(value)]??'Неизвестный статус';

export function useRunView() {
  const {runId,corridor}=useWorkspace();
  const root=runId ? '/runs/'+url(runId) : null;
  const run=useApiQuery<Schema['RunStatus']>(root,{refetchInterval:query=>
    query.state.error || terminal(query.state.data?.status) ? false : 1000});
  const match=run.data?.snapshot_id===corridor.snapshot_id && run.data?.forecast_id===corridor.forecast_id;
  const complete=run.data?.status==='verified'||run.data?.status==='infeasible';
  const base=complete ? root : null;
  const kpis=useApiQuery<Schema['RunKPIs']>(base?base+'/kpis':null);
  const items=kpis.data?.items;
  const valid=items && typeof items==='object';
  return {root,run,match,base,kpis,items:valid?items:undefined};
}

function reportMetrics(report:Schema['KPIReport']|null|undefined, branch:string) {
  if(report?.schema!=='zavoz.business-kpis.v1')return {};
  return branch ? object(object(report.scenarios?.[branch]).metrics) : object(report.expected);
}

export const statValue=(report:Schema['KPIReport']|null|undefined,name:string,branch='')=>
  number(object(reportMetrics(report,branch)[name]).value);

const metrics=[
  {id:'transport_cost_rub',title:'Расходы на перевозку',unit:'₽',Icon:Coins},
  {id:'on_time_t',title:'Доставка в срок',unit:'т',Icon:Truck},
  {id:'shortage_t',title:'Недоотпуск',unit:'т',Icon:Layers3},
  {id:'fleet_load_factor',title:'Загрузка активной мощности',unit:'%',Icon:Ship},
] as const;

export function Comparison({baseline,variant,branch='',compact=false}:{baseline?:Schema['KPIReport']|null;variant?:Schema['KPIReport']|null;branch?:string;compact?:boolean}) {
  if(!variant) return <Empty title="Сравнение появится после расчёта">Запустите проверку вариантов для текущего снимка.</Empty>;
  return <div className="table-wrap">
    <table className="comparison">
      <thead><tr><th>Показатель</th><th>Исходный план</th><th>Выбранный вариант</th>{!compact&&<th>Изменение</th>}</tr></thead>
      <tbody>{metrics.map(({id,title,unit,Icon})=>{
        const a=statValue(baseline,id,branch), b=statValue(variant,id,branch);
        const delta=metricDelta(a,b);
        const factor=unit==='%'?100:1;
        const show=(val:number|null)=> val===null?'—':formatNumber(val*factor,unit);
        const cls=delta && (id==='transport_cost_rub'||id==='shortage_t') ? delta.absolute>0?'text-warn':delta.absolute<0?'text-good':'' : '';
        return <tr key={id}><th><Icon size={16}/> {title}</th>
          <td>{show(a)}</td><td data-metric={id}><b>{show(b)}</b></td>
          {!compact&&<td className={cls}>{delta ?
            <>{delta.absolute>0?'+':''}{unit==='%'?formatNumber(delta.absolute*100,'п. п.'):show(delta.absolute)}<small>{delta.relative===null?'Не применимо · база 0':formatNumber(delta.relative*100,'%')}</small></>: '—'}</td>}
        </tr>;
      })}</tbody>
    </table>
  </div>;
}

function RecordReader({label,onRead}:{label:string;onRead:(id:string)=>void}) {
  const [id,setId]=useState('');
  return <form className="inline-form" onSubmit={event=>{event.preventDefault();if(isRecordId(id.trim()))onRead(id.trim());}}>
      <label className="field">{label}<input value={id} onChange={event=>setId(event.target.value)} maxLength={32} placeholder="32 символа ID"/></label>
      <button className="button" type="submit" disabled={!isRecordId(id.trim())}>Открыть</button>
    </form>;
}

export function Planning({switchForApproval}:{switchForApproval:(draft:string)=>void}) {
  const ws=useWorkspace();
  const api=useApi();
  const queryClient=useQueryClient();
  const {corridor,context,profile,runId,setRunId,draftId,setDraftId}=ws;
  const snapshot=useApiQuery<Schema['SnapshotDetail']>('/snapshots/'+url(corridor.snapshot_id));
  const priority=snapshot.data?.id===corridor.snapshot_id?object(snapshot.data.context).priority:null;
  const view=useRunView();
  const {run,base,items,match}=view;
  const result=useApiQuery<Schema['RunResult']>(base?base+'/result':null);
  const alternatives=useApiQuery<Schema['Alternatives']>(base?base+'/alternatives':null);
  const original=useApiQuery<Schema['OriginalPlan']>(base?base+'/original':null);
  const diagnosis=useApiQuery<Schema['Diagnosis']>(base?base+'/diagnosis':null);
  const impact=useApiQuery<Schema['RunForecastImpact']>(base?base+'/forecast-impact':null,{
    enabled:run.data?.status==='verified',
  });
  const [variant,setVariant]=useState('milp');
  const [branch,setBranch]=useState('');
  const [budget,setBudget]=useState('10');
  const [confirmation,setConfirmation]=useState<'approve'|'reject'|null>(null);
  const [reason,setReason]=useState('');
  const [failure,setFailure]=useState<unknown>(null);
  const [pending,setPending]=useState(false);
  const [wait,setWait]=useState(0);
  const lock=useRef(false);
  const readDraft=useApiQuery<Schema['DraftStatus']>(draftId?'/drafts/'+url(draftId):null);
  const draft=readDraft.data;
  const reviewedKpis=useApiQuery<Schema['RunKPIs']>(draft ? '/runs/'+url(draft.run_id)+'/kpis' : null,
    {enabled:!!confirmation});
  const approvalReport=reviewedKpis.data?.items?.[draft?.alternative_id??''];
  const selected=alternatives.data?.items?.find(item=>item.run_id===runId&&item.id===variant);
  const verification=useApiQuery<Schema['Verification']>(selected&&base ? base+'/alternatives/'+url(variant)+'/verification' : null);
  const variantReport=items?.[variant];
  const branchId=branch && variantReport?.scenarios?.[branch] ? branch : '';
  const writable=canWrite(profile.role);
  const draftIsCurrent=!!draft?.is_current && ws.cases.some(item=>item.id===draft.snapshot_id);
  const verified=selected?.status==='verified' && selected.plan!==null && verification.data?.status==='verified'
    && verification.data.independent?.physically_feasible===true;
  const ages=run.data && terminal(run.data.status);
  const live=run.data && match && !ages;
  const duration=Number(budget);
  const validBudget=budget!=='' && Number.isFinite(duration)&&duration>=.05&&duration<=45;
  useEffect(()=>{
    if(!wait) return;
    const id=setTimeout(()=>setWait(seconds=>seconds-1),1000);
    return ()=>clearTimeout(id);
  },[wait]);

  async function send<T>(path:string,body:ApiOptions['body'],done:(value:T)=>void) {
    if(lock.current || wait) return;
    lock.current=true;
    setFailure(null);
    setPending(true);
    try {
      const row=await api<T>(path,{method:'POST',body});
      done(row);
    } catch (issue) {
      setFailure(issue);
      if(issue instanceof ApiError) {
        if(issue.status===429) setWait(issue.wait||1);
        if(issue.status===409 || issue.status===0) {
          if(draftId) void readDraft.refetch();
          if(runId) void run.refetch();
        }
        if(issue.status===409) {
          void queryClient.invalidateQueries({predicate:query=>{
            const path=query.queryKey.at(-1);
            return typeof path==='string' && (path==='/corridors'||path.startsWith('/corridor/'));
          }});
        }
      }
    } finally {lock.current=false;setPending(false);}
  }
  function launch() {
    if(!writable||!validBudget||live||(runId&&run.isPending))return;
    void send<Schema['RunStatus']>('/runs',{snapshot_id:corridor.snapshot_id,budget_seconds:duration},row=>{
      if(setRunId(row.id,corridor.snapshot_id)) {
        setDraftId(null,corridor.snapshot_id);
        setVariant('milp');setBranch('');
      }
    });
  }
  function createDraft() {
    if(!runId||run.data?.status!=='verified'||!verified||!match||!writable)return;
    void send<Schema['DraftStatus']>('/drafts',{run_id:runId,alternative_id:variant},row=>setDraftId(row.id,corridor.snapshot_id));
  }
  function editDraft(action:'submit'|'approve'|'reject') {
    if(!draft||!draftIsCurrent||readDraft.isFetching)return;
    const path='/drafts/'+url(draft.id)+(action==='submit'?'/submit':'/decisions');
    void send<Schema['DraftStatus']>(path,action==='submit'?undefined:{decision:action,reason},()=>{
      void readDraft.refetch();
      setConfirmation(null);
      setReason('');
    });
  }
  const changes = verification.data?.independent.changes;
  const changeRows=Array.isArray(changes) ? changes.map(object) : [];
  const recipients = object(object(variantReport?.scenarios?.[branchId || Object.keys(variantReport?.scenarios??{})[0]]).receivers);
  const recipientBranch=branchId || (Object.keys(variantReport?.scenarios??{}).length===1?Object.keys(variantReport!.scenarios)[0]:'');
  const solvingStatus=string(object(result.data?.report.solution).status);
  const window=object(diagnosis.data?.decision_window);
  const hasKpis=!!variantReport && Object.keys(reportMetrics(variantReport,branchId)).length>0;
  const shortage=statValue(variantReport,'shortage_t',branchId);

  return <>
    <div className="page-heading"><h1>Сценарии и согласование</h1><SnapshotImport/></div>
    <Stage9Replay/>
    <PriorityBudget/>
    <CriticalSupplies data={priority}/>
    <div className="planning-grid">
      <Panel title="Параметры расчёта" icon={<Sliders/>}>
        <details className="disclosure"><summary>Исходные данные</summary><dl className="details-grid">
          <div><dt>Срез данных</dt><dd>{formatDate(corridor.as_of)}</dd></div>
          <div><dt>Конфигурация</dt><dd>{context.configuration_version}</dd></div>
          <div className="detail-long"><dt>Снимок</dt><dd><code>{corridor.snapshot_id}</code></dd></div>
          <div className="detail-long"><dt>Версия прогноза</dt><dd><code>{corridor.forecast_id}</code></dd></div>
        </dl></details>
        <div className="panel-controls">
          <label className="field small-field">Лимит времени, с<input type="number" step=".05" min=".05" max="45" value={budget} onChange={event=>setBudget(event.target.value)}/></label>
          {writable ? <button className="button primary" disabled={!validBudget||pending||!!wait||!!live||!!(runId&&run.isPending)} onClick={launch}><Play size={16}/>Запустить расчёт</button> : <span className="muted">Запуск доступен диспетчеру или администратору.</span>}
        </div>
      </Panel>
      <Panel title="Состояние задания" icon={<Hourglass size={18}/>}>
        {!runId ? <Empty title="Задание не выбрано"/> :
          run.isPending ? <Load/> : run.isError ? <ErrorState error={run.error} retry={()=>void run.refetch()}/> :
          run.data && <div className="state-box" data-run-status={run.data.status}>
            <Status tone={run.data.status==='verified'?'good':ages?'warn':'info'}>{runLabel(run.data.status)}</Status>
            <div className="field">ID задания<code data-testid="run-id">{run.data.id}</code></div>
            {!match && <InfoNote>Расчёт выполнен для другого снимка.</InfoNote>}
            {run.data.status==='timed_out' && <p className="muted">Лимит времени истёк. Запустите расчёт с большим лимитом.</p>}
            {live && writable && <button className="button" disabled={pending} onClick={()=>void send<Schema['RunStatus']>('/runs/'+url(runId)+'/cancel',undefined,()=>void run.refetch())}>Отменить расчёт</button>}
          </div>}
        <details className="disclosure"><summary>Открыть по ID</summary>
          <RecordReader label="Известный ID расчёта" onRead={id=>{setRunId(id);setVariant('milp');setBranch('');}}/>
        </details>
      </Panel>
    </div>
    {failure!=null && <ErrorState error={failure}/>}
    {wait>0 && <p role="status" className="notice tone-warn">Повторная отправка через {wait} с.</p>}
    {base&&<Panel title="Сравнение вариантов" icon={<GitCompare size={19}/>} className="planning-result">
      {alternatives.isPending||view.kpis.isPending||result.isPending ? <Load label="Получаем проверенные планы"/> :
        (alternatives.error||view.kpis.error||result.error) ? <ErrorState error={alternatives.error||view.kpis.error||result.error}
          retry={()=>{void alternatives.refetch();void result.refetch();void view.kpis.refetch();}}/> : <>
        <div className="panel-controls alternatives-controls">
          <label className="field">Вариант<select value={variant} onChange={event=>{setVariant(event.target.value);setBranch('');}}>
            {!selected && <option value={variant}>Выберите доступный вариант</option>}
            {(alternatives.data?.items??[]).map(item=><option key={item.id} value={item.id}>{strategyNames[item.id]??item.id} · {runLabel(item.status)}</option>)}
          </select></label>
          <label className="field">Сценарий<select value={branchId} onChange={event=>setBranch(event.target.value)}>
            <option value="">Ожидаемые значения</option>
            {Object.keys(variantReport?.scenarios??{}).map(key=><option key={key} value={key}>{branchNames[key]??key}</option>)}
          </select></label>
          <div className="badges">
            {verified&&<Status tone="good"><ShieldCheck size={14}/>Независимо проверен</Status>}
            {variant==='milp' && solvingStatus && <Status tone="info">{solverLabel(solvingStatus)}</Status>}
          </div>
        </div>
        {selected?.status==='rejected' && <InfoNote>Проверка отклонила этот вариант.
          {string(verification.data?.independent.reason) && <small className="failure-reason">Детали проверки · {string(verification.data?.independent.reason)}</small>}</InfoNote>}
        {verification.isError&&<ErrorState error={verification.error} retry={()=>void verification.refetch()}/>}
        {verified&&hasKpis ?
          <>
            {shortage!==null && shortage>0 && <div className="notice tone-warn"><TriangleAlert size={17}/>Модельная потребность не обеспечена на {formatNumber(shortage,'т')}.</div>}
            <Comparison baseline={items?.fixed} variant={variantReport} branch={branchId}/>
          </> : <Empty title={selected?.status==='rejected'?'Модельный план недоступен':'Нет проверенных показателей'}/>}
        {string(window.latest_calendar) && <p className="muted">Крайний срок модельной реакции · {formatDate(window.latest_calendar)}</p>}
        {impact.data && object(impact.data.consequences).calibrated===false&&<InfoNote>Риск и сроки условны при заданных весах.</InfoNote>}
        {changeRows.length>0&&<div className="plan-change-list">
          <h3>Изменения перевозок</h3>
          {changeRows.filter(row=>!branchId||row.scenario===branchId).map((row,idx)=><div className="plan-change" key={idx}>
            <div><b>{string(row.site)||'Получатель'}</b><small>{string(row.route)} · {branchNames[string(row.scenario)]??string(row.scenario)}</small></div>
            <span>{formatNumber(row.before_t,'т')} <ArrowRight size={14}/> {formatNumber(row.after_t,'т')}</span>
            <small>{row.approval==='requires_consent'?'Нужно дополнительное согласие':'Внутренний слот'}</small>
          </div>)}
        </div>}
        {recipientBranch && Object.keys(recipients).length>0 && <div className="table-wrap">
          <table><thead><tr><th>Получатель</th><th>В срок</th><th>Недоотпуск по дням</th></tr></thead><tbody>
            {Object.entries(recipients).map(([id,row])=><tr key={id}><th>{id}</th><td>{formatNumber(object(row).on_time_t,'т')}</td>
              <td>{Array.isArray(object(row).shortage_by_day_t)?(object(row).shortage_by_day_t as unknown[]).map(value=>formatNumber(value)).join(' · '):'Нет данных'}</td></tr>)}
          </tbody></table>
        </div>}
        {original.isError ? <ErrorState error={original.error} retry={()=>void original.refetch()}/> :
          original.data?.snapshot_id===run.data?.snapshot_id &&
            <details className="plan-original"><summary>Назначения исходного плана</summary>
              <div className="table-wrap"><table><thead><tr><th>Сценарий</th><th>Маршрут</th><th>Объём</th></tr></thead><tbody>
                {Object.entries(original.data?.original??{}).flatMap(([key,routes])=>Object.entries(routes).map(([id,value])=>
                  <tr key={key+id}><th>{branchNames[key]??key}</th><td>{id}</td><td>{formatNumber(value,'т')}</td></tr>))}
              </tbody></table></div>
            </details>}
        {runId&&run.data?.status==='verified'&&verified&&<RunEconomics runId={runId} alternative={variant}
          verifiedIds={(alternatives.data?.items??[]).filter(item=>item.status==='verified'&&item.plan!==null&&
            item.independent.physically_feasible===true).map(item=>item.id)}/>}
        {writable&&run.data?.status==='verified'&&verified&&match&&<button className="button primary" onClick={createDraft} disabled={pending||!!wait}><ClipboardCheck size={17}/>Подготовить проект</button>}
      </>}
    </Panel>}
    <BudgetResult runId={match&&base&&priority?runId:null} selected={variant} branch={branchId}/>
    <Panel title="Проект корректировки" icon={<ClipboardCheck size={19}/>} className="approval-panel">
      <InfoNote>Внутренний проект прототипа. Разрешение на рейс оформляется отдельно.</InfoNote>
      {draftId&&readDraft.isPending&&<Load/>}
      {readDraft.isError&&<ErrorState error={readDraft.error} retry={()=>void readDraft.refetch()}/>}
      {draft&&<div className="state-box" data-draft-status={draft.status}>
        <Status tone={draft.status==='prototype_approved'?'good':draft.status==='stale'||draft.status==='rejected'?'warn':'info'}>{runLabel(draft.status)}</Status>
        <dl className="details-grid"><div><dt>ID проекта</dt><dd><code data-testid="draft-id">{draft.id}</code></dd></div>
          <div><dt>Вариант</dt><dd>{strategyNames[draft.alternative_id]??draft.alternative_id}</dd></div>
          <div className="detail-long"><dt>Снимок проекта</dt><dd><code>{draft.snapshot_id}</code></dd></div>
          {draft.decided_by&&<div><dt>Решение принято</dt><dd>{draft.decided_by}</dd></div>}
          {draft.reason&&<div><dt>Основание</dt><dd>{draft.reason}</dd></div>}
        </dl>
        {!draftIsCurrent&&<div className="notice tone-warn">Проект закреплён за устаревшим снимком. Откройте текущий кейс для нового расчёта.</div>}
        <div className="panel-controls">
          {writable&&draft.status==='draft'&&draftIsCurrent&&<button className="button primary" disabled={pending||readDraft.isFetching} onClick={()=>editDraft('submit')}>Передать на согласование</button>}
          {draft.status==='requires_approval'&&draftIsCurrent&&(profile.role==='approver'?
            <><button className="button primary" onClick={()=>setConfirmation('approve')} disabled={pending}><Check size={17}/>Согласовать</button>
              <button className="button" onClick={()=>setConfirmation('reject')} disabled={pending}>Отклонить</button></>:
            writable&&<button className="button" onClick={()=>switchForApproval(draft.id)}><ArrowRight size={16}/>Войти как согласующий</button>)}
          {!runId&&<button className="button" onClick={()=>setRunId(draft.run_id)}>Открыть связанный расчёт</button>}
        </div>
      </div>}
      <RecordReader label="Известный ID проекта" onRead={id=>setDraftId(id)}/>
    </Panel>
    {confirmation&&draft&&<Modal title={confirmation==='approve'?'Согласовать проект':'Отклонить проект'} onClose={()=>setConfirmation(null)}>
      <p>Вариант «{strategyNames[draft.alternative_id]??draft.alternative_id}». Решение появится в журнале.</p>
      <dl className="details-grid modal-snapshot">
        <div className="detail-long"><dt>ID проекта</dt><dd><code>{draft.id}</code></dd></div>
        <div className="detail-long"><dt>Снимок</dt><dd><code>{draft.snapshot_id}</code></dd></div>
        <div className="detail-long"><dt>Версия прогноза</dt><dd><code>{draft.forecast_id}</code></dd></div>
      </dl>
      {approvalReport && <p className="modal-impact">В срок {formatNumber(statValue(approvalReport,'on_time_t'),'т')}
        {' · '}Недоотпуск {formatNumber(statValue(approvalReport,'shortage_t'),'т')}
        {' · '}Расходы {formatNumber(statValue(approvalReport,'transport_cost_rub'),'₽')}</p>}
      <label className="field">Основание решения<textarea rows={3} maxLength={1000} value={reason} onChange={event=>setReason(event.target.value)}/></label>
      <InfoNote>Навигационное разрешение оформляется отдельно.</InfoNote>
      {failure!=null&&<ErrorState error={failure}/>}
      <div className="dialog-actions"><button className="button" onClick={()=>setConfirmation(null)}>Назад</button>
        <button className="button primary" onClick={()=>editDraft(confirmation)} disabled={pending||readDraft.isFetching||!draftIsCurrent||draft.status!=='requires_approval'}>Подтвердить решение</button></div>
    </Modal>}
  </>;
}

function Sliders(){return <Layers3 size={19}/>;}
function solverLabel(value:string) {
  return ({optimal:'Решатель подтвердил оптимум',feasible:'Допустимый план',limit:'Предел времени',
    infeasible:'Ограничения несовместимы',fallback:'Проверенный резервный план',
    feasible_limit:'Допустимый план при лимите'} as Record<string,string>)[value] ?? 'Статус решателя '+value;
}
