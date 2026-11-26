import { request } from './client';
export interface ModelOption {
  id: string; configured: boolean; paid: boolean; reason: string | null; availability: 'local' | 'not_checked';
}
export interface ModelCatalog { providers: { id: string; models: ModelOption[]; reason?: string | null }[] }
export interface LLMSelection { provider: string; model: string }
export const defaultSelection: LLMSelection = { provider: 'mock', model: 'mock-v1' };
export const llmApi = {
  models: (signal?: AbortSignal) => request<ModelCatalog>('/llm/models', 'GET', undefined, undefined, signal),
};
export function selectedModel(catalog: ModelCatalog | null, selection: LLMSelection) {
  return catalog?.providers.find((item) => item.id === selection.provider)?.models.find((item) => item.id === selection.model);
}
