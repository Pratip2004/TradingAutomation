/** Phase 7 UI: the Backtest button's disabled state, the runs list and a finished run's page,
 *  against a mocked API (the engine is never contacted). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { App } from "antd";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import BacktestDetailPage from "@/features/backtest/BacktestDetailPage";
import { BacktestButton } from "@/features/backtest/BacktestButton";
import BacktestsPage from "@/features/backtest/BacktestsPage";

const UP = { reachable: true, latency_ms: 12, engine_version: null, breeze_connected: true, error: null, url: "http://localhost:8000" };
const DOWN = { reachable: false, latency_ms: null, engine_version: null, breeze_connected: null, error: "ConnectError", url: "http://localhost:8000" };

const ROW = {
  id: "bt_01JTEST",
  created_at: "2026-12-26T06:00:00Z",
  finished_at: "2026-12-26T06:01:00Z",
  name: "NIFTY 09:20 short straddle",
  underlying: "NIFTY",
  strategy_id: "st_1",
  strategy_version: 2,
  from_date: "2026-09-01",
  to_date: "2026-11-30",
  status: "done",
  engine_run_id: "run42",
  progress_done: 60,
  progress_total: 60,
  message: "Done",
  error: null,
  summary: { net_pnl: 4321.5, trades: 12, win_rate: 58.33, max_drawdown: -1500 },
};
const RESULT = {
  metrics: { net_pnl: 4321.5, gross_pnl: 5221.5, costs: 900, trades: 12, win_rate: 58.33, days_traded: 12, max_drawdown: -1500, longest_losing_streak: 2, profit_factor: 1.6, sharpe: 1.2, sortino: 1.9, avg_trade: 360.1, exit_reasons: { time: 7, stop: 5 } },
  equity: [{ t: "2026-09-02 15:10", equity: 500 }],
  breakdowns: { monthly: { "2026-09": { trades: 12, net_pnl: 4321.5, win_rate: 58.3 } }, by_weekday: { "1": { trades: 12, net_pnl: 4321.5, win_rate: 58.3 } } },
  trades: [{ trade_day: "2026-09-02", entry_at: "2026-09-02 09:20", exit_at: "2026-09-02 15:10", direction: null, dte: 1, spot_entry: 24510, premium: 210.5, gross: 600, costs: 100, net: 500, reason: "time", margin: 120000, legs: [] }],
  engine_version: 6,
};

// charts draw on <canvas>, which jsdom lacks
vi.mock("@ant-design/plots", () => ({ Line: () => null }));

const FIXTURES: Record<string, unknown> = {};
beforeEach(() => {
  FIXTURES["/api/backtest/health"] = UP;
  FIXTURES["/api/backtest"] = [ROW];
  FIXTURES[`/api/backtest/${ROW.id}`] = { ...ROW, spec: { name: ROW.name }, engine_spec: { name: ROW.name }, result: RESULT };
});

vi.mock("@/api/client", async (orig) => {
  const real = await orig<typeof import("@/api/client")>();
  return {
    ...real,
    api: (path: string) => (path in FIXTURES ? Promise.resolve(FIXTURES[path]) : Promise.reject(new Error(`unmocked ${path}`))),
  };
});

function wrap(node: ReactNode, at = "/") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[at]}>
        <App>
          <Routes>
            <Route path="/backtest/:id" element={node} />
            <Route path="*" element={node} />
          </Routes>
        </App>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const button = () => screen.getByRole("button", { name: "Backtest" });

describe("Backtest button", () => {
  it("is enabled when the engine is up and the spec is backtestable", async () => {
    wrap(<BacktestButton source={{ strategy_id: "st_1" }} name="x" underlying="NIFTY" />);
    await vi.waitFor(() => expect(button()).toBeEnabled());
  });

  it("is disabled while the engine is unreachable", async () => {
    FIXTURES["/api/backtest/health"] = DOWN;
    wrap(<BacktestButton source={{ strategy_id: "st_1" }} name="x" underlying="NIFTY" />);
    await vi.waitFor(() => expect(button()).toBeDisabled());
    fireEvent.mouseOver(button().parentElement as HTMLElement);
    expect(await screen.findByText(/unreachable at http:\/\/localhost:8000/)).toBeInTheDocument();
  });

  it("is disabled with the spec's blockers", async () => {
    wrap(<BacktestButton source={{ strategy_id: "st_1" }} name="x" underlying="GOLDM" blockers={["The backtest engine has no MCX data."]} />);
    await vi.waitFor(() => expect(button()).toBeDisabled());
  });
});

describe("Backtest pages", () => {
  it("lists runs with their headline numbers", async () => {
    wrap(<BacktestsPage />);
    expect(await screen.findByText("NIFTY 09:20 short straddle")).toBeInTheDocument();
    expect(screen.getByText("58.33%")).toBeInTheDocument();
    expect(screen.getByText(/engine up/)).toBeInTheDocument();
  });

  it("shows a finished run's metrics, breakdowns and trades", async () => {
    wrap(<BacktestDetailPage />, `/backtest/${ROW.id}`);
    expect(await screen.findByText("Net P&L (after costs)")).toBeInTheDocument();
    expect(screen.getByText("12 · 58.33%")).toBeInTheDocument();
    expect(screen.getAllByText("Square-off")).toHaveLength(2); // exit-reason list + trade row
    expect(screen.getByText("2026-09")).toBeInTheDocument();
    expect(screen.getByText("Tue")).toBeInTheDocument();
    expect(screen.getByText("210.50")).toBeInTheDocument(); // trade premium
  });

  it("explains a lost run", async () => {
    FIXTURES[`/api/backtest/${ROW.id}`] = { ...ROW, status: "lost", error: "The engine restarted and lost this job. Run it again.", spec: {}, engine_spec: {}, result: null };
    wrap(<BacktestDetailPage />, `/backtest/${ROW.id}`);
    expect(await screen.findByText("The engine lost this job")).toBeInTheDocument();
  });
});
