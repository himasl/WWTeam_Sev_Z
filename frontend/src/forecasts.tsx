import { useId, useState } from 'react'
import { ArrowUpRight, CalendarClock, CircleAlert, Droplets, Gauge, Snowflake, Waves } from 'lucide-react'
import {
  CartesianGrid, ComposedChart, ErrorBar, Legend, Line, ReferenceLine, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from 'recharts'
import { Link } from 'react-router-dom'
import { object, type Schema } from './api'
import { formatDate, formatNumber, url, useApiQuery, useWorkspace } from './workspace'
import './geo-forecast.css'

type Data = Record<string, unknown>
type Snapshot = {id: string; context: Data}
type Quality = { model: string; n: number; mae: number; rmse: number | null }
type ChartPoint = {
  day: string
  measured: number | null
  forecast: number | null
  spread: [number, number] | null
}

const HORIZONS = [1, 3, 5, 7] as const
const MODELS: Record<string, string> = {
  persistence: 'Сохранение уровня',
  local_drift: 'Локальный тренд',
  drift: 'Локальный тренд',
  trend: 'Локальный тренд',
  ridge: 'Ridge',
  ridge_ar: 'Ridge',
  ridge_residual: 'Ridge',
}
const STATUS: Record<string, string> = {
  available: 'Доступен',
  forecast: 'Доступен',
  archive_replay: 'Архивный срез',
  stale: 'Данные устарели',
  stale_latest_observation: 'Последнее наблюдение устарело',
  expired: 'Срок прогноза истёк',
  unavailable: 'Прогноз недоступен',
  unknown: 'Не определено',
  unverified: 'Не подтверждено',
  insufficient_data: 'Недостаточно данных',
  insufficient_features_or_fit: 'Недостаточно признаков или модель не обучена',
  insufficient_comparable_seasons: 'Недостаточно сопоставимых сезонов',
  insufficient_labels: 'Недостаточно подтверждённых исходов',
  insufficient_movement_history: 'Недостаточно истории движения',
  external_forecast_available: 'Опубликован внешний прогноз',
  published_external_forecast: 'Опубликован внешний прогноз',
  observed_reported: 'Опубликовано наблюдение',
  observed_between_reports: 'Событие между публикациями',
  observed_state: 'Опубликовано наблюдение',
  observed_state_secondary: 'Наблюдение по вторичному источнику',
  observed_selected_extreme: 'Отдельное наблюдение',
}
const REASONS: Record<string, string> = {
  series_missing: 'Для указанного гидропоста и источника нет ряда наблюдений.',
  no_matching_series: 'Не найден ряд с выбранным гидропостом, источником, датумом и единицами.',
  no_observation_available: 'К дате среза наблюдения не опубликованы.',
  missing_as_of_observation: 'К дате среза нет свежего наблюдения.',
  historical_series_unavailable_at_cut: 'На дату среза исторический прогноз недоступен.',
  insufficient_recent_features: 'Недостаточно недавних наблюдений для выбранной модели.',
  no_applicable_model: 'Нет применимой версии выбранной модели для этого среза.',
  no_visible_observation: 'К дате среза наблюдения не опубликованы.',
  datum_mismatch: 'Датум ряда не совпадает с выбранным датумом.',
  unit_mismatch: 'Единицы ряда не совпадают с выбранными единицами.',
  latest_observation_stale: 'Для даты среза нет свежего наблюдения.',
  insufficient_features_or_fit: STATUS.insufficient_features_or_fit,
}
const ICE_EVENTS: Record<string, string> = {
  drifting_ice: 'Дрейфующий лёд',
  breakup_start: 'Начало ледохода',
  river_ice_breakup: 'Ледоход',
  ice_clearance: 'Очищение ото льда',
  ice_cover_present: 'Ледяной покров',
  early_autumn_ice_phenomena: 'Первые осенние ледовые явления',
}
const PROVENANCE: Record<string, string> = {
  OBSERVED_PUBLIC: 'Публичные наблюдения',
  OBSERVED_PRIVATE: 'Закрытые наблюдения профиля',
  SYNTHETIC: 'Синтетические данные',
}

const text = (value: unknown) => typeof value === 'string' ? value : ''
const numeric = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value : null
const entries = (value: unknown) => Array.isArray(value) ? value.map(object) : []
const modelName = (id: string) => MODELS[id] ?? id
const statusName = (value: unknown) => STATUS[text(value)] ?? (text(value) || 'Нет данных')
const isoDay = (value: unknown) => /^\d{4}-\d{2}-\d{2}$/.test(text(value)) ? text(value) : ''
const calendarDay = (value: unknown) => isoDay(text(value).slice(0, 10))
const dayLabel = (day: string) => /^\d{4}-\d{2}-\d{2}$/.test(day) ? day.slice(8) + '.' + day.slice(5, 7) : day
const isAvailable = (value: unknown) => value === 'available' || value === 'forecast'

function dateQuery(path: string, day: string) {
  return `${path}?as_of=${url(day)}`
}

function externalLink(value: unknown) {
  try {
    const link = new URL(text(value))
    return link.protocol === 'https:' && !link.username && !link.password ? link.href : null
  } catch {
    return null
  }
}

function Source({ link, children }: { link: unknown; children: string }) {
  const href = externalLink(link)
  return href ? <a href={href} target="_blank" rel="noreferrer">{children}</a> : <span>{children}</span>
}

function dateRange(first: unknown, last: unknown) {
  const start = isoDay(first)
  const end = isoDay(last)
  return start && start !== end ? `${formatDate(start)} — ${formatDate(end)}` : formatDate(end || start)
}

function daysBetween(first: string, last: string): string[] {
  const days = []
  const cursor = new Date(first + 'T00:00:00Z')
  const end = new Date(last + 'T00:00:00Z')
  while (cursor <= end && days.length < 45) {
    days.push(cursor.toISOString().slice(0, 10))
    cursor.setUTCDate(cursor.getUTCDate() + 1)
  }
  return days
}

function priorDate(day: string, offset: number) {
  const value = new Date(day + 'T00:00:00Z')
  if (!Number.isFinite(value.valueOf())) return day
  value.setUTCDate(value.getUTCDate() - offset)
  return value.toISOString().slice(0, 10)
}

function chartRows(cut: string, observed: Map<string, number>, forecast: Data): ChartPoint[] {
  if (!isoDay(cut)) return []
  const valid = isAvailable(forecast.status) ? isoDay(forecast.valid_time) : ''
  const point = valid ? numeric(forecast.point) : null
  const interval = object(forecast.interval)
  const lower = numeric(interval.lower)
  const upper = numeric(interval.upper)
  const bounds: [number, number] | null = point !== null && lower !== null && upper !== null
    && lower <= point && upper >= point ? [point - lower, upper - point] : null
  return daysBetween(priorDate(cut, 13), valid && valid >= cut ? valid : cut).map(day => ({
    day,
    measured: day <= cut ? observed.get(day) ?? null : null,
    forecast: day === valid ? point : null,
    spread: day === valid ? bounds : null,
  }))
}

function collectObservations(cut: string, namedStation: string, rows: unknown, archivedStation: Data) {
  const measurements = new Map<string, number>()
  const publishedByDay = new Map<string, string>()
  for (const row of entries(rows)) {
    const day = isoDay(row.observation_date)
    const published = isoDay(row.published_date)
    const level = numeric(row.level_raw) ?? (/^-?\d+(?:\.\d+)?$/.test(text(row.level_raw)) ? Number(row.level_raw) : null)
    if (row.station === namedStation && row.unit === 'cm' && day && published && day <= cut
      && published <= cut && level !== null && Number.isFinite(level) && published >= (publishedByDay.get(day) ?? '')) {
      measurements.set(day, level)
      publishedByDay.set(day, published)
    }
  }
  const daily = object(object(archivedStation.rolling_backtest)['1'])
  for (const row of entries(daily.predictions)) {
    const day = isoDay(row.target)
    const level = numeric(row.observed_target_cm)
    if (day && day <= cut && level !== null && !measurements.has(day)) measurements.set(day, level)
  }
  const latest = isoDay(archivedStation.last_observed)
  const level = numeric(archivedStation.latest_level_cm)
  if (latest && latest <= cut && level !== null && !measurements.has(latest)) measurements.set(latest, level)
  return measurements
}

function matchedComparison(value: unknown) {
  const cohort = object(value)
  const n = numeric(cohort.n ?? cohort.common_n ?? cohort.common_dates)
  if (n === null || n < 1) return []
  return Object.entries(object(cohort.metrics)).flatMap(([model, raw]): Quality[] => {
    const row = object(raw)
    const sample = numeric(row.n) ?? n
    const mae = numeric(row.mae)
    return sample === n && mae !== null ? [{model, n, mae, rmse: numeric(row.rmse)}] : []
  })
}

function availableModels(items: Data[], baseline: string) {
  return Array.from(new Set([baseline, ...items.map(item => text(item.model_id)).filter(Boolean)]))
}

function ForecastChart({ rows, cut, compact }: { rows: ChartPoint[]; cut: string; compact: boolean }) {
  const id = useId()
  const observed = rows.some(row => row.measured !== null)
  const forecast = rows.some(row => row.forecast !== null)
  if (!observed && !forecast) return <div className="hydro-empty"><Waves size={22} /> Нет значений для построения графика.</div>
  return (
    <figure className="hydro-chart" aria-labelledby={id}>
      <figcaption id={id}>Уровень воды, см над нулём гидропоста</figcaption>
      <div className="hydro-chart-frame">
        <ResponsiveContainer width="100%" height={compact ? 162 : 260} minWidth={0}>
          <ComposedChart data={rows} margin={{top: 14, left: -12, right: 14, bottom: 1}} accessibilityLayer>
            <CartesianGrid vertical={false} stroke="var(--border, #dce5df)" strokeDasharray="3 4" />
            <XAxis dataKey="day" tickFormatter={dayLabel} tickLine={false} axisLine={false} minTickGap={18} />
            <YAxis domain={['auto', 'auto']} tickLine={false} axisLine={false} allowDecimals={false} />
            <Tooltip
              labelFormatter={value => formatDate(value)}
              formatter={(value, name) => [formatNumber(value, 'см'), name]}
              contentStyle={{borderRadius: 10, borderColor: 'var(--border, #dce5df)', fontSize: 12}}
            />
            <Legend iconType="plainline" />
            <ReferenceLine x={cut} stroke="#5d7169" strokeDasharray="4 3"
              label={compact ? undefined : {value: 'Срез', position: 'insideTopRight', fontSize: 11, fill: '#52615a'}} />
            {observed && <Line type="linear" dataKey="measured" name="Наблюдения" stroke="#286484" strokeWidth={2}
              dot={{r: 2}} connectNulls={false} isAnimationActive={false} />}
            {forecast && <Line dataKey="forecast" name="Прогноз" stroke="#267655" strokeWidth={2.5}
              dot={{r: 5, fill: '#267655', strokeWidth: 1}} connectNulls={false} isAnimationActive={false}>
              {rows.some(row => row.spread) && <ErrorBar dataKey="spread" width={5} strokeWidth={1.6} stroke="#267655" isAnimationActive={false} />}
            </Line>}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </figure>
  )
}

function AdditionalEvidence({ hardened, legacy, station, cut, consequences }: {
  hardened: Schema['HardenedForecast'] | undefined; legacy: boolean; station: string; cut: string; consequences?: Data
}) {
  const navigation = object(hardened?.navigation)
  const ice = object(hardened?.ice)
  const eta = object(hardened?.eta)
  const risk = object(hardened?.risk)
  const restrictions = entries(navigation.published_evidence).filter(row => row.kind === 'published_draft_restriction'
    && isoDay(row.published_date) && text(row.published_date) <= cut)
  const iceEvents = entries(ice.dated_evidence)
    .filter(row => row.station_id === station || text(row.station_id).split(' — ').includes(station))
    .filter(row => isoDay(row.available_at) && text(row.available_at) <= cut)
    .sort((a, b) => text(b.available_at).localeCompare(text(a.available_at)))
    .slice(0, 3)
  const scenarios = Object.entries(object(consequences?.weights)).filter(([, weight]) => numeric(weight) !== null)
  const recipients = Object.entries(object(consequences?.recipients)).map(([id, value]) => ({id, details: object(value)}))
  return (
    <div className="hydro-evidence">
      <article className="hydro-evidence-card">
        <h3><Snowflake size={17} /> Ледовые условия</h3>
        <div className="hydro-state">{statusName(ice.status)}</div>
        <p>{legacy ? statusName(ice.model_status) : 'Нет данных о льде.'}</p>
        {iceEvents.length > 0 && <ul>
          {iceEvents.map((row, i) => <li key={i}>
            <Source link={row.source}>{ICE_EVENTS[text(row.event)] || 'Ледовое свидетельство'}</Source>
            {' · '}{dateRange(row.valid_from, row.valid_time)} · {statusName(row.status)}
          </li>)}
        </ul>}
      </article>
      <article className="hydro-evidence-card">
        <h3><CircleAlert size={17} /> Опубликованные ограничения</h3>
        {restrictions.length > 0 ? <ul>
          {restrictions.map((row, i) => <li key={i}>
            <Source link={row.source}>{text(row.reach) || 'Бюллетень'}</Source>
            {' · '}{formatDate(row.published_date)}
            {numeric(row.maximum_draft_cm) !== null
              ? <> · осадка до {formatNumber(row.maximum_draft_cm, 'см')}</>
              : ' · числовой предел осадки не опубликован'}
            {row.effective_from && !row.effective_to ? ' · дата окончания не указана' : null}
          </li>)}
        </ul> : <p>В доступных публикациях ограничений на эту дату нет.</p>}
      </article>
      <article className="hydro-evidence-card">
        <h3><Waves size={17} /> Навигационное окно</h3>
        <div className="hydro-state">{statusName(navigation.status)}</div>
        <p>Нужны сведения о глубине и действующих ограничениях.</p>
      </article>
      <article className="hydro-evidence-card">
        <h3><CalendarClock size={17} /> Время прибытия</h3>
        <div className="hydro-state">{statusName(eta.status)}</div>
        <p>Оценка по расчёту, модельные сутки.</p>
        {recipients.length > 0 && <ul>
          {recipients.flatMap(({ id, details }) => {
            const delivery = object(details.delivery_eta)
            return Object.entries(object(delivery.by_scenario)).map(([scenario, value]) => {
              const etaRange = object(value)
              const first = numeric(etaRange.first_day)
              const last = numeric(etaRange.last_day)
              const range = typeof first === 'number' && typeof last === 'number'
                ? first === last ? String(first) : `${first}–${last}`
                : etaRange.first_day === null ? 'в этой ветви нет доставки' : 'прибытие не рассчитано'
              return <li key={id + ':' + scenario}>{id} · {scenario} · {range}</li>
            })
          })}
        </ul>}
      </article>
      <article className="hydro-evidence-card">
        <h3><Gauge size={17} /> Риск поставки</h3>
        <div className="hydro-state">{statusName(risk.status)}</div>
        <p>Вероятность срыва не подтверждена.</p>
        {scenarios.length > 0 && <>
          <p>Оценка зависит от весов сценариев.</p>
          <ul>{scenarios.map(([id, weight]) => <li key={id}>{id} · вес {formatNumber(weight)}</li>)}</ul>
          {recipients.length > 0 && <ul>{recipients.flatMap(({ id, details }) => {
            const probability = numeric(object(details.delivery_deadline).probability)
            return probability === null ? [] : [<li key={id}>{id} · риск нарушения срока {formatNumber(probability * 100, '%')}</li>]
          })}</ul>}
        </>}
      </article>
    </div>
  )
}

export function Forecasts({ compact = false }: { compact?: boolean }) {
  const { context, corridor, runId } = useWorkspace()
  const legacy = context.legacy_yana
  const [cutInput, setCutInput] = useState('')
  const [stationChoice, setStationChoice] = useState('')
  const [sourceChoice, setSourceChoice] = useState('')
  const [horizon, setHorizon] = useState<number>(1)
  const [modelChoice, setModelChoice] = useState('persistence')

  const stationQuery = useApiQuery<Schema['StationList']>('/stations')
  const base = useApiQuery<Schema['ForecastProducts'] | Schema['ProfileForecasts']>('/forecast-products')
  const pinned = useApiQuery<Schema['ForecastResponse']>(corridor.forecast_id ? `/forecasts/${url(corridor.forecast_id)}` : null)
  const pinnedMatches = !!corridor.forecast_id && pinned.data?.forecast_id === corridor.forecast_id
  const pinnedForecast = pinnedMatches ? object(pinned.data?.forecast) : {}
  const archiveCut = isoDay(base.data?.as_of)
  const pinnedCut = isoDay(pinnedForecast.as_of)
  const pinnedArchive = pinnedForecast.status === 'archive_replay'
    || (pinnedForecast.schema === 'zavoz.forecast-products.v1' && (!archiveCut || pinnedCut <= archiveCut))
  const defaultCut = legacy ? (pinnedArchive && pinnedCut) || archiveCut
    : pinnedCut || archiveCut || calendarDay(corridor.as_of)
  const cut = isoDay(cutInput) || defaultCut
  const allStations = stationQuery.data?.items ?? []
  const stations = Array.from(new Map(allStations.map(item => [item.station_id, item.label])))
  const stationId = allStations.some(item => item.station_id === stationChoice) ? stationChoice : stations[0]?.[0]
  const sources = allStations.filter(item => item.station_id === stationId)
  const selectedStation = sources.find(item => item.source_id === sourceChoice) ?? sources[0]

  const asOfProducts = useApiQuery<Schema['ForecastProducts'] | Schema['ProfileForecasts']>(
    cut && cut !== base.data?.as_of && (legacy || !compact) ? dateQuery('/forecast-products', cut) : null)
  const hardening = useApiQuery<Schema['HardenedForecast']>(
    legacy && cut ? dateQuery('/forecast-products/hardened', cut) : null)
  const registry = useApiQuery<Schema['RegistryResponse']>(
    cut && !compact ? dateQuery('/forecast-registry', cut) : null)
  const archive = useApiQuery<Schema['ForecastResponse']>(
    legacy && cut ? dateQuery('/forecasts', cut) : null)
  const observedSnapshot = useApiQuery<Snapshot>(
    legacy && corridor.snapshot_id ? `/snapshots/${url(corridor.snapshot_id)}` : null)

  const currentBundle = base.data?.as_of === cut ? base.data : asOfProducts.data?.as_of === cut ? asOfProducts.data : undefined
  const hardened = hardening.data?.bundle.as_of === cut ? hardening.data : undefined
  const localProducts = (hardened?.bundle.products ?? currentBundle?.products ?? []).map(object)
  const registryItems = registry.data?.as_of === cut ? (registry.data?.items ?? []).map(object) : []
  const matches = (item: Data) => !!selectedStation && item.target === 'water_level'
    && item.horizon_days === horizon && item.unit === selectedStation.unit
    && (legacy ? item.station_id === selectedStation.label
      : item.station_id === stationId && item.source_id === selectedStation.source_id
        && item.vertical_datum === selectedStation.vertical_datum)
  const products = localProducts.filter(matches)
  const models = availableModels(registryItems.filter(matches), 'persistence')
  const model = models.includes(modelChoice) ? modelChoice : 'persistence'
  const selectedProduct = products.find(candidate => candidate.model_id === model)
  const portablePath = selectedStation && cut && (!compact || !legacy) ? '/forecast-selection?' + new URLSearchParams({
    station_id: selectedStation.station_id,
    source_id: selectedStation.source_id,
    target: 'water_level',
    vertical_datum: selectedStation.vertical_datum,
    unit: selectedStation.unit,
    horizon_days: String(horizon),
    as_of: cut,
    ...(model !== 'persistence' ? {model_id: model} : {}),
  }).toString() : null
  const portable = useApiQuery<Schema['PortableForecast']>(portablePath)
  const portableCurrent = portable.data && portable.data.as_of === cut && matches(object(portable.data)) ? portable.data : undefined
  const product = selectedProduct && legacy ? selectedProduct : object(portableCurrent)
  const archived = archive.data?.forecast.schema === 'zavoz.yana-navigation-forecast.v1'
    && archive.data.forecast.as_of === cut ? archive.data.forecast : undefined
  const archivedStation = object(archived?.stations[selectedStation?.label ?? ''])
  const observed = collectObservations(cut, selectedStation?.label ?? '',
    observedSnapshot.data?.id === corridor.snapshot_id ? observedSnapshot.data?.context.observations : undefined,
    archivedStation)
  const rows = chartRows(cut, observed, product)
  const shownObservations = rows.filter(row => row.measured !== null)
  const checking = stationQuery.isPending || base.isPending || (!!cut && (legacy
    ? hardening.isPending && !currentBundle : portable.isPending && !!portablePath))
  const error = stationQuery.isError || (base.isError && !cut) || (legacy ? hardening.isError && !currentBundle : portable.isError)
  const state = product.status ?? (selectedStation?.data_status === 'unavailable' ? 'unavailable'
    : model !== 'persistence' ? 'insufficient_features_or_fit' : archivedStation.status
      ?? currentBundle?.status ?? 'insufficient_data')
  const displayedPoint = isAvailable(product.status) ? numeric(product.point) : null
  const interval = object(product.interval)
  const comparison = legacy ? matchedComparison(object(object(archivedStation.rolling_backtest)[String(horizon)]).all_models)
    : matchedComparison(object(product.quality).comparison)
  const hardenedMetrics = legacy ? products.flatMap((item): Quality[] => {
    const info = object(item.quality)
    const n = numeric(info.common_n)
    const mae = numeric(info.common_mae)
    return n !== null && n > 0 && mae !== null
      ? [{model: text(item.model_id), n, mae, rmse: null}] : []
  }) : []
  const commonN = hardenedMetrics[0]?.n
  const hardenedCommon = hardenedMetrics.length > 1 && hardenedMetrics.every(row => row.n === commonN)
    ? hardenedMetrics : []
  const quality = !legacy ? comparison : hardenedCommon.length > 0 ? hardenedCommon : comparison
  const external = localProducts.filter(item => item.origin === 'published_external'
    && item.station_id === selectedStation?.label && item.target === 'water_level_window_minimum')
  const installed = pinnedCut
  const provenance = selectedStation?.provenance
  const fallback = object(product.fallback)
  const intervalAvailable = rows.some(row => row.spread !== null)
  const impact = useApiQuery<Schema['RunForecastImpact']>(
    !compact && runId ? `/runs/${url(runId)}/forecast-impact` : null, {retry: false})
  const consequences = impact.data?.snapshot_id === corridor.snapshot_id && impact.data?.forecast_id === corridor.forecast_id
    ? object(impact.data?.consequences) : undefined
  const actualModel = text(product.model_id)
  const reason = text(product.reason) || (fallback.used === true ? text(fallback.reason) : '')

  return (
    <section className={`panel hydro-panel ${compact ? 'hydro-panel-compact' : ''}`} aria-label={compact ? 'Прогноз уровня воды' : 'Прогнозы и риски'}>
      <div className="geo-panel-heading">
        <div>
          <h2 className="panel-title">Прогноз уровня воды</h2>
          <p className="geo-caption">
            {legacy ? 'Архив гидропостов Яны' : 'Синтетический перевозчик'}
            {cut && <> · срез {formatDate(cut)}</>}
          </p>
        </div>
        <div className="hydro-panel-actions">
          {displayedPoint !== null && <div className="hydro-point"><Droplets size={18} /> {formatNumber(displayedPoint, 'см')}</div>}
          {compact && <Link className="button geo-small-button" to="/forecasts"><ArrowUpRight size={14} /> Подробнее</Link>}
        </div>
      </div>
      {!compact && <div className="hydro-filters">
        <label className="hydro-field field">Гидропост
          <select aria-label="Гидропост" value={stationId ?? ''} disabled={stations.length === 0}
            onChange={event => { setStationChoice(event.target.value); setSourceChoice(''); setModelChoice('persistence') }}>
            {stations.length === 0 && <option value="">Нет гидропостов</option>}
            {stations.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </label>
        <label className="hydro-field field">Дата среза
          <input aria-label="Дата среза" type="date" value={cut} onChange={event => setCutInput(event.target.value)} />
        </label>
        <label className="hydro-field field">Горизонт
          <select aria-label="Горизонт" value={horizon}
            onChange={event => { setHorizon(Number(event.target.value)); setModelChoice('persistence') }}>
            {HORIZONS.map(days => <option key={days} value={days}>{days} {days === 1 ? 'сутки' : 'суток'}</option>)}
          </select>
        </label>
        <label className="hydro-field field">Источник
          <select aria-label="Источник" value={selectedStation?.source_id ?? ''} disabled={sources.length === 0}
            onChange={event => { setSourceChoice(event.target.value); setModelChoice('persistence') }}>
            {sources.length === 0 && <option value="">Нет источников</option>}
            {sources.map(source => <option key={source.source_id} value={source.source_id}>
              {source.source_id === 'rech22' ? 'РЕЧ-22' : source.source_id}
            </option>)}
          </select>
        </label>
        <label className="hydro-field field">Модель
          <select aria-label="Модель" value={model}
            onChange={event => setModelChoice(event.target.value)}>
            {models.map(id => <option key={id} value={id}>
              {modelName(id)}
            </option>)}
          </select>
        </label>
      </div>}
      {!compact && legacy && pinnedMatches && (
        <p className="hydro-pinned">Прогноз снимка: {statusName(pinnedForecast.status)}{installed && <> · {formatDate(installed)}</>}.
          {installed && installed !== cut && <> График построен на другую дату.</>}
        </p>
      )}
      {!compact && <div className="hydro-metadata">
        <span className="tag">{statusName(state)}</span>
        {provenance && <span>{PROVENANCE[provenance] ?? provenance}</span>}
        {selectedStation && <span>Датум {selectedStation.vertical_datum}</span>}
        {actualModel && <span>{modelName(actualModel)} · {text(product.model_version) || 'версия не указана'}</span>}
        {product.source ? <Source link={product.source}>Исходная публикация</Source> : null}
      </div>}
      {checking && <div className="hydro-empty" role="status">Загружаем прогноз…</div>}
      {!checking && error && <div className="hydro-empty" role="status">
        <CircleAlert size={18} /> Не удалось загрузить прогноз.
        <button className="button" type="button" onClick={() => {
          void stationQuery.refetch()
          void base.refetch()
          if (cut && legacy) void hardening.refetch()
          if (portablePath) void portable.refetch()
        }}>Повторить</button>
      </div>}
      {!checking && !error && <>
        {compact && <div className="hydro-compact-meta">
          <span>{selectedStation?.label ?? 'Нет гидропоста'}</span>
          <span>{statusName(state)}</span>
          {displayedPoint !== null && <span>+{horizon} {horizon === 1 ? 'сутки' : 'суток'}</span>}
        </div>}
        <ForecastChart rows={rows} cut={cut} compact={compact} />
        {(!compact || displayedPoint === null) && <p className="hydro-note">
          {reason && <>{REASONS[reason] ?? reason} </>}
          {fallback.used === true && <>Использован базовый прогноз. </>}
          {displayedPoint === null && <>{statusName(state)}. </>}
          {shownObservations.length === 0 && <>Ряд наблюдений для этого периода недоступен. </>}
          {!compact && legacy && <>Срез на конец дня публикации. </>}
          {!compact && shownObservations.length > 0 && <>
            Наблюдения {dateRange(shownObservations[0].day, shownObservations.at(-1)?.day)}. </>
          }
          {displayedPoint !== null && (!compact || intervalAvailable) && (intervalAvailable
            ? <>Прогноз на {formatDate(product.valid_time)}, эмпирический интервал {formatNumber(interval.lower)}–{formatNumber(interval.upper, 'см')}.</>
            : <>Прогноз на {formatDate(product.valid_time)}. Интервал не опубликован.</>)}
        </p>}
      </>}
      {!compact && <>
        {external.length > 0 && <article className="hydro-evidence-card hydro-external">
          <h3>Внешний прогноз минимума за период</h3>
          <ul>{external.map(item => <li key={text(item.model_id) + text(item.valid_time)}>
            <Source link={item.source}>{dateRange(item.valid_from, item.valid_time)}</Source>
            {' · '}{formatNumber(item.point, 'см')} · {statusName(item.status)}.
            Публикация {formatDate(item.available_at)}.
          </li>)}</ul>
        </article>}
        <article className="hydro-evidence-card hydro-comparison">
          <h3>Качество на общих датах</h3>
          {quality.length > 1 ? <>
            <p>{horizon} {horizon === 1 ? 'сутки' : 'суток'} · {legacy ? 'архивные исходы, один сезон' : 'оценка доступной серии'}
              {legacy && hardenedCommon.length > 0 && ' · первые публикации'}</p>
            <div className="hydro-table">
              <table>
                <thead><tr><th>Модель</th><th>Дат</th><th>MAE, см</th><th>RMSE, см</th></tr></thead>
                <tbody>{quality.map(row => <tr key={row.model}>
                  <td>{modelName(row.model)}</td><td>{row.n}</td><td>{formatNumber(row.mae)}</td><td>{formatNumber(row.rmse)}</td>
                </tr>)}</tbody>
              </table>
            </div>
          </> : <p>Нет общих наблюдений для сравнения.</p>}
        </article>
        <AdditionalEvidence hardened={hardened} legacy={legacy} station={selectedStation?.label ?? ''} cut={cut} consequences={consequences} />
        <p className="geo-map-warning"><CircleAlert size={17} /> Для прохода нужны данные о глубине и действующих ограничениях. На графике показан уровень воды.</p>
      </>}
    </section>
  )
}
