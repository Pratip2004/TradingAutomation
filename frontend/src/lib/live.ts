import { create } from "zustand";

import type { S } from "@/api/client";

export type OrderEvent = {
  internal_id: string;
  deployment_id: string;
  leg_id: string;
  symbol: string;
  side: string;
  qty: number;
  filled_qty: number;
  avg_price: string | null;
  status: string;
  purpose: string;
  mode: string;
  reason: string | null;
  at: number; // received (ms)
};

export type AlertEvent = { level: string; message: string; at: string };

type LiveState = {
  connected: boolean;
  snapshot: S["EngineState"] | null;
  snapshotAt: number | null;
  orders: OrderEvent[];
  alerts: AlertEvent[];
  feed: Record<string, unknown> | null;
};

export const useLive = create<LiveState>(() => ({
  connected: false,
  snapshot: null,
  snapshotAt: null,
  orders: [],
  alerts: [],
  feed: null,
}));

type Listener = (event: string, data: unknown) => void;
const listeners = new Set<Listener>();
export function onLiveEvent(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

const TOPICS = ["snapshot", "order", "alert", "kill", "deployment_state", "feed_status"];

let socket: WebSocket | null = null;
let stopped = true;
let retry = 0;

function handle(event: string, data: unknown): void {
  if (event === "snapshot") {
    useLive.setState({ snapshot: data as S["EngineState"], snapshotAt: Date.now() });
  } else if (event === "order") {
    const o = { ...(data as Omit<OrderEvent, "at">), at: Date.now() };
    useLive.setState((s) => ({
      orders: [o, ...s.orders.filter((x) => !(x.internal_id === o.internal_id && x.status === o.status))].slice(0, 100),
    }));
  } else if (event === "alert") {
    useLive.setState((s) => ({ alerts: [data as AlertEvent, ...s.alerts].slice(0, 50) }));
  } else if (event === "feed_status") {
    useLive.setState({ feed: data as Record<string, unknown> });
  }
  listeners.forEach((fn) => fn(event, data));
}

function connect(): void {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/stream`);
  socket = ws;
  ws.onopen = () => {
    retry = 0;
    useLive.setState({ connected: true });
    ws.send(JSON.stringify({ action: "subscribe", topics: TOPICS }));
  };
  ws.onmessage = (m) => {
    try {
      const msg = JSON.parse(String(m.data)) as { event: string; data?: unknown };
      if (msg.event !== "subscribed") handle(msg.event, msg.data);
    } catch {
      /* ignore malformed frames */
    }
  };
  ws.onclose = () => {
    useLive.setState({ connected: false });
    socket = null;
    if (stopped) return;
    retry = Math.min(retry + 1, 6);
    setTimeout(() => !stopped && connect(), 500 * 2 ** retry);
  };
}

export function startLive(): void {
  if (!stopped) return;
  stopped = false;
  connect();
}

export function stopLive(): void {
  stopped = true;
  socket?.close();
}
