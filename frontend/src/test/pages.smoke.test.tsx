/** Render the step-5 pages against a mocked API: catches runtime errors the typechecker can't. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { App } from "antd";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import LogsPage from "@/features/logs/LogsPage";
import OptionChainPage from "@/features/option-chain/OptionChainPage";
import RiskPage from "@/features/risk/RiskPage";
import SettingsPage from "@/features/settings/SettingsPage";
import { decodeChainLeg, encodeChainLeg, specFromChain } from "@/features/strategies/builder/model";

const leg = (strike: number, ltp: string) => ({ security_id: String(strike), symbol: null, ltp, change: null, oi: 1000, oi_change: -50, volume: 10, iv: "14.2", delta: "0.5", gamma: null, theta: null, vega: null, bid: null, ask: null });

const FIXTURES: Record<string, unknown> = {
  "/api/instruments/underlyings": [{ symbol: "NIFTY", exchange: "NSE" }],
  "/api/instruments/expiries": { underlying: "NIFTY", exchange: "NSE", options: ["2026-12-24", "2026-12-31"], futures: ["2026-12-29"], lot_size: 75, strike_step: "50" },
  "/api/option-chain": {
    underlying: "NIFTY",
    exchange: "NSE",
    expiry: "2026-12-24",
    underlying_ltp: "24012.5",
    pcr: "0.93",
    lot_size: 75,
    rows: [23950, 24000, 24050].map((k) => ({ strike: String(k), ce: leg(k, "110.5"), pe: leg(k, "98") })),
  },
  "/api/risk/limits": {
    limits: { account_daily_loss: "5000", deployment_daily_loss: "3000", deployment_capital: "200000", max_lots_per_order: 2, max_open_positions: 8, max_open_positions_per_deployment: 4, max_open_orders: 20, max_open_orders_per_deployment: 8, per_trade_risk_pct: "1", margin_buffer_pct: "10", price_band_pct: "5", max_consecutive_rejections: 3, kill_policy: "square_off_all", kill_include_manual: false },
    hard_caps: { daily_loss: "10000", open_positions: 10, lots_per_order: 10, max_ops: 8 },
    notes: [],
    applied: true,
  },
  "/api/risk/policies": ["cancel_open_orders", "square_off_all", "flatten_strategy_only"],
  "/api/risk/kill/events": [{ scope: "account", active: true, reason: "test kill", source: "ui", policy: "square_off_all", at: "2026-12-20T05:00:00Z" }],
  "/api/state": { worker_up: false, heartbeat: null, engine: null },
  "/api/broker/status": { token: { has_token: true, valid: true, expires_at: "2026-12-22T01:30:00Z", generated_at: "2026-12-21T01:35:00Z", seconds_left: 3600 }, worker_up: true, worker_heartbeat: "2026-12-21T06:00:00Z", feed: { state: "connected" }, live_trading_enabled: false, whitelisted_ip: null },
  "/api/alerts": [{ id: 7, at: "2026-12-21T04:00:00Z", level: "info", category: "fill", title: "Filled", message: "BUY NIFTY 24000 CE · 75 @ ₹120.50", deployment_id: null, sent_at: "2026-12-21T04:00:01Z", send_error: null }],
  "/api/notify/status": { notifier_up: true, telegram_active: false, telegram_configured: false, chat_count: 0, queue_length: 0, categories: { critical: true, fill: true, exit: true, deployment: true, report: false }, mcp_enabled: true, mcp_path: "/mcp/" },
  "/api/backtest/health": { reachable: true, latency_ms: 9, engine_version: null, breeze_connected: false, error: null, url: "http://localhost:8000" },
  "/api/auth/me": { username: "admin", live_trading_enabled: false, app_env: "local" },
  "/api/market/status": [{ exchange: "NSE", state: "closed", label: "Closed", opens_at: null, closes_at: null }],
};

vi.mock("@/api/client", async (orig) => {
  const real = await orig<typeof import("@/api/client")>();
  return {
    ...real,
    api: (path: string) => (path in FIXTURES ? Promise.resolve(FIXTURES[path]) : Promise.reject(new Error(`unmocked ${path}`))),
  };
});

function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <App>{node}</App>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("page smoke", () => {
  it("option chain shows strikes, ATM and stats", async () => {
    wrap(<OptionChainPage />);
    expect(await screen.findByText("0.93")).toBeInTheDocument();
    expect(screen.getAllByText("110.50").length).toBe(3);
  });

  it("risk page loads limits, history and the danger zone", async () => {
    wrap(<RiskPage />);
    expect(await screen.findByDisplayValue("5000")).toBeInTheDocument();
    expect(screen.getByText("test kill")).toBeInTheDocument();
    expect(screen.getByText("Danger zone")).toBeInTheDocument();
  });

  it("settings never shows a token, only its status", async () => {
    wrap(<SettingsPage />);
    expect(await screen.findByText("valid")).toBeInTheDocument();
    expect(screen.getByText("Regenerate token")).toBeInTheDocument();
    expect(await screen.findByText("not configured")).toBeInTheDocument();
    expect(screen.getByText("report (muted)")).toBeInTheDocument();
    expect(await screen.findByText("reachable · 9 ms")).toBeInTheDocument();
    expect(screen.getByText("not connected")).toBeInTheDocument();
  }, 15_000);

  it("logs page lists stored alerts", async () => {
    wrap(<LogsPage />);
    expect(await screen.findByText(/BUY NIFTY 24000 CE/)).toBeInTheDocument();
  });
});

describe("option chain → builder", () => {
  it("encodes, decodes and builds a spec", () => {
    const s = encodeChainLeg({ action: "sell", instrument: "CE", offset: 2, expiry: "weekly", n: 0 });
    expect(decodeChainLeg(s)).toEqual({ action: "sell", instrument: "CE", offset: 2, expiry: "weekly", n: 0 });
    expect(decodeChainLeg("short,CE,1,weekly,0")).toBeNull();
    expect(decodeChainLeg("buy,PE,1,weekly,9")).toBeNull();
    const q = new URLSearchParams({ underlying: "nifty", exchange: "NSE" });
    q.append("leg", s);
    q.append("leg", "sell,CE,-2,weekly,0");
    const spec = specFromChain(q)!;
    expect(spec.underlying).toBe("NIFTY");
    expect((spec.position as { legs: { id: string; strike: unknown }[] }).legs.map((l) => [l.id, l.strike])).toEqual([
      ["CE", { by: "atm_offset", value: 2 }],
      ["CE2", { by: "atm_offset", value: -2 }],
    ]);
    expect(specFromChain(new URLSearchParams({ underlying: "NIFTY" }))).toBeNull();
  });
});
