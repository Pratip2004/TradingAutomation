import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { App as AntApp, ConfigProvider } from "antd";
import enGB from "antd/locale/en_GB";
import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { ApiError } from "@/api/client";

import { AppShell } from "./AppShell";
import { AuthGate } from "./AuthGate";
import { theme } from "./theme";

const LoginPage = lazy(() => import("@/features/auth/LoginPage"));
const DashboardPage = lazy(() => import("@/features/dashboard/DashboardPage"));
const StrategiesPage = lazy(() => import("@/features/strategies/StrategiesPage"));
const StrategyDetailPage = lazy(() => import("@/features/strategies/StrategyDetailPage"));
const StrategyBuilderPage = lazy(() => import("@/features/strategies/builder/StrategyBuilderPage"));
const DeploymentsPage = lazy(() => import("@/features/deployments/DeploymentsPage"));
const PositionsPage = lazy(() => import("@/features/positions/PositionsPage"));
const OrdersPage = lazy(() => import("@/features/orders/OrdersPage"));
const OptionChainPage = lazy(() => import("@/features/option-chain/OptionChainPage"));
const RiskPage = lazy(() => import("@/features/risk/RiskPage"));
const SettingsPage = lazy(() => import("@/features/settings/SettingsPage"));
const LogsPage = lazy(() => import("@/features/logs/LogsPage"));
const BacktestsPage = lazy(() => import("@/features/backtest/BacktestsPage"));
const BacktestDetailPage = lazy(() => import("@/features/backtest/BacktestDetailPage"));

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 2,
      refetchOnWindowFocus: false,
      staleTime: 5_000,
    },
  },
});

export function App() {
  return (
    <ConfigProvider theme={theme} locale={enGB}>
      <AntApp>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <Suspense fallback={null}>
              <Routes>
                <Route path="/login" element={<LoginPage />} />
                <Route
                  element={
                    <AuthGate>
                      <AppShell />
                    </AuthGate>
                  }
                >
                  <Route index element={<DashboardPage />} />
                  <Route path="strategies" element={<StrategiesPage />} />
                  <Route path="strategies/new" element={<StrategyBuilderPage />} />
                  <Route path="strategies/:id" element={<StrategyDetailPage />} />
                  <Route path="strategies/:id/edit" element={<StrategyBuilderPage />} />
                  <Route path="deployments" element={<DeploymentsPage />} />
                  <Route path="positions" element={<PositionsPage />} />
                  <Route path="orders" element={<OrdersPage />} />
                  <Route path="option-chain" element={<OptionChainPage />} />
                  <Route path="risk" element={<RiskPage />} />
                  <Route path="settings" element={<SettingsPage />} />
                  <Route path="logs" element={<LogsPage />} />
                  <Route path="backtest" element={<BacktestsPage />} />
                  <Route path="backtest/:id" element={<BacktestDetailPage />} />
                  <Route path="*" element={<Navigate to="/" replace />} />
                </Route>
              </Routes>
            </Suspense>
          </BrowserRouter>
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  );
}
