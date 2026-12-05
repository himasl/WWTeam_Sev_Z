import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, canWrite, discoverProfile, fetchJson, formatDate, formatNumber, isRecordId, metricDelta, safePath, scopedBase, terminal } from '../src/api';
import { queryKey } from '../src/workspace';
import type {Profile} from '../src/api';

const profile:Profile={
  organization_id:'demo_river_b',corridor_id:'fictional-river-b',configuration_version:'demo-b-v1',
  role:'dispatcher',api_base:'/organizations/demo_river_b/api/v1',
};
function environment(fetcher:unknown){
  vi.stubGlobal('window',{location:{origin:'http://127.0.0.1:4173'}});
  vi.stubGlobal('fetch',fetcher);
}
afterEach(()=>vi.unstubAllGlobals());

describe('контракты клиента',()=>{
  it('проверяет область, роль и запрет внешнего базового URL',()=>{
    expect(scopedBase(profile)).toBe(true);
    for(const api_base of ['//example.org/api/v1','https://example.org','/organizations/lorp/api/v1','/api/v1']) {
      expect(scopedBase({...profile,api_base})).toBe(false);
    }
    expect(scopedBase({...profile,role:'owner'})).toBe(false);
    expect(safePath('/runs/../context')).toBe(false);
    expect(safePath('/forecast-selection?as_of=2027-07-02')).toBe(true);
  });
  it('различает кэш компаний, ролей и снимков',()=>{
    const first=queryKey(profile,'/runs/example','snapshot-a');
    expect(first).not.toEqual(queryKey({...profile,organization_id:'lorp'},'/runs/example','snapshot-a'));
    expect(first).not.toEqual(queryKey({...profile,role:'approver'},'/runs/example','snapshot-a'));
    expect(first).not.toEqual(queryKey(profile,'/runs/example','snapshot-b'));
  });
  it('сохраняет календарный день, единицы, пустые значения и нулевую базу',()=>{
    expect(formatDate('2026-09-21')).toBe('21.09.2026');
    expect(formatDate('2027-07-03T00:00:00+08:00')).toBe('03.07.2027 · 00:00 UTC+08:00');
    expect(formatNumber(null,'т')).toBe('Нет данных');
    expect(formatNumber(0,'т')).toBe('0\u00a0т');
    expect(metricDelta(0,8)).toEqual({absolute:8,relative:null});
    expect(metricDelta(null,8)).toBeNull();
    expect(metricDelta(10,12)).toEqual({absolute:2,relative:.2});
  });
  it('разделяет роли и терминальные статусы',()=>{
    expect(canWrite('approver')).toBe(false);
    expect(canWrite('dispatcher')).toBe(true);
    expect(canWrite('admin')).toBe(true);
    expect(terminal('running')).toBe(false);
    for (const status of ['verified','infeasible','timed_out','cancelled','failed'])expect(terminal(status)).toBe(true);
    expect(isRecordId('a'.repeat(32))).toBe(true);
    expect(isRecordId('a'.repeat(64))).toBe(false);
  });
  it('отклоняет профиль с несовместимым URL, читает JSON только один раз',async()=>{
    const fn=vi.fn().mockImplementation(()=>Response.json({items:[{...profile,api_base:'https://example.org/api/v1'}]}));
    environment(fn);
    await expect(discoverProfile('unit-only',new AbortController().signal)).rejects.toMatchObject({status:502});
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn.mock.calls[0][0]).toBe('/api/v1/profiles');
  });
  it('отклоняет неожиданный JSON и не ретраит мутации',async()=>{
    const fn=vi.fn().mockImplementation(()=>new Response('<html>proxy</html>',{status:200}));
    environment(fn);
    await expect(fetchJson('/context','unit-only')).rejects.toMatchObject({status:502});
    fn.mockImplementation(()=>new Response(null,{status:429,headers:{'Retry-After':'4'}}));
    await expect(fetchJson('/runs','unit-only',{method:'POST',body:{}})).rejects.toMatchObject({status:429,wait:4});
    expect(fn).toHaveBeenCalledTimes(2);
  });
  it('отменяет старое чтение при завершении сессии',async()=>{
    const fn=vi.fn().mockImplementation((_path:string,opts:RequestInit)=>new Promise((_,reject)=>{
      opts.signal?.addEventListener('abort',()=>reject(opts.signal?.reason),{once:true});
    }));
    environment(fn);
    const session=new AbortController();
    const promise=fetchJson('/context','unit-only',{},session.signal);
    session.abort();
    await expect(promise).rejects.toMatchObject({name:'AbortError'});
  });
  it('не передаёт токен внешнему адресу и не следует редиректам',async()=>{
    const fn=vi.fn().mockImplementation(()=>new Response(null,{status:403}));
    environment(fn);
    await expect(fetchJson('//external.invalid/path','unit-only')).rejects.toBeInstanceOf(ApiError);
    expect(fn).not.toHaveBeenCalled();
    await expect(fetchJson('/runs','unit-only')).rejects.toMatchObject({status:403});
    expect(fn.mock.calls[0][1].redirect).toBe('error');
  });
});
