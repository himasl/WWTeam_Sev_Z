import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Activity, CalendarDays, ChevronDown, Coins, Database, History as HistoryIcon, Layers3, LayoutGrid, LogOut, Map as MapIcon, MoreHorizontal, Ship, SlidersHorizontal, UserRound, Waves, X } from 'lucide-react';
import { Link, NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { ApiError, canWrite, discoverProfile, formatDate, formatNumber, roleNames, url } from './api';
import type {Schema} from './api';
import { SessionContext, useApiQuery, useScope, WorkspaceContext } from './workspace';
import type {Session} from './workspace';
import { ErrorState, Load } from './ui';
import { Operations } from './operations';
import { CorridorMap } from './geo';
import { Forecasts } from './forecasts';
import { Planning } from './planning';
import { Fleet, Economics, History, Sources } from './secondary';

const navigation=[
  ['/', 'Оперативный центр', LayoutGrid], ['/map','Карта',MapIcon], ['/fleet','Флот и рейсы',Ship],
  ['/forecasts','Прогнозы',Activity], ['/planning','Сценарии',Layers3], ['/economics','Экономика',Coins],
  ['/history','История',HistoryIcon], ['/sources','Источники данных',Database],
] as const;

export const caseLabel=(key:string)=>key.startsWith('stage7-criticality-v1-')
  ? 'Критичность · '+formatNumber(Number(key.slice('stage7-criticality-v1-'.length)),'₽')
  : caseNames[key] || key;
const caseNames:Record<string,string>={
  early:'Ранняя реакция', normal:'Штатная навигация', late:'Поздняя реакция',
  limited_reserve:'Ограниченный резерв', no_resources:'Все слоты закрыты',
  imported:'Импортированный снимок',
};
type Resume = {org:string;draft:string};
type Authenticated = {session:Session;client:QueryClient;initialDraft:string|null};

export function Brand() {
  return <div className="brand"><span className="mark"><Waves size={22} strokeWidth={2.2}/></span><span>Завозу Быть<span className="brand-punctuation">!</span></span></div>;
}

export function App() {
  const [active,setActive]=useState<Authenticated|null>(null);
  const [notice,setNotice]=useState('');
  const [resume,setResume]=useState<Resume|null>(null);
  const navigate=useNavigate();
  const current=useRef<Authenticated|null>(null);

  function end(auth:Authenticated,expired=false,next:Resume|null=null) {
    if(current.current!==auth) return;
    auth.session.controller.abort();
    void auth.client.cancelQueries();
    auth.client.clear();
    current.current=null;
    setActive(null);
    setResume(next);
    setNotice(expired ? 'Сессия истекла. Войдите с действующим токеном.' : '');
    navigate('/',{replace:true});
  }
  function start(session:Session) {
    const initialDraft=resume?.org===session.profile.organization_id ? resume.draft : null;
    const client=new QueryClient({defaultOptions:{mutations:{retry:false}}});
    const auth={session,client,initialDraft};
    current.current=auth;
    setActive(auth);
    setNotice('');
    setResume(null);
    navigate(initialDraft ? '/planning' : '/', {replace:true});
  }
  if(!active) return <Login onLogin={start} notice={notice} resume={!!resume}/>;
  return <QueryClientProvider client={active.client}>
    <SessionContext.Provider value={{session:active.session,expire:()=>end(active,true),exit:()=>end(active)}}>
      <Layout initialDraft={active.initialDraft} endForApproval={draft=>end(active,false,{draft,org:active.session.profile.organization_id})}/>
    </SessionContext.Provider>
  </QueryClientProvider>;
}

function Login({onLogin,notice,resume}:{onLogin:(session:Session)=>void;notice:string;resume:boolean}) {
  const [token,setToken]=useState('');
  const [error,setError]=useState<unknown>(null);
  const pending=useRef<AbortController|null>(null);
  const [busy,setBusy]=useState(false);
  useEffect(()=>()=>pending.current?.abort(),[]);
  async function connect() {
    if(pending.current || !token.trim()) return;
    const controller=new AbortController();
    pending.current=controller;
    setError(null);
    setBusy(true);
    try {
      const secret=token.trim();
      const profile=await discoverProfile(secret,controller.signal);
      if(controller.signal.aborted) return;
      pending.current=null;
      setToken('');
      onLogin({profile,token:secret,controller:new AbortController()});
    } catch (issue) {
      if(!controller.signal.aborted) setError(issue);
    } finally {
      if(pending.current===controller) {
        pending.current=null;
        setBusy(false);
      }
    }
  }
  return <main className="login-layout">
    <div className="login-product">
      <Brand/>
      <div className="login-copy"><h1>Планирование северного завоза</h1><p>Прогнозируем изменение глубины рек и предлагаем корректировки перевозок, чтобы населённые пункты вовремя получали топливо.</p></div>
      <span className="login-footer">Защищённый локальный демо-доступ</span>
    </div>
    <div className="login-main">
      <form className="panel login-form" onSubmit={event=>{event.preventDefault();void connect();}}>
        <h2>{resume ? 'Вход для согласования' : 'Вход в рабочую область'}</h2>
        {resume && <p className="muted">Введите токен согласующего вашей организации.</p>}
        {notice && <p className="notice tone-warn" role="alert">{notice}</p>}
        {error!=null && <ErrorState error={error}/>}
        <label className="field">Локальный токен<input name="token" autoComplete="off" autoCapitalize="none" spellCheck={false} required
          type="password" maxLength={512} value={token} onChange={event=>setToken(event.target.value)}/></label>
        <button className="button primary" disabled={!token.trim()||busy} type="submit">{busy ? 'Проверяем токен…' : 'Войти'}</button>
        <details className="disclosure"><summary>Где взять токен?</summary>Получите токен для своей роли у администратора демо.</details>
      </form>
    </div>
  </main>;
}

function Layout({initialDraft,endForApproval}:{initialDraft:string|null;endForApproval:(draft:string)=>void}) {
  const {session,exit}=useScope();
  const {profile}=session;
  const {pathname}=useLocation();
  useLayoutEffect(()=>{window.scrollTo(0,0);},[pathname]);
  const [selectedCase,setSelectedCase]=useState('');
  const [runId,setRun]=useState<string|null>(null);
  const [draftId,setDraft]=useState<string|null>(initialDraft);
  const [knownRuns,setKnownRuns]=useState<string[]>([]);
  const [knownDrafts,setKnownDrafts]=useState<string[]>(initialDraft?[initialDraft]:[]);
  const [online,setOnline]=useState(navigator.onLine);
  useEffect(()=>{
    function update(){setOnline(navigator.onLine);}
    addEventListener('offline',update);addEventListener('online',update);
    return ()=>{removeEventListener('offline',update);removeEventListener('online',update);};
  },[]);
  const context=useApiQuery<Schema['ProfileContext']>('/context');
  const list=useApiQuery<Schema['CorridorIndex']>('/corridors');
  const cases=Array.isArray(list.data?.cases)
    ? list.data.cases.filter(item=>item && typeof item.scope==='string' && typeof item.id==='string') : [];
  const caseId=cases.some(item=>item.scope===selectedCase) ? selectedCase :
    cases.find(item=>item.scope==='early')?.scope ?? cases[0]?.scope ?? '';
  const corridor=useApiQuery<Schema['Corridor']>(caseId?'/corridor/'+url(caseId):null);
  const [navExpanded,expandNav]=useState(false);
  const [mobileMore,setMobileMore]=useState(false);
  const scopeSnapshot=useRef<string|null>(null);
  useLayoutEffect(()=>{
    scopeSnapshot.current=corridor.data?.snapshot_id??null;
  },[caseId,corridor.data?.snapshot_id]);
  function setCaseId(value:string, expectedSnapshot?:string) {
    if(value===caseId||(expectedSnapshot && scopeSnapshot.current!==expectedSnapshot))return;
    scopeSnapshot.current=null;
    setSelectedCase(value);
    setRun(null);
    setDraft(null);
  }
  function trackRun(value:string|null, expectedSnapshot?:string) {
    if(value) setKnownRuns(list=>[value,...list.filter(id=>id!==value)].slice(0,40));
    if(expectedSnapshot && scopeSnapshot.current!==expectedSnapshot)return false;
    setRun(value);
    return true;
  }
  function trackDraft(value:string|null, expectedSnapshot?:string) {
    if(value) setKnownDrafts(list=>[value,...list.filter(id=>id!==value)].slice(0,40));
    if(expectedSnapshot && scopeSnapshot.current!==expectedSnapshot)return false;
    setDraft(value);
    return true;
  }
  const info=context.data;
  const selected=corridor.data;
  const broken=(info&&(info.organization_id!==profile.organization_id || typeof info.corridor_label!=='string')) ||
    (list.data && (!Array.isArray(list.data.cases)||list.data.cases.length!==cases.length)) ||
    (selected && (typeof selected.snapshot_id!=='string'||typeof selected.forecast_id!=='string'||!selected.preflight
      ||!Array.isArray(selected.restrictions)));
  const mainError=context.error||list.error||corridor.error||(broken?new ApiError(502,0,'Ответ по коридору имеет неизвестный формат.'):null);
  const planningLabel=canWrite(profile.role)?'Рассчитать варианты':'Открыть сценарии';
  const subtitle=info?.legacy_yana?'ПАО «ЛОРП»':info?.organization_label??'Рабочая область';
  return <div className="app-shell">
    <a className="skip" href="#content">Перейти к содержанию</a>
    <aside className={`sidebar ${navExpanded?'nav-open':''}`}>
      <Link to="/" className="home-link" aria-label="Завозу Быть. На главную"><Brand/></Link>
      <button className="mobile-menu icon-button" aria-expanded={navExpanded} aria-label="Меню разделов" onClick={()=>expandNav(value=>!value)}><LayoutGrid size={21}/></button>
      <nav aria-label="Разделы приложения" className="nav-links">{navigation.map(([to,label,Icon])=>
        <NavLink key={to} to={to} end={to==='/'} title={label} aria-label={label} onClick={()=>expandNav(false)}>
          <Icon size={20} strokeWidth={1.8}/><span>{label}</span>
        </NavLink>)}</nav>
      <div className="sidebar-bottom">
        <div className="mode"><span className="status-dot"/><span>{online ? 'Демо' : 'Нет сети'}</span></div>
        <div className="user-row"><span className="user-icon"><UserRound size={17}/></span><span><b>{roleNames[profile.role]}</b><small>{subtitle}</small></span></div>
        <button className="logout" onClick={exit} title="Сменить токен" aria-label="Сменить токен"><LogOut size={18}/><span>Сменить токен</span></button>
      </div>
    </aside>
    <nav className="mobile-bottom-nav" aria-label="Быстрая навигация">
      <NavLink to="/" end><LayoutGrid size={20}/><span>Главная</span></NavLink>
      <NavLink to="/map"><MapIcon size={20}/><span>Карта</span></NavLink>
      <NavLink to="/forecasts"><Activity size={20}/><span>Прогнозы</span></NavLink>
      <NavLink to="/planning"><Layers3 size={20}/><span>Сценарии</span></NavLink>
      <button type="button" aria-expanded={mobileMore} aria-haspopup="dialog" onClick={()=>setMobileMore(value=>!value)}><MoreHorizontal size={20}/><span>Ещё</span></button>
    </nav>
    {mobileMore && <div className="mobile-more-backdrop" role="presentation" onClick={()=>setMobileMore(false)}>
      <div className="mobile-more-sheet" role="dialog" aria-modal="true" aria-label="Дополнительные разделы" onClick={event=>event.stopPropagation()}>
        <div className="mobile-more-title"><b>Дополнительно</b><button type="button" className="icon-button" aria-label="Закрыть" onClick={()=>setMobileMore(false)}><X size={18}/></button></div>
        {[['/fleet','Флот и рейсы',Ship],['/economics','Экономика',Coins],['/history','История',HistoryIcon],['/sources','Источники данных',Database]].map(([to,label,Icon])=>{
          const Destination=Icon as typeof Ship;
          return <Link key={String(to)} to={String(to)} onClick={()=>setMobileMore(false)}><Destination size={19}/><span>{String(label)}</span></Link>;
        })}
      </div>
    </div>}
    <div className="main-shell">
      <header className="context-bar">
        <div className="context-item carrier"><small>Перевозчик</small><strong title={subtitle}>{subtitle}</strong></div>
        <div className="context-item corridor-context"><small>Коридор</small><strong title={info?.corridor_label}>{info?.corridor_label??'Загрузка…'}</strong></div>
        <label className="context-select"><small>Сценарий</small><select value={caseId} aria-label="Сценарий коридора" disabled={!cases.length}
          onChange={event=>setCaseId(event.target.value)}>
          {cases.map(item=><option key={item.scope} value={item.scope}>{caseLabel(item.scope)}</option>)}
        </select><ChevronDown size={16}/></label>
        <Link className="button primary top-action" to="/planning" aria-label={planningLabel}><SlidersHorizontal size={17}/><span>{planningLabel}</span></Link>
      </header>
      <main id="content" className="page-content">
        {!online && <div className="notice tone-warn" role="status">Браузер сообщает об отсутствии сети. Локальный сервис может работать.</div>}
        {mainError ? <ErrorState error={mainError} retry={()=>{void context.refetch();void list.refetch();if(caseId)void corridor.refetch();}}/> :
        !info || !selected ? <Load label="Открываем коридор"/> :
        <WorkspaceContext.Provider value={{profile,context:info,caseId,setCaseId,corridor:selected,cases,
          runId,setRunId:trackRun,draftId,setDraftId:trackDraft,knownRuns,knownDrafts}}>
          <div className="context-strip"><CalendarDays size={15}/><span>Срез {formatDate(selected.as_of)}</span>

            <details className="context-version"><summary>Версия конфигурации</summary><code>{info.configuration_version}</code></details>
            {!info.legacy_yana && <span className="tag tone-info">Синтетический перевозчик</span>}
          </div>
          <Routes>
            <Route path="/" element={<Operations/>}/>
            <Route path="/map" element={<CorridorMap runId={runId??undefined}/>}/>
            <Route path="/forecasts" element={<><h1>Прогнозы и риски</h1><Forecasts/></>}/>
            <Route path="/planning" element={<Planning switchForApproval={endForApproval}/>}/>
            <Route path="/fleet" element={<Fleet/>}/>
            <Route path="/economics" element={<Economics/>}/>
            <Route path="/history" element={<History/>}/>
            <Route path="/sources" element={<Sources/>}/>
            <Route path="*" element={<Navigate to="/" replace/>}/>
          </Routes>
        </WorkspaceContext.Provider>}
      </main>
    </div>
  </div>;
}
