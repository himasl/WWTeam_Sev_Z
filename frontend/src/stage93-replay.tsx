import { useState } from 'react'
import { formatNumber, useApiQuery } from './workspace'

export type VesselClass = 'demo-main' | 'tz-empty' | 'tz-loaded'

type DeliveryRisk = {
  status: string
  probability: number | null
  n: number
  threshold_depth_cm: number | null
  threshold_type: string
  sample_through: string | null
  type: string
}
type ReplayPoint = {
  date?: string
  target_date?: string
  method?: string
  horizon_days?: number
  depth_cm: number
  depth_type: string
  fallback_to_persistence?: boolean
  allowed_load_t: number | null
  allowed_load_type: string
  status: string
  delivery_risk: DeliveryRisk
}
type FutureFact = {
  date:string; depth_cm:number; allowed_load_t:number|null; allowed_load_type:string; status:string
}
type HistoricalRow = {
  bulletin_date:string; corridor_depth_cm:number; capacity_t:number|null; capacity_type:string; status:string
}
type Replay = {
  decision_date: string
  current: ReplayPoint
  forecasts: ReplayPoint[]
  future_facts: FutureFact[]
  rows: HistoricalRow[]
  first_closure_date: string | null
  first_load_restriction_date: string | null
  training_through: string
  timezone_note: string
}

const vesselLabels: Record<VesselClass, string> = {
  'demo-main': 'Демо-судно 100 см (синтетика)',
  'tz-empty': 'ТЗ 220 см порожнём (ориентир)',
  'tz-loaded': 'ТЗ 290 см в грузу (ориентир)',
}
const statusLabels: Record<string, string> = {
  closed: 'закрыто',
  limited: 'ограничена',
  restricted: 'ограничена',
  full: 'полная',
  capacity_unknown: 'нет данных о допустимой загрузке',
}

export function Stage93Replay({vesselClass, onVesselClassChange}:{
  vesselClass: VesselClass
  onVesselClassChange: (value: VesselClass) => void
}) {
  const [day, setDay] = useState(20)
  const [showAfter, setShowAfter] = useState(false)
  const decisionDate = `2026-09-${String(day).padStart(2, '0')}`
  const query = new URLSearchParams({
    decision_date: decisionDate,
    vessel_class: vesselClass,
    show_after: String(showAfter),
  })
  const replay = useApiQuery<Replay>(`/stage93/rolling-replay?${query}`)

  const renderPoint = (point: ReplayPoint, date: string, method: string, key: string) =>
    <tr key={key}>
      <th scope="row">{date}</th>
      <td>{method}</td>
      <td>{formatNumber(point.depth_cm, 'см')} <small>({point.depth_type})</small></td>
      <td>{point.allowed_load_t === null ? 'нет данных' : formatNumber(point.allowed_load_t, 'т')}
        <small> ({point.allowed_load_type})</small></td>
      <td>{statusLabels[point.status] ?? point.status}</td>
      <td>{point.delivery_risk.status === 'few_errors'
        ? `мало данных (n=${point.delivery_risk.n})`
        : point.delivery_risk.status === 'threshold_unknown'
          ? 'нет данных: запас под килем не задан'
          : point.delivery_risk.probability === null
            ? 'нет данных'
            : <>{formatNumber(point.delivery_risk.probability * 100, '%')} (модель, n={point.delivery_risk.n})
              <small> · {point.delivery_risk.type}; порог {formatNumber(point.delivery_risk.threshold_depth_cm, 'см')} ({point.delivery_risk.threshold_type})</small></>}</td>
    </tr>

  return <section className="panel hydro-panel" aria-label="Реплей глубины РЕЧ-22">
    <div className="geo-panel-heading">
      <div>
        <h2 className="panel-title">Решение на дату D · глубины коридора</h2>
        <p className="geo-caption">В расчёте используются только бюллетени РЕЧ-22 с датой не позже D.</p>
        <p className="geo-caption">Конкретные поставки на эти даты не заданы: оценки относятся к модельным датам рейса D+h, а не к фактическому плану перевозок.</p>
      </div>
    </div>
    <div className="hydro-filters">
      <label className="field">Сегодня = дата D
        <input aria-label="Сегодня = дата D" type="range" min="15" max="30" step="1" value={day}
          onChange={event => setDay(Number(event.target.value))} />
        <output>{decisionDate}</output>
      </label>
      <label className="field">Класс судна
        <select aria-label="Класс судна" value={vesselClass}
          onChange={event => {
            const value = event.target.value
            if (value === 'demo-main' || value === 'tz-empty' || value === 'tz-loaded') {
              onVesselClassChange(value)
            }
          }}>
          {(Object.keys(vesselLabels) as VesselClass[]).map(value =>
            <option key={value} value={value}>{vesselLabels[value]}</option>)}
        </select>
      </label>
      <span className="tag">{vesselClass === 'demo-main' ? 'синтетика' : 'ТЗ · ориентир'}</span>
      <label className="field">
        <input type="checkbox" checked={showAfter} onChange={event => setShowAfter(event.target.checked)} />
        Показать, что было потом
      </label>
    </div>
    {replay.isPending && <p role="status">Загружаем реплей глубин…</p>}
    {replay.isError && <p className="notice tone-bad" role="alert">Не удалось загрузить реплей РЕЧ-22.</p>}
    {replay.data && <>
      <p className="hydro-note">
        Текущая глубина на {replay.data.current.date}: {formatNumber(replay.data.current.depth_cm, 'см')} (факт).
        Допустимая загрузка: {replay.data.current.allowed_load_t === null
          ? 'нет данных' : <>{formatNumber(replay.data.current.allowed_load_t, 'т')} ({replay.data.current.allowed_load_type})</>}.
        Статус: {statusLabels[replay.data.current.status] ?? replay.data.current.status}.
      </p>
      <p className="hydro-note">
        {replay.data.first_closure_date
          ? `Закрытие подтверждено с ${replay.data.first_closure_date} (по данным не позже D).`
          : 'Закрытие по доступным данным до D не зафиксировано.'}
        {replay.data.first_load_restriction_date &&
          ` Ограничение загрузки демо-судна с ${replay.data.first_load_restriction_date} (модель).`}
      </p>
      <div className="hydro-table"><table aria-label="Ограничения по бюллетеням не позже D">
        <thead><tr><th>Дата бюллетеня</th><th>Глубина коридора, см (факт)</th><th>Допустимая загрузка</th><th>Статус</th></tr></thead>
        <tbody>{replay.data.rows.map(row => <tr key={row.bulletin_date}>
          <th scope="row">{row.bulletin_date}</th><td>{formatNumber(row.corridor_depth_cm, 'см')}</td>
          <td>{row.capacity_t === null ? 'нет данных' : formatNumber(row.capacity_t, 'т')}
            <small> ({row.capacity_type})</small></td>
          <td>{statusLabels[row.status] ?? row.status}</td>
        </tr>)}</tbody>
      </table></div>
      {replay.data.training_through !== decisionDate && <p className="hydro-note">
        Последний доступный бюллетень датирован {replay.data.training_through}; глубина на дату D отсутствует.
      </p>}
      <div className="hydro-table"><table aria-label="Прогноз глубины и допустимой загрузки">
        <thead><tr><th>Дата рейса</th><th>Модель</th><th>Глубина</th><th>Допустимая загрузка</th><th>Статус</th><th>P(глубина ниже осадки + запас)</th></tr></thead>
        <tbody>{replay.data.forecasts.map((point, index) => renderPoint(
          point,
          point.target_date ?? '',
          `${point.method === 'trend' ? 'Trend' : 'Persistence'} · горизонт ${point.horizon_days} сут.` +
            (point.fallback_to_persistence ? ' · fallback Persistence (мало бюллетеней)' : ''),
          `${point.method}-${point.horizon_days}-${index}`,
        ))}</tbody>
      </table></div>
      {showAfter && replay.data.future_facts.length > 0 && <div className="hydro-table" style={{opacity: 0.45}}>
        <table aria-label="Фактические глубины после даты решения">
          <thead><tr><th>Дата</th><th>Тип</th><th>Глубина</th><th>Допустимая загрузка</th><th>Статус</th></tr></thead>
          <tbody>{replay.data.future_facts.map(point => <tr key={point.date}>
            <th scope="row">{point.date}</th><td>Факт после D</td>
            <td>{formatNumber(point.depth_cm, 'см')}</td>
            <td>{point.allowed_load_t === null ? 'нет данных' : formatNumber(point.allowed_load_t, 'т')}
              <small> ({point.allowed_load_type})</small></td>
            <td>{statusLabels[point.status] ?? point.status}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      <p className="hydro-note">{replay.data.timezone_note}</p>
    </>}
  </section>
}
