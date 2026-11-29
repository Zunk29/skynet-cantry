import { useEffect, useRef, useState } from 'react';
import { isAbort } from './client';

export interface Resource<T> {
  data?: T;
  error?: Error;
  loading: boolean;
  retry: () => void;
}

/** Key gates rendering as well as effects: no old selector result even for one paint. */
export function useResource<T>(
  key: string | null,
  load: (signal: AbortSignal) => Promise<T>,
  background = false,
): Resource<T> {
  const loader = useRef(load);
  loader.current = load;
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState<{
    key: string | null;
    data?: T;
    error?: Error;
    loading: boolean;
  }>({ key, loading: !!key });
  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    setState(old =>
      background && old.key === key && old.data !== undefined
        ? { ...old, error: undefined }
        : { key, loading: true },
    );
    loader.current(controller.signal).then(
      data => {
        if (!controller.signal.aborted) setState({ key, data, loading: false });
      },
      error => {
        if (!controller.signal.aborted && !isAbort(error))
          setState({
            key,
            error: error instanceof Error ? error : new Error('Ошибка сети'),
            loading: false,
          });
      },
    );
    return () => controller.abort();
  }, [key, revision, background]);
  const visible = state.key === key ? state : { loading: !!key };
  return { ...visible, retry: () => setRevision(value => value + 1) };
}

export function usePages<T, Extra extends object = object>(
  key: string | null,
  load: (
    cursor: string | undefined,
    signal: AbortSignal,
  ) => Promise<{ items: T[]; nextCursor: string | null } & Extra>,
) {
  const loader = useRef(load);
  loader.current = load;
  const [cursor, setCursor] = useState<{ key: string | null; value?: string }>({ key });
  const currentCursor = cursor.key === key ? cursor.value : undefined;
  const page = useResource(key ? `${key}|${currentCursor ?? ''}` : null, signal =>
    loader.current(currentCursor, signal),
  );
  const [accumulated, setAccumulated] = useState<{ key: string | null; items: T[]; page?: string }>(
    { key, items: [] },
  );
  useEffect(() => {
    setCursor({ key });
    setAccumulated({ key, items: [] });
  }, [key]);
  useEffect(() => {
    if (!page.data) return;
    setAccumulated(old => ({
      key,
      page: currentCursor,
      items:
        currentCursor && old.key === key
          ? old.page === currentCursor
            ? old.items
            : [...old.items, ...page.data!.items]
          : page.data!.items,
    }));
  }, [page.data, key, currentCursor]);
  const previousItems = accumulated.key === key ? accumulated.items : [];
  const items = page.data
    ? !currentCursor
      ? page.data.items
      : accumulated.key === key && accumulated.page === currentCursor
        ? accumulated.items
        : [...previousItems, ...page.data.items]
    : previousItems;
  return {
    ...page,
    items,
    more: page.data?.nextCursor
      ? () => setCursor({ key, value: page.data!.nextCursor! })
      : undefined,
  };
}
