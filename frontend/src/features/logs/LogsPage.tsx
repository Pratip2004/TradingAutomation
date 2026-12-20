import { Alert, Table, Tabs, Tag, Typography } from "antd";

import type { S } from "@/api/client";
import { useKillEvents } from "@/api/hooks";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { OrderStatusTag, SideTag } from "@/components/shared/StatusTag";
import { formatDateTime, formatPrice, formatTime } from "@/lib/format";
import { useLive, type AlertEvent, type OrderEvent } from "@/lib/live";

const { Text } = Typography;

const LEVEL_COLOR: Record<string, string> = { critical: "red", error: "red", warning: "gold", info: "blue" };

// ---------------------------------------------------------------- tabs

function KillTab() {
  const events = useKillEvents();
  return (
    <Table<S["KillEventOut"]>
      size="small"
      rowKey={(r) => `${r.scope}-${r.at}-${String(r.active)}`}
      loading={events.isLoading}
      dataSource={events.data ?? []}
      pagination={{ pageSize: 20, hideOnSinglePage: true }}
      columns={[
        { title: "When", dataIndex: "at", width: 170, render: (v: string) => formatDateTime(v) },
        { title: "Scope", dataIndex: "scope", width: 150, render: (v: string) => <Mono>{v}</Mono> },
        { title: "Event", dataIndex: "active", width: 90, render: (a: boolean) => (a ? <Tag color="red">KILL</Tag> : <Tag color="green">RESET</Tag>) },
        { title: "Source", dataIndex: "source", width: 100 },
        { title: "Policy", dataIndex: "policy", width: 150, render: (v: string | null) => v?.replaceAll("_", " ") ?? "—" },
        { title: "Reason", dataIndex: "reason" },
      ]}
    />
  );
}

function AlertsTab() {
  const alerts = useLive((s) => s.alerts);
  return (
    <Table<AlertEvent>
      size="small"
      rowKey={(r) => `${r.at}-${r.level}-${r.message}`}
      dataSource={alerts}
      pagination={{ pageSize: 20, hideOnSinglePage: true }}
      locale={{ emptyText: "No alerts since this page was opened" }}
      columns={[
        { title: "When", dataIndex: "at", width: 170, render: (v: string) => formatDateTime(v) },
        { title: "Level", dataIndex: "level", width: 100, render: (v: string) => <Tag color={LEVEL_COLOR[v]}>{v}</Tag> },
        { title: "Message", dataIndex: "message" },
      ]}
    />
  );
}

function OrdersTab() {
  const orders = useLive((s) => s.orders);
  return (
    <Table<OrderEvent>
      size="small"
      rowKey={(r) => `${r.internal_id}-${r.status}-${r.at}`}
      dataSource={orders}
      pagination={{ pageSize: 20, hideOnSinglePage: true }}
      locale={{ emptyText: "No order events since this page was opened" }}
      columns={[
        { title: "Received", dataIndex: "at", width: 100, render: (v: number) => formatTime(new Date(v).toISOString()) },
        { title: "Order", dataIndex: "internal_id", width: 210, render: (v: string) => <Mono>{v}</Mono> },
        { title: "Mode", dataIndex: "mode", width: 80, render: (v: string) => <Tag color={v === "LIVE" ? "red" : "blue"}>{v}</Tag> },
        { title: "Instrument", dataIndex: "symbol" },
        { title: "Side", dataIndex: "side", width: 70, render: (v: string) => <SideTag side={v} /> },
        { title: "Qty", width: 90, render: (_, r) => `${r.filled_qty}/${r.qty}` },
        { title: "Avg", dataIndex: "avg_price", width: 90, align: "right", render: (v: string | null) => formatPrice(v) },
        { title: "Status", dataIndex: "status", width: 120, render: (v: string) => <OrderStatusTag status={v} /> },
        { title: "Purpose", dataIndex: "purpose", width: 90 },
        { title: "Reason", dataIndex: "reason", render: (v: string | null) => (v ? <Text type="secondary">{v}</Text> : "—") },
      ]}
    />
  );
}

// ---------------------------------------------------------------- page

export default function LogsPage() {
  return (
    <div style={{ padding: 24 }}>
      <PageTitle title="Logs & audit" subtitle="Kill-switch history is stored; alerts and order events stream live into this browser session." />
      <Alert
        type="info"
        showIcon
        className="mb-4"
        message="Stored alert history arrives with Telegram in Phase 6, and the broker audit trail (every live order request/response) with live enablement in Phase 8. The full order history is on Orders & trades."
      />
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm px-6 pb-4">
        <Tabs
          items={[
            { key: "kill", label: "Kill events", children: <KillTab /> },
            { key: "alerts", label: "Alerts (live)", children: <AlertsTab /> },
            { key: "orders", label: "Order events (live)", children: <OrdersTab /> },
          ]}
        />
      </div>
    </div>
  );
}
