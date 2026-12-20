import { DatePicker, Empty, Select, Table, Tabs, Typography } from "antd";
import dayjs from "dayjs";
import { useState } from "react";

import type { S } from "@/api/client";
import { useDeployments, useOrders, useTrades } from "@/api/hooks";
import { ModeBadge } from "@/components/shared/ModeBadge";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { OrderStatusTag, SideTag } from "@/components/shared/StatusTag";
import { formatDateTime, formatPrice, todayIST } from "@/lib/format";

const { Text } = Typography;

function OrdersTable({ day, dep }: { day: string; dep?: string }) {
  const q = useOrders({ day, deployment_id: dep });
  return (
    <Table<S["OrderOut"]>
      rowKey="internal_id"
      size="middle"
      loading={q.isLoading}
      dataSource={q.data ?? []}
      pagination={{ pageSize: 50, hideOnSinglePage: true }}
      locale={{ emptyText: <Empty description="No orders on this day" /> }}
      expandable={{
        expandedRowRender: (o) => (
          <div className="space-y-1">
            <Text className="text-xs block">
              Internal <Mono copyable>{o.internal_id}</Mono> · broker <Mono>{o.broker_order_id ?? "—"}</Mono> · {o.modifications} modification(s)
            </Text>
            {o.reason && <Text type="danger" className="text-xs block">{o.reason}</Text>}
          </div>
        ),
      }}
      columns={[
        { title: "Time", dataIndex: "created_at", render: (v: string) => <Text className="text-xs">{formatDateTime(v)}</Text> },
        { title: "Mode", dataIndex: "mode", render: (v: string) => <ModeBadge mode={v} /> },
        { title: "Deployment", dataIndex: "deployment_id", render: (v: string) => <Mono>{v}</Mono> },
        { title: "Leg", dataIndex: "leg_id" },
        { title: "Purpose", dataIndex: "purpose", render: (v: string) => <Text className="text-xs">{v.toLowerCase().replace("_", " ")}</Text> },
        { title: "Side", dataIndex: "side", render: (v: string) => <SideTag side={v} /> },
        { title: "Instrument", dataIndex: "symbol" },
        { title: "Type", dataIndex: "order_type" },
        { title: "Qty", align: "right", render: (_, o) => `${o.filled_qty}/${o.qty}` },
        { title: "Limit", dataIndex: "price", align: "right", render: formatPrice },
        { title: "Avg", dataIndex: "avg_price", align: "right", render: formatPrice },
        { title: "Status", dataIndex: "status", render: (v: string) => <OrderStatusTag status={v} /> },
      ]}
    />
  );
}

function TradesTable({ day, dep }: { day: string; dep?: string }) {
  const q = useTrades({ day, deployment_id: dep });
  return (
    <Table<S["TradeOut"]>
      rowKey={(t) => `${t.order_id}:${t.ts}:${t.qty}`}
      size="middle"
      loading={q.isLoading}
      dataSource={q.data ?? []}
      pagination={{ pageSize: 50, hideOnSinglePage: true }}
      locale={{ emptyText: <Empty description="No fills on this day" /> }}
      columns={[
        { title: "Time", dataIndex: "ts", render: (v: string) => <Text className="text-xs">{formatDateTime(v)}</Text> },
        { title: "Mode", dataIndex: "mode", render: (v: string) => <ModeBadge mode={v} /> },
        { title: "Deployment", dataIndex: "deployment_id", render: (v: string) => <Mono>{v}</Mono> },
        { title: "Leg", dataIndex: "leg_id" },
        { title: "Side", dataIndex: "side", render: (v: string) => <SideTag side={v} /> },
        { title: "Instrument", dataIndex: "symbol" },
        { title: "Qty", dataIndex: "qty", align: "right" },
        { title: "Price", dataIndex: "price", align: "right", render: formatPrice },
        { title: "Order", dataIndex: "order_id", render: (v: string) => <Mono>{v}</Mono> },
      ]}
    />
  );
}

export default function OrdersPage() {
  const [day, setDay] = useState(todayIST());
  const [dep, setDep] = useState<string | undefined>();
  const deps = useDeployments();
  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title="Orders & trades"
        subtitle="Every order placed through the OMS (paper and live), with its risk/broker outcome."
        extra={
          <>
            <Select
              allowClear
              placeholder="All deployments"
              className="min-w-56"
              value={dep}
              onChange={setDep}
              options={(deps.data ?? []).map((d) => ({ value: d.id, label: `${d.name} · ${d.id.slice(-6)}` }))}
            />
            <DatePicker value={dayjs(day)} allowClear={false} onChange={(d) => d && setDay(d.format("YYYY-MM-DD"))} />
          </>
        }
      />
      <div className="bg-white rounded-lg px-4" style={{ border: "1px solid #E4E4E7" }}>
        <Tabs
          items={[
            { key: "orders", label: "Orders", children: <OrdersTable day={day} dep={dep} /> },
            { key: "trades", label: "Trades", children: <TradesTable day={day} dep={dep} /> },
          ]}
        />
      </div>
    </div>
  );
}
