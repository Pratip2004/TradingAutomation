import {
  AlertOutlined,
  ApartmentOutlined,
  AppstoreOutlined,
  DashboardOutlined,
  FileSearchOutlined,
  LogoutOutlined,
  SafetyOutlined,
  SettingOutlined,
  TableOutlined,
  UnorderedListOutlined,
  WalletOutlined,
  ExperimentOutlined,
} from "@ant-design/icons";
import { useQueryClient } from "@tanstack/react-query";
import { Alert, App, Badge, Button, Layout, Menu, Tag, Tooltip, Typography } from "antd";
import { useEffect } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";

import { useLogout, useMarketStatus, useMe } from "@/api/hooks";
import { ModeBadge } from "@/components/shared/ModeBadge";
import { formatTime } from "@/lib/format";
import { onLiveEvent, useLive, type OrderEvent } from "@/lib/live";

const { Header, Sider, Content } = Layout;
const { Text } = Typography;

const NAV = [
  { key: "/", icon: <DashboardOutlined />, label: "Dashboard" },
  { key: "/strategies", icon: <AppstoreOutlined />, label: "Strategies" },
  { key: "/deployments", icon: <ApartmentOutlined />, label: "Deployments" },
  { key: "/positions", icon: <WalletOutlined />, label: "Positions" },
  { key: "/orders", icon: <UnorderedListOutlined />, label: "Orders & trades" },
  { key: "/option-chain", icon: <TableOutlined />, label: "Option chain" },
  { key: "/backtest", icon: <ExperimentOutlined />, label: "Backtests" },
  { key: "/risk", icon: <SafetyOutlined />, label: "Risk" },
  { key: "/logs", icon: <FileSearchOutlined />, label: "Logs" },
  { key: "/settings", icon: <SettingOutlined />, label: "Settings" },
];

const PILL: Record<string, string> = { open: "green", evening: "purple", pre_open: "gold", closed: "default" };

function MarketPills() {
  const { data } = useMarketStatus();
  return (
    <div className="flex items-center gap-1">
      {(data ?? []).map((m) => (
        <Tooltip key={m.exchange} title={m.opens_at ? `${formatTime(m.opens_at)}–${formatTime(m.closes_at)} IST` : undefined}>
          <Tag color={PILL[m.state] ?? "default"} className="!m-0">
            {m.exchange} · {m.label}
          </Tag>
        </Tooltip>
      ))}
    </div>
  );
}

function LiveDot() {
  const connected = useLive((s) => s.connected);
  const snapAt = useLive((s) => s.snapshotAt);
  const workerUp = snapAt !== null && Date.now() - snapAt < 10_000;
  return (
    <Tooltip title={connected ? (workerUp ? "Live stream connected; worker publishing" : "Stream connected; no worker updates") : "Stream disconnected"}>
      <Badge status={connected && workerUp ? "success" : connected ? "warning" : "error"} text={<Text type="secondary" className="text-xs">{connected && workerUp ? "Live" : connected ? "Worker idle" : "Offline"}</Text>} />
    </Tooltip>
  );
}

function useOrderToasts() {
  const { notification } = App.useApp();
  const qc = useQueryClient();
  useEffect(
    () =>
      onLiveEvent((event, data) => {
        if (event === "order") {
          const o = data as OrderEvent;
          qc.invalidateQueries({ queryKey: ["orders"] });
          if (o.status === "FILLED" || o.status === "REJECTED") {
            const ok = o.status === "FILLED";
            notification[ok ? "success" : "error"]({
              message: `${o.mode} ${o.side} ${o.qty} ${o.symbol} — ${o.status.toLowerCase()}`,
              description: ok ? `@ ${o.avg_price ?? "—"} · ${o.purpose.toLowerCase()}` : o.reason,
              placement: "bottomRight",
              duration: ok ? 4 : 8,
            });
          }
        } else if (event === "kill") {
          notification.error({ message: "Kill switch triggered", description: String((data as { reason?: string }).reason ?? ""), placement: "top", duration: 0 });
          qc.invalidateQueries();
        } else if (event === "alert") {
          const a = data as { level: string; message: string };
          notification[a.level === "error" || a.level === "critical" ? "error" : "warning"]({ message: a.message, placement: "bottomRight" });
        } else if (event === "deployment_state") {
          qc.invalidateQueries({ queryKey: ["deployments"] });
        }
      }),
    [notification, qc],
  );
}

function KillBanner() {
  const kill = useLive((s) => s.snapshot?.kill);
  if (!kill || (!kill.active && kill.scopes.length === 0)) return null;
  return (
    <Alert
      banner
      type="error"
      showIcon
      icon={<AlertOutlined />}
      message={
        kill.active
          ? `Kill switch active since ${formatTime(kill.since)} — ${kill.reason ?? ""}. No new entries.`
          : `Kill active for: ${kill.scopes.join(", ")}`
      }
      action={
        <Link to="/risk">
          <Button size="small" danger>
            Risk
          </Button>
        </Link>
      }
    />
  );
}

export function AppShell() {
  const loc = useLocation();
  const nav = useNavigate();
  const me = useMe();
  const logout = useLogout();
  const live = useLive((s) => (s.snapshot?.deployments ?? []).some((d) => d.mode === "LIVE"));
  useOrderToasts();
  const selected = NAV.filter((n) => n.key !== "/" && loc.pathname.startsWith(n.key)).map((n) => n.key);

  return (
    <Layout className="min-h-screen">
      <Sider width={208} theme="light" style={{ borderRight: "1px solid #E4E4E7" }}>
        <div className="h-14 flex items-center px-5" style={{ borderBottom: "1px solid #E4E4E7" }}>
          <Text className="text-[16px] font-semibold">IndAlgo</Text>
        </div>
        <Menu
          mode="inline"
          className="!border-0 px-2 pt-2"
          selectedKeys={selected.length ? selected : loc.pathname === "/" ? ["/"] : []}
          items={NAV}
          onClick={(e) => nav(e.key)}
        />
      </Sider>
      <Layout>
        <Header className="flex items-center justify-between gap-4" style={{ borderBottom: "1px solid #E4E4E7" }}>
          <div className="flex items-center gap-3">
            <ModeBadge mode={live ? "LIVE" : "PAPER"} />
            <MarketPills />
          </div>
          <div className="flex items-center gap-4">
            <LiveDot />
            <Text type="secondary" className="text-xs">
              {me.data?.username}
            </Text>
            <Tooltip title="Sign out">
              <Button
                type="text"
                icon={<LogoutOutlined />}
                onClick={() => logout.mutate(undefined, { onSettled: () => nav("/login") })}
              />
            </Tooltip>
          </div>
        </Header>
        <KillBanner />
        <Content>
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
}
