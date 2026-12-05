import { useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Upload } from 'lucide-react';
import { ApiError, canWrite, object, url } from './api';
import type { Schema } from './api';
import { ErrorState, Modal } from './ui';
import { snapshotCsvTemplate, snapshotFromCsv } from './snapshot-csv';
import { queryKey, useApi, useScope, useWorkspace } from './workspace';

const MAX_BYTES = 512 * 1024;
const IMPORTED = '/corridor/imported';
const INDEX = '/corridors';

type Selection = { name:string; payload:Record<string,unknown>; version:string; days:number;
  csv?:{baseId:string;baseVersion:string;rows:number;updatedDemand:number} };

export function SnapshotImport() {
  const { context, profile, corridor, setCaseId } = useWorkspace();
  const { session } = useScope();
  const api = useApi();
  const cache = useQueryClient();
  const [open,setOpen] = useState(false);
  const [selected,setSelected] = useState<Selection|null>(null);
  const [error,setError] = useState<unknown>(null);
  const [reading,setReading] = useState(false);
  const [templateBusy,setTemplateBusy] = useState(false);
  const [pending,setPending] = useState(false);
  const [notice,setNotice] = useState('');
  const readId = useRef(0);
  const submitting = useRef(false);

  function close() {
    if (submitting.current) return;
    readId.current++;
    setOpen(false);
    setReading(false);
    setSelected(null);
    setError(null);
  }

  async function readBase(snapshotId:string) {
    const path='/snapshots/'+url(snapshotId);
    const base=await cache.fetchQuery({queryKey:queryKey(profile,path,snapshotId),staleTime:30000,
      queryFn:({signal})=>api<Schema['SnapshotDetail']>(path,{signal})});
    if(base.id!==snapshotId) throw new ApiError(409,0,'Выбранный снимок изменился. Выберите файл снова.');
    return base;
  }

  async function downloadTemplate() {
    setTemplateBusy(true);
    setError(null);
    const id=readId.current;
    try {
      const base=await readBase(corridor.snapshot_id);
      if(id!==readId.current||session.controller.signal.aborted) return;
      const link=document.createElement('a');
      const blob=URL.createObjectURL(new Blob([snapshotCsvTemplate(base.payload)],{type:'text/csv;charset=utf-8'}));
      link.href=blob;
      link.download='snapshot-stocks.csv';
      link.click();
      setTimeout(()=>URL.revokeObjectURL(blob),0);
    } catch(issue) {
      if(id===readId.current&&!session.controller.signal.aborted) setError(issue);
    } finally {setTemplateBusy(false);}
  }

  async function choose(file?:File) {
    const id = ++readId.current;
    setSelected(null);
    setError(null);
    setReading(false);
    if (!file) return;
    if (file.size > MAX_BYTES) {
      setError(new ApiError(413,0,'Файл больше 512 КиБ.'));
      return;
    }
    setReading(true);
    try {
      const source=await file.text();
      if (id !== readId.current) return;
      let csv:Selection['csv'];
      let payload:Record<string,unknown>;
      if (/\.csv$/i.test(file.name)) {
        const base=await readBase(corridor.snapshot_id);
        if(id!==readId.current||session.controller.signal.aborted) return;
        const result=snapshotFromCsv(source,base.payload);
        payload=result.payload;
        csv={baseId:base.id,baseVersion:base.version,rows:result.rows,updatedDemand:result.updatedDemand};
      } else payload=object(JSON.parse(source));
      const problem = object(payload.problem);
      const { version, days } = problem;
      if (payload.schema !== 'zavoz.snapshot.v1' || typeof version !== 'string' || !version.trim() || version.length > 512
        || typeof days !== 'number' || !Number.isInteger(days) || days < 1 || days > 90) {
        setError(new ApiError(422,0,'Нужен снимок zavoz.snapshot.v1 с версией и горизонтом от 1 до 90 суток.'));
        return;
      }
      if ((problem.provenance ?? 'SYNTHETIC') !== 'SYNTHETIC') {
        setError(new ApiError(422,0,'Демо принимает только синтетические снимки.'));
        return;
      }
      setSelected({name:file.name,payload,version,days,csv});
    } catch (issue) {
      if(id===readId.current&&!session.controller.signal.aborted) setError(issue instanceof ApiError ? issue :
        new ApiError(400,0,/\.csv$/i.test(file.name)?'Не удалось прочитать CSV. Сохраните таблицу в UTF-8.':'Не удалось прочитать JSON. Проверьте файл.'));
    } finally {
      if (id === readId.current) setReading(false);
    }
  }

  async function upload() {
    if (!selected || submitting.current) return;
    if(selected.csv && selected.csv.baseId!==corridor.snapshot_id) {
      setError(new ApiError(409,0,'Исходный сценарий изменился. Выберите CSV ещё раз.'));
      setSelected(null);
      return;
    }
    submitting.current = true;
    setPending(true);
    setError(null);
    const previous = corridor.snapshot_id;
    let saved = false;
    try {
      const result = await api<Schema['SnapshotRef']>('/snapshots',{method:'POST',body:selected.payload});
      saved = true;
      const indexKey = queryKey(profile,INDEX,null);
      const corridorKey = queryKey(profile,IMPORTED,null);
      await Promise.all([cache.cancelQueries({queryKey:indexKey,exact:true}),
        cache.cancelQueries({queryKey:corridorKey,exact:true})]);
      const list = await cache.fetchQuery({queryKey:indexKey,staleTime:0,queryFn:({signal})=>api<Schema['CorridorIndex']>(INDEX,{signal})});
      const current = list.cases.find(row=>row.scope==='imported');
      let active = current?.id === result.snapshot_id;
      if (active) {
        const summary = await cache.fetchQuery({
          queryKey:corridorKey,staleTime:0,queryFn:({signal})=>api<Schema['Corridor']>(IMPORTED,{signal}),
        });
        active = summary.snapshot_id === result.snapshot_id;
      }
      if (session.controller.signal.aborted) return;
      if (active) setCaseId('imported',previous);
      setNotice(active ? 'Снимок загружен. Он доступен в списке сценариев.'
        : 'Снимок сохранён в истории. Текущая версия сценария другая.');
      submitting.current = false;
      close();
    } catch (issue) {
      if (session.controller.signal.aborted) return;
      if (saved) {
        setNotice('Снимок загружен. Обновите страницу, чтобы увидеть сценарий.');
        submitting.current = false;
        close();
      } else {
        setError(issue instanceof ApiError && issue.status === 422
          ? new ApiError(422,0,'Сервер отклонил снимок. Проверьте поля, ограничения и связи в данных.')
          : issue);
      }
    } finally {
      submitting.current = false;
      setPending(false);
    }
  }

  if (context.snapshot_import !== 'operator_import' || !canWrite(profile.role)) return null;

  return <>
    <button className="button" type="button" onClick={()=>{setNotice('');setOpen(true);}}>
      <Upload size={16} aria-hidden="true"/>Импортировать снимок
    </button>
    {notice && <p className="notice tone-info" role="status">{notice}</p>}
    {open && <Modal title="Импортировать снимок" onClose={close}>
      <form onSubmit={event=>{event.preventDefault();void upload();}}>
        <p>Файл до 512 КиБ. JSON загружает готовый снимок. CSV обновляет остатки и расход в копии выбранного сценария.</p>
        <label className="field">Файл JSON или CSV
          <input type="file" accept=".json,.csv,application/json,text/csv" disabled={pending}
            onChange={event=>void choose(event.target.files?.[0])}/>
        </label>
        <p><button type="button" className="button small" disabled={templateBusy||pending} onClick={()=>void downloadTemplate()}>
          {templateBusy?'Готовим шаблон…':'Скачать шаблон CSV'}
        </button></p>
        {reading && <p role="status">Проверяем файл…</p>}
        {selected && <p className="snapshot-file"><b>{selected.name}</b><br/>Версия {selected.version} · горизонт {selected.days} сут.
          {selected.csv && <><br/>Основа: {selected.csv.baseVersion}. Строк получателей: {selected.csv.rows}.
            {selected.csv.updatedDemand>0 && <> Новая норма расхода применяется во всех ветвях.</>}</>}
        </p>}
        {error!=null && <ErrorState error={error}/>}
        <div className="dialog-actions">
          <button className="button" type="button" disabled={pending} onClick={close}>Отмена</button>
          <button className="button primary" type="submit" disabled={!selected||pending}>
            {pending?'Загружаем…':selected?.csv?'Загрузить CSV':'Загрузить JSON'}
          </button>
        </div>
      </form>
    </Modal>}
  </>;
}
