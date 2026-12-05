import { useState } from 'react';
import { object } from './api';
import { formatNumber, useApiQuery, useWorkspace } from './workspace';

const entries = (value: unknown) => Array.isArray(value) ? value.map(object) : [];
type Json = Record<string, unknown>;
const text = (value: unknown) => typeof value === 'string' ? value : '';
const modes: Record<string, string> = { river:'Река', road:'Автомобиль', 'winter-road':'Автозимник', transfer:'Перевалка' };
const reasons: Record<string, string> = {
  unknown_depth_or_ice_for_transit:'Нет данных о глубине или льде на время рейса',
  no_data_beyond_forecast_horizon:'Нет данных за горизонтом прогноза',
  prior_closure_or_incompatibility:'Исходное закрытие или ограничение совместимости',
  road_gross_weight:'Учтена полная масса автомобиля',
  road_approval_unconfirmed:'Нет подтверждённого окна проезда',
  depth_envelope:'Ограничение по глубине и осадке',
};

export function Stage9Replay() {
  const legacy = useWorkspace().context.legacy_yana;
  const [open,setOpen] = useState(false);
  const query = useApiQuery<Json>(legacy && open ? '/stage9/multimodal-replay' : null);
  if (!legacy) return null;

  const data = object(query.data);
  const corrected = object(data.corrected_replay);
  const solution = object(corrected.solution);
  const rows = [
    ['Исходный план по расписанию', object(data.original_as_planned)],
    ['Исходный после проверки допуска', object(data.original_after_gate)],
    ['Корректировка с перевалкой', solution],
  ] as const;
  return <details className="panel" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Яна 2026 · сравнение реки и автоперевозки</summary>
    {open && (query.isPending ? <p role="status">Загружаем проверенный пример…</p>
      : query.isError ? <p role="alert">Пример недоступен.</p> : <>
        <p className="hydro-note">Уровни и ограничение АЛБВВП подтверждены. Рейсы, груз и расходы смоделированы.</p>
        <div className="hydro-table"><table aria-label="Сравнение планов Яны">
          <thead><tr><th>План</th><th>Доставлено</th><th>Дефицит</th><th>Перевозка</th></tr></thead>
          <tbody>{rows.map(([label,row]) => <tr key={label}><th scope="row">{label}</th>
            <td>{formatNumber(row.tonnes_received,'т')}</td><td>{formatNumber(row.shortage_t,'т')}</td>
            <td>{formatNumber(row.transport_spend_rub,'₽')}</td></tr>)}</tbody>
        </table></div>
        <div className="hydro-table"><table aria-label="Маршрут и перевалка">
          <thead><tr><th>Способ</th><th>Откуда</th><th>Куда</th><th>Груз</th><th>Загрузка</th></tr></thead>
          <tbody>{entries(solution.assignments).flatMap(row => entries(row.legs).map(leg =>
            <tr key={text(row.route) + text(leg.id)}><th scope="row">{modes[text(leg.mode)] ?? text(leg.mode)}</th>
              <td>{text(leg.origin)}</td><td>{text(leg.destination)}</td><td>{formatNumber(row.cargo_t,'т')}</td>
              <td>{typeof leg.utilization === 'number' ? formatNumber(100*leg.utilization,'%') : '—'}</td></tr>
          ))}</tbody>
        </table></div>
        <ul>{entries(corrected.restrictions).map(row => <li key={text(row.leg)}>
          {modes[text(row.leg)] ?? text(row.leg)} · {formatNumber(row.capacity_t,'т')} · {reasons[text(row.reason)] ?? text(row.reason)}
        </li>)}</ul>
        {solution.verified === true && <p className="hydro-note">Модельный план проверен независимым симулятором.</p>}
      </>)}
  </details>;
}

export function Stage9Economics() {
  const legacy = useWorkspace().context.legacy_yana;
  const [open,setOpen] = useState(false);
  const [factor,setFactor] = useState('');
  const [season,setSeason] = useState('');
  const params = new URLSearchParams();
  if (factor !== '' && Number(factor) >= 0 && Number(factor) <= 100) params.set('realization',String(Number(factor)/100));
  if (/^\d+$/.test(season) && Number(season) >= 1 && Number(season) <= 305) params.set('annual_active_days',season);
  const query = useApiQuery<Json>(legacy && open ? '/stage9/economics?' + params : null);
  if (!legacy) return null;

  const result = object(query.data);
  const names = object(result.scenario_labels);
  const rows = Object.entries(object(result.scenarios));
  return <details className="panel" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Пилот ЛОРП · 90 дней и 12 месяцев</summary>
    {open && <>
      <p className="hydro-note">Один коридор, сценарные ставки. Фактический эффект пока не измерен.</p>
      <div className="hydro-filters">
        <label className="field">Доля ожидаемого эффекта, %<input type="number" min="0" max="100" step="1"
          placeholder="По сценарию" value={factor} onChange={event => setFactor(event.target.value)} /></label>
        <label className="field">Дней навигационной экспозиции<input type="number" min="1" max="305" step="1"
          placeholder="По сценарию" value={season} onChange={event => setSeason(event.target.value)} /></label>
      </div>
      {query.isPending ? <p role="status">Считаем эффект…</p>
        : query.isError ? <p role="alert">Расчёт недоступен.</p>
        : <div className="hydro-table"><table aria-label="Эффект пилота и годового внедрения">
          <thead><tr><th>Сценарий</th><th>Период</th><th>Затраты</th><th>Чистый эффект</th><th>ROI</th><th>Окупаемость</th></tr></thead>
          <tbody>{rows.flatMap(([key,value]) => (['pilot_90d','year_12m'] as const).map(phase => {
            const row = object(object(value)[phase]);
            return <tr key={key + phase}><th scope="row">{text(names[key])}</th>
              <td>{phase === 'pilot_90d' ? '90 дней' : '12 месяцев'}</td>
              <td>{formatNumber(row.incremental_cost_rub,'₽')}</td>
              <td>{formatNumber(row.expected_net_effect_rub,'₽')}</td>
              <td>{typeof row.roi === 'number' ? formatNumber(100*row.roi,'%') : '—'}</td>
              <td>{row.payback_days == null ? '—' : formatNumber(row.payback_days,'дн.')}</td>
            </tr>;
          }))}</tbody>
        </table></div>}
    </>}
  </details>;
}
