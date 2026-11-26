export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function request<T>(path: string, method = 'GET', body?: object | FormData, csrfToken?: string, signal?: AbortSignal, extraHeaders?: Record<string, string>): Promise<T> {
  const headers = new Headers(extraHeaders);
  if (method !== 'GET') {
    if (!(body instanceof FormData)) headers.set('Content-Type', 'application/json');
    headers.set('X-CSRF-Protection', '1');
  }
  if (csrfToken) headers.set('X-CSRF-Token', csrfToken);
  const response = await fetch(`/api${path}`, {
    method, headers, signal, credentials: 'include', cache: 'no-store',
    body: body === undefined ? undefined : body instanceof FormData ? body : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const message = typeof data?.detail === 'string' ? data.detail
      : response.status === 422 ? 'Проверьте введённые данные.'
      : 'Не удалось выполнить запрос. Попробуйте ещё раз.';
    throw new ApiError(response.status, message);
  }
  return response.status === 204 ? undefined as T : await response.json() as T;
}
