import { useState, type FormEvent, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';
import { ArrowDownRight, ArrowUpRight, ChevronLeft, ChevronRight, Clock3, ExternalLink, Info, Search, Ship, TriangleAlert } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import type { components } from './schema';
import { isRecordId, object as record, terminal } from './api';
import { ErrorState, Load, Panel } from './ui';
import { formatDate, formatNumber, url, useApi, useApiQuery, useWorkspace } from './workspace';
import { EconomicsV2 } from './final-validation';
import { demoSlotDraft } from './depth-scenario';
import { Stage9Economics } from './stage9';
import './secondary.css';

type Schema = components['schemas'];
type Json = Record<string, unknown>;
type RequestState = { isPending: boolean; isError: boolean; error: unknown; refetch: () => unknown };
type CheckedMetrics = Schema['RunKPIs'] & { baselineRejected: boolean; verifiedAlternatives: Schema['Alternative'][] };
const none = 'Нет данных';
const labels: Record<string, string> = {
  river: 'Речное судно', road: 'Автотранспорт', rail: 'Железнодорожный транспорт', sea: 'Морское судно',
  fixed: 'Исходный план', reactive: 'Реактивное правило', strong: 'Сильная эвристика', milp: 'MILP',
  persistence: 'Сохранение уровня', selected: 'Базовая модель', external: 'Внешний прогноз',
  'trend-candidate': 'Кандидат локального тренда', trend: 'Локальный тренд', ridge: 'Ridge',
  'interval-stress': 'Интервальный стресс', limited: 'Ограниченная навигация', closed: 'Закрытие участка', normal: 'Обычные условия',
  SYNTHETIC: 'Синтетика', OBSERVED_PUBLIC: 'Публичное наблюдение', OBSERVED_PRIVATE: 'Частное наблюдение',
  MIXED_HISTORICAL_SYNTHETIC: 'История и синтетика', OBSERVED: 'Наблюдение', FORECAST: 'Прогноз', ESTIMATE: 'Оценка',
  own_model: 'Собственная модель', published_external: 'Внешний прогноз', baseline: 'Базовая модель',
  research: 'Исследовательская модель', historical_replay: 'Архив', configured: 'Настроен', unavailable: 'Недоступно',
  stale: 'Устарел', stale_latest_observation: 'Наблюдения устарели', archive_replay: 'Архивный срез',
  unknown: 'Неизвестно', available: 'Доступно', unverified: 'Не проверен', insufficient_data: 'Недостаточно данных',
  local_drift: 'Локальный тренд', ridge_ar: 'Ridge',
  draft: 'Черновик', requires_approval: 'На согласовании', prototype_approved: 'Согласован внутри прототипа',
  rejected: 'Отклонён', queued: 'В очереди', running: 'Выполняется', verified: 'Проверен', infeasible: 'Нет допустимого плана',
  timed_out: 'Истекло время расчёта', cancelled: 'Отменён', failed: 'Ошибка',
  availability_unconfirmed: 'Доступность не подтверждена', closed_in_all_scenarios: 'Закрыт во всех ветвях',
  scenario_dependent: 'Зависит от сценария', predicted_restriction: 'Прогноз ограничения', confirmed_restriction: 'Ограничение подтверждено',
  no_gauge_alert: 'Нет сигнала по уровню', no_early_information: 'Нет раннего сигнала',
  severny: 'Северный', 'ust-kuiga': 'Усть-Куйга', nizhneyansk: 'Нижнеянск',
};

function records(value: unknown): Json[] { return Array.isArray(value) ? value.map(record) : []; }
function entries(value: unknown): [string, Json][] { return Object.entries(record(value)).map(([key, item]) => [key, record(item)]); }
function list(value: unknown): unknown[] { return Array.isArray(value) ? value : []; }
function number(value: unknown): number | undefined { return typeof value === 'number' && Number.isFinite(value) ? value : undefined; }
function str(value: unknown): string | undefined { return typeof value === 'string' && value.trim() ? value : undefined; }
function named(value: unknown): string { const text = str(value); return text ? labels[text] ?? text : n(value); }
function n(value: unknown, unit?: string): string { const numeric = number(value); return numeric === undefined ? none : formatNumber(numeric, unit); }
function fraction(value: unknown): string { const numeric = number(value); return numeric === undefined ? none : n(numeric * 100, '%'); }
function date(value: unknown): string { const iso = str(value); return iso ? formatDate(iso) : none; }
function span(values: unknown[], unit?: string): string {
  const unique = [...new Set(values.map(number).filter((value): value is number => value !== undefined))].sort((a, b) => a - b);
  return unique.length > 1 ? `${n(unique[0])}–${n(unique.at(-1), unit)}` : n(unique[0], unit);
}
function message(error: unknown): string { return error instanceof Error ? error.message : 'Запрос не выполнен.'; }
function link(value: unknown): string | undefined {
  const address = str(value);
  if (!address) return undefined;
  try { const parsed = new URL(address); return ['https:', 'http:'].includes(parsed.protocol) ? parsed.href : undefined; }
  catch { return undefined; }
}

function External({ value, children = 'Открыть источник' }: {value: unknown; children?: ReactNode}) {
  const href = link(value);
  return href ? <a className="sec-link" href={href} target="_blank" rel="noopener noreferrer">{children}<ExternalLink size={13} aria-hidden="true" /></a> : <>{none}</>;
}
function Card({ title, note, action, children }: {title: string; note?: string; action?: ReactNode; children: ReactNode}) {
  return <Panel className="sec-card">
    <header className="sec-card-heading"><div><h2>{title}</h2>{note && <p className="muted">{note}</p>}</div>{action}</header>
    {children}
  </Panel>;
}
function Hint({ children, warning = false }: {children: ReactNode; warning?: boolean}) {
  const Icon = warning ? TriangleAlert : Info;
  return <p className={`sec-hint${warning ? ' sec-hint-warning' : ''}`}><Icon size={16} aria-hidden="true"/><span>{children}</span></p>;
}
function QueryState({ query, children }: {query: RequestState; children: ReactNode}) {
  if (query.isPending) return <Load />;
  if (query.isError) return <ErrorState error={query.error} retry={() => {void query.refetch();}} />;
  return <>{children}</>;
}
function Select({ label, value, options, onChange }: {label: string; value: string; options: [string, string][]; onChange: (value: string) => void}) {
  return <label className="sec-select"><span>{label}</span><select className="field" value={value} onChange={(event) => onChange(event.target.value)}>{options.map(([key, caption]) => <option key={key} value={key}>{caption}</option>)}</select></label>;
}
function Tabs<Value extends string>({ value, options, onChange }: {value: Value; options: [Value, string][]; onChange: (value: Value) => void}) {
  return <div className="sec-tabs">{options.map(([key, label]) => <button key={key} type="button" className={`button small${key === value ? ' sec-selected' : ''}`} aria-pressed={key === value} onClick={() => onChange(key)}>{label}</button>)}</div>;
}
function Table({ label, headings, children, empty = 'В этом снимке записей нет.' }: {label: string; headings: string[]; children: ReactNode[]; empty?: string}) {
  if (!children.length) return <p className="sec-empty muted">{empty}</p>;
  return <div className="table-wrap sec-table-wrap" tabIndex={0} role="region" aria-label={label}>
    <table className="sec-table"><thead><tr>{headings.map((item) => <th key={item} scope="col">{item}</th>)}</tr></thead><tbody>{children}</tbody></table>
  </div>;
}
function Facts({ items }: {items: [string, ReactNode][]}) {
  return <dl className="sec-facts">{items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}
function Id({ value }: {value: string}) { return <code className="sec-id" title={value}>{value.length > 24 ? `${value.slice(0, 12)}…${value.slice(-5)}` : value}</code>; }
function DataTag({ value }: {value: unknown}) {
  return <span className={`tag sec-tag${value === 'SYNTHETIC' ? ' sec-synthetic' : ''}`}>{named(value)}</span>;
}
function useSnapshotFacts(kind: string) {
  const { corridor } = useWorkspace();
  return useApiQuery<Schema['FactList']>(corridor ? `/snapshots/${url(corridor.snapshot_id)}/facts/${kind}` : null);
}
function useRunMetrics() {
  const { runId, corridor } = useWorkspace();
  const run = useApiQuery<Schema['RunStatus']>(runId ? `/runs/${url(runId)}` : null, {
    refetchInterval: (query) => query.state.error || terminal(query.state.data?.status) ? false : 1200,
  });
  const matched = Boolean(run.data && corridor && run.data.snapshot_id === corridor.snapshot_id && run.data.forecast_id === corridor.forecast_id);
  const completed = runId && matched && run.data?.status === 'verified' ? `/runs/${url(runId)}` : null;
  const kpis = useApiQuery<Schema['RunKPIs']>(completed ? `${completed}/kpis` : null);
  const alternatives = useApiQuery<Schema['Alternatives']>(completed ? `${completed}/alternatives` : null);
  return { run, kpis, alternatives, matched, runId };
}
function BranchPicker({ kpis, children }: {kpis: Schema['RunKPIs']; children: (branch: Json, branchId: string, alternativeId: string) => ReactNode}) {
  const available = Object.entries(kpis.items).flatMap(([key, item]) => item?.schema === 'zavoz.business-kpis.v1' ? [[key, item] as const] : []);
  const [selected, setSelected] = useState('milp');
  const [selectedBranch, setSelectedBranch] = useState('');
  const [alternative, report] = available.find(([key]) => key === selected) ?? available[0] ?? [];
  const branch = report?.scenarios;
  const branchNames = Object.keys(branch ?? {});
  const active = branchNames.includes(selectedBranch) ? selectedBranch : branchNames[0] ?? '';
  if (!alternative || !branch || !active) return <Hint>Нет проверенных вариантов.</Hint>;
  return <><div className="sec-toolbar">
    <Select label="Вариант" value={alternative} options={available.map(([key]) => [key, named(key)])} onChange={setSelected} />
    <Select label="Ветвь сценария" value={active} options={branchNames.map((key) => [key, named(key)])} onChange={setSelectedBranch} />
  </div>{children(record(branch[active]), active, alternative)}</>;
}
function ScopedMetrics({ children }: {children: (data: CheckedMetrics) => ReactNode}) {
  const { run, kpis, alternatives, matched, runId } = useRunMetrics();
  if (!runId) return <Hint>Запустите расчёт в «Сценариях».</Hint>;
  const variants = alternatives.data?.run_id === runId ? alternatives.data.items : [];
  const available = new Set(variants.filter((item) => item.run_id === runId && item.status === 'verified' && item.plan !== null && item.independent.physically_feasible === true).map((item) => item.id));
  const metrics = kpis.data && {
    ...kpis.data,
    items: Object.fromEntries(Object.entries(kpis.data.items).filter(([id]) => available.has(id))),
    verifiedAlternatives: variants.filter((item) => available.has(item.id)),
    baselineRejected: variants.some((item) => item.run_id === runId && item.id === 'fixed' && item.status === 'rejected'),
  };
  return <QueryState query={run}>{!matched ? <Hint>Расчёт выполнен для других исходных данных.</Hint>
    : run.data?.status !== 'verified' ? <Hint>Проверенный результат ещё недоступен. Статус расчёта — {named(run.data?.status)}.</Hint>
    : <QueryState query={kpis}><QueryState query={alternatives}>{metrics && children(metrics)}</QueryState></QueryState>}</QueryState>;
}

function useSyntheticYanaDraft() {
  const { corridor, context, profile, cases } = useWorkspace();
  const version = cases.find(row => row.id === corridor.snapshot_id)?.version ?? '';
  return context.legacy_yana && profile.organization_id === 'lorp' && corridor.provenance === 'SYNTHETIC' &&
    (version.startsWith('yana-demo-1:') || version.startsWith('depth-stress-v1:'));
}
function slotDraft(vehicle: string, leg: Json, enabled: boolean, cargo?: number) {
  const capacity=number(leg.capacity), snapshotDraft=number(leg.draft_cm);
  if (!enabled || leg.mode !== 'river' || capacity === undefined || snapshotDraft === undefined) return undefined;
  return demoSlotDraft(vehicle, capacity, snapshotDraft, cargo ?? capacity);
}
function VesselDetail({ vehicle, close }: {vehicle: string; close: () => void}) {
  const { corridor } = useWorkspace();
  const syntheticDraft = useSyntheticYanaDraft();
  const details = useApiQuery<Schema['Vessel']>(corridor ? `/snapshots/${url(corridor.snapshot_id)}/fleet/${url(vehicle)}` : null);
  return <Card title={`Ресурс ${vehicle}`} action={<button className="button small" onClick={close}>Свернуть</button>}>
    <QueryState query={details}>{details.data && <>
      <Facts items={[
        ['Тип', named(details.data.mode)], ['Фактическая позиция', details.data.actual_position === null ? none : named(record(details.data.actual_position).node)],
        ['Фактическая загрузка', n(details.data.actual_load_t, 'т')], ['Фактический простой', n(details.data.actual_idle_hours, 'ч')],
      ]}/>
      <Table label="Плановые плечи ресурса" headings={['Плечо', 'Участок', 'Интервал, тик', 'Мощность', syntheticDraft ? 'Расч. осадка при мощности / лимит' : 'Осадка / лимит', 'Наличие в сценарии']}>
        {records(details.data.candidates).map((leg) => {
          const slot = str(leg.id) ?? '';
          const estimate = slotDraft(vehicle, leg, syntheticDraft);
          return <tr key={slot}><th scope="row">{slot}</th><td>{named(leg.origin)} → {named(leg.target)}</td><td>{n(leg.depart)}–{n(leg.arrive)}</td><td>{n(leg.capacity, 'т')}</td>
            <td>{n(estimate ?? leg.draft_cm, 'см')} / {n(leg.allowed_cm, 'см')}{estimate !== undefined && estimate !== leg.draft_cm && <small className="sec-row-caption">Осадка в снимке: {n(leg.draft_cm, 'см')}</small>}{syntheticDraft && estimate === undefined && <small className="sec-row-caption">Параметр снимка; кривая не подтверждена</small>}</td><td>{slot in (corridor?.excluded_slots ?? {}) ? named(corridor?.excluded_slots[slot]) : leg.status === 'confirmed' ? 'Подтверждён в модели' : named(leg.status)}</td></tr>;
        })}
      </Table>
      {syntheticDraft && <Hint>Расчётная осадка при мощности плеча использует синтетическую кривую, не измерение. Параметр осадки и лимит снимка остаются неизменными; для пересчёта ограничений используйте стресс-снимок из «Прогнозов». Плановая осадка по фактическому объёму модели приведена ниже.</Hint>}
      <Hint>Параметры слота из снимка <Id value={details.data.snapshot_id} />. Позиция судна и полный цикл рейса не подтверждены.</Hint>
    </>}</QueryState>
  </Card>;
}

function FleetExperiment() {
  const result = useApiQuery<Json>('/fleet/hardening');
  const [availability, selectAvailability] = useState('with_reserve');
  const experiment = record(result.data?.[availability]);
  return <Card title="Модельные рейсы отдельных судов" note="Рейсы, ожидание и возвраты в модельном календаре.">
    <Tabs value={availability} options={[[ 'with_reserve', 'Есть резерв' ], [ 'without_reserve', 'Без резерва' ]]} onChange={selectAvailability} />
    <QueryState query={result}>
      <Table label="Синтетические циклы" headings={['Стратегия', 'Доставлено', 'Полные циклы', 'Порожние движения', 'Ожидание', 'Оборотное время', 'Расходы']}>
        {entries(experiment.checked_strategies).map(([strategy, row]) => <tr key={strategy}><th scope="row">{named(strategy)}</th><td>{n(row.delivered_t, 'т')}</td><td>{n(row.completed_voyage_cycles)}</td><td>{n(row.empty_movements)}</td><td>{n(row.modeled_waiting_vessel_hours, 'мод. ч')}</td><td>{n(row.total_turnaround_vessel_hours, 'мод. ч')}</td><td>{n(row.controlled_carrier_cost_rub, '₽')}</td></tr>)}
      </Table>
    </QueryState>
  </Card>;
}

function PlanDraftTable({resources, alternative, branchId}: {resources: {id:string;data:Json}[]; alternative: Schema['Alternative'] | undefined; branchId:string}) {
  const evaluation=record(alternative?.independent.evaluation);
  const branch=record(record(evaluation.branches)[branchId]);
  const loads=record(branch.leg_load), capacities=record(branch.leg_capacity);
  const activated=new Set(list(branch.activated_legs));
  const rows=resources.flatMap(resource=>records(resource.data.candidates).flatMap(leg=>{
    const id=str(leg.id);
    if(!id || leg.mode!=='river' || !activated.has(id)) return [];
    const cargo=number(loads[id]), capacity=number(capacities[id]);
    const estimate=cargo===undefined || capacity===undefined || cargo>capacity ? undefined : slotDraft(resource.id,leg,true,cargo);
    return [{id,resource:resource.id,leg,cargo,capacity,estimate}];
  }));
  if(!rows.length) return <Hint>Нет данных о задействованных речных плечах выбранного проверенного плана.</Hint>;
  return <><h3>Расчётная осадка по плечам выбранного плана</h3>
    <Table label="Плановая осадка по плечам" headings={['Ресурс','Плечо','Груз по плану','Мощность в ветви','Расч. осадка','Лимит снимка']}>
      {rows.map(row=><tr key={row.id}><th scope="row">{row.resource}</th><td>{row.id}</td><td>{n(row.cargo,'т')}</td><td>{n(row.capacity,'т')}</td><td>{n(row.estimate,'см')}</td><td>{n(row.leg.allowed_cm,'см')}</td></tr>)}
    </Table>
    <Hint>Груз и мощность по каждому плечу взяты из независимой проверки выбранной ветви и варианта. Осадка — синтетическая оценка по загрузке, не измерение и не новый навигационный допуск. Неиспользованные плечи не показаны.</Hint>
  </>;
}

function FleetList() {
  const { corridor, context } = useWorkspace();
  const fleet = useSnapshotFacts('vehicles');
  const syntheticDraft = useSyntheticYanaDraft();
  const [selected, setSelected] = useState('');
  const [sorted, setSorted] = useState('identifier');
  const resources = (fleet.data?.items ?? []).slice().sort((a, b) => sorted === 'slots'
    ? list(b.data.candidates).length - list(a.data.candidates).length || a.id.localeCompare(b.id) : a.id.localeCompare(b.id));
  const select = resources.some((row) => row.id === selected) ? selected : '';
  return <div className="sec-grid">
    <Card title="Суда и ресурсы" note="Вместимость и осадка зависят от слота." action={<Select label="Сортировка" value={sorted} options={[[ 'identifier', 'По ID' ], [ 'slots', 'По числу слотов' ]]} onChange={setSorted} />}>
      <QueryState query={fleet}>
        <Table label="Ресурсы снимка" headings={['ID ресурса', 'Тип', 'Вместимость слота', syntheticDraft ? 'Расч. осадка при мощности' : 'Осадка', 'Слоты', 'Подтверждены', 'Фактическая загрузка']}>
          {resources.map((row) => {
            const legs = records(row.data.candidates);
            const available = corridor?.confirmed_slots.filter((slot) => slot.data.vehicle === row.id).length;
            return <tr key={row.id}><th scope="row"><button className="sec-link sec-resource" onClick={() => setSelected(row.id)} aria-expanded={select === row.id}><Ship size={15} aria-hidden="true"/>{row.id}</button></th>
              <td>{named(row.data.mode)}</td><td>{span(legs.map((leg) => leg.capacity), 'т')}</td><td>{span(legs.map((leg) => slotDraft(row.id, leg, syntheticDraft) ?? leg.draft_cm), 'см')}</td>
              <td>{legs.length}</td><td>{n(available)}</td><td>{n(row.data.actual_load_t, 'т')}</td></tr>;
          })}
        </Table>
      </QueryState>
    </Card>
    {select && <VesselDetail vehicle={select} close={() => setSelected('')} />}
    <Card title="Загрузка по проверенному плану" note="Речные плечи с назначенным судном.">
      <ScopedMetrics>{(metrics) => <BranchPicker kpis={metrics}>{(branch, branchId, alternativeId) => <>
        <Table label="Модельная загрузка флота" headings={['Ресурс', 'Тонны на плечах', 'Эффективная вместимость', 'Загрузка', 'Движение, тик']}>
          {entries(branch.vessels).map(([id, row]) => <tr key={id}><th scope="row">{id}</th><td>{n(row.cargo_t, 'т')}</td><td>{n(row.effective_capacity_t, 'т')}</td><td>{fraction(row.load_factor)}</td><td>{n(row.movement_ticks)}</td></tr>)}
        </Table>
        {syntheticDraft && <PlanDraftTable resources={resources.map(row=>({id:row.id,data:row.data}))} alternative={metrics.verifiedAlternatives.find(row=>row.id===alternativeId)} branchId={branchId}/>}
      </>}</BranchPicker>}</ScopedMetrics>
    </Card>
    {context.legacy_yana && <FleetExperiment />}
  </div>;
}

function slotState(slot: Schema['Fact'], confirmed: Set<string>, excluded: Record<string, string>) {
  if (confirmed.has(slot.id)) return { state: 'available', label: 'Доступен в модели' };
  if (excluded[slot.id] || str(slot.data.exclusion)) return { state: 'excluded', label: named(excluded[slot.id] ?? slot.data.exclusion) };
  return { state: 'unknown', label: 'Не подтверждён' };
}
export function Trips() {
  const { corridor } = useWorkspace();
  const slots = useSnapshotFacts('slots');
  const [filter, setFilter] = useState('all');
  const confirmed = new Set(corridor?.confirmed_slots.map((slot) => slot.id));
  const rows = (slots.data?.items ?? []).map((slot) => ({ slot, ...slotState(slot, confirmed, corridor?.excluded_slots ?? {}) }))
    .sort((a, b) => (number(a.slot.data.depart) ?? Infinity) - (number(b.slot.data.depart) ?? Infinity) || a.slot.id.localeCompare(b.slot.id));
  const maxTick = Math.max(1, ...rows.map(({ slot }) => number(slot.data.arrive) ?? 0));
  const minTick = Math.min(0, ...rows.map(({ slot }) => number(slot.data.depart) ?? 0));
  const distance = Math.max(1, maxTick - minTick);
  return <Card title="Расписание слотов" action={
    <Select label="Показывать" value={filter} options={[[ 'all', 'Все слоты' ], [ 'available', 'Доступные' ], [ 'excluded', 'Исключённые' ], [ 'unknown', 'Не подтверждённые' ]]} onChange={setFilter} />
  }>
    <QueryState query={slots}>
      <Table label="Шкала помодельного расписания" headings={['Слот', 'Ресурс', 'Участок', 'Интервал, тик', 'Шкала модели', 'Состояние']} empty="Слоты с этим состоянием отсутствуют.">
        {rows.filter((row) => filter === 'all' || row.state === filter).map(({ slot, state, label }) => {
          const start = number(slot.data.depart), end = number(slot.data.arrive);
          const evidence = record(slot.data.evidence);
          return <tr key={slot.id}><th scope="row">{slot.id}<small className="sec-row-caption">{named(evidence.source)}</small></th><td>{named(slot.data.vehicle)}</td><td>{named(slot.data.display_edge ?? slot.data.edge)}</td>
            <td>{start === undefined || end === undefined ? none : `${n(start)}–${n(end)}`}</td>
            <td>{start === undefined || end === undefined || start > end ? none : <div className="sec-timeline" aria-hidden="true"><i className={`sec-range ${state}`} style={{left: `${(start - minTick) / distance * 100}%`, width: `${(end - start) / distance * 100}%`}}/></div>}</td>
            <td><span className={`sec-slot-state ${state}`}>{label}</span></td></tr>;
        })}
      </Table>
      {corridor && <p className="sec-footer muted"><Clock3 size={15} aria-hidden="true" /> Тик среза: {corridor.as_of_tick} · 3 тика в сутках</p>}
    </QueryState>
  </Card>;
}

export function Recipients() {
  const receivers = useSnapshotFacts('receivers');
  const scenarios = useSnapshotFacts('scenarios');
  const [search, setSearch] = useState('');
  const [sort, sortBy] = useState('identifier');
  const [selected, setSelected] = useState('');
  const rows = (receivers.data?.items ?? []).filter((row) => `${row.id} ${named(row.id)}`.toLowerCase().includes(search.trim().toLowerCase()))
    .sort((a, b) => sort === 'stock' ? (number(b.data.stock) ?? -Infinity) - (number(a.data.stock) ?? -Infinity) || a.id.localeCompare(b.id) : a.id.localeCompare(b.id));
  return <div className="sec-grid">
    <Card title="Обеспеченность получателей">
      <div className="sec-toolbar"><label className="sec-select"><span>Найти получателя</span><input className="field" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Название или ID"/></label>
        <Select label="Сортировка" value={sort} options={[[ 'identifier', 'По ID' ], [ 'stock', 'По остатку' ]]} onChange={sortBy} /></div>
      <QueryState query={receivers}>
        <Table label="Получатели снабжения" headings={['Получатель', 'Запас на срезе', 'Потребность в сутки', 'Минимальный запас', 'Договорный объём', 'Крайний день договора', 'Приоритет модели']} empty="Получатели по заданному фильтру отсутствуют.">
          {rows.map((row) => <tr key={row.id}><th scope="row"><button className="sec-link" aria-pressed={selected === row.id} onClick={() => setSelected(row.id)}>{named(row.id)}</button></th>
            <td>{n(row.data.stock, 'т')}</td><td>{span(list(row.data.demand), 'т')}</td><td>{n(row.data.reserve, 'т')}</td><td>{n(row.data.commitment, 'т')}</td><td>{n(row.data.due_day)}</td><td>{named(row.data.category ?? row.data.priority)}</td></tr>)}
        </Table>
      </QueryState>
    </Card>
    <Card title="Поставки и дефицит по дням" note="День 0 — начальный запас. Дальше — модельные сутки.">
      <ScopedMetrics>{(metrics) => <BranchPicker kpis={metrics}>{(branch, branchId) => {
        const recipients = entries(branch.receivers);
        const [id, row] = recipients.find(([id]) => id === selected) ?? recipients[0] ?? [];
        if (!id || !row) return <Hint>Сведения по получателям для этой ветви недоступны.</Hint>;
        const arrivals = list(row.arrivals_by_day_t), shortage = list(row.shortage_by_day_t), stocks = list(row.stock_by_day_t);
        const selectedBranch = scenarios.data?.items.find((item) => item.id === branchId);
        const demand = selectedBranch ? list(record(selectedBranch.data.demand)[id] ?? receivers.data?.items.find((item) => item.id === id)?.data.demand) : [];
        const days = Math.max(arrivals.length, shortage.length, stocks.length);
        return <><Select label="Получатель" value={id} options={recipients.map(([key]) => [key, named(key)])} onChange={setSelected} />
          <Facts items={[[ 'Доставлено', n(row.delivered_t, 'т') ], [ 'Доставлено в срок', n(row.on_time_t, 'т') ], [ 'Разрыв договорного объёма', n(row.contract_gap, 'т') ]]} />
          <Table label="Посуточная обеспеченность" headings={['Модельный день', 'Поставка', 'Потребность', 'Запас на конец дня', 'Недоотпуск']}>
            {Array.from({ length: days }, (_, day) => <tr key={day}><th scope="row">{day}</th><td>{n(arrivals[day], 'т')}</td><td>{n(demand[day - 1], 'т')}</td><td>{n(stocks[day], 'т')}</td><td className={(number(shortage[day]) ?? 0) > 0 ? 'sec-negative' : undefined}>{n(shortage[day], 'т')}</td></tr>)}
          </Table></>;
      }}</BranchPicker>}</ScopedMetrics>
    </Card>
  </div>;
}

type FleetSection = 'fleet' | 'trips' | 'recipients';
export function Fleet({ section }: {section?: FleetSection} = {}) {
  const [tab, setTab] = useState<FleetSection>('fleet');
  const { corridor } = useWorkspace();
  const active = section ?? tab;
  if (!corridor) return <Hint>Выберите доступный снимок коридора.</Hint>;
  return <div className="sec-grid">{!section && <><h1>Флот и рейсы</h1><Tabs value={active} options={[[ 'fleet', 'Флот' ], [ 'trips', 'Расписание' ], [ 'recipients', 'Получатели' ]]} onChange={setTab} /></>}
    {active === 'fleet' ? <FleetList key={corridor.snapshot_id} /> : active === 'trips' ? <Trips /> : <Recipients />}
  </div>;
}

type EconomicsInput = Schema['EconomicInputs'];
type EcoField = keyof Schema['Phase'];
type EcoScenario = keyof EconomicsInput;
type EcoPeriod = keyof Schema['EconomicScenario'];
const ecoScenarios: [EcoScenario, string][] = [['cautious', 'Осторожный'], ['base', 'Базовый']];
const ecoPeriods: [EcoPeriod, string][] = [['before', 'До внедрения'], ['pilot', 'Пилот'], ['scale', 'Масштабирование']];
const ecoFields: {key: EcoField; label: string; unit: string; min: number; max: number}[] = [
  { key: 'avoidable_expense_pool_rub', label: 'Расходы, которые можно предотвратить', unit: '₽', min: 0, max: 1e12 },
  { key: 'avoided_fraction', label: 'Доля предотвращённых расходов', unit: '%', min: 0, max: 100 },
  { key: 'available_extra_capacity_t', label: 'Дополнительная провозная возможность', unit: 'т', min: 0, max: 1e9 },
  { key: 'paying_demand_t', label: 'Оплачиваемый спрос', unit: 'т', min: 0, max: 1e9 },
  { key: 'margin_per_t_rub', label: 'Маржа после переменных затрат', unit: '₽/т', min: -1e9, max: 1e9 },
  { key: 'additional_opex_rub', label: 'Дополнительные операционные расходы', unit: '₽', min: 0, max: 1e12 },
  { key: 'implementation_rub', label: 'Внедрение за период', unit: '₽', min: 0, max: 1e12 },
  { key: 'recurring_cost_rub', label: 'Эксплуатация за период', unit: '₽', min: 0, max: 1e12 },
];
const costs: [string, string][] = [
  ['avoided_expenses_rub', 'Предотвращённые расходы'], ['additional_contribution_margin_rub', 'Дополнительная маржа'],
  ['incremental_expenses_rub', 'Дополнительные расходы'], ['net_effect_delta_from_before_rub', 'Изменение к периоду до внедрения'],
];
const operationalMetrics: [string, string, string?][] = [
  ['delivered_t', 'Объём доставки', 'т'], ['on_time_t', 'В срок', 'т'], ['on_time_delivery_share', 'Доля доставки в срок', '%'],
  ['shortage_t', 'Недоотпуск', 'т'], ['transport_cost_rub', 'Стоимость перевозки', '₽'], ['cost_per_delivered_t_rub', 'Стоимость доставленной тонны', '₽/т'],
  ['loaded_transport_legs', 'Гружёные транспортные плечи'], ['fleet_load_factor', 'Загрузка речных плеч', '%'],
  ['river_movement_ticks', 'Движение речного флота', 'тик'], ['round_trip_count', 'Полные оборотные рейсы'],
  ['downtime_ticks', 'Простои', 'тик'], ['empty_movements', 'Порожние движения'], ['timely_payment_share', 'Своевременная оплата', '%'],
];

function interpretInputs(value: unknown): EconomicsInput | undefined {
  const inputs = record(value);
  for (const [scenario] of ecoScenarios) {
    for (const [period] of ecoPeriods) {
      const phase = record(record(inputs[scenario])[period]);
      if (number(phase.period_days) === undefined || ecoFields.some(({key}) => number(phase[key]) === undefined)) return undefined;
    }
  }
  return value as EconomicsInput;
}
function NumericField({ value, label, unit, onChange, min, max }: {value: string; label: string; unit: string; onChange: (value: string) => void; min: number; max: number}) {
  return <label className="sec-number-field"><span>{label}</span><div><input className="field" type="number" min={min} max={max} step={unit === 'дн.' ? '1' : 'any'} required value={value} onChange={(event) => onChange(event.target.value)} /><span aria-hidden="true">{unit}</span></div></label>;
}
function EconomyForm({ initial, demo }: {initial: EconomicsInput; demo: Schema['EconomicDemo']}) {
  const [scenario, setScenario] = useState<EcoScenario>('base');
  const [period, setPeriod] = useState<EcoPeriod>('pilot');
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [lastSubmitted, setLastSubmitted] = useState<Record<string, string>>({});
  const [invalid, setInvalid] = useState('');
  const api = useApi();
  const calculate = useMutation({mutationFn: (inputs: EconomicsInput) => api<Schema['EconomicResult']>('/economics/calculate', {method: 'POST', body: inputs})});
  const calculated = calculate.data ?? demo.effect;
  const phase = record(calculated.scenarios[scenario]?.[period]);
  const net = number(phase.net_effect_rub);
  const draftValue = (key: EcoField) => edits[key === 'period_days' ? key : `${scenario}/${period}/${key}`]
    ?? String(initial[scenario][period][key] * (key === 'avoided_fraction' ? 100 : 1));
  const update = (key: EcoField, value: string) => {
    setInvalid('');
    setEdits((prev) => ({...prev, [key === 'period_days' ? key : `${scenario}/${period}/${key}`]: value}));
  };
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (calculate.isPending) return;
    const periodDays = Number(edits.period_days ?? initial.base.pilot.period_days);
    if (!Number.isInteger(periodDays) || periodDays < 1 || periodDays > 3650) {
      setInvalid('Период должен составлять от 1 до 3650 целых дней.'); return;
    }
    const inputs = structuredClone(initial);
    for (const [name, nameLabel] of ecoScenarios) {
      for (const [phase, phaseLabel] of ecoPeriods) {
        inputs[name][phase].period_days = periodDays;
        for (const {key, label, min, max} of ecoFields) {
          const raw = edits[`${name}/${phase}/${key}`];
          if (raw === undefined) continue;
          const numeric = Number(raw);
          if (!raw.trim() || !Number.isFinite(numeric) || numeric < min || numeric > max) {
            setInvalid(`${nameLabel} · ${phaseLabel}. Проверьте поле «${label}».`); return;
          }
          inputs[name][phase][key] = key === 'avoided_fraction' ? numeric / 100 : numeric;
        }
      }
    }
    setInvalid('');
    calculate.mutate(inputs, {onSuccess: () => setLastSubmitted(edits)});
  }
  const changed = Object.keys({...edits, ...lastSubmitted}).some((field) => edits[field] !== lastSubmitted[field]);
  return <div className="sec-economy-grid">
    <Card title="Финансовые допущения" note="Единый период сравнения для всех сценариев.">
      <div className="sec-toolbar">
        <Select label="Сценарий" value={scenario} options={ecoScenarios} onChange={(next) => setScenario(next as EcoScenario)} />
        <Select label="Фаза" value={period} options={ecoPeriods} onChange={(next) => setPeriod(next as EcoPeriod)} />
      </div>
      <form className="sec-eco-form" onSubmit={submit}>
        <NumericField label="Длительность периода" unit="дн." min={1} max={3650} value={draftValue('period_days')} onChange={(value) => update('period_days', value)} />
        {ecoFields.map(({key, ...field}) => <NumericField key={key} {...field} value={draftValue(key)} onChange={(value) => update(key, value)} />)}
        <p className="sec-form-help muted">Переменные расходы уже учтены в марже на тонну.</p>
        {(invalid || calculate.isError) && <p className="sec-form-help sec-negative" role="alert">{invalid || message(calculate.error)}</p>}
        <div className="sec-toolbar sec-form-actions"><button className="button primary" type="submit" disabled={calculate.isPending}>{calculate.isPending ? 'Пересчёт…' : 'Пересчитать'}</button>
          <button className="button" type="button" disabled={calculate.isPending} onClick={() => {setEdits({}); setLastSubmitted({}); setInvalid(''); calculate.reset();}}>К исходным допущениям</button></div>
      </form>
    </Card>
    <Card title="Эффект для перевозчика" note="Условная оценка расходов и доходов перевозчика.">
      <div className="sec-net"><span className="muted">Чистый эффект за период · {n(record(phase.inputs).period_days, 'дн.')}</span>
        <strong className={net !== undefined && net < 0 ? 'sec-negative' : undefined}>{n(net, '₽')}</strong>
      </div>
      <Facts items={costs.map(([key, title]) => [title, n(phase[key], '₽')])} />
      <Facts items={[[ 'Дополнительный оплачиваемый объём', n(phase.additional_paid_volume_t, 'т') ]]} />
      {changed && <Hint warning>Допущения изменены. Показан предыдущий расчёт.</Hint>}
      <Hint>Сроки оплаты и задолженность в расчёт не входят.</Hint>
    </Card>
  </div>;
}
function OperationalEconomics({ results }: {results: CheckedMetrics}) {
  const [selected, setSelected] = useState('milp');
  const options = Object.entries(results.items).filter(([, value]) => value?.schema === 'zavoz.business-kpis.v1');
  const [alternative, report] = options.find(([key]) => key === selected) ?? options[0] ?? [];
  if (!alternative || !report) return <Hint>Операционные показатели проверенного варианта недоступны.</Hint>;
  const comparative = results.against_fixed[alternative];
  return <>
    <Select label="Вариант" value={alternative} options={options.map(([key]) => [key, named(key)])} onChange={setSelected} />
    <Table label="Операционные показатели" headings={['Показатель', results.baselineRejected ? 'Исходный план · отклонён' : 'Исходный план', 'Выбранный вариант', 'Изменение к исходному']}>
      {operationalMetrics.map(([key, label, unit]) => {
        const before = comparative?.before.expected[key]?.value;
        const after = report.expected[key]?.value;
        const delta = comparative?.delta[key];
        const render = unit === '%' ? fraction : (value: unknown) => n(value, unit);
        const changed = number(delta);
        const Symbol = changed !== undefined && changed < 0 ? ArrowDownRight : ArrowUpRight;
        return <tr key={key}><th scope="row">{label}</th><td>{render(before)}</td><td>{render(after)}</td><td>{changed === undefined ? none : <span className="sec-delta">{changed !== 0 && <Symbol size={15} aria-hidden="true" />}{changed > 0 ? '+' : ''}{unit === '%' ? n(changed * 100, 'п. п.') : render(changed)}</span>}</td></tr>;
      })}
    </Table>
    {results.baselineRejected && comparative && <Hint warning>Исходный план отклонён. Доступные показатели приведены для сравнения.</Hint>}
    <Hint>Показатели усреднены по сценариям. Плечо — один участок рейса.</Hint>
  </>;
}
export function Economics() {
  const scenarios = useApiQuery<Schema['EconomicDemo']>('/economics/scenarios');
  const { profile } = useWorkspace();
  const initial = interpretInputs(scenarios.data?.inputs);
  return <div className="sec-grid">
    <h1>Экономика перевозок</h1>
    <Stage9Economics/>
    <EconomicsV2/>
    {initial && scenarios.data ? <EconomyForm key={profile.organization_id} initial={initial} demo={scenarios.data} />
      : <Card title="Финансовые допущения"><QueryState query={scenarios}><Hint warning>Сервис не предоставил совместимые входы для калькулятора.</Hint></QueryState></Card>}
    <Card title="Операционные показатели и стоимость">
      <ScopedMetrics>{(metrics) => <OperationalEconomics results={metrics} />}</ScopedMetrics>
    </Card>
  </div>;
}

const historyTypes = [['snapshots', 'Снимок'], ['forecasts', 'Выпуск прогноза'], ['runs', 'Расчёт'], ['drafts', 'Проект корректировки']] as const;
type HistoryType = typeof historyTypes[number][0];
type HistorySearch = {kind: HistoryType; id: string};
const auditActions: Record<string, string> = {
  snapshot_created: 'Создан снимок', snapshot_head_changed: 'Обновлён снимок', snapshot_head_retired: 'Снят текущий снимок',
  run_queued: 'Расчёт поставлен в очередь', run_started: 'Расчёт запущен', run_verified: 'Результат проверен',
  run_infeasible: 'Допустимого плана нет', run_timed_out: 'Истекло время расчёта', run_failed: 'Ошибка расчёта',
  run_cancelled: 'Расчёт отменён', draft_created: 'Создан проект', draft_submit: 'Направлен на согласование',
  draft_approve: 'Проект согласован', draft_reject: 'Проект отклонён',
};

function Audit() {
  const query = useApiQuery<Schema['AuditLog']>('/audit?limit=100');
  return <Card title="Журнал аудита организации" note="Последние 100 событий." action={<button className="button small" onClick={() => query.refetch()}>Обновить</button>}>
    <QueryState query={query}><Table label="События аудита" headings={['Дата и время', 'Участник', 'Действие', 'Объект']}>
      {(query.data?.items ?? []).map((row) => <tr key={row.id}><td>{date(row.created_at)}</td><td>{row.actor}</td><td>{auditActions[row.action] ?? row.action}</td><td><Id value={row.ref}/></td></tr>)}
    </Table></QueryState>
  </Card>;
}
function HistoryLookup({ search }: {search: HistorySearch}) {
  const lookup = useApiQuery<Json>(`/${search.kind}/${url(search.id)}`);
  const row = lookup.data;
  const forecast = record(row?.forecast);
  const values: Record<HistoryType, [string, ReactNode][]> = {
    snapshots: [['Сценарий', named(row?.scope)], ['Версия', named(row?.version)], ['Срез модели, тик', n(row?.as_of)], ['Создан', date(row?.created_at)], ['Происхождение', <DataTag value={row?.provenance} />]],
    forecasts: [['Выпуск', <Id value={search.id} />], ['Срез', date(forecast.as_of)], ['Статус', named(forecast.status)], ['Схема продукта', named(forecast.schema)]],
    runs: [['Состояние', named(row?.status)], ['Снимок', <Id value={str(row?.snapshot_id) ?? none} />], ['Прогноз', <Id value={str(row?.forecast_id) ?? none} />], ['Создан', date(row?.created_at)], ['Завершён', date(row?.finished_at)]],
    drafts: [['Состояние', named(row?.status)], ['Вариант', named(row?.alternative_id)], ['Снимок', <Id value={str(row?.snapshot_id) ?? none} />], ['Прогноз', <Id value={str(row?.forecast_id) ?? none} />], ['Создан', date(row?.created_at)], ['Основание решения', named(row?.reason)]],
  };
  return <QueryState query={lookup}>{row && <>
    <Facts items={values[search.kind]} />
    {search.kind === 'drafts' && <Hint>Внутреннее согласование прототипа. Разрешение на навигацию в системе не выдаётся.</Hint>}
  </>}</QueryState>;
}
function ServerHistory({choose}:{choose:(kind:HistoryType,id:string)=>void}) {
  const {corridor}=useWorkspace();
  const [kind,setKind]=useState<'runs'|'drafts'>('runs');
  const [onlyCurrent,setOnlyCurrent]=useState(false);
  const [cursor,setCursor]=useState<{scope:string;id:string}|null>(null);
  const scope=kind+(onlyCurrent?corridor.snapshot_id:'');
  const before=cursor?.scope===scope?cursor.id:null;
  const path='/'+kind+'?limit=15'+(onlyCurrent?'&snapshot_id='+url(corridor.snapshot_id):'')+
    (before?'&before_id='+url(before):'');
  const history=useApiQuery<Schema['HistoryPage']>(path,{staleTime:0});
  return <Card title="Сохранённые расчёты и проекты">
    <div className="sec-toolbar">
      <Select label="Список записей" value={kind} options={[[ 'runs','Расчёты' ],[ 'drafts','Проекты' ]]}
        onChange={next=>{setKind(next as 'runs'|'drafts');setCursor(null);}}/>
      <label><input type="checkbox" checked={onlyCurrent} onChange={event=>{setOnlyCurrent(event.target.checked);setCursor(null);}}/> Только текущий снимок</label>
      <button className="button small" onClick={()=>void history.refetch()}>Обновить список</button>
    </div>
    <QueryState query={history}>{(history.data?.items?.length??0)>0?
      <Table label="Сохранённые записи" headings={['Сценарий','Статус','Создан','Автор','ID записи']}>
        {(history.data?.items??[]).map(row=><tr key={row.id}><th>{row.scope}</th><td>{named(row.status)}</td>
          <td>{date(row.created_at)}</td><td>{row.actor}</td>
          <td><button className="sec-link" onClick={()=>choose(kind,row.id)} aria-label={'Открыть запись '+row.id}><Id value={row.id}/></button></td></tr>)}
      </Table>:<Hint>Сохранённых записей для этого выбора нет.</Hint>}
    </QueryState>
    <div className="sec-toolbar">
      {before&&<button className="button small" onClick={()=>setCursor(null)}>К первой странице</button>}
      {history.data?.next_before_id&&<button className="button small" onClick={()=>setCursor({
        scope,id:history.data!.next_before_id!,
      })}>Следующая страница</button>}
    </div>
  </Card>;
}

function RecordHistory() {
  const { corridor, runId, draftId, profile, knownRuns, knownDrafts } = useWorkspace();
  const snapshots = useApiQuery<Schema['SnapshotList']>('/snapshots');
  const [kind, setKind] = useState<HistoryType>('runs');
  const [id, setId] = useState('');
  const [search, setSearch] = useState<HistorySearch>();
  const [error, setError] = useState('');
  const choose = (kind: HistoryType, key: string) => {setError(''); setKind(kind); setId(key); setSearch({kind, id: key});};
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const key = id.trim();
    const snapshotLike = kind === 'snapshots' || kind === 'forecasts';
    if (snapshotLike ? !/^[0-9a-f]{64}$/.test(key) : !isRecordId(key)) {
      setError(`Введите полный ID из ${snapshotLike ? 64 : 32} символов.`); return;
    }
    choose(kind, key);
  }
  return <div className="sec-grid">
    <ServerHistory choose={choose}/>
    <Card title="Снимки организации">
      <QueryState query={snapshots}><Table label="Список снимков" headings={['Сценарий', 'Версия', 'Срез, тик', 'Сохранён', 'ID']}>
        {(snapshots.data?.items ?? []).map((snap) => <tr key={snap.id}><th scope="row">{snap.scope}{snap.current === 1 && <small className="sec-row-caption">Текущий для сценария</small>}</th><td>{snap.version}</td><td>{snap.as_of}</td><td>{date(snap.created_at)}</td><td><button className="sec-link" onClick={() => choose('snapshots', snap.id)} aria-label={`Открыть снимок ${snap.scope}, ${snap.version}`}><Id value={snap.id}/></button></td></tr>)}
      </Table></QueryState>
    </Card>
    <Card title="Проверка записи по ID">
      <div className="sec-toolbar">
        {corridor?.forecast_id && <button className="button small" onClick={() => choose('forecasts', corridor.forecast_id)}>Прогноз текущего снимка</button>}
        {runId && <button className="button small" onClick={() => choose('runs', runId)}>Текущий расчёт</button>}
        {draftId && <button className="button small" onClick={() => choose('drafts', draftId)}>Текущий проект</button>}
      </div>
      <form className="sec-lookup" onSubmit={submit}>
        <Select label="Тип записи" value={kind} options={historyTypes.map(([key, title]) => [key, title])} onChange={(value) => {setError(''); setKind(value as HistoryType);}} />
        <label className="sec-select"><span>ID записи</span><input className="field" value={id} onChange={(event) => {setError(''); setId(event.target.value);}} placeholder="Полный ID" autoComplete="off" required maxLength={128} /></label>
        <button className="button primary" type="submit"><Search size={16} aria-hidden="true"/> Открыть</button>
      </form>
      {error && <p className="sec-negative" role="alert">{error}</p>}
      {search && <HistoryLookup search={search} />}
      {(knownRuns.length > 0 || knownDrafts.length > 0) && <details className="sec-details"><summary>Известные записи сессии</summary>
        <Table label="Записи текущей сессии" headings={['Тип', 'ID']}>
          {[...knownRuns.map((key) => ({kind: 'runs' as const, key, title: 'Расчёт'})), ...knownDrafts.map((key) => ({kind: 'drafts' as const, key, title: 'Проект корректировки'}))]
            .map(({kind, key, title}) => <tr key={`${kind}-${key}`}><th scope="row">{title}</th><td><button className="sec-link" onClick={() => choose(kind, key)}><Id value={key} /></button></td></tr>)}
        </Table>
      </details>}
    </Card>
    {profile.role === 'admin' && <Audit />}
  </div>;
}
const eventNames: Record<string, string> = {
  public_hydrological_forecast: 'Опубликован внешний гидрологический прогноз', prior_ice_warning: 'Опубликовано предупреждение о льде',
  earliest_observed_below_threshold: 'Зафиксирован уровень ниже порога', same_day_restriction_notice: 'Опубликовано извещение об ограничении',
  restriction_effective: 'Вступило в силу ограничение', navigation_marks_removed: 'Сняты навигационные знаки', authority_report_published: 'Опубликованы итоги навигации',
};
const caseLabels: Record<string, string> = {
  after_public_forecast: 'Реакция на внешний прогноз', after_published_restriction: 'Реакция после публикации ограничения',
  zero_reserve: 'Резерв закрыт', expensive_reserve: 'Повышенный тариф резерва', threshold_down_25_cm: 'Порог снижен на 25 см',
  external_not_yet_published: 'До публикации внешнего прогноза',
};
function DocumentFacts({ facts }: {facts: Json}) {
  return <Table label="Документированные события" headings={['Событие', 'Дата наблюдения / события', 'Опубликовано', 'Источник']} empty="Публикации для этого среза отсутствуют.">
    {Object.entries(eventNames).flatMap(([key, label]) => {
      const value = facts[key];
      if (!value) return [];
      const event = record(value);
      return [<tr key={key}><th scope="row">{label}</th><td>{date(key === 'authority_report_published' ? undefined : str(value) ?? event.observation_date)}</td><td>{date(key === 'authority_report_published' ? value : event.published_date ?? event.issued)}</td><td><External value={event.source ?? facts.source} /></td></tr>];
    })}
  </Table>;
}
function CaseRows({ entries: rows, snapshotCases, activeDate }: {entries: [string, Json][]; snapshotCases: unknown; activeDate: string}) {
  const { setCaseId } = useWorkspace();
  const navigate = useNavigate();
  return <Table label="Проверка политик в ретроспективе" headings={['Политика', 'Статус сигнала', 'Расходы при ограничении', 'Недоотпуск при ограничении', 'Расходы без ограничения', 'Снимок для пересчёта']}>
    {rows.map(([key, row]) => {
      const policy = record(row.policy ?? row.scenario);
      const milp = record(record(row.strategies).milp);
      const stress = record(record(milp.outcomes).stress ?? milp.stress);
      const clear = record(record(milp.outcomes).clear ?? milp.clear_counterfactual);
      const scope = str(policy.case_scope);
      const snapshot = scope ? str(record(snapshotCases)[scope]) : undefined;
      return <tr key={key}><th scope="row">{caseLabels[key] ?? named(key)}</th><td>{named(record(policy.signal).state)}</td><td>{n(stress.cost_rub, '₽')}</td><td>{n(stress.shortage_t, 'т')}</td><td>{n(clear.cost_rub, '₽')}</td>
        <td>{scope && snapshot && (!activeDate || policy.cut === activeDate) ? <button className="sec-link" title={snapshot} onClick={() => {setCaseId(scope); navigate('/planning');}}>Открыть снимок <ArrowUpRight size={14} aria-hidden="true"/></button> : 'Не опубликован для пересчёта'}</td></tr>;
    })}
  </Table>;
}
function LorpRetrospective() {
  const dates = useApiQuery<Schema['RetrospectiveIndex']>('/retrospective');
  const overview = useApiQuery<Schema['RetrospectiveComparison']>('/retrospective/2026');
  const policies = useApiQuery<Schema['ForecastPolicyReplay']>('/retrospective/2026/forecast-policies');
  const hardening = useApiQuery<Schema['HardenedReplay']>('/retrospective/2026/hardening');
  const [active, setActive] = useState('');
  const available = dates.data?.signal_date_values ?? [];
  const selected = available.includes(active) ? active : available[0] ?? '';
  const index = available.indexOf(selected);
  const slice = useApiQuery<Schema['RetrospectiveSlice']>(selected ? `/retrospective/2026?signal_date=${url(selected)}` : null);
  const scenario = record(slice.data?.selected_scenario);
  const simulated = record(scenario.counterfactual);
  const publicForecast = record(record(overview.data?.public_facts).public_hydrological_forecast);
  return <div className="sec-grid">
    <Card title="Публикации навигации 2026">
      <QueryState query={dates}>
        {selected ? <>
          <div className="sec-toolbar sec-date-tools">
            <button type="button" className="button small" aria-label="Предыдущий срез" disabled={index <= 0} onClick={() => setActive(available[index - 1])}><ChevronLeft size={17} aria-hidden="true"/></button>
            <Select label="Дата публикации" value={selected} onChange={setActive} options={available.map((dateValue) => [dateValue, date(dateValue)])} />
            <button type="button" className="button small" aria-label="Следующий срез" disabled={index >= available.length - 1} onClick={() => setActive(available[index + 1])}><ChevronRight size={17} aria-hidden="true"/></button>
          </div>
          <QueryState query={slice}><DocumentFacts facts={record(slice.data?.public_facts_available)} /></QueryState>
        </> : <Hint>Даты публикаций недоступны.</Hint>}
      </QueryState>
      <details className="sec-details"><summary>Хронология с позднейшими публикациями</summary><QueryState query={overview}>
        <DocumentFacts facts={record(overview.data?.public_facts)} />
        <Facts items={[[ 'Внешний прогноз до ограничения', n(publicForecast.calendar_days_before_restriction, 'календарных дн.') ]]} />
      </QueryState></details>
    </Card>
    <Card title="Сроки реакции" note="События из бюллетеней. Объёмы и расходы заданы моделью.">
      <QueryState query={overview}>
        <Table label="Ранняя и поздняя реакция" headings={['Сценарий', 'Модельный срез', 'Расходы', 'Недоотпуск']}>
          {entries(overview.data?.modelled_replay).map(([id, row]) => {
            const effect = record(row.counterfactual);
            return <tr key={id}><th scope="row">{caseLabels[id] ?? id}</th><td>{date(row.as_of)}</td><td>{n(effect.cost, '₽')}</td><td>{n(effect.shortage, 'т')}</td></tr>;
          })}
        </Table>
        <Facts items={[[ 'Дополнительные расходы ранней реакции', n(record(overview.data?.effect).additional_cost_rub, '₽') ], [ 'Предотвращённый недоотпуск', n(record(overview.data?.effect).prevented_shortage_t, 'т') ]]} />
      </QueryState>
      {selected && <QueryState query={slice}><Facts items={[[ 'Расходы на выбранном срезе', n(simulated.cost, '₽') ], [ 'Недоотпуск на выбранном срезе', n(simulated.shortage, 'т') ]]} /></QueryState>}
      <Hint>Заблаговременность относится к внешнему бюллетеню. Допуск к проходу оформляется отдельно.</Hint>
    </Card>
    <Card title="Политики прогноза">
      <QueryState query={policies}><CaseRows entries={entries(record(policies.data?.replays)[selected])} snapshotCases={policies.data?.snapshot_cases} activeDate={selected} /></QueryState>
    </Card>
    <Card title="Проверки устойчивости и резерва" note="Расходы и дефицит при ограничении.">
      <QueryState query={hardening}>
        <CaseRows entries={entries(record(hardening.data?.by_cut)[selected])} snapshotCases={hardening.data?.snapshot_cases} activeDate={selected} />
        <h3>Контрольные допущения</h3>
        <CaseRows entries={entries(hardening.data?.controls)} snapshotCases={null} activeDate="" />
      </QueryState>
    </Card>
  </div>;
}
export function Retrospective() {
  const { context } = useWorkspace();
  return context.legacy_yana ? <LorpRetrospective /> : <Card title="Ретроспектива"><Hint>Исторический продукт для этого коридора отсутствует.</Hint></Card>;
}

type HistorySection = 'history' | 'retrospective';
export function History({ section }: {section?: HistorySection} = {}) {
  const [tab, select] = useState<HistorySection>('history');
  const { profile } = useWorkspace();
  const active = section ?? tab;
  return <div className="sec-grid">{!section && <><h1>История</h1><Tabs value={active} options={[[ 'history', 'История записей' ], [ 'retrospective', 'Ретроспектива' ]]} onChange={select} /></>}
    {active === 'history' ? <RecordHistory key={profile.organization_id} /> : <Retrospective />}
  </div>;
}

const sourceTitles: Record<string, string> = {
  at442: 'Распоряжение АТ-442-р', 'fixture-v1': 'Синтетический сценарий Яны', 'lena-water': 'Ленское бассейновое водное управление',
  'lorp-2024': 'Сообщение ЛОРП об открытии навигации', 'osm-yana': 'Ось водотока OpenStreetMap', 'severny-location': 'Приближённые координаты Северного',
};
function OriginFacts({ label, data }: {label: string; data: unknown}) {
  return <Table label={label} headings={['Объект', 'Источник', 'Тип данных', 'Дата свидетельства', 'Дата состояния в модели']}>
    {entries(data).map(([id, row]) => <tr key={id}><th scope="row">{named(id)}</th><td>{sourceTitles[str(row.source) ?? ''] ?? named(row.source)}</td><td><DataTag value={row.status} /></td><td>{date(row.observed)}</td><td>{date(row.timestamp)}</td></tr>)}
  </Table>;
}
export function Sources() {
  const { caseId, context, corridor } = useWorkspace();
  const sources = useApiQuery<Schema['SourceList']>(caseId ? `/corridor/${url(caseId)}/sources` : null);
  const stations = useApiQuery<Schema['StationList']>('/stations');
  const registry = useApiQuery<Schema['RegistryResponse']>('/forecast-registry');
  const forecast = useApiQuery<Schema['ForecastResponse']>(corridor.forecast_id ? `/forecasts/${url(corridor.forecast_id)}` : null);
  const hydro = useSnapshotFacts('hydrology');
  const [kind, select] = useState('all');
  const data = (sources.data?.items ?? []).filter(({ data }) => kind === 'all' || (kind === 'linked' ? Boolean(link(data.url)) : data.status === 'SYNTHETIC' || str(data.access)?.includes('synthetic')));
  return <div className="sec-grid">
    <h1>Источники и качество данных</h1>
    <Card title="Источники выбранного снимка" action={
      <Select label="Источники" value={kind} onChange={select} options={[[ 'all', 'Все' ], [ 'linked', 'Со ссылкой' ], [ 'synthetic', 'Синтетические' ]]} />
    }>
      <div className="sec-toolbar sec-legend" aria-label="Происхождение данных">
        <DataTag value="OBSERVED_PUBLIC" /><DataTag value="OBSERVED_PRIVATE" /><DataTag value="SYNTHETIC" /><DataTag value="FORECAST" /><DataTag value="ESTIMATE" />
      </div>
      <QueryState query={sources}>
        <Facts items={[[ 'Срез источников', date(sources.data?.as_of) ], [ 'Версия профиля', context.configuration_version ]]} />
        <Table label="Реестр источников снимка" headings={['Источник', 'Тип / доступ', 'Дата свидетельства', 'Ограничения / права', 'Подтверждение']} empty="Источников с таким фильтром нет.">
          {data.map((row) => <tr key={row.id}><th scope="row">{str(row.data.title) ?? sourceTitles[row.id] ?? row.id}<small className="sec-row-caption">{row.id}</small></th>
            <td>{row.data.status ? <DataTag value={row.data.status} /> : named(row.data.access)}</td>
            <td>{date(row.data.observation_date ?? row.data.observed ?? row.data.published_at)}</td><td>{named(row.data.limitations ?? row.data.rights)}</td><td><External value={row.data.url} /></td></tr>)}
        </Table>
        <details className="sec-details"><summary>Происхождение слотов</summary><OriginFacts label="Свидетельства по слотам" data={sources.data?.slot_provenance} /></details>
        <details className="sec-details"><summary>Происхождение остатков</summary><OriginFacts label="Свидетельства по остаткам" data={sources.data?.stocks_provenance} /></details>
      </QueryState>
    </Card>
    <Card title="Гидропосты и данные наблюдений" note="Уровень в сантиметрах от нуля поста. Для сравнения постов нужно привести уровни к общей отметке.">
      <QueryState query={stations}>
        <Table label="Доступные гидропосты" headings={['Гидропост', 'Источник', 'Датум', 'Применимость', 'Происхождение', 'Состояние']}>
          {(stations.data?.items ?? []).map((station) => <tr key={`${station.station_id}/${station.source_id}`}><th scope="row">{station.label}</th><td>{station.source_id}</td><td>{station.vertical_datum}</td>
            <td>{station.reach_ids.join(', ') || none}</td><td><DataTag value={station.provenance} /><small className="sec-row-caption">{station.visibility === 'private' ? 'Только организация' : 'Публичный доступ'}</small></td><td>{named(station.data_status)}</td></tr>)}
        </Table>
      </QueryState>
      <details className="sec-details"><summary>Наблюдения из снимка</summary><QueryState query={hydro}>
        <Table label="Наблюдения гидропостов в снимке" headings={['Гидропост', 'Наблюдение', 'Публикация', 'Уровень, см', 'Подтверждение']} empty="В снимке нет доступных записей наблюдений.">
          {(hydro.data?.items ?? []).map(({ id, data }) => <tr key={id}><th scope="row">{named(data.station)}</th><td>{date(data.observation_date)}</td><td>{date(data.published_date)}</td>
            <td>{typeof data.level_raw === 'number' ? n(data.level_raw) : str(data.level_raw) ?? none}</td><td><External value={data.source_pdf_url ?? data.source_url} /></td></tr>)}
        </Table>
      </QueryState></details>
    </Card>
    <Card title="Реестр прогнозов" note="Даты выпуска и прогноза снимка могут различаться.">
      <QueryState query={forecast}>
        <Facts items={[[ 'Выпуск снимка', <Id value={corridor.forecast_id} /> ], [ 'Дата выпуска снимка', date(record(forecast.data?.forecast).as_of) ], [ 'Статус выпуска снимка', named(record(forecast.data?.forecast).status) ]]} />
      </QueryState>
      <QueryState query={registry}>
        <Facts items={[[ 'Срез реестра', date(registry.data?.as_of) ], [ 'Версия артефакта', registry.data?.artifact_sha256 ? <Id value={registry.data.artifact_sha256} /> : none ]]} />
        <Table label="Прогнозные продукты" headings={['Гидропост', 'Модель / версия', 'Горизонт', 'Доступен с', 'Состояние / происхождение', 'Ограничения']}>
          {records(registry.data?.items).map((item, index) => {
            const limitations = list(item.limitations).filter((value) => typeof value === 'string').join(' · ');
            return <tr key={`${str(item.station_id)}/${str(item.model_id)}/${n(item.horizon_days)}/${index}`}><th scope="row">{named(item.station_id)}<small className="sec-row-caption">{named(item.source_id ?? item.target)}</small></th>
              <td>{named(item.model_id)}<small className="sec-row-caption">{named(item.model_version)}</small></td><td>{n(item.horizon_days, 'сут.')}</td>
              <td>{date(item.available_at)}</td><td><DataTag value={item.status} /><small className="sec-row-caption">{named(item.provenance ?? item.origin)}</small></td><td>{limitations || named(record(item.quality).status)}</td></tr>;
          })}
        </Table>
        {context.legacy_yana && <Hint>Для повторной проверки ГМВО нужны исходные выгрузки.</Hint>}
      </QueryState>
    </Card>
  </div>;
}
