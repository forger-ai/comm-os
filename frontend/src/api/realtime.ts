/**
 * Realtime push from the local backend to the frontend.
 *
 * The backend exposes a Server-Sent Events stream at
 * `/api/conversations/stream`. Whenever the local DB acquires new
 * plaintext rows (drained from the relay or written by a send-side
 * commit) the backend publishes a `messages_changed` event and the
 * stream forwards it.
 *
 * `subscribeToRealtime(callback)` registers a listener. A single
 * `EventSource` is shared across listeners to avoid opening one
 * connection per visible view. The connection is opened lazily on the
 * first subscriber and closed when the last listener unsubscribes.
 */

import { useEffect, useRef } from "react";
import { API_BASE_URL } from "./client";

export type RealtimeEvent = {
  type: string;
  scope?: string;
  contact_username?: string;
  channel_id?: string;
};

type Listener = (event: RealtimeEvent) => void;

const listeners = new Set<Listener>();
let eventSource: EventSource | null = null;

function ensureConnection(): void {
  if (eventSource && eventSource.readyState !== EventSource.CLOSED) return;

  const url = `${API_BASE_URL}/api/conversations/stream`;
  const es = new EventSource(url, { withCredentials: false });
  eventSource = es;

  es.onmessage = (raw) => {
    if (!raw.data) return;
    let parsed: RealtimeEvent;
    try {
      parsed = JSON.parse(raw.data) as RealtimeEvent;
    } catch {
      return;
    }
    for (const listener of listeners) {
      try {
        listener(parsed);
      } catch (err) {
        // eslint-disable-next-line no-console
        console.error("realtime listener error", err);
      }
    }
  };

  es.onerror = () => {
    // The browser auto-reconnects on transient errors. If the
    // EventSource is in CLOSED state (e.g. the backend went away),
    // drop our reference so the next subscriber re-opens.
    if (es.readyState === EventSource.CLOSED) {
      eventSource = null;
    }
  };
}

function teardownIfIdle(): void {
  if (listeners.size === 0 && eventSource) {
    eventSource.close();
    eventSource = null;
  }
}

export function subscribeToRealtime(listener: Listener): () => void {
  listeners.add(listener);
  ensureConnection();
  return () => {
    listeners.delete(listener);
    teardownIfIdle();
  };
}

/**
 * React hook: invoke `callback` whenever the backend signals new local
 * activity. Listener identity is captured at mount; pass a stable
 * function (e.g. wrapped in `useCallback`) to avoid unnecessary
 * resubscriptions.
 */
export function useRealtimeRefresh(callback: () => void): void {
  const callbackRef = useRef(callback);
  callbackRef.current = callback;

  useEffect(() => {
    const unsubscribe = subscribeToRealtime((event) => {
      if (event.type === "messages_changed") {
        callbackRef.current();
      }
    });
    return unsubscribe;
  }, []);
}
