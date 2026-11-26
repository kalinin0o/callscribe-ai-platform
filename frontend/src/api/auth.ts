import { request } from './client';

export interface User {
  id: string;
  email: string;
  created_at: string;
}

export interface Session {
  user: User;
  csrf_token: string;
}

export const authApi = {
  me: (signal?: AbortSignal) => request<Session>('/auth/me', 'GET', undefined, undefined, signal),
  register: (email: string, password: string) => request<User>('/auth/register', 'POST', { email, password }),
  login: (email: string, password: string) => request<Session>('/auth/login', 'POST', { email, password }),
  logout: (csrfToken: string) => request<void>('/auth/logout', 'POST', {}, csrfToken),
};
