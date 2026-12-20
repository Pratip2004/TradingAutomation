import { Empty, Segmented, Table, Typography } from "antd";
import { useState } from "react";

import type { S } from "@/api/client";
import { useEngineState } from "@/api/hooks";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { PnLText } from "@/components/shared/PnLText";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { formatINR, formatPrice, toNumber } from "@/lib/format";
import { useLive } from "@/lib/live";

const { Text } = Typography;

type T_Filter = "open" | "all";

export default function PositionsPage() {
  const live = useLive((s) => s.snapshot);
  const q = useEngineState();
  const snap = live ?? q.data?.engine ?? null;
  const [filter, setFilter] = useState<T_Filter>("open");
  const rows = (snap?.positions ?? []).filter((p) => filter === "all" || p.net_qty !== 0);
  const total = rows.reduce(
    (a, p) => a + (toNumber(p.realised) ?? 0) + (toNumber(p.unrealised) ?? 0) - (toNumber(p.charges) ?? 0),
    0,
  );

  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title="Positions"
        subtitle="Today's positions from our own orders (manual broker positions are never shown or touched here). Exit a position by stopping its deployment."
        extra={
          <Segmented<T_Filter>
            value={filter}
            onChange={setFilter}
            options={[
              { value: "open", label: "Open" },
              { value: "all", label: "All today" },
            ]}
          />
        }
      />
      <QueryBoundary isLoading={q.isLoading && !live} error={snap ? null : q.error} retry={() => q.refetch()}>
        <div className="bg-white rounded-lg overflow-hidden" style={{ border: "1px solid #E4E4E7" }}>
          <Table<S["PositionOut"]>
            rowKey={(p) => `${p.deployment_id}:${p.security_id}`}
            dataSource={rows}
            pagination={false}
            locale={{ emptyText: <Empty description={snap ? "No positions" : "The trading worker isn't publishing"} /> }}
            summary={() =>
              rows.length ? (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} colSpan={8}>
                    <Text strong>Net</Text>
                  </Table.Summary.Cell>
                  <Table.Summary.Cell index={1} align="right">
                    <PnLText value={total} strong />
                  </Table.Summary.Cell>
                </Table.Summary.Row>
              ) : null
            }
            columns={[
              { title: "Deployment", dataIndex: "deployment_id", render: (v: string) => <Mono>{v}</Mono> },
              { title: "Instrument", dataIndex: "symbol" },
              { title: "Exch", dataIndex: "exchange" },
              {
                title: "Net qty",
                dataIndex: "net_qty",
                align: "right",
                render: (v: number) => <Text style={{ color: v < 0 ? "#DC2626" : v > 0 ? "#16A34A" : undefined }}>{v}</Text>,
              },
              { title: "Avg", dataIndex: "avg", align: "right", render: formatPrice },
              { title: "LTP", dataIndex: "ltp", align: "right", render: formatPrice },
              { title: "Realised", dataIndex: "realised", align: "right", render: (v: string) => <PnLText value={v} /> },
              { title: "Charges", dataIndex: "charges", align: "right", render: (v: string) => formatINR(v) },
              {
                title: "Net P&L",
                align: "right",
                render: (_, p) => (
                  <PnLText value={(toNumber(p.realised) ?? 0) + (toNumber(p.unrealised) ?? 0) - (toNumber(p.charges) ?? 0)} strong />
                ),
              },
            ]}
          />
        </div>
      </QueryBoundary>
    </div>
  );
}
