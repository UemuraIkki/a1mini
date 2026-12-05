import { useEffect, useState } from 'react';
import type { PrinterStatus } from '../types';
import { api } from './client';

export type Transport = 'live' | 'polling' | 'connecting' | 'offline';

export function usePrinterStatus() {
  const [status, setStatus] = useState<PrinterStatus | null>(null);
  const [transport, setTransport] = useState<Transport>('connecting');

  useEffect(() => {
    let socket: WebSocket | null = null;
    let disposed = false;
    let live = false;
    let retryDelay = 1000;
    let lastMessage = 0;
    let reconnect: number | undefined;
    let pollRequest: AbortController | null = null;

    const poll = async () => {
      if (disposed || live || pollRequest) return;
      const controller = new AbortController();
      pollRequest = controller;
      try {
        const data = await api.status(AbortSignal.any([controller.signal, AbortSignal.timeout(3500)]));
        if (!disposed && !live) {
          setStatus(data);
          setTransport('polling');
        }
      } catch {
        if (!disposed && !live) setTransport('offline');
      } finally {
        if (pollRequest === controller) pollRequest = null;
      }
    };

    const scheduleReconnect = () => {
      if (disposed || reconnect !== undefined) return;
      reconnect = window.setTimeout(() => {
        reconnect = undefined;
        connect();
      }, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 15_000);
    };

    const connect = () => {
      if (disposed) return;
      const url = new URL('/api/ws/status', window.location.href);
      url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
      let next: WebSocket;
      try {
        next = new WebSocket(url);
      } catch {
        scheduleReconnect();
        return;
      }
      socket = next;
      lastMessage = Date.now();
      next.onmessage = (event) => {
        if (disposed || next !== socket) return;
        try {
          const data = JSON.parse(event.data) as PrinterStatus | null;
          if (!data || !['mock', 'lan'].includes(data.mode) || typeof data.connected !== 'boolean') return;
          lastMessage = Date.now();
          pollRequest?.abort();
          live = true;
          retryDelay = 1000;
          setStatus(data);
          setTransport('live');
        } catch {
          // Malformed messages leave the watchdog running.
        }
      };
      next.onerror = () => next.close();
      next.onclose = () => {
        if (disposed || next !== socket) return;
        socket = null;
        live = false;
        setTransport((value) => value === 'live' ? 'connecting' : value);
        void poll();
        scheduleReconnect();
      };
    };

    void poll();
    connect();
    const timer = window.setInterval(() => {
      if (socket && Date.now() - lastMessage > 5000) socket.close();
      void poll();
    }, 2000);

    return () => {
      disposed = true;
      clearInterval(timer);
      clearTimeout(reconnect);
      pollRequest?.abort();
      socket?.close();
    };
  }, []);

  return { status, transport, setStatus };
}
