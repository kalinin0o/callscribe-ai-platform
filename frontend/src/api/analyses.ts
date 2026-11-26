import { request } from './client';
import type { LLMSelection } from './llm';
import type { Page } from './files';

export type Category = 'yes' | 'no' | 'unknown';
export interface AnalysisSummary {
  total_dialogues: number; counts: Record<Category, number>; percentages: Record<Category, number>;
}
export interface DialogueResult { dialogue_id: string; category: Category; explanation: string; external_id?: string | null; prompt_version?: string | null; provider?: string | null; model?: string | null }
export interface AnalysisResultsPage extends Page<DialogueResult> { summary: AnalysisSummary | null }

export interface Analysis {
  transcription_id?: string | null;
  analysis_id: string; workspace_id: string; file_id: string; file_name: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed'; progress: number;
  created_at: string; started_at: string | null; finished_at: string | null;
  error: string | null; uncertain_calls?: boolean;
  question?: string | null;
  provider?: string | null; model?: string | null;
  result: { handler: 'local-test' | 'mock-llm' | 'openai-llm' | 'gemini-llm' | 'ollama-llm'; dialogues: number; messages: number;
    summary?: AnalysisSummary | null } | null;
}
const base = (workspace: string) => `/workspaces/${encodeURIComponent(workspace)}/analyses`;
export const analysisApi = {
  create: (workspace: string, fileId: string, csrf: string, question?: string, selection?: LLMSelection, idempotencyKey?: string) =>
    request<{ analysis_id: string; status: Analysis['status'] }>(base(workspace), 'POST', { file_id: fileId, question, ...selection }, csrf, undefined, idempotencyKey ? {'Idempotency-Key': idempotencyKey} : undefined),
  resume: (workspace: string, id: string, csrf: string, confirmUncertainCalls: boolean) =>
    request<{ analysis_id: string }>(`${base(workspace)}/${encodeURIComponent(id)}/resume`, 'POST', { confirm_uncertain_calls: confirmUncertainCalls }, csrf),
  list: (workspace: string, page: number, signal?: AbortSignal) =>
    request<Page<Analysis>>(`${base(workspace)}?offset=${(page - 1) * 20}&limit=20`, 'GET', undefined, undefined, signal),
  results: (workspace: string, id: string, page: number, signal?: AbortSignal) =>
    request<AnalysisResultsPage>(`${base(workspace)}/${encodeURIComponent(id)}/results?offset=${(page - 1) * 20}&limit=20`, 'GET', undefined, undefined, signal),
  get: (workspace: string, id: string, signal?: AbortSignal) =>
    request<Analysis>(`${base(workspace)}/${encodeURIComponent(id)}`, 'GET', undefined, undefined, signal),
};
