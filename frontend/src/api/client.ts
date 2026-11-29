import type { components, paths } from './generated';

export type DTO<K extends keyof components['schemas']> = components['schemas'][K];
type Operation<P extends keyof paths, M extends 'get' | 'post'> = NonNullable<paths[P][M]>;
type ParametersOf<O> = O extends { parameters: infer P } ? P : never;
type Field<O, K extends PropertyKey> = K extends keyof ParametersOf<O> ? ParametersOf<O>[K] : never;
type ResponseOf<O> = O extends { responses: infer R }
  ? {
      [K in keyof R]: K extends 200 | 202
        ? R[K] extends { content: { 'application/json': infer T } }
          ? T
          : never
        : never;
    }[keyof R]
  : never;
type BodyOf<O> = O extends { requestBody: { content: infer C } }
  ? C extends { 'application/json': infer J }
    ? J
    : FormData
  : never;
type Options<O> = {
  path?: Field<O, 'path'>;
  query?: Field<O, 'query'>;
  signal?: AbortSignal;
  headers?: Record<string, string>;
};
type GetPath = { [P in keyof paths]: paths[P]['get'] extends undefined ? never : P }[keyof paths];
type PostPath = { [P in keyof paths]: paths[P]['post'] extends undefined ? never : P }[keyof paths];

export class ApiFailure extends Error {
  constructor(
    public status: number,
    public detail: DTO<'ApiError'>,
  ) {
    super(detail.message);
    this.name = 'ApiFailure';
  }
}

const active = new Set<AbortController>();
export const sessionExpired = 'signal:session-expired';
let generation = 0;
export function clearRequests() {
  generation++;
  for (const controller of active) controller.abort();
  active.clear();
}

async function request<T>(
  template: string,
  method: string,
  options: {
    path?: unknown;
    query?: unknown;
    body?: unknown;
    headers?: Record<string, string>;
    signal?: AbortSignal;
  },
): Promise<T> {
  let path = template;
  for (const [key, value] of Object.entries(options.path ?? {}))
    path = path.replace(`{${key}}`, encodeURIComponent(String(value)));
  if (path.includes('{')) throw new Error('Не указан параметр пути API');
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {}))
    if (value != null && value !== '') query.set(key, String(value));
  const controller = new AbortController();
  const abort = () => controller.abort();
  options.signal?.addEventListener('abort', abort, { once: true });
  if (options.signal?.aborted) controller.abort();
  active.add(controller);
  const epoch = generation;
  try {
    const multipart = options.body instanceof FormData;
    const response = await fetch(`/api/v2${path}${query.size ? `?${query}` : ''}`, {
      method,
      credentials: 'same-origin',
      signal: controller.signal,
      headers: {
        ...(options.body !== undefined && !multipart ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
      body:
        options.body === undefined
          ? undefined
          : multipart
            ? (options.body as FormData)
            : JSON.stringify(options.body),
    });
    const value: unknown = await response.json();
    if (epoch !== generation || controller.signal.aborted)
      throw new DOMException('Superseded', 'AbortError');
    if (!response.ok) {
      if (response.status === 401 && template !== '/login' && template !== '/demo/session')
        window.dispatchEvent(new Event(sessionExpired));
      const error = value as DTO<'ErrorResponse'>;
      throw new ApiFailure(
        response.status,
        error?.error ?? {
          code: 'internal_error',
          message: 'Сервер вернул некорректную ошибку',
          requestId: 'unknown',
        },
      );
    }
    return value as T;
  } finally {
    active.delete(controller);
    options.signal?.removeEventListener('abort', abort);
  }
}

export const api = {
  get<P extends GetPath>(path: P, options: Options<Operation<P, 'get'>> = {}) {
    return request<ResponseOf<Operation<P, 'get'>>>(path, 'GET', options);
  },
  post<P extends PostPath>(
    path: P,
    options: Options<Operation<P, 'post'>> & { body?: BodyOf<Operation<P, 'post'>> } = {},
  ) {
    return request<ResponseOf<Operation<P, 'post'>>>(path, 'POST', options);
  },
};

export function isAbort(error: unknown) {
  return error instanceof DOMException && error.name === 'AbortError';
}
