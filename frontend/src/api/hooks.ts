import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type S } from "./client";

export type Spec = Record<string, unknown>;

// ---------------------------------------------------------------- auth

export const useMe = () =>
  useQuery({ queryKey: ["me"], queryFn: () => api<S["Me"]>("/api/auth/me"), retry: false });

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: S["LoginIn"]) =>
      api<S["Me"]>("/api/auth/login", { method: "POST", body }),
    onSuccess: (me) => qc.setQueryData(["me"], me),
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<void>("/api/auth/logout", { method: "POST" }),
    onSettled: () => qc.clear(),
  });
}

// ---------------------------------------------------------------- state / market

export const useEngineState = () =>
  useQuery({
    queryKey: ["state"],
    queryFn: () => api<S["StateOut"]>("/api/state"),
    refetchInterval: 15_000,
  });

export const useMarketStatus = () =>
  useQuery({
    queryKey: ["market-status"],
    queryFn: () => api<S["MarketStatus"][]>("/api/market/status"),
    refetchInterval: 60_000,
  });

export const useBrokerStatus = () =>
  useQuery({
    queryKey: ["broker-status"],
    queryFn: () => api<S["BrokerStatus"]>("/api/broker/status"),
    refetchInterval: 30_000,
  });

export const useExpiries = (underlying?: string, exchange = "NSE") =>
  useQuery({
    queryKey: ["expiries", underlying, exchange],
    queryFn: () =>
      api<S["ExpiriesOut"]>("/api/instruments/expiries", { query: { underlying, exchange } }),
    enabled: Boolean(underlying),
    staleTime: 5 * 60_000,
  });

export const useOptionChain = (
  p: { underlying?: string; exchange: string; expiry?: string; strikes: number },
) =>
  useQuery({
    queryKey: ["chain", p],
    queryFn: () => api<S["OptionChainOut"]>("/api/option-chain", { query: p }),
    enabled: Boolean(p.underlying && p.expiry),
    refetchInterval: 15_000,
  });

export const useInstrumentSearch = (q: string) =>
  useQuery({
    queryKey: ["instruments", q],
    queryFn: () => api<S["InstrumentOut"][]>("/api/instruments/search", { query: { q } }),
    enabled: q.trim().length >= 2,
    staleTime: 60_000,
  });

// ---------------------------------------------------------------- strategies

export const useStrategies = () =>
  useQuery({ queryKey: ["strategies"], queryFn: () => api<S["StrategyOut"][]>("/api/strategies") });

export const useStrategy = (id?: string) =>
  useQuery({
    queryKey: ["strategy", id],
    queryFn: () => api<S["StrategyDetail"]>(`/api/strategies/${id}`),
    enabled: Boolean(id),
  });

export const useStrategyVersion = (id?: string, version?: number) =>
  useQuery({
    queryKey: ["strategy", id, "v", version],
    queryFn: () => api<S["VersionOut"]>(`/api/strategies/${id}/versions/${version}`),
    enabled: Boolean(id && version),
  });

export const useTemplates = () =>
  useQuery({
    queryKey: ["templates"],
    queryFn: () => api<S["Template"][]>("/api/strategies/templates"),
    staleTime: Infinity,
  });

export const validateSpec = (spec: Spec) =>
  api<S["Validation"]>("/api/strategies/validate", { method: "POST", body: { spec } });

export function useSaveStrategy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, spec }: { id?: string; spec: Spec }) =>
      id
        ? api<S["VersionOut"]>(`/api/strategies/${id}/versions`, { method: "POST", body: { spec } }).then(
            (v) => ({ id: v.strategy_id, version: v.version }),
          )
        : api<S["StrategyDetail"]>("/api/strategies", { method: "POST", body: { spec } }).then(
            (d) => ({ id: d.id, version: d.latest_version }),
          ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["strategies"] }),
  });
}

export function useDuplicateStrategy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      api<S["StrategyDetail"]>(`/api/strategies/${id}/duplicate`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["strategies"] }),
  });
}

// ---------------------------------------------------------------- deployments

export const useDeployments = () =>
  useQuery({
    queryKey: ["deployments"],
    queryFn: () => api<S["DeploymentOut"][]>("/api/deployments"),
    refetchInterval: 10_000,
  });

export function useCreateDeployment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Partial<S["DeploymentIn"]> & { strategy_id: string }) =>
      api<S["DeploymentOut"]>("/api/deployments", { method: "POST", body }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["deployments"] }),
  });
}

export type DeploymentAction = "start" | "pause" | "resume" | "stop" | "unhalt";

export function useDeploymentAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; action: DeploymentAction }) =>
      api<S["DeploymentOut"]>(`/api/deployments/${id}/${action}`, { method: "POST" }),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["deployments"] });
      qc.invalidateQueries({ queryKey: ["state"] });
    },
  });
}

// ---------------------------------------------------------------- trading reads

export const useOrders = (q: { day?: string; deployment_id?: string; open_only?: boolean } = {}) =>
  useQuery({
    queryKey: ["orders", q],
    queryFn: () => api<S["OrderOut"][]>("/api/orders", { query: q }),
    refetchInterval: 10_000,
  });

export const useTrades = (q: { day?: string; deployment_id?: string } = {}) =>
  useQuery({
    queryKey: ["trades", q],
    queryFn: () => api<S["TradeOut"][]>("/api/trades", { query: q }),
    refetchInterval: 15_000,
  });

export const useEquityCurve = (deployment_id?: string) =>
  useQuery({
    queryKey: ["equity", deployment_id],
    queryFn: () => api<S["EquityPoint"][]>("/api/pnl/equity-curve", { query: { deployment_id } }),
  });

export const useDailyPnl = (deployment_id?: string) =>
  useQuery({
    queryKey: ["daily-pnl", deployment_id],
    queryFn: () => api<S["DailyPnL"][]>("/api/pnl/daily", { query: { deployment_id } }),
  });

// ---------------------------------------------------------------- risk

export const useRiskLimits = () =>
  useQuery({ queryKey: ["risk-limits"], queryFn: () => api<S["LimitsOut"]>("/api/risk/limits") });

export function useSaveRiskLimits() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (limits: Record<string, unknown>) =>
      api<S["LimitsOut"]>("/api/risk/limits", { method: "PUT", body: limits }),
    onSuccess: (d) => qc.setQueryData(["risk-limits"], d),
  });
}

export const useKillEvents = () =>
  useQuery({
    queryKey: ["kill-events"],
    queryFn: () => api<S["KillEventOut"][]>("/api/risk/kill/events"),
  });

export function useKill() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: S["KillIn"]) =>
      api<S["KillResultOut"]>("/api/risk/kill", { method: "POST", body }),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["state"] });
      qc.invalidateQueries({ queryKey: ["kill-events"] });
      qc.invalidateQueries({ queryKey: ["deployments"] });
    },
  });
}

export function useKillReset() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: S["ResetIn"]) =>
      api<{ reset: boolean }>("/api/risk/kill/reset", { method: "POST", body }),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["state"] });
      qc.invalidateQueries({ queryKey: ["kill-events"] });
    },
  });
}

// ---------------------------------------------------------------- builder pickers

export const useCatalog = () =>
  useQuery({
    queryKey: ["catalog"],
    queryFn: () => api<S["IndicatorOut"][]>("/api/strategies/catalog"),
    staleTime: Infinity,
  });

export const useUnderlyings = () =>
  useQuery({
    queryKey: ["underlyings"],
    queryFn: () => api<S["UnderlyingOut"][]>("/api/instruments/underlyings"),
    staleTime: 60 * 60_000,
  });

export const useRiskPolicies = () =>
  useQuery({ queryKey: ["risk-policies"], queryFn: () => api<string[]>("/api/risk/policies"), staleTime: Infinity });

export function useRegenerateToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api<S["RegenerateOut"]>("/api/broker/token/regenerate", { method: "POST", body: { confirm: "REGENERATE" } }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["broker-status"] }),
  });
}

// ---------------------------------------------------------------- notifications (Phase 6)

export const useAlerts = (category?: string) =>
  useQuery({
    queryKey: ["alerts", category],
    queryFn: () => api<S["AlertOut"][]>("/api/alerts", { query: { category, limit: 500 } }),
    refetchInterval: 15_000,
  });

export const useNotifyStatus = () =>
  useQuery({
    queryKey: ["notify-status"],
    queryFn: () => api<S["NotifyStatus"]>("/api/notify/status"),
    refetchInterval: 30_000,
  });

export function useNotifyTest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<{ queued: boolean }>("/api/notify/test", { method: "POST" }),
    onSettled: () => {
      setTimeout(() => void qc.invalidateQueries({ queryKey: ["alerts"] }), 2000);
    },
  });
}

// ---------------------------------------------------------------- backtest (Phase 7)

/** Engine reachability: polled every 30 s and shared by every Backtest button. */
export const useBacktestHealth = () =>
  useQuery({
    queryKey: ["backtest-health"],
    queryFn: () => api<S["EngineStatus"]>("/api/backtest/health"),
    refetchInterval: 30_000,
    staleTime: 25_000,
  });

export function useBacktestHealthCheck() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<S["EngineStatus"]>("/api/backtest/health", { query: { fresh: true } }),
    onSuccess: (h) => qc.setQueryData(["backtest-health"], h),
  });
}

export const useBacktests = (strategyId?: string) =>
  useQuery({
    queryKey: ["backtests", strategyId ?? null],
    queryFn: () =>
      api<S["BacktestOut"][]>("/api/backtest", { query: strategyId ? { strategy_id: strategyId } : {} }),
    refetchInterval: (q) => ((q.state.data ?? []).some((b) => b.status === "running") ? 3_000 : 30_000),
  });

export const useBacktest = (id?: string) =>
  useQuery({
    queryKey: ["backtest", id],
    queryFn: () => api<S["BacktestDetail"]>(`/api/backtest/${id}`),
    enabled: Boolean(id),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2_000 : false),
  });

export const useBacktestDataCheck = (p: { underlying?: string; from_date?: string; to_date?: string }) =>
  useQuery({
    queryKey: ["backtest-data-check", p],
    queryFn: () => api<S["DataCheck"]>("/api/backtest/data-check", { query: p }),
    enabled: Boolean(p.underlying && p.from_date && p.to_date),
    retry: false,
    staleTime: 60_000,
  });

export function useRunBacktest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: S["RunIn"]) => api<S["BacktestOut"]>("/api/backtest/run", { method: "POST", body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["backtests"] }),
  });
}

export function useDeleteBacktest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<void>(`/api/backtest/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["backtests"] }),
  });
}
