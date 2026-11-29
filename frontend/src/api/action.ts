import { useEffect, useRef, useState } from 'react';
import { isAbort } from './client';

/** Mutations are cancelled/ignored on unmount or input-context replacement too. */
export function useAction<T>(context: string) {
  const active = useRef<AbortController | null>(null);
  const current = useRef(context);
  current.current = context;
  const [state, setState] = useState<{
    context: string;
    loading: boolean;
    data?: T;
    error?: Error;
  }>({ context, loading: false });
  useEffect(() => {
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [context]);
  async function run(action: (signal: AbortSignal) => Promise<T>) {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setState({ context, loading: true });
    try {
      const data = await action(controller.signal);
      if (!controller.signal.aborted && current.current === context) {
        setState({ context, loading: false, data });
        return data;
      }
    } catch (error) {
      if (!controller.signal.aborted && current.current === context && !isAbort(error)) {
        setState({
          context,
          loading: false,
          error: error instanceof Error ? error : new Error('Ошибка сети'),
        });
      }
    }
  }
  const visible: { loading: boolean; data?: T; error?: Error } =
    state.context === context ? state : { loading: false };
  return { ...visible, run };
}
