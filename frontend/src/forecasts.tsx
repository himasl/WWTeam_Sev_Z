import { useEffect, useId, useRef, useState } from 'react'
import { ArrowUpRight, CalendarClock, CircleAlert, Droplets, Gauge, Snowflake, Upload, Waves } from 'lucide-react'
import {
  CartesianGrid, ComposedChart, ErrorBar, Legend, Line, ReferenceLine, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from 'recharts'
import { Link } from 'react-router-dom'
import { canWrite, object, type Schema } from './api'
import { DEPTH_STATIONS } from './depth-scenario'
import { DepthRun, type IceInput } from './depth-run'
import { Stage93Replay, type VesselClass } from './stage93-replay'
import { ExtendedSeasonDepth } from './extended-season-depth'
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

const HORIZONS = [1, 2, 3] as const
const STAGE9_HORIZONS = [1, 2, 3] as const
const MODELS: Record<string, string> = {
  persistence: 'Сохранение уровня',
  local_drift: 'Локальный тренд',
  drift: 'Локальный тренд',
  trend: 'Локальный тренд',
  ridge: 'Ridge',
  ridge_ar: 'Ridge',
  ridge_residual: 'Ridge',
  hist_gradient_boosting: 'Градиентный бустинг',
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

function ForecastChart({ rows, cut, compact, caption = 'Уровень воды, см над нулём гидропоста', observationsAsPoints = false }: {
  rows: ChartPoint[]; cut?: string; compact?: boolean; caption?: string; observationsAsPoints?: boolean
}) {
  const id = useId()
  const observed = rows.some(row => row.measured !== null)
  const forecast = rows.some(row => row.forecast !== null)
  if (!observed && !forecast) return <div className="hydro-empty"><Waves size={22} /> Нет значений для построения графика.</div>
  return (
    <figure className="hydro-chart" aria-labelledby={id}>
      <figcaption id={id}>{caption}</figcaption>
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
            {cut && <ReferenceLine x={cut} stroke="#5d7169" strokeDasharray="4 3"
              label={compact ? undefined : {value: 'Срез', position: 'insideTopRight', fontSize: 11, fill: '#52615a'}} />}
            {observed && <Line type="linear" dataKey="measured" name="Наблюдения" stroke="#286484" strokeWidth={2}
              strokeOpacity={observationsAsPoints ? 0 : 1} dot={{r: observationsAsPoints ? 5 : 2, fill: '#286484'}}
              connectNulls={false} isAnimationActive={false} />}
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

type HydroReading = { level: number | null; depth: number | null; air: number | null; ice: IceInput['ice_state'] }
const ICE_STATES = ['open_water', 'drifting_ice', 'freeze_up', 'ice_cover', 'breakup'] as const

// RFC-style CSV quoting, comma/semicolon delimiters, BOM and CRLF.
function csvHydrology(contents: string): unknown[] {
  const body = contents.replace(/^\uFEFF/, '')
  const header = body.split(/\r?\n/, 1)[0]
  const delimiter = header.includes(';') ? ';' : ','
  const rows: string[][] = []
  let row: string[] = [], cell = '', quoted = false
  for (let i = 0; i < body.length; i++) {
    const ch = body[i]
    if (ch === '"') {
      if (quoted && body[i + 1] === '"') { cell += '"'; i++ }
      else if (quoted || !cell) quoted = !quoted
      else throw new Error('Некорректные кавычки в CSV.')
    } else if (!quoted && ch === delimiter) {
      row.push(cell.trim()); cell = ''
    } else if (!quoted && (ch === '\n' || ch === '\r')) {
      if (ch === '\r' && body[i + 1] === '\n') i++
      row.push(cell.trim()); if (row.some(Boolean)) rows.push(row)
      row = []; cell = ''
    } else cell += ch
  }
  if (quoted) throw new Error('Незакрытая кавычка в CSV.')
  row.push(cell.trim()); if (row.some(Boolean)) rows.push(row)
  const fields = rows.shift() ?? []
  if (!['date', 'station'].every(field => fields.includes(field))
    || !['water_level_cm', 'fairway_depth_cm'].some(field => fields.includes(field))
    || new Set(fields).size !== fields.length) throw new Error('CSV: нужны date, station и water_level_cm или fairway_depth_cm.')
  return rows.map((values, index) => {
    if (values.length !== fields.length) throw new Error(`CSV: неверное число столбцов в строке ${index + 2}.`)
    const record = Object.fromEntries(fields.map((field, i) => [field, values[i]]))
    const convert = (v: string | undefined) => v?.trim() ? Number(v.replace(',', '.')) : null
    return {...record, water_level_cm: convert(record.water_level_cm), fairway_depth_cm: convert(record.fairway_depth_cm),
      air_temperature_c: convert(record.air_temperature_c), ice_state: record.ice_state?.trim() || null}
  })
}

function parseHydrology(contents: string, filename = '') {
  const body = contents.replace(/^\uFEFF/, '').trim()
  const parsed: unknown = filename.toLowerCase().endsWith('.csv') || !/^[\[{]/.test(body)
    ? csvHydrology(body) : JSON.parse(body)
  if (object(parsed).schema === 'zavoz.snapshot.v1') {
    throw new Error('Это снимок MILP без истории уровней. Для графика выберите yana_2025_input.json или CSV.')
  }
  const raw = Array.isArray(parsed) ? parsed : object(parsed).historical_hydrology
  if (!Array.isArray(raw) || !raw.length) {
    throw new Error('Нужен JSON с historical_hydrology (или массивом наблюдений) либо CSV.')
  }
  if (raw.length > 10000) throw new Error('Не более 10 000 наблюдений.')
  const stations = new Map<string, Map<string, HydroReading>>()
  for (const [index, row] of entries(raw).entries()) {
    const day = isoDay(row.date)
    const station = text(row.station).trim()
    const level = numeric(row.water_level_cm)
    const depth = numeric(row.fairway_depth_cm)
    const air = numeric(row.air_temperature_c)
    const ice = ICE_STATES.find(state => state === row.ice_state) ?? null
    if (!day || day < '1900-01-01' || day > '2200-12-31' || priorDate(day, 0) !== day || !Number.isFinite(Date.parse(day))
      || !station || (level === null && depth === null && air === null && ice === null)
      || (row.air_temperature_c != null && (air === null || air < -100 || air > 70))
      || (row.ice_state != null && ice === null)
      || (row.water_level_cm != null && (level === null || Math.abs(level) > 100000))
      || (row.fairway_depth_cm != null && (depth === null || depth < 0 || depth > 100000))) {
      throw new Error(`Проверьте дату, пост и значения в строке ${index + 1}.`)
    }
    const readings = stations.get(station) ?? new Map<string, HydroReading>()
    if (readings.has(day)) throw new Error(`Дублируется пост и дата в строке ${index + 1}.`)
    readings.set(day, {level, depth, air, ice})
    stations.set(station, readings)
  }
  return stations
}

// Local exploratory counterpart of zavoz/forecast.py: same two daily
// differences, median drift, standardized ridge (alpha=10, >=5 pairs).
// No archive model or calibrated intervals are borrowed from other data.
function importedForecast(values: Map<string, number>, cut: string, horizon: number) {
  const level = values.get(cut)
  const forecasts: Record<string, number> = {}
  const features = (day: string): [number, number] | null => {
    const a = values.get(day), b = values.get(priorDate(day, 1)), c = values.get(priorDate(day, 2))
    return a === undefined || b === undefined || c === undefined ? null : [a - b, b - c]
  }
  if (level === undefined) return {forecasts, pairs: 0}
  forecasts.persistence = level
  const state = features(cut)
  if (!state) return {forecasts, pairs: 0}
  forecasts.local_drift = level + horizon * (state[0] + state[1]) / 2
  const training: { x: [number, number]; y: number }[] = []
  for (const day of [...values.keys()].sort()) {
    const future = priorDate(day, -horizon)
    const x = features(day), y = values.get(future)
    if (x && future <= cut && y !== undefined) training.push({x, y: y - values.get(day)!})
  }
  const n = training.length
  if (n > 730) training.splice(0, n - 730)
  if (n >= 5) {
    const mean = (xs: number[]) => xs.reduce((a, b) => a + b, 0) / xs.length
    const cx = mean(training.map(r => r.x[0])), cy = mean(training.map(r => r.x[1]))
    const sx = Math.max(1, Math.sqrt(mean(training.map(r => (r.x[0] - cx) ** 2))))
    const sy = Math.max(1, Math.sqrt(mean(training.map(r => (r.x[1] - cy) ** 2))))
    const my = mean(training.map(r => r.y))
    let a = 10, b = 0, d = 10, e = 0, f = 0
    for (const r of training) {
      const u = (r.x[0] - cx) / sx, v = (r.x[1] - cy) / sy
      a += u*u; b += u*v; d += v*v; e += u*(r.y-my); f += v*(r.y-my)
    }
    const det = a*d-b*b
    const w1 = (d*e-b*f)/det, w2 = (a*f-b*e)/det
    forecasts.ridge_ar = level + my + (state[0]-cx)/sx*w1 + (state[1]-cy)/sy*w2
  }
  return {forecasts, pairs: n}
}

// Store validated hydrological rows only, never the source file's other metadata.
type SavedHydrology = {id: string; name: string; savedAt: string; contents: string; count: number}
const SAVED_MAX = 10
const SAVED_CHAR_LIMIT = 1_500_000
function libraryKey(org: string, role: string) {
  return `zavoz.hydrology.v1:${encodeURIComponent(org)}:${encodeURIComponent(role)}`
}
function normalizedHydrology(stations: ReturnType<typeof parseHydrology>) {
  const rows = [...stations].sort(([a], [b]) => a.localeCompare(b)).flatMap(([station, readings]) =>
    [...readings].sort(([a], [b]) => a.localeCompare(b)).map(([date, r]) => ({
      date, station, water_level_cm: r.level, fairway_depth_cm: r.depth,
      ...(r.air !== null ? {air_temperature_c:r.air} : {}), ...(r.ice !== null ? {ice_state:r.ice} : {}),
    })))
  return {contents: JSON.stringify(rows), count: rows.length}
}
function readHydroLibrary(key: string): SavedHydrology[] {
  const raw = localStorage.getItem(key)
  if (!raw) return []
  if (raw.length > SAVED_CHAR_LIMIT) throw new Error('Список сохранённых данных слишком большой.')
  const items: unknown = JSON.parse(raw)
  if (!Array.isArray(items) || items.length > SAVED_MAX || !items.every(item =>
    item && typeof item.id === 'string' && typeof item.name === 'string' && typeof item.savedAt === 'string'
    && typeof item.contents === 'string' && Number.isInteger(item.count) && item.count > 0)) {
    throw new Error('Не удалось прочитать список сохранённых данных.')
  }
  return items as SavedHydrology[]
}
function writeHydroLibrary(key: string, items: SavedHydrology[]) {
  const raw = JSON.stringify(items)
  if (items.length > SAVED_MAX || raw.length > SAVED_CHAR_LIMIT) {
    throw new Error('Хранилище заполнено: удалите ненужные наборы (максимум 10).')
  }
  localStorage.setItem(key, raw)
}

function HydrologyImport({onActive, vesselClass}: {
  onActive: (active: boolean) => void
  vesselClass: VesselClass
}) {
  const input = useRef<HTMLInputElement>(null)
  const {context, profile, corridor} = useWorkspace()
  const [datasetVersion, setDatasetVersion] = useState(0)
  const [loaded, setLoaded] = useState<{ name: string; stations: ReturnType<typeof parseHydrology> } | null>(null)
  const [station, setStation] = useState('')
  const [metric, setMetric] = useState<'level' | 'depth'>('level')
  const [cutChoice, setCutChoice] = useState('')
  const [horizon, setHorizon] = useState<number>(3)
  const [model, setModel] = useState('persistence')
  const [reading, setReading] = useState(false)
  const [error, setError] = useState('')
  const storageKey = libraryKey(profile.organization_id, profile.role)
  const [saved, setSaved] = useState<SavedHydrology[]>([])
  const [storageNotice, setStorageNotice] = useState('')
  const [selectedSaved, setSelectedSaved] = useState('')

  useEffect(() => {
    function refresh() {
      try { setSaved(readHydroLibrary(storageKey)); setStorageNotice('') }
      catch { setSaved([]); setStorageNotice('Локальное хранилище недоступно или повреждено. Загрузка и прогноз всё равно работают.') }
    }
    refresh()
    function changed(event: StorageEvent) { if (event.key === storageKey || event.key === null) refresh() }
    window.addEventListener('storage', changed)
    return () => window.removeEventListener('storage', changed)
  }, [storageKey])

  function activate(name: string, stations: ReturnType<typeof parseHydrology>, id = '') {
    setLoaded({name, stations})
    setSelectedSaved(id)
    setDatasetVersion(n => n + 1); setError('')
    const firstStation = stations.keys().next().value ?? ''
    setStation(firstStation)
    setMetric([...stations.get(firstStation)?.values() ?? []].some(row => row.level !== null) ? 'level' : 'depth')
    setCutChoice('')
    setModel('persistence')
    onActive(true)
  }
  function remember(name: string, stations: ReturnType<typeof parseHydrology>) {
    try {
      const {contents, count} = normalizedHydrology(stations)
      const items = readHydroLibrary(storageKey)
      const existing = items.find(item => item.contents === contents)
      if (existing) { setSaved(items); setStorageNotice('Этот набор уже сохранён.'); return existing.id }
      const entry = {id: crypto.randomUUID(), name, savedAt: new Date().toISOString(), contents, count}
      const next = [entry, ...items]
      writeHydroLibrary(storageKey, next)
      setSaved(next); setStorageNotice('Набор сохранён в этом браузере.')
      return entry.id
    } catch (issue) {
      setStorageNotice(issue instanceof Error && issue.name !== 'QuotaExceededError' ? issue.message : 'Не удалось сохранить набор: хранилище недоступно или заполнено. Прогноз работает без сохранения.')
      return ''
    }
  }
  function reopen(id: string) {
    if (!id) return
    try {
      const item = readHydroLibrary(storageKey).find(row => row.id === id)
      if (!item) throw new Error('Набор удалён. Выберите другой.')
      activate(item.name, parseHydrology(item.contents), item.id)
      setStorageNotice('')
    } catch (issue) { setError(issue instanceof Error ? issue.message : 'Не удалось открыть набор.') }
  }
  function removeSaved(id: string) {
    if (!id) return
    try {
      const next = readHydroLibrary(storageKey).filter(item => item.id !== id)
      writeHydroLibrary(storageKey, next); setSaved(next); setSelectedSaved('')
      setStorageNotice('Набор удалён из списка. Открытый график не изменён.')
    } catch { setStorageNotice('Не удалось удалить набор из локального хранилища.') }
  }

  async function choose(file: File) {
    setError('')
    setReading(true)
    try {
      if (file.size > 512 * 1024) throw new Error('Файл больше 512 КиБ.')
      const stations = parseHydrology(await file.text(), file.name)
      const id = remember(file.name, stations)
      activate(file.name, stations, id)
    } catch (issue) {
      setError(issue instanceof Error && !(issue instanceof SyntaxError) ? issue.message : 'Не удалось прочитать JSON или CSV.')
    } finally {
      setReading(false)
    }
  }

  const observations = loaded?.stations.get(station)
  const dates = observations ? [...observations].filter(([, value]) => value[metric] !== null).map(([day]) => day).sort() : []
  const cut = dates.includes(cutChoice) ? cutChoice : dates.at(-1) ?? ''
  const values = new Map<string, number>()
  const visibleDates = dates.filter(day => day <= cut).slice(metric === 'depth' ? -800 : 0)
  for (const day of visibleDates) {
    const measured = observations?.get(day)?.[metric]
    if (measured != null) values.set(day, measured)
  }
  const fit = cut ? importedForecast(values, cut, horizon) : null
  const rawPoint = fit?.forecasts[model]
  const invalidDepth = metric === 'depth' && rawPoint !== undefined && rawPoint < 0
  const point = invalidDepth ? undefined : rawPoint
  const projected = cut && point !== undefined ? priorDate(cut, -horizon) : ''
  const first = cut ? dates.find(day => day >= priorDate(cut, 35) && day <= cut) : undefined
  const trajectory = new Map<string, number>()
  if (cut) {
    for (let lead = 1; lead <= horizon; lead++) {
      const value = (lead === horizon ? fit : importedForecast(values, cut, lead))?.forecasts[model]
      if (value !== undefined && Number.isFinite(value) && (metric !== 'depth' || value >= 0)) {
        trajectory.set(priorDate(cut, -lead), value)
      }
    }
  }
  const rows: ChartPoint[] = first ? daysBetween(first, priorDate(cut, -horizon)).map(day => ({
    day, measured: day <= cut ? observations?.get(day)?.[metric] ?? null : null,
    forecast: trajectory.get(day) ?? null, spread: null,
  })) : []
  const targetActual = projected ? observations?.get(projected)?.[metric] : undefined
  const depthInput = Object.entries(DEPTH_STATIONS).flatMap(([station, label]) =>
    [...loaded?.stations.get(label) ?? []].filter(([day, row]) => day <= cut && row.depth !== null)
      .sort(([a], [b]) => a.localeCompare(b)).slice(-800)
      .map(([date, row]) => ({station, date, depth_cm: row.depth!})))
  const iceInput: IceInput[] = cut ? Object.entries(DEPTH_STATIONS).flatMap(([station, label]) =>
    [...loaded?.stations.get(label) ?? []].filter(([day, row]) => day >= priorDate(cut, 13) && day <= cut && (row.air !== null || row.ice !== null))
      .sort(([a],[b]) => a.localeCompare(b)).map(([date,row]) => ({station,date,air_temperature_c:row.air,ice_state:row.ice}))) : []
  return <section className="panel hydro-import" aria-label="Данные из файла">
    <div className="geo-panel-heading">
      <div>
        <h2 className="panel-title">{loaded ? `${metric === 'depth' ? 'Прогноз глубины судового хода' : 'Прогноз уровня воды'} · данные из файла` : 'Данные из файла'}</h2>
        {loaded && <p className="geo-caption">{station} · {cut ? `срез ${formatDate(cut)}` : 'нет наблюдений показателя'}</p>}
      </div>
      <div className="hydro-panel-actions">
        {point !== undefined && <div className="hydro-point"><Droplets size={18} /> {formatNumber(point, 'см')}</div>}
        <button type="button" className="button" onClick={() => input.current?.click()} disabled={reading}>
          <Upload size={16} aria-hidden="true" /> {reading ? 'Читаем файл…' : 'Загрузить данные по воде'}
        </button>
        <input type="file" ref={input} hidden accept=".json,.csv,application/json,text/csv"
          onChange={event => {
            const file = event.currentTarget.files?.[0]
            event.currentTarget.value = ''
            if (file) void choose(file)
          }} />
        {loaded && <button type="button" className="button" disabled={reading} onClick={() => {
          setLoaded(null); setSelectedSaved(''); setError(''); onActive(false)
        }}>Вернуть исходные данные</button>}
      </div>
    </div>
    <article className="hydro-evidence-card" aria-label="Сохранённые наборы данных">
      <h3>Сохранённые наборы данных ({saved.length})</h3>
      <p className="hydro-note">Список хранится в этом браузере отдельно для профиля и роли. При расчёте на сервер передаются глубины до даты среза, а в температурном сценарии — также последние 14 дней температуры и наблюдений льда.</p>
      {saved.length > 0 && <div className="hydro-panel-actions">
        <label className="field">Выбрать сохранённый набор
          <select aria-label="Сохранённый набор данных" value={saved.some(item=>item.id===selectedSaved) ? selectedSaved : ''}
            disabled={reading} onChange={event => reopen(event.target.value)}>
            <option value="">Выберите файл из списка</option>
            {saved.map(item => <option key={item.id} value={item.id}>{item.name} · {item.count} наблюдений · {formatDate(item.savedAt.slice(0,10))}</option>)}
          </select>
        </label>
        <button type="button" className="button" disabled={!saved.some(item=>item.id===selectedSaved) || reading}
          onClick={()=>removeSaved(selectedSaved)}>Удалить из списка</button>
      </div>}
      {storageNotice && <p className="hydro-note" role="status">{storageNotice}</p>}
    </article>
    {error && <p className="notice tone-bad" role="alert">{error}</p>}
    {loaded && <>
      <p className="hydro-note hydro-file-name" role="status">{loaded.name} · {dates.length} наблюдений показателя · источник и датум не проверены</p>
      <div className="hydro-filters">
        <label className="hydro-field field">Гидропост
          <select aria-label="Гидропост из файла" value={station} onChange={event => {setStation(event.target.value); setCutChoice('')}}>
            {[...loaded.stations.keys()].map(name => <option key={name}>{name}</option>)}
          </select>
        </label>
        <label className="hydro-field field">Дата среза
          <select aria-label="Дата среза из файла" value={cut} onChange={event => setCutChoice(event.target.value)}>
            {dates.map(day => <option key={day} value={day}>{formatDate(day)}</option>)}
          </select>
        </label>
        <label className="hydro-field field">Горизонт
          <select aria-label="Горизонт из файла" value={horizon} onChange={event => setHorizon(Number(event.target.value))}>
            {STAGE9_HORIZONS.map(days => <option key={days} value={days}>{days} {days === 1 ? 'сутки' : 'суток'}</option>)}
          </select>
        </label>
        <label className="hydro-field field">Модель
          <select aria-label="Модель из файла" value={model} onChange={event => setModel(event.target.value)}>
            <option value="persistence">{metric === 'depth' ? 'Сохранение глубины (Persistence)' : 'Сохранение уровня (Persistence)'}</option>
            <option value="local_drift">Локальный тренд (Trend)</option>
            <option value="ridge_ar">Ridge · обучение на файле</option>
          </select>
        </label>
        <label className="hydro-field field">Показатель
          <select aria-label="Показатель из файла" value={metric} onChange={event =>
            setMetric(event.target.value === 'depth' ? 'depth' : 'level')}>
            <option value="level">Уровень воды</option>
            <option value="depth">Глубина судового хода</option>
          </select>
        </label>
      </div>
      <ForecastChart rows={rows} cut={cut}
        caption={metric === 'level' ? 'Уровень воды, см (датум файла)' : 'Глубина судового хода, см'} />
      {(point !== undefined ? <p className="hydro-note">
        {model === 'persistence' && metric === 'depth' ? 'Сохранение глубины' : modelName(model)}: прогноз на {formatDate(projected)} — {formatNumber(point, 'см')}. Интервал не калиброван.
        {targetActual != null && <> Факт в файле: {formatNumber(targetActual, 'см')}, абсолютная ошибка: {formatNumber(Math.abs(point-targetActual), 'см')}.</>}
      </p> : <p className="hydro-note" role="status">
        {invalidDepth ? 'Расчёт дал отрицательную глубину: прогноз физически недопустим.' : !cut ? 'В файле нет наблюдений выбранного показателя для этого поста.' : <>Недостаточно данных для {modelName(model)}.{model === 'ridge_ar' && <> Нужно минимум 5 обучающих пар; доступно {fit?.pairs ?? 0}.</>}</>}
      </p>)}
      {metric === 'depth' && <p className="hydro-note">Прогноз рассчитан непосредственно по глубинам из файла, отдельно от уровня воды. Не является официальным допуском судна к проходу.</p>}
      {metric === 'depth' && point !== undefined && context.snapshot_import === 'operator_import' && canWrite(profile.role) &&
        <DepthRun key={JSON.stringify([datasetVersion, cut, horizon, model, corridor.snapshot_id, vesselClass])}
          cut={cut} horizon={horizon} model={model} readings={depthInput} iceReadings={iceInput}
          snapshotId={corridor.snapshot_id} vesselClass={vesselClass} />}
      <p className="hydro-note">Локальный исследовательский расчёт. Считаем наблюдения доступными в день записи.</p>
    </>}
  </section>
}

function Stage9Archive() {
  const [station, setStation] = useState('yana-ust-kuyga')
  const [cut, setCut] = useState('2026-09-22')
  const [horizon, setHorizon] = useState(3)
  const [waterModel, setWaterModel] = useState('persistence')
  const [depthModel, setDepthModel] = useState('persistence')
  const [metric, setMetric] = useState('water')
  const model = metric === 'depth' ? depthModel : waterModel
  const setModel = metric === 'depth' ? setDepthModel : setWaterModel
  const params = new URLSearchParams({station_id: station, horizon_days: String(horizon)})
  if (cut) params.set('as_of', cut)
  const query = useApiQuery<Data>('/stage9/trajectory?' + params)
  const data = object(query.data)
  const points = entries(data.points).filter(row => text(row.model_version).startsWith(model + '.'))
  const cutDate = text(data.as_of)
  const learnedFrom = text(data.learned_models_from)
  const learned = model === 'ridge_ar' || model === 'hist_gradient_boosting'
  const observed = new Map(entries(data.observations).map(row => [row.day, numeric(row.level_cm)]))
  const predicted = new Map(points.map(row => [row.target_date, numeric(row.water_level_cm)]))
  const depthRows = entries(data.spot_depths)
  const depths = new Map(depthRows.map(row => [text(row.observed_date), numeric(row.depth_cm)]))
  const depthPoints = entries(data.depth_points).filter(row => text(row.model_version).startsWith(model + '.'))
  const depthForecast = new Map(depthPoints.map(row => [row.target_date, numeric(row.fairway_depth_cm)]))
  const iceRows = entries(data.ice_events)
  const rows = cutDate ? daysBetween(priorDate(cutDate, 13), priorDate(cutDate, -horizon)).map(day => ({
    day, measured: observed.get(day) ?? null, forecast: predicted.get(day) ?? null, spread: null,
  })) : []
  const depthChart = rows.map(({day}) => ({
    day, measured: depths.get(day) ?? null, forecast: depthForecast.get(day) ?? null, spread: null,
  }))

  return <section className="panel" aria-label="Публичный архив Яны">
    <div className="geo-panel-heading"><div>
      <h2 className="panel-title">Публичный архив Яны</h2>
      <p className="geo-caption">РЕЧ‑22 и датированные ледовые сводки</p>
    </div></div>
    <div className="hydro-filters">
      <label className="field">Пост архива<select value={station} onChange={e => setStation(e.target.value)}>
        <option value="yana-ust-kuyga">Усть-Куйга</option><option value="yana-nizhneyansk">Нижнеянск</option>
        <option value="yana-severny">Северный</option>
      </select></label>
      <label className="field">Дата архива<input type="date" min="2024-01-01" max="2026-12-05" value={cut}
        onChange={e => setCut(e.target.value)} /></label>
      <label className="field">Горизонт архива<select value={horizon} onChange={e => setHorizon(Number(e.target.value))}>
        {STAGE9_HORIZONS.map(days => <option key={days} value={days}>{days} {days === 1 ? 'сутки' : 'суток'}</option>)}
      </select></label>
      <label className="field">Показатель архива<select value={metric} onChange={e => setMetric(e.target.value)}>
        <option value="water">Уровень воды</option><option value="depth">Глубина судового хода</option>
        <option value="ice">Ледовая обстановка</option>
      </select></label>
      {metric !== 'ice' && <label className="field">Модель архива<select value={model} onChange={e => setModel(e.target.value)}>
        {['persistence','local_drift','ridge_ar','hist_gradient_boosting'].map(id =>
          <option key={id} value={id}>{modelName(id)}</option>)}
      </select></label>}
    </div>
    {query.isPending ? <p className="hydro-note" role="status">Загружаем архив…</p>
      : query.isError ? <p className="hydro-note" role="alert">Архив недоступен для выбранного среза.</p> : <>
        {metric === 'water' && <>
          <ForecastChart rows={rows} cut={cutDate} />
          <div className="hydro-table">
            <table aria-label="Прогноз по суткам">
              <thead><tr><th>Дата</th><th>Уровень</th><th>Статус</th></tr></thead>
              <tbody>{points.map(point => <tr key={text(point.target_date)}>
                <td>{formatDate(point.target_date)}</td><td>{formatNumber(point.water_level_cm, 'см')}</td>
                <td>{point.status === 'available' ? 'Архивный расчёт' : 'Недостаточно данных'}</td>
              </tr>)}</tbody>
            </table>
          </div>
          <p className="hydro-note">{learned && learnedFrom && <>
            Обучение по выпускам РЕЧ‑22 до {formatDate(learnedFrom)}. Доступно для срезов с этой даты при наличии наблюдений.{' '}
          </>}Оценка по архиву 2026 года. Независимая точность не подтверждена.</p>
        </>}
        {metric === 'depth' && <>
          <p className="hydro-note">Участок {text(data.depth_reach)}. Источник глубины — промеры РЕЧ‑22.</p>
          {depthChart.some(row => row.measured !== null || row.forecast !== null) &&
            <ForecastChart rows={depthChart} cut={cutDate} caption="Глубина судового хода, см" />}
          {depthPoints.some(point => point.status === 'available')
            ? <div className="hydro-table"><table aria-label="Прогноз глубины по суткам">
              <thead><tr><th>Дата</th><th>Глубина</th><th>Статус</th></tr></thead>
              <tbody>{depthPoints.map(point => <tr key={text(point.target_date)}>
                <td>{formatDate(point.target_date)}</td><td>{formatNumber(point.fairway_depth_cm, 'см')}</td>
                <td>{point.status === 'available' ? 'Архивный расчёт' : 'Недостаточно данных'}</td>
              </tr>)}</tbody>
            </table></div>
            : <p className="hydro-note">{data.depth_status === 'unavailable'
              ? 'Выберите дату с промером для прогноза глубины.'
              : `Для модели «${modelName(model)}» на этот срез не хватает промеров.`}</p>}
          {depthRows.length > 0 ? <div className="hydro-table"><table aria-label="Промеры глубины">
            <thead><tr><th>Дата</th><th>Перекат</th><th>Глубина</th></tr></thead>
            <tbody>{depthRows.map(row => <tr key={text(row.observed_date) + text(row.published_date) + text(row.crossing)}>
              <td><Source link={row.source_pdf_url}>{formatDate(row.observed_date)}</Source></td>
              <td>{text(row.crossing)}</td><td>{formatNumber(row.depth_cm, 'см')}</td>
            </tr>)}</tbody>
          </table></div> : <p className="hydro-note">К этой дате нет опубликованных промеров в архиве.</p>}
        </>}
        {metric === 'ice' && <>
          <p className="hydro-note">Прогноз льда недоступен. Доступные события приведены по датам публикации.</p>
          <div className="hydro-table"><table aria-label="Ледовые события">
            <thead><tr><th>Дата наблюдения</th><th>Событие</th></tr></thead>
            <tbody>{iceRows.map(row => <tr key={text(row.available_at) + text(row.event) + text(row.source)}>
              <td><Source link={row.source}>{formatDate(row.valid_time)}</Source></td>
              <td>{ICE_EVENTS[text(row.event)] ?? text(row.event)}</td>
            </tr>)}</tbody>
          </table></div>
          {!iceRows.length && <p className="hydro-note">К этой дате для поста нет событий в архиве.</p>}
        </>}
      </>}
  </section>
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
        <p>{legacy ? 'Валидированный собственный прогноз недоступен.' : 'Нет подтверждённых данных о льде.'}</p>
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
        </ul> : <p>Ограничение в доступных публикациях не подтверждено.</p>}
      </article>
      <article className="hydro-evidence-card">
        <h3><Waves size={17} /> Навигационное окно</h3>
        <div className="hydro-state">{statusName(navigation.status)}</div>
        <p>Нужны сведения о глубине и действующих ограничениях.</p>
      </article>
      <article className="hydro-evidence-card">
        <h3><CalendarClock size={17} /> Время прибытия</h3>
        <div className="hydro-state">{statusName(eta.status)}</div>
        <p>Модельная оценка прибытия, в сутках.</p>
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
          <p>Сценарный риск при заданных весах.</p>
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
  const { context, corridor, runId, profile } = useWorkspace()
  const legacy = context.legacy_yana
  const [fileActive, setFileActive] = useState(false)
  const [stage93VesselClass, setStage93VesselClass] = useState<VesselClass>('demo-main')
  const [cutInput, setCutInput] = useState('')
  const [stationChoice, setStationChoice] = useState('')
  const [sourceChoice, setSourceChoice] = useState('')
  const [horizon, setHorizon] = useState<number>(3)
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
  const consequences = cut === pinnedCut && impact.data?.snapshot_id === corridor.snapshot_id && impact.data?.forecast_id === corridor.forecast_id
    ? object(impact.data?.consequences) : undefined
  const actualModel = text(product.model_id)
  const issued = displayedPoint === null ? '' : calendarDay(product.issued_at)
  const modelType = (id: string) => id.startsWith('ridge') ? 'Исследовательская модель' : 'Базовая модель'
  const reason = text(product.reason) || (fallback.used === true ? text(fallback.reason) : '')

  return <>
    {!compact && <HydrologyImport key={libraryKey(profile.organization_id, profile.role)}
      onActive={setFileActive} vesselClass={stage93VesselClass} />}
    {!compact && legacy && !fileActive && <Stage9Archive />}
    {!compact && legacy && !fileActive && <ExtendedSeasonDepth />}
    {!compact && legacy && <Stage93Replay
      vesselClass={stage93VesselClass} onVesselClassChange={setStage93VesselClass} />}
    {(compact || !fileActive) &&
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
              {modelName(id)} · {modelType(id).toLowerCase()}
            </option>)}
          </select>
        </label>
      </div>}
      {!compact && pinnedMatches && (
        <p className="hydro-pinned">Прогноз снимка: {statusName(pinnedForecast.status)}{installed && <> · {formatDate(installed)}</>}.
          {installed && installed !== cut && <> График построен на другую дату.</>}
        </p>
      )}
      {!compact && <div className="hydro-metadata">
        <span className="tag">{statusName(state)}</span>
        {provenance && <span>{PROVENANCE[provenance] ?? provenance}</span>}
        {selectedStation && <span>Датум {selectedStation.vertical_datum}</span>}
        {actualModel && <span>{modelType(actualModel)}: {modelName(actualModel)}{text(product.model_version) && <> · {text(product.model_version)}</>}</span>}
        {issued && <span>Выпуск {formatDate(issued)}</span>}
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
          {displayedPoint !== null && <>
            <span>+{horizon} {horizon === 1 ? 'сутки' : 'суток'}</span>
            {actualModel && <span>{modelType(actualModel)}</span>}
            {issued && <span>Выпуск {formatDate(issued)}</span>}
          </>}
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
        <p className="geo-map-warning"><CircleAlert size={17} /> Уровень от нуля поста. Для прохода нужны глубина и действующий допуск.</p>
      </>}
    </section>}
  </>
}
