import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDownRight, ArrowUpRight, CircleAlert, Expand, Layers3, LocateFixed, MapPin, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import maplibregl, { type GeoJSONSource, type StyleSpecification } from 'maplibre-gl'
import type { Feature, FeatureCollection, LineString, MultiLineString, Point, Position } from 'geojson'
import yanaAxis from '../../data/yana/raw/yana-waterwaymap.geojson?raw'
import { formatNumber, url, useApiQuery, useWorkspace } from './workspace'
import 'maplibre-gl/dist/maplibre-gl.css'
import './geo-forecast.css'

type RecordData = Record<string, unknown>
type Fact = { id: string; data: RecordData }
type MapResponse = { snapshot_id: string; geojson: unknown }
type Snapshot = { id: string; context: RecordData; payload: { problem: RecordData } }
type Facts = { snapshot_id: string; items: Fact[] }
type Sources = { snapshot_id: string; items: Fact[] }
type Run = { snapshot_id: string; forecast_id: string; status: string; report: RecordData }
type CorridorFeature = Feature<Point | LineString | null, RecordData> & { id: string }
type Change = { route: string; scenario: string; before: number; after: number }
type MapState = { slots: Fact[]; restrictions: Fact[]; changes: Change[]; state: 'base' | 'restricted' | 'excluded' }

const stateText = {
  base: 'Геометрия участка',
  restricted: 'Ограничение на участке',
  excluded: 'Есть исключённые слоты',
}

const restrictionText: Record<string, string> = {
  closed: 'Слот закрыт',
  forecast: 'Прогноз ограничения',
  unknown: 'Доступность не подтверждена',
  confirmed: 'Условие слота проверяется',
  availability_unconfirmed: 'Доступность не подтверждена',
  closed_in_all_scenarios: 'Закрыт во всех сценариях',
  unavailable_in_all_scenarios: 'Недоступен во всех сценариях',
  booking_closed: 'Срок бронирования истёк',
  cargo_or_draft_incompatible: 'Несовместимость груза или осадки',
  outside_season: 'Вне сезона',
  permission_forbidden: 'Запрещено условиями',
  zero_capacity: 'Мощность отсутствует',
  source_unavailable_at_cut: 'Источник не был доступен к срезу',
}

const provenanceLabels: Record<string, string> = {
  VERIFIED: 'Документировано',
  UNVERIFIED: 'Не подтверждено',
  DERIVED: 'Производные данные',
  SYNTHETIC: 'Синтетика',
}

function object(value: unknown): RecordData {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as RecordData : {}
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined
}

function position(value: unknown): value is Position {
  return Array.isArray(value) && value.length === 2
    && typeof value[0] === 'number' && Math.abs(value[0]) <= 180
    && typeof value[1] === 'number' && Math.abs(value[1]) <= 90
}

function parseGeometry(value: unknown): CorridorFeature[] {
  const geo = object(value)
  if (geo.type !== 'FeatureCollection' || !Array.isArray(geo.features)) return []
  return geo.features.flatMap((item): CorridorFeature[] => {
    const feature = object(item)
    const props = object(feature.properties)
    const geometry = object(feature.geometry)
    if (feature.type !== 'Feature' || typeof feature.id !== 'string') return []
    if (props.kind === 'node' && geometry.type === 'Point' && position(geometry.coordinates)) {
      return [{ type: 'Feature', id: feature.id, properties: props, geometry: { type: 'Point', coordinates: geometry.coordinates } }]
    }
    if (props.kind === 'edge') {
      if (feature.geometry === null) return [{ type: 'Feature', id: feature.id, properties: props, geometry: null }]
      if (geometry.type === 'LineString' && Array.isArray(geometry.coordinates)
        && geometry.coordinates.length >= 2 && geometry.coordinates.every(position)) {
        return [{ type: 'Feature', id: feature.id, properties: props, geometry: { type: 'LineString', coordinates: geometry.coordinates } }]
      }
    }
    return []
  })
}

function checkedAxis(): FeatureCollection<MultiLineString> {
  const geometry = object(JSON.parse(yanaAxis))
  if (geometry.type !== 'MultiLineString' || !Array.isArray(geometry.coordinates)
    || !geometry.coordinates.every(line => Array.isArray(line) && line.every(position))) {
    return { type: 'FeatureCollection', features: [] }
  }
  return {
    type: 'FeatureCollection',
    features: [{ type: 'Feature', properties: {}, geometry: {
      type: 'MultiLineString', coordinates: geometry.coordinates,
    } }],
  }
}

function edgeName(feature: CorridorFeature, names: Map<string, string>) {
  const props = feature.properties
  if (props.kind === 'node') return text(props.label) ?? feature.id
  const from = names.get(text(props.from) ?? '')
  const to = names.get(text(props.to) ?? '')
  return from && to ? `${from} — ${to}` : feature.id
}

function styleFor(localAxis: boolean, useBase: boolean): StyleSpecification {
  return {
    version: 8,
    sources: {
      ...(localAxis ? { axis: { type: 'geojson' as const, data: checkedAxis() } } : {}),
      ...(useBase ? { osm: {
        type: 'raster' as const,
        tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
        tileSize: 256,
        maxzoom: 19,
        attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
      } } : {}),
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': localAxis ? '#edf3ee' : '#f3f5f2' } },
      ...(useBase ? [{ id: 'osm', type: 'raster' as const, source: 'osm', paint: {
        'raster-opacity': 0.54, 'raster-saturation': -0.5,
      } }] : []),
      ...(localAxis ? [{
        id: 'river-axis', type: 'line' as const, source: 'axis',
        layout: { 'line-cap': 'round' as const, 'line-join': 'round' as const },
        paint: { 'line-color': '#b5ced3', 'line-width': 5, 'line-opacity': 0.65 },
      }] : []),
    ],
  }
}

function sceneBounds(features: CorridorFeature[]) {
  const bounds = new maplibregl.LngLatBounds()
  for (const { geometry } of features) {
    if (geometry?.type === 'Point') bounds.extend([geometry.coordinates[0], geometry.coordinates[1]])
    if (geometry?.type === 'LineString') {
      for (const coord of geometry.coordinates) bounds.extend([coord[0], coord[1]])
    }
  }
  return bounds
}

function cameraPadding(width: number, compact: boolean) {
  if (width <= 500) return { top: 38, right: 92, bottom: 38, left: 27 }
  return compact ? 48 : 68
}

function safeExternal(value: unknown) {
  if (typeof value !== 'string') return undefined
  try {
    const link = new URL(value)
    return link.protocol === 'https:' || link.protocol === 'http:' ? link.href : undefined
  } catch { return undefined }
}

export function CorridorMap({ compact = false, selectedEdge, runId }: {
  compact?: boolean
  selectedEdge?: string
  runId?: string
}) {
  const { context, caseId, corridor } = useWorkspace()
  const snapshotId = corridor?.snapshot_id
  const map = useApiQuery<MapResponse>(caseId && snapshotId ? `/corridor/${url(caseId)}/map` : null)
  const detail = useApiQuery<Snapshot>(snapshotId ? `/snapshots/${url(snapshotId)}` : null)
  const slots = useApiQuery<Facts>(snapshotId ? `/snapshots/${url(snapshotId)}/facts/slots` : null)
  const sources = useApiQuery<Sources>(caseId && snapshotId && !compact ? `/corridor/${url(caseId)}/sources` : null)
  const run = useApiQuery<Run>(snapshotId && runId ? `/runs/${url(runId)}/result` : null)
  const [picked, setPicked] = useState<string>()
  const [useBase, setUseBase] = useState(false)
  const [baseError, setBaseError] = useState(false)
  const [mapError, setMapError] = useState(false)
  const mapContainer = useRef<HTMLDivElement>(null)
  const mapInstance = useRef<maplibregl.Map | null>(null)
  const localAxis = context?.legacy_yana === true
  const mapMatches = !!map.data && map.data.snapshot_id === snapshotId
  const features = useMemo(() => mapMatches ? parseGeometry(map.data?.geojson) : [], [mapMatches, map.data])
  const nodes = useMemo(() => new Map(features.filter(f => f.properties.kind === 'node')
    .map(f => [f.id, text(f.properties.label) ?? f.id])), [features])
  const bounds = useMemo(() => sceneBounds(features), [features])
  const edges = useMemo(() => features.filter(f => f.properties.kind === 'edge'), [features])
  const stateMatches = detail.data?.id === snapshotId && slots.data?.snapshot_id === snapshotId
  const confirmed = corridor?.confirmed_slots ?? []
  const exclusions = corridor?.excluded_slots ?? {}

  const layerModel = useMemo(() => {
    const records = new Map<string, MapState>(edges.map(edge => [edge.id, {
      slots: [], restrictions: [], changes: [], state: 'base',
    }]))
    if (!snapshotId || !stateMatches || !detail.data || !slots.data) return records
    const legToEdge = object(detail.data.context.leg_to_display_edge)
    const availableSlots = new Map(slots.data.items.map(slot => [slot.id, slot]))
    const scopedEdge = (slot: string) => text(legToEdge[slot]) ?? text(availableSlots.get(slot)?.data.edge)
    for (const slot of slots.data.items) {
      const match = records.get(scopedEdge(slot.id) ?? '')
      if (!match) continue
      match.slots.push(slot)
      if (exclusions[slot.id] || text(slot.data.exclusion)) match.state = 'excluded'
    }
    const rawScenarios = detail.data.payload.problem.scenarios
    if (Array.isArray(rawScenarios)) {
      for (const value of rawScenarios) {
        const scenario = object(value)
        if (typeof scenario.probability !== 'number' || scenario.probability <= 0) continue
        for (const [leg, rawCondition] of Object.entries(object(scenario.conditions))) {
          const condition = object(rawCondition)
          const match = records.get(scopedEdge(leg) ?? '')
          const status = text(condition.status) ?? 'confirmed'
          const constrained = ['closed', 'unknown', 'forecast'].includes(status)
            || typeof condition.capacity === 'number' || Number(condition.delay) > 0
          if (!match || !constrained) continue
          match.state = 'restricted'
          match.restrictions.push({ id: leg, data: { ...condition, scenario: scenario.id } })
        }
      }
    }
    if (run.data?.status === 'verified' && run.data.snapshot_id === snapshotId
      && run.data.forecast_id === corridor?.forecast_id && Array.isArray(run.data.report.changes)) {
      for (const value of run.data.report.changes) {
        const change = object(value)
        if (!Array.isArray(change.future_legs) || typeof change.before_t !== 'number'
          || typeof change.after_t !== 'number' || typeof change.route !== 'string'
          || typeof change.scenario !== 'string') continue
        const destinationEdges = new Set(change.future_legs
          .filter((leg): leg is string => typeof leg === 'string')
          .map(leg => text(legToEdge[leg])))
        for (const id of destinationEdges) {
          records.get(id ?? '')?.changes.push({
            route: change.route, scenario: change.scenario, before: change.before_t, after: change.after_t,
          })
        }
      }
    }
    return records
  }, [edges, stateMatches, detail.data, slots.data, snapshotId, exclusions, run.data, corridor?.forecast_id])

  const selected = features.find(f => f.id === picked)
    ?? (selectedEdge ? features.find(f => f.id === selectedEdge) : undefined)
  const selectedId = selected?.id
  const displayLines = useMemo((): FeatureCollection<LineString> => ({
    type: 'FeatureCollection',
    features: edges.flatMap((edge): Feature<LineString>[] => edge.geometry?.type !== 'LineString' ? [] : [{
      type: 'Feature', id: edge.id, geometry: edge.geometry,
      properties: {
        selected: edge.id === selectedId,
        condition: layerModel.get(edge.id)?.state ?? 'base',
        changed: Boolean(layerModel.get(edge.id)?.changes.length),
        excluded: Boolean(layerModel.get(edge.id)?.slots.some(slot => exclusions[slot.id] || text(slot.data.exclusion))),
      },
    }]),
  }), [edges, layerModel, selectedId, exclusions])
  const linesRef = useRef(displayLines)
  const realMap = localAxis && !bounds.isEmpty()
  const displayBase = realMap && useBase && !baseError

  useEffect(() => {
    setPicked(undefined)
    setUseBase(false)
    setBaseError(false)
    setMapError(false)
  }, [snapshotId])

  useEffect(() => {
    setPicked(selectedEdge)
  }, [selectedEdge])

  useEffect(() => {
    linesRef.current = displayLines
    const source = mapInstance.current?.getSource<GeoJSONSource>('corridor-edges')
    if (source) source.setData(displayLines)
  }, [displayLines])

  useEffect(() => {
    const container = mapContainer.current
    if (!container || bounds.isEmpty()) return
    let widget: maplibregl.Map
    try {
      widget = new maplibregl.Map({
        container, style: styleFor(localAxis, displayBase),
        bounds, fitBoundsOptions: { padding: cameraPadding(container.clientWidth, compact), maxZoom: 10, linear: true, duration: 0 },
        maxZoom: 18, minZoom: 2, attributionControl: false, renderWorldCopies: false, trackResize: false,
        scrollZoom: !compact, dragRotate: false, pitchWithRotate: false,
        touchPitch: false,
      })
    } catch {
      setMapError(true)
      return
    }
    mapInstance.current = widget
    const markers: maplibregl.Marker[] = []
    const fit = () => widget.fitBounds(bounds, {
      padding: cameraPadding(container.clientWidth, compact), maxZoom: 10, linear: true, duration: 0,
    })
    let width = container.clientWidth
    let height = container.clientHeight
    let resizeFrame = 0
    const resize = new ResizeObserver(() => {
      cancelAnimationFrame(resizeFrame)
      resizeFrame = requestAnimationFrame(() => {
        const newWidth = container.clientWidth
        const newHeight = container.clientHeight
        if (!newWidth || !newHeight || (width === newWidth && height === newHeight)) return
        width = newWidth
        height = newHeight
        widget.resize()
        fit()
      })
    })
    resize.observe(container)
    widget.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right')
    widget.addControl(new maplibregl.ScaleControl({ unit: 'metric', maxWidth: 100 }), 'bottom-left')
    widget.on('error', event => {
      if (displayBase && 'sourceId' in event && event.sourceId === 'osm') setBaseError(true)
    })
    for (const feature of features) {
      if (feature.geometry?.type !== 'Point') continue
      const label = nodes.get(feature.id) ?? feature.id
      const marker = document.createElement('button')
      marker.type = 'button'
      marker.className = 'local-map-marker'
      marker.textContent = label.replace(/^Макет · /, '')
      marker.setAttribute('aria-label', label)
      marker.addEventListener('click', () => setPicked(feature.id))
      markers.push(new maplibregl.Marker({ element: marker, anchor: 'bottom-left' })
        .setLngLat([feature.geometry.coordinates[0], feature.geometry.coordinates[1]])
        .addTo(widget))
    }
    widget.on('load', () => {
      widget.addSource('corridor-edges', { type: 'geojson', data: linesRef.current })
      widget.addLayer({
        id: 'corridor-halo', type: 'line', source: 'corridor-edges',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': '#ffffff', 'line-width': 8, 'line-opacity': 0.86 },
      })
      widget.addLayer({
        id: 'corridor-line', type: 'line', source: 'corridor-edges',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': ['match', ['get', 'condition'], 'restricted', '#a04735', 'excluded', '#9c5d09', '#3775ae'],
          'line-width': ['case', ['==', ['get', 'selected'], true], 5.5, 3.5],
        },
      })
      widget.addLayer({
        id: 'corridor-exclusions', type: 'line', source: 'corridor-edges',
        filter: ['all', ['==', ['get', 'excluded'], true], ['==', ['get', 'condition'], 'restricted']],
        layout: { 'line-cap': 'round' },
        paint: { 'line-color': '#9c5d09', 'line-width': 2.5, 'line-dasharray': [2, 2], 'line-offset': -5 },
      })
      widget.addLayer({
        id: 'corridor-plan', type: 'line', source: 'corridor-edges',
        filter: ['==', ['get', 'changed'], true],
        layout: { 'line-cap': 'round' },
        paint: { 'line-color': '#226b49', 'line-width': 3, 'line-dasharray': [2, 2], 'line-offset': 5 },
      })
      widget.addLayer({
        id: 'corridor-hit', type: 'line', source: 'corridor-edges',
        paint: { 'line-color': 'rgba(0,0,0,0)', 'line-width': 20 },
      })
      widget.on('click', 'corridor-hit', event => {
        const id = event.features?.[0]?.id
        if (typeof id === 'string') setPicked(id)
      })
      widget.on('mouseenter', 'corridor-hit', () => { widget.getCanvas().style.cursor = 'pointer' })
      widget.on('mouseleave', 'corridor-hit', () => { widget.getCanvas().style.cursor = '' })
      fit()
    })
    return () => {
      resize.disconnect()
      cancelAnimationFrame(resizeFrame)
      markers.forEach(marker => marker.remove())
      widget.remove()
      mapInstance.current = null
    }
  }, [bounds, compact, displayBase, features, localAxis, nodes, realMap])

  const title = 'Карта коридора'
  const sourceRows = sources.data?.snapshot_id === snapshotId ? sources.data?.items ?? [] : []
  const selectedState = layerModel.get(selectedId ?? '')
  const provenance = object(selected?.properties.provenance)
  const selectedSource = [provenance.geometry, provenance.location, provenance.edge, ...Object.values(provenance)]
    .map(object).find(item => item.source)
  const bindingSource = sourceRows.find(item => item.id === selectedSource?.source)
  const provenanceName = text(selectedSource?.status)
  const sourceLink = safeExternal(bindingSource?.data.url)
  const drawMap = features.length > 0 && !bounds.isEmpty() && !mapError
  const kindLabel = realMap ? 'Ось русла показана приблизительно' : 'Условная схема'

  return (
    <section className={`panel geo-panel ${compact ? 'geo-panel-compact' : ''}`} aria-label={title}>
      <div className="geo-panel-heading">
        <div>
          {compact ? <h2>{title}</h2> : <h1>{title}</h1>}
          {features.length > 0 && <p className="geo-caption">{kindLabel}</p>}
        </div>
        {compact && <Link className="button geo-small-button" to="/map"><Expand size={14} /> Развернуть</Link>}
        {realMap && !compact && (
          <button type="button" className={`button geo-small-button ${displayBase ? 'geo-button-selected' : ''}`}
            onClick={() => { setBaseError(false); setUseBase(!displayBase) }}
            aria-pressed={displayBase} aria-label="Подложка OpenStreetMap">
            <Layers3 size={15} aria-hidden /> Подложка
          </button>
        )}
      </div>
      {!snapshotId && <div className="geo-empty"><MapPin size={22} /> Выберите сценарий с транспортным коридором.</div>}
      {snapshotId && map.isPending && <div className="geo-loading" role="status">Загружаем геометрию…</div>}
      {map.isError && <div className="geo-empty" role="status"><CircleAlert size={20} /> Не удалось загрузить карту.
        <button type="button" className="button" onClick={() => void map.refetch()}>Повторить</button>
      </div>}
      {map.data && !mapMatches && <div className="geo-empty" role="status">Карта относится к другому снимку.</div>}
      {mapMatches && !features.length && (
        <div className="geo-empty"><MapPin size={22} /> Для этого снимка геометрия коридора отсутствует.</div>
      )}
      {features.length > 0 && (
        <>
          {drawMap && (
            <div className="geo-canvas-wrap">
              <div ref={mapContainer} className="geo-map-canvas" data-testid="corridor-map"
                aria-label={realMap ? 'Интерактивная карта геометрии коридора Яны' : 'Интерактивная синтетическая схема коридора'} />
              <button type="button" className="geo-map-reset" title="Показать весь коридор" aria-label="Показать весь коридор"
                onClick={() => mapInstance.current?.fitBounds(bounds, {
                  padding: cameraPadding(mapContainer.current?.clientWidth ?? 0, compact), maxZoom: 10, linear: true, duration: 0,
                })}>
                <LocateFixed size={18} />
              </button>
              {baseError && <span className="geo-map-notice">Подложка недоступна · геометрия сохранена</span>}
              {realMap && (
                <div className="geo-attribution">
                  <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap contributors</a>
                  {' · '}
                  <a href="https://opendatacommons.org/licenses/odbl/1-0/" target="_blank" rel="noreferrer">ODbL 1.0</a>
                </div>
              )}
            </div>
          )}
          {!drawMap && <div className="geo-map-fallback" role="status">
            {mapError ? 'Графическая карта недоступна. Выберите участок из списка.' :
              'Нет координат для карты. Выберите участок из списка.'}
          </div>}
          <div className="geo-legend" aria-label="Легенда карты">
            <span><i className="geo-legend-base" /> Участок</span>
            <span><i className="geo-legend-restricted" /> Ограничение</span>
            <span><i className="geo-legend-excluded" /> Исключённый слот</span>
            {Array.from(layerModel.values()).some(state => state.changes.length > 0) &&
              <span><i className="geo-legend-change" /> Изменение проверенного плана</span>}
          </div>
          {!compact || !drawMap ? (
            <div className="geo-reach-list" aria-label="Объекты и участки коридора">
              {(!drawMap ? features : edges).map(feature => (
                <button type="button" className="geo-reach-button" key={feature.id}
                  aria-pressed={selectedId === feature.id}
                  onClick={() => setPicked(feature.id)}>
                  <span>{edgeName(feature, nodes)}</span>
                  <small>{!feature.geometry ? 'Геометрия отсутствует' : feature.properties.kind === 'node' ? 'Пункт коридора' :
                    stateText[layerModel.get(feature.id)?.state ?? 'base']}</small>
                </button>
              ))}
            </div>
          ) : null}
          {selected && (
            <aside className="geo-object-details" aria-label="Подробности объекта карты">
              <div className="geo-object-top">
                <div>
                  <h3>{edgeName(selected, nodes)}</h3>
                  <p>{selected.properties.kind === 'node' ? 'Пункт коридора' : stateText[selectedState?.state ?? 'base']}
                    {typeof selected.properties.length_km === 'number' ? ` · ${formatNumber(selected.properties.length_km)} км` : ''}</p>
                </div>
                {!selectedEdge && <button type="button" className="geo-close-button" aria-label="Закрыть сведения об объекте" onClick={() => setPicked(undefined)}><X size={18} /></button>}
              </div>
              <p className="geo-source-line">
                {sourceLink ? <a href={sourceLink} target="_blank" rel="noreferrer">{text(bindingSource?.data.title) ?? text(selectedSource?.source)}</a>
                  : text(selectedSource?.source) ?? 'Источник уточняется'}
                {provenanceName ? ` · ${provenanceLabels[provenanceName] ?? provenanceName}` : ''}
              </p>
              {text(selected.properties.location_basis) && <p className="geo-source-line">{text(selected.properties.location_basis)}</p>}
              {selectedState && selectedState.restrictions.length > 0 && (
                <ul className="geo-detail-list">
                  {selectedState.restrictions.map((item, index) => (
                    <li key={`${item.id}:${index}`}>{item.id} · {restrictionText[text(item.data.status) ?? ''] ?? 'Ограничение'}
                      {typeof item.data.capacity === 'number' ? ` · предел ${formatNumber(item.data.capacity)} т` : ''}
                      {typeof item.data.delay === 'number' && item.data.delay > 0 ? ` · задержка ${formatNumber(item.data.delay)} тик.` : ''}
                    </li>
                  ))}
                </ul>
              )}
              {selectedState && selectedState.slots.length > 0 && (
                <ul className="geo-detail-list" aria-label="Слоты участка">
                  {selectedState.slots.map(slot => {
                    const excluded = exclusions[slot.id] ?? text(slot.data.exclusion)
                    const slotStatus = excluded ? restrictionText[excluded] ?? 'Исключённый слот'
                      : confirmed.some(item => item.id === slot.id) ? 'Подтверждён в модели' : 'Слот по сценарию'
                    return <li key={slot.id}><span>{slot.id}</span><span>{slotStatus}</span></li>
                  })}
                </ul>
              )}
              {selectedState && selectedState.changes.length > 0 && (
                <ul className="geo-detail-list geo-change-list" aria-label="Изменения объёмов">
                  {selectedState.changes.map(change => <li key={`${change.scenario}:${change.route}`}>
                    {change.after > change.before ? <ArrowUpRight size={15} aria-hidden /> : <ArrowDownRight size={15} aria-hidden />}
                    <span>{change.route} · {change.scenario}</span>
                    <strong>{formatNumber(change.before)} → {formatNumber(change.after)} т</strong>
                  </li>)}
                </ul>
              )}
            </aside>
          )}
          {!compact && <p className="geo-map-warning">
            {realMap ? 'Для навигации используйте действующие карты и допуски.' : 'На схеме показаны модельные узлы.'} Позиций судов и гидропостов нет.
          </p>}
        </>
      )}
    </section>
  )
}
