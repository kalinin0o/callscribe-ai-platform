import { request } from './client';
import type { Page } from './files';
import type { LLMSelection } from './llm';
export interface Transcription {
  id:string;workspace_id:string;filename:string;size:number;content_type:string;duration:number;
  status:'queued'|'processing'|'completed'|'failed';language:string;model:string;created_at:string;
  finished_at:string|null;error:string|null;segment_count:number;attempts:number;last_analysis_id:string|null;
}
export interface Transcript {transcription_id:string;text:string;segments:{start:number;end:number;text:string}[];total_segments:number;offset:number;limit:number;model:string;language:string}
const base=(workspace:string)=>`/workspaces/${encodeURIComponent(workspace)}/transcriptions`;
const item=(workspace:string,id:string)=>`${base(workspace)}/${encodeURIComponent(id)}`;
export const transcriptionApi={
  list:(workspace:string,page:number,signal?:AbortSignal)=>request<Page<Transcription>>(`${base(workspace)}?offset=${(page-1)*20}&limit=20`,'GET',undefined,undefined,signal),
  get:(workspace:string,id:string,signal?:AbortSignal)=>request<Transcription>(item(workspace,id),'GET',undefined,undefined,signal),
  transcript:(workspace:string,id:string,page:number,signal?:AbortSignal)=>request<Transcript>(`${item(workspace,id)}/transcript?offset=${(page-1)*50}&limit=50`,'GET',undefined,undefined,signal),
  upload:(workspace:string,file:File,language:string,csrf:string,key:string)=>{const body=new FormData();body.append('file',file);body.append('language',language);return request<Transcription>(base(workspace),'POST',body,csrf,undefined,{'Idempotency-Key':key});},
  remove:(workspace:string,id:string,csrf:string)=>request<void>(item(workspace,id),'DELETE',undefined,csrf),
  retry:(workspace:string,id:string,csrf:string)=>request<Transcription>(`${item(workspace,id)}/retry`,'POST',{},csrf),
  analyze:(workspace:string,id:string,question:string,selection:LLMSelection,csrf:string,key:string)=>request<{analysis_id:string}>(`${item(workspace,id)}/analyses`,'POST',{question,...selection},csrf,undefined,{'Idempotency-Key':key}),
};
export function timecode(seconds:number):string {
  const ms=Math.round(seconds*1000);const whole=Math.floor(ms/1000);
  return `${String(Math.floor(whole/3600)).padStart(2,'0')}:${String(Math.floor(whole/60)%60).padStart(2,'0')}:${String(whole%60).padStart(2,'0')}.${String(ms%1000).padStart(3,'0')}`;
}
