import { ApiError, request } from './client';

export interface ImportedFile {
  id: string; workspace_id: string; name: string; size_bytes: number;
  format: 'dialogues' | 'utterances' | 'infinity' | 'transcript'; row_count: number;
  dialogue_count: number; utterance_count: number; created_at: string;
}
export interface Page<T> { items: T[]; total: number; offset: number; limit: number }
export interface Dialogue { id: string; external_id: string; utterance_count: number }
export interface Utterance { position: number; role: string | null; text: string; metadata?: Record<string, unknown> }
export interface DialogueDetail extends Dialogue { metadata?: Record<string, unknown>; utterances: Utterance[]; offset: number; limit: number }
const base = (workspace: string) => `/workspaces/${encodeURIComponent(workspace)}/files`;
const item = (workspace: string, file: string) => `${base(workspace)}/${encodeURIComponent(file)}`;
export const fileApi = {
  get: (workspace: string, file: string) => request<ImportedFile>(item(workspace, file)),
  list: (workspace: string, page: number, signal?: AbortSignal) =>
    request<Page<ImportedFile>>(`${base(workspace)}?offset=${(page - 1) * 20}&limit=20`, 'GET', undefined, undefined, signal),
  upload: (workspace: string, file: File, csrf: string) => {
    const body = new FormData(); body.append('file', file);
    return request<ImportedFile>(base(workspace), 'POST', body, csrf);
  },
  remove: (workspace: string, file: string, csrf: string) => request<void>(item(workspace, file), 'DELETE', undefined, csrf),
  dialogues: (workspace: string, file: string, page: number, signal?: AbortSignal) =>
    request<Page<Dialogue>>(`${item(workspace, file)}/dialogues?offset=${(page - 1) * 20}&limit=20`, 'GET', undefined, undefined, signal),
  dialogue: (workspace: string, file: string, dialogue: string, page: number, signal?: AbortSignal) =>
    request<DialogueDetail>(`${item(workspace, file)}/dialogues/${encodeURIComponent(dialogue)}?offset=${(page - 1) * 50}&limit=50`, 'GET', undefined, undefined, signal),
  download: async (workspace: string, file: ImportedFile) => {
    const response = await fetch(`/api${item(workspace, file.id)}/download`, { credentials: 'include', cache: 'no-store' });
    if (!response.ok) throw new ApiError(response.status, 'Не удалось скачать файл.');
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = file.name;
    document.body.append(anchor); anchor.click(); anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  },
};
