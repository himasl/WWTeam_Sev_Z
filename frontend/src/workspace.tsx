import { createContext, useContext } from 'react';
import { useQuery } from '@tanstack/react-query';
import type {UseQueryOptions} from '@tanstack/react-query';
import { ApiError, fetchJson, safePath } from './api';
import type {ApiOptions, Profile, Schema} from './api';

export {formatNumber,formatDate,url} from './api';

export type Session = {profile:Profile; token:string; controller:AbortController};
export type Scope = {session:Session; expire:() => void; exit:() => void};
export const SessionContext=createContext<Scope|null>(null);

export type Workspace = {
  profile:Profile;
  context:Schema['ProfileContext'];
  caseId:string;
  setCaseId:(value:string,expectedSnapshot?:string)=>void;
  corridor:Schema['Corridor'];
  cases:Schema['SnapshotHead'][];
  runId:string|null;
  setRunId:(value:string|null, expectedSnapshot?:string)=>boolean;
  draftId:string|null;
  setDraftId:(value:string|null, expectedSnapshot?:string)=>boolean;
  knownRuns:string[];
  knownDrafts:string[];
};
export const WorkspaceContext=createContext<Workspace|null>(null);
export function useWorkspace() {
  const state=useContext(WorkspaceContext);
  if (!state) throw new Error('Workspace required');
  return state;
}
export function useScope() {
  const scope=useContext(SessionContext);
  if (!scope) throw new Error('Authorized session required');
  return scope;
}
export function useApi() {
  const {session,expire}=useScope();
  return async <T,>(path:string, options?:ApiOptions) => {
    if (!safePath(path)) throw new ApiError(400);
    try {
      return await fetchJson<T>(session.profile.api_base+path,session.token,options,session.controller.signal);
    } catch (error) {
      if (error instanceof ApiError && error.status===401 && !session.controller.signal.aborted) expire();
      throw error;
    }
  };
}

export function queryKey(profile:Profile, path:string|null, snapshot:string|null) {
  return [profile.organization_id,profile.configuration_version,profile.role,snapshot,path] as const;
}

export function useApiQuery<T>(path:string|null,options?:Omit<UseQueryOptions<T,Error>,'queryKey'|'queryFn'>) {
  const api=useApi();
  const {session}=useScope();
  const snapshot=useContext(WorkspaceContext)?.corridor.snapshot_id ?? null;
  return useQuery<T,Error>({
    queryKey:queryKey(session.profile,path,snapshot),
    queryFn:({signal})=>api<T>(path!,{signal}),
    staleTime:30000,
    retry:(count,error)=> count<1 && error instanceof ApiError && (error.status===0||error.status>=500),
    ...options,
    enabled:!!path && options?.enabled!==false,
  });
}
