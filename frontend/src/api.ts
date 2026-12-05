import type {components} from './schema';

export type Schema = components['schemas'];
export type Role = 'dispatcher' | 'approver' | 'analyst' | 'admin';
export type Profile = Omit<Schema['AvailableProfile'], 'role'> & {role:Role};
export type ApiOptions = {method?:'GET'|'POST'; body?:unknown; signal?:AbortSignal};
export type Api = <T>(path:string, options?:ApiOptions) => Promise<T>;

const jsonId = /^[a-f0-9]{32}$/;
export const isRecordId = (value:string) => jsonId.test(value);
export const url = encodeURIComponent;
const format = new Intl.NumberFormat('ru-RU', {maximumFractionDigits:2});

export function formatNumber(value:unknown, unit?:string) {
  return typeof value === 'number' && Number.isFinite(value)
    ? `${format.format(value)}${unit ? '\u00a0'+unit : ''}` : 'Нет данных';
}

export function formatDate(value:unknown) {
  if (typeof value !== 'string') return 'Нет даты';
  const data = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$/.exec(value);
  if (!data) return 'Нет даты';
  const [,y,m,d,time,offset] = data;
  return `${d}.${m}.${y}${time ? ' · '+time : ''}${offset ? ' UTC'+(offset==='Z'?'+00:00':offset) : ''}`;
}

export function object(value:unknown): Record<string,unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string,unknown> : {};
}

export const strings = (value:unknown):string[] =>
  Array.isArray(value) ? value.filter((item):item is string => typeof item === 'string') : [];
export const string = (value:unknown):string => typeof value === 'string' ? value : '';
export const number = (value:unknown):number|null => typeof value === 'number' && Number.isFinite(value) ? value : null;

const errors:Record<number,string> = {
  400:'Проверьте параметры запроса.',
  401:'Токен недействителен. Проверьте его и войдите снова.',
  403:'У вашей роли нет доступа к этому действию.',
  404:'Запись недоступна.',
  409:'Данные изменились. Обновите страницу.',
  413:'Объём данных превышает лимит.',
  415:'Неподдерживаемый формат запроса.',
  422:'Проверьте значения полей и диапазоны.',
  429:'Очередь расчётов заполнена. Повторите позже.',
};

export class ApiError extends Error {
  constructor(public status:number, public wait=0, message?:string, public fields:string[] = []) {
    super(message ?? errors[status] ?? 'Сервис недоступен. Повторите позже.');
  }
}

export function scopedBase(profile:unknown): profile is Profile {
  const value = object(profile);
  const id = string(value.organization_id);
  return /^[a-z0-9][a-z0-9_-]{0,62}$/.test(id)
    && value.api_base === `/organizations/${id}/api/v1`
    && ['dispatcher','approver','analyst','admin'].includes(string(value.role))
    && typeof value.corridor_id === 'string' && typeof value.configuration_version === 'string';
}

export function safePath(path:string) {
  return /^\/[a-zA-Z0-9_-]/.test(path) && !path.includes('#') && !path.includes('\\')
    && !/(?:^|\/)\.{1,2}(?:\/|\?|$)/.test(path.split('?')[0]);
}

export async function fetchJson<T>(path:string, token:string, options:ApiOptions={}, sessionSignal?:AbortSignal):Promise<T> {
  if (!safePath(path) || new URL(path, window.location.origin).origin !== window.location.origin) {
    throw new ApiError(400,0,'Недопустимый путь API.');
  }
  const timeout=AbortSignal.timeout(14000);
  const aborts = [sessionSignal, options.signal, timeout].filter((signal):signal is AbortSignal => signal != null);
  const signal=AbortSignal.any(aborts);
  const method=options.method ?? 'GET';
  try {
    const response=await fetch(path,{signal,method, credentials:'omit',cache:'no-store',redirect:'error',
      headers:{Accept:'application/json',Authorization:'Bearer '+token,
        ...(options.body === undefined ? {} : {'Content-Type':'application/json'})},
      body: options.body === undefined ? undefined : JSON.stringify(options.body)});
    if (!response.ok) {
      const wait=Number(response.headers.get('Retry-After'));
      const errorBody:unknown= response.status===422 ? await response.json().catch(() => null) : null;
      const detail=object(errorBody).detail;
      const known={budget_seconds:'время расчёта', snapshot_id:'идентификатор снимка',
        margin_per_t_rub:'маржа на тонну', avoided_fraction:'доля избегаемых расходов', reason:'основание решения'};
      const fields=Array.isArray(detail) ? detail.flatMap((item:unknown) => {
        const loc=object(item).loc;
        const key=Array.isArray(loc)?loc.at(-1):null;
        return typeof key==='string' && key in known ? [known[key as keyof typeof known]] : [];
      }) : [];
      const message=path==='/stage91/prepare' && typeof detail==='string' ? detail : undefined;
      throw new ApiError(response.status,Number.isFinite(wait) ? Math.min(120,Math.max(0,wait)) : 0,message,fields);
    }
    const value:unknown=await response.json().catch(() => null);
    if (!value || Array.isArray(value) || typeof value !== 'object') {
      throw new ApiError(502,0,'Ответ сервера имеет неизвестный формат.');
    }
    return value as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (sessionSignal?.aborted || options.signal?.aborted) throw error;
    if (method === 'POST') {
      throw new ApiError(0,0,'Команда могла сохраниться. Проверьте статус перед повтором.');
    }
    throw new ApiError(0,0,timeout.aborted?'Сервер не ответил вовремя.':'Нет связи с локальным сервером.');
  }
}

export async function discoverProfile(token:string,signal:AbortSignal) {
  const data=await fetchJson<{items?:unknown}>('/api/v1/profiles',token,{signal});
  if (!Array.isArray(data.items) || data.items.length!==1 || !scopedBase(data.items[0])) {
    throw new ApiError(502,0,'Сервер вернул неизвестный профиль.');
  }
  return data.items[0];
}

export const terminal = (status:unknown) =>
  ['verified','infeasible','timed_out','cancelled','failed'].includes(string(status));
export const canWrite = (role:Role) => role==='dispatcher' || role==='admin';

export function metricDelta(before:unknown,after:unknown) {
  const base=number(before), variant=number(after);
  if (base===null || variant===null) return null;
  return {absolute:variant-base,relative:base===0 ? null : (variant-base)/Math.abs(base)};
}

export const roleNames:Record<Role,string>={
  dispatcher:'Диспетчер', approver:'Согласующий', analyst:'Аналитик', admin:'Администратор',
};
