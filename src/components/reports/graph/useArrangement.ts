import { useEffect, useMemo, useState } from 'react';
import {
  arrange,
  type ArrangeRequest,
  type Arrangement,
  isQuick,
} from './graphArrange';

/** A chart to work out, and what it is a chart of. */
export interface Wanted<T> {
  of: T;
  request: ArrangeRequest;
}

interface Settled<T> extends Wanted<T> {
  arrangement: Arrangement;
}

/**
 * Arranges in a worker. Calling what this returns stops the work at once: a
 * worker busy with a layout nobody wants would not read a message saying so.
 */
function arrangeInWorker(
  request: ArrangeRequest,
  onDone: (arrangement: Arrangement) => void,
  onFail: () => void,
): () => void {
  let worker: Worker;
  try {
    worker = new Worker(new URL('./graphWorker.ts', import.meta.url), {
      type: 'module',
    });
  } catch {
    const id = setTimeout(onFail);
    return () => clearTimeout(id);
  }
  const stop = () => {
    worker.onmessage = null;
    worker.onerror = null;
    worker.terminate();
  };
  worker.onmessage = (event: MessageEvent<Arrangement>) => {
    stop();
    onDone(event.data);
  };
  worker.onerror = () => {
    stop();
    onFail();
  };
  worker.postMessage(request);
  return stop;
}

/**
 * The arrangement of `wanted`: at once for a small chart, from a worker for any
 * other, which a newer `wanted` or an unmount stops. Until it is ready
 * `settled` is the last one that was, with what that is of, and `pending` is
 * true. `wanted` must keep its identity while nothing in it changes; null asks
 * for nothing.
 */
export function useArrangement<T>(wanted: Wanted<T> | null): {
  settled: Settled<T> | null;
  pending: boolean;
  failed: boolean;
} {
  const quick = useMemo(
    () =>
      wanted && isQuick(wanted.request)
        ? { ...wanted, arrangement: arrange(wanted.request) }
        : null,
    [wanted],
  );
  const [last, setLast] = useState<Settled<T> | null>(quick);
  const [failed, setFailed] = useState<Wanted<T> | null>(null);
  // Kept as it is shown, so that a slow chart can follow a quick one.
  if (quick && last !== quick) setLast(quick);

  useEffect(() => {
    if (!wanted || quick) return undefined;
    return arrangeInWorker(
      wanted.request,
      (arrangement) => setLast({ ...wanted, arrangement }),
      () => setFailed(wanted),
    );
  }, [wanted, quick]);

  const settled = quick ?? last;
  const ready = settled !== null && settled.request === wanted?.request;
  const broken = wanted !== null && failed === wanted;
  return {
    settled,
    pending: wanted !== null && !ready && !broken,
    failed: broken,
  };
}
