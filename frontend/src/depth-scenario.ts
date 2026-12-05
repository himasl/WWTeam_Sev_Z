// The Yana demo has synthetic vessel envelopes, not verified vessel curves.
// Compile a monotone linear draft constraint into an integer slot capacity.
type Obj = Record<string, unknown>
const obj = (v: unknown): Obj => typeof v === 'object' && v !== null && !Array.isArray(v) ? v as Obj : {}
const int = (v: unknown): number => { if (typeof v !== 'number' || !Number.isSafeInteger(v) || v < 0) throw new Error('Неверный целочисленный параметр снимка.'); return v }
const name = (v: unknown): string => { if (typeof v !== 'string' || !v) throw new Error('Нет ID участка или судна.'); return v }
export const DEPTH_STATIONS = {nizhneyansk:'Нижнеянск',severny:'Северный','ust-kuiga':'Усть-Куйга'} as const
export type DepthNode = keyof typeof DEPTH_STATIONS
export type DepthBounds = Record<DepthNode,number>
const ENVELOPES: Record<string,{empty:number;full:number;capacity:number}> = {
  'demo-main':{empty:100,full:160,capacity:40},
  'demo-reserve':{empty:80,full:100,capacity:18},
  'demo-late':{empty:80,full:100,capacity:8},
}
// Display uses the very same synthetic envelopes as the depth-stress compiler.
export function demoDraftAtCargo(vehicle:string, cargo:number): number | undefined {
  const env=ENVELOPES[vehicle];
  if(!env || !Number.isFinite(cargo) || cargo<0 || cargo>env.capacity) return undefined;
  return env.empty+(env.full-env.empty)*cargo/env.capacity;
}
export function demoSlotDraft(vehicle:string, capacity:number, snapshotDraft:number, cargo=capacity): number | undefined {
  const env=ENVELOPES[vehicle];
  const atCapacity=demoDraftAtCargo(vehicle,capacity);
  if(!env || atCapacity===undefined || !Number.isFinite(snapshotDraft) || cargo>capacity ||
    (snapshotDraft!==env.full && snapshotDraft!==Math.ceil(atCapacity-1e-9))) return undefined;
  return demoDraftAtCargo(vehicle,cargo);
}
export type DepthRow = {id:string;vehicle:string;from:string;to:string;depth:number;oldCap:number;cap:number;draft:number;limit:number;status:string}
export function compileDepthScenario(base:unknown, depths:DepthBounds, clearance:number, cut:string, horizon:number, model:string) {
  if (!Number.isSafeInteger(clearance) || clearance < 0 || clearance > 1000) throw new Error('Запас под килем должен быть целым числом 0–1000 см.')
  if (!Object.keys(DEPTH_STATIONS).every(k=>Number.isFinite(depths[k as DepthNode])&&depths[k as DepthNode]>=0)) throw new Error('Нужны глубины всех трёх пунктов.')
  const payload = structuredClone(obj(base)); const p = obj(payload.problem)
  if(payload.schema !== 'zavoz.snapshot.v1'||p.provenance !== 'SYNTHETIC'||p.operational_policy != null || !Array.isArray(p.legs)) throw new Error('Выберите обычный синтетический сценарий Яны, не бюджетный.')
  if(String(p.version).startsWith('depth-stress-v1:')) throw new Error('Выберите исходный сценарий, не ранее импортированный стресс.')
  if(Object.values(obj(p.locks)).some(q=>typeof q==='number'&&q>0)) throw new Error('В снимке есть закреплённые брони. Используйте исходный сценарий без них.')
  const rows:DepthRow[]=[]
  p.legs=p.legs.map(raw=>{
    const leg=obj(raw); if(leg.mode!=='river') return leg
    const id=name(leg.id), vehicle=name(leg.vehicle), from=name(leg.origin), to=name(leg.target)
    const a=depths[from as DepthNode], b=depths[to as DepthNode]
    if(!Number.isFinite(a)||!Number.isFinite(b)) throw new Error('Нет привязки глубины к плечу '+id)
    const depth=Math.min(a,b)
    const oldCap=int(leg.capacity), oldLimit=int(leg.allowed_cm), oldDraft=int(leg.draft_cm)
    const env=ENVELOPES[vehicle]
    if(!env) throw new Error('Нет синтетической кривой осадки для '+vehicle)
    if(oldCap>env.capacity||oldDraft!==env.full) throw new Error('Характеристики '+vehicle+' отличаются от проверенного демо.')
    if(int(leg.depart)<int(p.as_of)) throw new Error('Нельзя менять уже начатое плечо '+id)
    // Existing administrative limit is never increased. A zero/unknown limit is not opened.
    const limit=Math.max(0,Math.min(oldLimit,Math.floor(depth-clearance)))
    const slope=(env.full-env.empty)/env.capacity
    let cap=Math.max(0,Math.min(oldCap,Math.floor((limit-env.empty)/slope)))
    while(cap>0 && Math.ceil(env.empty+slope*cap-1e-9)>limit) cap--
    const status=leg.status==='confirmed' && oldLimit>0 && oldDraft<=oldLimit && leg.compatible!==false && cap>0 ? 'confirmed' : leg.status==='confirmed'?'closed':String(leg.status)
    if(status!=='confirmed') cap=0
    const draft=Math.ceil(env.empty+slope*cap-1e-9)
    rows.push({id,vehicle,from,to,depth,oldCap,cap,draft,limit,status})
    return {...leg,capacity:cap,draft_cm:draft,allowed_cm:limit,status}
  })
  if(!rows.length) throw new Error('В снимке нет речных плеч.')
  // Keep all scenarios, locks (zero only), references, costs and historical legs unchanged.
  // Use a clearly marked static sensitivity stress; no date binding to the base schedule is asserted.
  p.version=`depth-stress-v1:${cut}+${horizon}:${model}:N${depths.nizhneyansk.toFixed(2)}:S${depths.severny.toFixed(2)}:U${depths['ust-kuiga'].toFixed(2)}:ukc${clearance}:base:${String(p.version).slice(0,180)}`
  payload.problem=p
  return {payload,rows}
}
