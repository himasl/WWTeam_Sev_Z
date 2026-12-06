import { useState } from 'react'
import {
  CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { formatDate, formatNumber, useApiQuery } from './workspace'

type HistoryPoint = {
  bulletin_date: string
  published_date: string
  sounding_location: string
  depth_relation: '=' | '>'
  depth_cm: number
  width_m: number
  source_pdf_url: string
  source_pdf_sha256: string
}
type ForecastPoint = {
  method: 'persistence' | 'trend'
  horizon_days: number
  target_date: string
  status: string
  depth_cm: number | null
  fallback_to_persistence: boolean
  uncertainty_margin_cm: number | null
  margin_status: string
  margin_sample_count: number
  planning_lower_depth_cm: number | null
}
type Trajectory = {
  as_of: string
  selected_reach: string
  reach_label: string
  history: HistoryPoint[]
  known_through: string | null
  forecasts: ForecastPoint[]
  quality_metrics: {
    method: 'persistence' | 'trend'
    horizon_days: number
    sample_count: number
    mae_cm: number | null
    rmse_cm: number | null
    bias_cm_predicted_minus_actual: number | null
    scope: string
  }[]
  data_provenance: {
    source: string
    data_range: [string, string] | null
    archive_scope: string
    model_metrics_are_operationally_validated: false
  }
  quality: string
  depth_note: string
  margin_note: string
  operationally_authorized: false
}
type ChartRow = {
  day: string
  measured: number | null
  lowerBound: number | null
  persistence: number | null
  trend: number | null
}

const REACHES = [
  ['batagay-adycha', 'Батагай — устье р. Адыча'],
  ['adycha-ust-kuyga', 'устье р. Адыча — Усть-Куйга'],
  ['ust-kuyga-severny', 'Усть-Куйга — Северный'],
  ['severny-nizhneyansk', 'Северный — Нижнеянск'],
  ['nizhneyansk-udey', 'Нижнеянск — Уэдей'],
  ['udey-yana-gulf', 'Уэдей — залив Янский'],
] as const

const rows = <T,>(value: unknown): T[] => Array.isArray(value) ? value as T[] : []
const text = (value: unknown) => typeof value === 'string' ? value : ''
const methodLabel = (method: string) => method === 'trend' ? 'Trend' : 'Persistence'
const dayLabel = (value: string) => value.slice(8, 10) + '.' + value.slice(5, 7)

function chartRows(history: HistoryPoint[], forecasts: ForecastPoint[], robust: boolean): ChartRow[] {
  const points = new Map<string, ChartRow>()
  for (const row of history) {
    points.set(row.bulletin_date, {
      day: row.bulletin_date,
      measured: row.depth_relation === '=' ? row.depth_cm : null,
      lowerBound: row.depth_relation === '>' ? row.depth_cm : null,
      persistence: null,
      trend: null,
    })
  }
  for (const row of forecasts) {
    if (row.status !== 'available' || row.depth_cm === null) continue
    const point = points.get(row.target_date) ?? {
      day: row.target_date, measured: null, lowerBound: null, persistence: null, trend: null,
    }
    point[row.method] = robust ? row.planning_lower_depth_cm : row.depth_cm
    points.set(row.target_date, point)
  }
  return [...points.values()].sort((a, b) => a.day.localeCompare(b.day))
}

function sourceUrl(value: unknown) {
  try {
    const parsed = new URL(text(value))
    return parsed.protocol === 'https:' && !parsed.username && !parsed.password ? parsed.href : null
  } catch {
    return null
  }
}

export function ExtendedSeasonDepth() {
  const [reach, setReach] = useState('ust-kuyga-severny')
  const [asOf, setAsOf] = useState('2026-09-30')
  const [horizonDays, setHorizonDays] = useState(3)
  const [robust, setRobust] = useState(false)
  const query = new URLSearchParams({
    reach_id: reach,
    as_of: asOf,
    horizon_days: String(horizonDays),
  })
  const request = useApiQuery<Trajectory>(`/stage93/extended-depth-trajectory?${query}`)
  const data = request.data
  const history = rows<HistoryPoint>(data?.history)
  const forecasts = rows<ForecastPoint>(data?.forecasts)
  const chart = chartRows(history, forecasts, robust)
  const qualityMetrics = rows<Trajectory['quality_metrics'][number]>(data?.quality_metrics)

  return <section className="panel hydro-panel" aria-label="Глубины РЕЧ-22 за навигационный сезон">
    <div className="geo-panel-heading">
      <div>
        <h2 className="panel-title">РЕЧ-22 · полный архив доступных глубин 2026</h2>
        <p className="geo-caption">Срез D использует только бюллетени, опубликованные не позже D.</p>
      </div>
    </div>
    <div className="hydro-filters">
      <label className="field">Плечо
        <select aria-label="Плечо РЕЧ-22" value={reach} onChange={event => setReach(event.target.value)}>
          {REACHES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </label>
      <label className="field">Дата решения D
        <input aria-label="Дата решения D" type="date" min="2026-05-27" max="2026-10-11"
          value={asOf} onChange={event => setAsOf(event.target.value)} />
      </label>
      <label className="field">Горизонт
        <select aria-label="Горизонт прогноза" value={horizonDays}
          onChange={event => setHorizonDays(Number(event.target.value))}>
          {[1, 2, 3].map(days => <option key={days} value={days}>до D+{days}</option>)}
        </select>
      </label>
      <label className="field">
        <input aria-label="Robust: нижняя оценка" type="checkbox" checked={robust}
          onChange={event => setRobust(event.target.checked)} />
        Robust · forecast − маржа
      </label>
      <span className="tag">Архив · не эксплуатационная валидация</span>
    </div>
    {request.isPending && <p role="status">Загружаем архив глубин…</p>}
    {request.isError && <p className="notice tone-bad" role="alert">Архив глубин недоступен.</p>}
    {data && <>
      <p className="hydro-note">
        {data.reach_label}: доступно {history.length} записей по D;
        последняя публикация {data.known_through ? formatDate(data.known_through) : 'нет данных'}.
        Отметки `&gt; N` остаются нижними границами и не выдаются за точные значения.
      </p>
      {chart.length > 0
        ? <figure className="hydro-chart" aria-label="Архив глубин и краткосрочные прогнозы">
          <figcaption>Глубина, см · точные промеры и прогнозы</figcaption>
          <div className="hydro-chart-frame">
            <ResponsiveContainer width="100%" height={260} minWidth={0}>
              <ComposedChart data={chart} margin={{top: 14, left: -12, right: 14, bottom: 1}}>
                <CartesianGrid vertical={false} stroke="var(--border, #dce5df)" strokeDasharray="3 4" />
                <XAxis dataKey="day" tickFormatter={dayLabel} tickLine={false} axisLine={false} minTickGap={18} />
                <YAxis domain={['auto', 'auto']} tickLine={false} axisLine={false} allowDecimals={false} />
                <Tooltip labelFormatter={value => formatDate(value)}
                  formatter={(value, name) => [formatNumber(value, 'см'), name]} />
                <Legend />
                <Line dataKey="measured" name="Опубликованная точная глубина"
                  stroke="#286484" strokeWidth={2} dot={{r: 2}} connectNulls={false} isAnimationActive={false} />
                <Line dataKey="lowerBound" name="Нижняя граница (> N см)"
                  stroke="#6b7280" strokeDasharray="3 3" strokeWidth={2}
                  dot={{r: 4}} connectNulls={false} isAnimationActive={false} />
                <Line dataKey="persistence" name={robust ? 'Persistence · lower estimate' : 'Persistence'}
                  stroke="#ca7e23" strokeWidth={2} dot={{r: 4}} connectNulls={false} isAnimationActive={false} />
                <Line dataKey="trend" name={robust ? 'Trend · lower estimate' : 'Trend'}
                  stroke="#267655" strokeWidth={2} dot={{r: 4}} connectNulls={false} isAnimationActive={false} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        </figure>
        : <p className="hydro-empty">Нет глубин или прогнозов для выбранного плеча к этой дате.</p>}
      <p className="hydro-note">
        Для строк «свыше N см» точка N на графике — нижняя граница, не точное измерение.
        {robust ? ' Выбраны нижние планировочные оценки прогноза.' : ' Показаны точечные прогнозы глубины.'}
      </p>
      <div className="hydro-table">
        <table aria-label="Прогноз глубины и односторонний запас ошибки">
          <thead><tr><th>Дата рейса</th><th>Модель</th><th>Прогноз, см</th>
            <th>Маржа ошибки, см</th><th>Нижняя оценка, см</th><th>Основание</th></tr></thead>
          <tbody>{forecasts.map(row => <tr key={`${row.method}-${row.horizon_days}`}>
            <th scope="row">{formatDate(row.target_date)}</th>
            <td>{methodLabel(row.method)} · D+{row.horizon_days}
              {row.fallback_to_persistence ? ' · fallback Persistence' : ''}</td>
            <td>{row.depth_cm === null ? 'нет данных' : formatNumber(row.depth_cm, 'см')}</td>
            <td>{row.uncertainty_margin_cm === null ? 'недостаточно истории'
              : `${formatNumber(row.uncertainty_margin_cm, 'см')} (n=${row.margin_sample_count})`}</td>
            <td>{row.planning_lower_depth_cm === null ? 'нет данных'
              : formatNumber(row.planning_lower_depth_cm, 'см')}</td>
            <td>{row.margin_status === 'estimated' ? 'q90 прежних ошибок' : 'нет калибровки'}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <div className="hydro-table">
        <table aria-label="Метрики прогноза глубины за сезон">
          <thead><tr><th>Метод · полный сезон</th><th>Горизонт</th><th>n</th>
            <th>MAE, см</th><th>RMSE, см</th><th>Bias, см</th></tr></thead>
          <tbody>{qualityMetrics.filter(row => row.horizon_days === horizonDays).map(row =>
            <tr key={`${row.method}-${row.horizon_days}`}>
              <th scope="row">{methodLabel(row.method)}</th>
              <td>D+{row.horizon_days}</td><td>{row.sample_count}</td>
              <td>{row.mae_cm === null ? 'нет данных' : formatNumber(row.mae_cm, 'см')}</td>
              <td>{row.rmse_cm === null ? 'нет данных' : formatNumber(row.rmse_cm, 'см')}</td>
              <td>{row.bias_cm_predicted_minus_actual === null
                ? 'нет данных' : formatNumber(row.bias_cm_predicted_minus_actual, 'см')}</td>
            </tr>)}</tbody>
        </table>
      </div>
      <p className="hydro-note">
        Источник: {data?.data_provenance.source ?? 'нет данных'}; период архива {
          data?.data_provenance.data_range
            ? `${formatDate(data.data_provenance.data_range[0])} — ${formatDate(data.data_provenance.data_range[1])}`
            : 'нет данных'
        }. Метрики — сезонная псевдоретроспектива и не используются как эксплуатационная валидация.
      </p>
      <p className="hydro-note">{data.depth_note} {data.margin_note}</p>
      <p className="hydro-note">
        Один сезон РЕЧ-22 — короткая псевдоретроспектива, не независимая эксплуатационная проверка.
        Маржа прогноза не включает физический запас под килем; осадка судна и безопасность всего транзита здесь не подтверждаются.
      </p>
      <details>
        <summary>Последние опубликованные промеры и источники (до 14 строк)</summary>
        <div className="hydro-table"><table aria-label="Последние глубины из бюллетеней">
          <thead><tr><th>Дата бюллетеня</th><th>Перекат / место промера</th>
            <th>Глубина, см</th><th>Ширина, м</th><th>Источник</th></tr></thead>
          <tbody>{history.slice(-14).reverse().map(row => {
            const href = sourceUrl(row.source_pdf_url)
            return <tr key={row.bulletin_date}>
              <th scope="row">{formatDate(row.bulletin_date)}</th>
              <td>{row.sounding_location || 'нет названия в записи'}</td>
              <td>{row.depth_relation === '>' ? '> ' : ''}{formatNumber(row.depth_cm, 'см')}</td>
              <td>{formatNumber(row.width_m, 'м')}</td>
              <td>{href ? <>
                <a href={href} target="_blank" rel="noreferrer">PDF РЕЧ-22</a>
                <small title={row.source_pdf_sha256}>SHA-256 {row.source_pdf_sha256.slice(0, 12)}…</small>
              </> : 'нет ссылки'}</td>
            </tr>
          })}</tbody>
        </table></div>
      </details>
      {data.operationally_authorized === false && <p className="hydro-note">
        Только исследовательский архив; расчёт не разрешает выполнение рейса.
      </p>}
    </>}
  </section>
}
