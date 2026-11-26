import { request } from './client';
import type { Page } from './files';
export interface KnowledgeBase {
  id: string; workspace_id: string; name: string; description: string; created_at: string; updated_at: string; deleting: boolean;
}
export interface KnowledgeDocument {
  id: string; workspace_id: string; knowledge_base_id: string; filename: string; content_type: string;
  size: number; status: 'uploaded' | 'processing' | 'indexed' | 'failed'; created_at: string;
  chunk_count?: number; index_progress?: number; index_model?: string | null; index_error?: string | null;
  index_duration_seconds?: number | null; index_cleanup_pending?: boolean;
}
export interface KnowledgeSearchHit {
  document_id: string; filename: string; page_number: number | null; text: string; score: number; chunk_id: string;
}
export interface KnowledgeSearchResponse { query: string; top_k: number; items: KnowledgeSearchHit[] }
export interface RAGSource {
  source_id: string; document_id: string; filename: string; page_number: number | null; chunk_id: string; text: string;
}
export interface RAGResponse { answer: string; sources: RAGSource[]; insufficient_context: boolean }
export interface AgentAction { operation: string; status: 'completed' | 'failed' }
export interface AgentResponse extends RAGResponse {
  status: 'succeeded' | 'insufficient_context' | 'failed'; execution_mode: 'tool_calling' | 'bounded_fallback' | 'unknown';
  actions: AgentAction[]; retrieval_attempts: number; error: { code: string } | null;
}
const base = (workspace: string) => `/workspaces/${encodeURIComponent(workspace)}/knowledge-bases`;
const item = (workspace: string, id: string) => `${base(workspace)}/${encodeURIComponent(id)}`;
export const knowledgeApi = {
  askAgent: (workspace: string, id: string, query: string, topK: number, csrf: string, signal?: AbortSignal) =>
    request<AgentResponse>(`${item(workspace, id)}/agent/ask`, 'POST', { query, top_k: topK }, csrf, signal),
  ask: (workspace: string, id: string, query: string, topK: number, csrf: string, signal?: AbortSignal) =>
    request<RAGResponse>(`${item(workspace, id)}/ask`, 'POST', { query, top_k: topK }, csrf, signal),
  search: (workspace: string, id: string, query: string, topK: number, csrf: string, signal?: AbortSignal) =>
    request<KnowledgeSearchResponse>(`${item(workspace, id)}/search`, 'POST', { query, top_k: topK }, csrf, signal),
  list: (workspace: string, page: number, signal?: AbortSignal) =>
    request<Page<KnowledgeBase>>(`${base(workspace)}?offset=${(page - 1) * 20}&limit=20`, 'GET', undefined, undefined, signal),
  get: (workspace: string, id: string, signal?: AbortSignal) => request<KnowledgeBase>(item(workspace, id), 'GET', undefined, undefined, signal),
  create: (workspace: string, name: string, description: string, csrf: string) =>
    request<KnowledgeBase>(base(workspace), 'POST', { name, description }, csrf),
  update: (workspace: string, id: string, data: { name?: string; description?: string }, csrf: string) =>
    request<KnowledgeBase>(item(workspace, id), 'PATCH', data, csrf),
  remove: (workspace: string, id: string, csrf: string) => request<void>(item(workspace, id), 'DELETE', undefined, csrf),
  documents: (workspace: string, id: string, page: number, signal?: AbortSignal) =>
    request<Page<KnowledgeDocument>>(`${item(workspace, id)}/documents?offset=${(page - 1) * 20}&limit=20`, 'GET', undefined, undefined, signal),
  upload: (workspace: string, id: string, file: File, csrf: string) => {
    const body = new FormData(); body.append('file', file);
    return request<KnowledgeDocument>(`${item(workspace, id)}/documents`, 'POST', body, csrf);
  },
  index: (workspace: string, id: string, document: string, csrf: string) =>
    request<KnowledgeDocument>(`${item(workspace, id)}/documents/${encodeURIComponent(document)}/index`, 'POST', undefined, csrf),
  indexStatus: (workspace: string, id: string, document: string, signal?: AbortSignal) =>
    request<KnowledgeDocument>(`${item(workspace, id)}/documents/${encodeURIComponent(document)}/index`, 'GET', undefined, undefined, signal),
  removeDocument: (workspace: string, id: string, document: string, csrf: string) =>
    request<void>(`${item(workspace, id)}/documents/${encodeURIComponent(document)}`, 'DELETE', undefined, csrf),
};
