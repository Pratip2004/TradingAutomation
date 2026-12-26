import { Alert, Segmented, Table, Tabs, Tag, Tooltip, Typography } from "antd";
import { useState } from "react";

import type { S } from "@/api/client";
import { useAlerts, useKillEvents } from "@/api/hooks";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { OrderStatusTag, SideTag } from "@/components/shared/StatusTag";
import { formatDateTime, formatPrice, formatTime } from "@/lib/format";
import { useLive, type OrderEvent } from "@/lib/live";

const { Text } = Typography;

const LEVEL_COLOR: Record<string, string> = { critical: "red", error: "red", warning: "gold", info: "blue" };
const CATEGORIES = ["all", "critical", "fill", "exit", "deployment", "report", "info"] as const;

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

function Delivery({ a }: { a: S["AlertOut"] }) {
  if (a.sent_at) return <Tooltip title={`Sent ${formatDateTime(a.sent_at)}`}><Tag color="green">sent</Tag></Tooltip>;
  if (a.send_error) return <Tooltip title={a.send_error}><Tag color="red">failed</Tag></Tooltip>;
  return <Tooltip title="Stored only: Telegram is off, or this category is muted"><Tag>stored</Tag></Tooltip>;
}

function AlertsTab() {
  const [category, setCategory] = useState<(typeof CATEGORIES)[number]>("all");
  const alerts = useAlerts(category === "all" ? undefined : category);
  return (
    <div className="space-y-3">
      <Segmented size="small" value={category} options={[...CATEGORIES]} onChange={(v) => setCategory(v as (typeof CATEGORIES)[number])} />
      <Table<S["AlertOut"]>
        size="small"
        rowKey="id"
        loading={alerts.isLoading}
        dataSource={alerts.data ?? []}
        pagination={{ pageSize: 25, hideOnSinglePage: true }}
        locale={{ emptyText: "No alerts yet" }}
        columns={[
          { title: "When", dataIndex: "at", width: 170, render: (v: string) => formatDateTime(v) },
          { title: "Level", dataIndex: "level", width: 90, render: (v: string) => <Tag color={LEVEL_COLOR[v]}>{v}</Tag> },
          { title: "Category", dataIndex: "category", width: 110 },
          {
            title: "Alert",
            render: (_, a) => (
              <div>
                <Text className="text-[13px] block">{a.title}</Text>
                {a.message && (
                  <Text type="secondary" className="text-xs whitespace-pre-line">
                    {a.message}
                  </Text>
                )}
              </div>
            ),
          },
          { title: "Telegram", width: 90, render: (_, a) => <Delivery a={a} /> },
        ]}
      />
    </div>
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
      <PageTitle title="Logs & audit" subtitle="Stored alerts and kill-switch history; order events stream live into this session." />
      <Alert
        type="info"
        showIcon
        className="mb-4"
        message="The broker audit trail (every live order request and response) arrives with live enablement in Phase 8. The full order history is on Orders & trades."
      />
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm px-6 pb-4">
        <Tabs
          items={[
            { key: "alerts", label: "Alerts", children: <AlertsTab /> },
            { key: "kill", label: "Kill events", children: <KillTab /> },
            { key: "orders", label: "Order events (live)", children: <OrdersTab /> },
          ]}
        />
      </div>
    </div>
  );
}
