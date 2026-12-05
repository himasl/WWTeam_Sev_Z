import type {ReactNode} from 'react';
import { AlertCircle, CircleHelp, Info, LoaderCircle, RotateCw, X } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { ApiError } from './api';

export function Panel({title,icon,actions,children,className=''}:{title?:string;icon?:ReactNode;actions?:ReactNode;children:ReactNode;className?:string}) {
  return <section className={`panel ${className}`}>
    {title && <div className="panel-title"><h2>{icon}{title}</h2>{actions}</div>}
    {children}
  </section>;
}
export function Status({children,tone='neutral'}:{children:ReactNode;tone?:'neutral'|'good'|'warn'|'bad'|'info'}) {
  return <span className={`tag tone-${tone}`}>{children}</span>;
}
export function Empty({title='Нет данных', children}:{title?:string;children?:ReactNode}) {
  return <div className="empty"><CircleHelp size={21} aria-hidden="true"/><strong>{title}</strong>{children && <div>{children}</div>}</div>;
}
export function Load({label='Загрузка данных'}:{label?:string}) {
  return <div className="loading" role="status"><LoaderCircle size={18} aria-hidden="true"/>{label}…</div>;
}
export function ErrorState({error,retry}:{error:unknown;retry?:()=>void}) {
  return <div role="alert" className="notice tone-bad">
    <AlertCircle size={18}/><div>
      {error instanceof ApiError ? error.message : 'Действие прервано. Проверьте соединение и повторите.'}
      {error instanceof ApiError && error.wait>0 && <span> Повтор через {error.wait} с.</span>}
      {error instanceof ApiError && error.fields.length>0 && <span> Поля: {error.fields.join(', ')}.</span>}
    </div>{retry && <button className="button small" onClick={retry}><RotateCw size={14}/>Повторить</button>}
  </div>;
}
export function InfoNote({children}:{children:ReactNode}) {
  return <div className="notice tone-info"><Info size={17}/><div>{children}</div></div>;
}
export function Modal({title,onClose,children}:{title:string;onClose:()=>void;children:ReactNode}) {
  const ref=useRef<HTMLDialogElement>(null);
  useEffect(()=>{
    const dialog=ref.current;
    const target=document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialog?.showModal();
    return ()=>{ dialog?.close(); target?.focus(); };
  },[]);
  return <dialog ref={ref} aria-label={title} onCancel={event=>{event.preventDefault();onClose();}}>
    <div className="panel-title"><h2>{title}</h2><button className="icon-button" aria-label="Закрыть" onClick={onClose}><X size={20}/></button></div>
    {children}
  </dialog>;
}
