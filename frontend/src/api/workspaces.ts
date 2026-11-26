import { request } from './client';

export interface Workspace {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
}

const path = (id: string) => `/workspaces/${encodeURIComponent(id)}`;

export const workspaceApi = {
  list: (signal?: AbortSignal) => request<Workspace[]>('/workspaces', 'GET', undefined, undefined, signal),
  get: (id: string, signal?: AbortSignal) => request<Workspace>(path(id), 'GET', undefined, undefined, signal),
  create: (name: string, csrf: string) => request<Workspace>('/workspaces', 'POST', { name }, csrf),
  rename: (id: string, name: string, csrf: string) => request<Workspace>(path(id), 'PATCH', { name }, csrf),
  remove: (id: string, csrf: string) => request<void>(path(id), 'DELETE', undefined, csrf),
};
