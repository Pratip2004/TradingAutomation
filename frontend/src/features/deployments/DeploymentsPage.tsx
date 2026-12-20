import { Empty, Segmented, Table, Tag, Typography } from "antd";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import type { S } from "@/api/client";
import { useDeployments } from "@/api/hooks";
import { DeploymentActions } from "@/components/shared/DeploymentActions";
import { ModeBadge } from "@/components/shared/ModeBadge";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { PnLText } from "@/components/shared/PnLText";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { DeploymentStatusTag, PhaseTag } from "@/components/shared/StatusTag";
import { formatDateTime, formatINR, formatPrice } from "@/lib/format";

const { Text } = Typography;

type T_Filter = "active" | "all";

function Legs({ legs }: { legs: S["LegLive"][] }) {
  if (!legs.length) return <Text type="secondary" className="text-xs">No legs today</Text>;
  return (
    <Table<S["LegLive"]>
      size="small"
      rowKey="leg_id"
      pagination={false}
      dataSource={legs}
      columns={[
        { title: "Leg", dataIndex: "leg_id", render: (v: string) => <Mono>{v}</Mono> },
        { title: "Side", dataIndex: "side", render: (v: number) => <Tag color={v > 0 ? "green" : "red"}>{v > 0 ? "BUY" : "SELL"}</Tag> },
        { title: "Instrument", dataIndex: "symbol" },
        { title: "Qty", dataIndex: "qty", align: "right" },
        { title: "Entry", dataIndex: "entry_price", align: "right", render: formatPrice },
        { title: "LTP", dataIndex: "ltp", align: "right", render: formatPrice },
        { title: "Stop", dataIndex: "stop", align: "right", render: formatPrice },
        { title: "Target", dataIndex: "target", align: "right", render: formatPrice },
        { title: "", dataIndex: "open", render: (v: boolean) => (v ? <Tag color="green">Open</Tag> : <Tag>Closed</Tag>) },
      ]}
    />
  );
}

export default function DeploymentsPage() {
  const q = useDeployments();
  const [params] = useSearchParams();
  const highlight = params.get("highlight");
  const [filter, setFilter] = useState<T_Filter>("active");
  const rows = useMemo(
    () => (q.data ?? []).filter((d) => filter === "all" || ["RUNNING", "PAUSED", "HALTED", "CREATED"].includes(d.status)),
    [q.data, filter],
  );

  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title="Deployments"
        subtitle="A deployment runs one frozen strategy version in PAPER (LIVE arrives in Phase 8)."
        extra={
          <Segmented<T_Filter>
            value={filter}
            onChange={setFilter}
            options={[
              { value: "active", label: "Active" },
              { value: "all", label: "All" },
            ]}
          />
        }
      />
      <QueryBoundary isLoading={q.isLoading} error={q.error} retry={() => q.refetch()}>
        <div className="bg-white rounded-lg overflow-hidden" style={{ border: "1px solid #E4E4E7" }}>
          <Table<S["DeploymentOut"]>
            rowKey="id"
            dataSource={rows}
            pagination={{ pageSize: 25, hideOnSinglePage: true }}
            rowClassName={(d) => (d.id === highlight ? "bg-blue-50" : "")}
            expandable={{ expandedRowRender: (d) => <Legs legs={d.legs ?? []} />, rowExpandable: (d) => (d.legs ?? []).length > 0 }}
            locale={{
              emptyText: (
                <Empty description="No deployments">
                  <Link to="/strategies">Pick a strategy to deploy</Link>
                </Empty>
              ),
            }}
            columns={[
              {
                title: "Deployment",
                render: (_, d) => (
                  <div>
                    <Link to={`/strategies/${d.strategy_id}`}>
                      <Text strong className="text-[13px]">
                        {d.name}
                      </Text>
                    </Link>
                    <Text type="secondary" className="text-xs ml-1">
                      v{d.version}
                    </Text>
                    <div>
                      <Mono>{d.id}</Mono>
                    </div>
                  </div>
                ),
              },
              { title: "Mode", render: (_, d) => <ModeBadge mode={d.mode} /> },
              { title: "Status", render: (_, d) => <DeploymentStatusTag status={d.status} /> },
              {
                title: "Runtime",
                render: (_, d) => (
                  <div>
                    <PhaseTag phase={d.phase} />
                    {d.halt_reason && (
                      <Text type="danger" className="text-xs block">
                        {d.halt_reason}
                      </Text>
                    )}
                    {d.kill && (
                      <Text type="danger" className="text-xs block">
                        Kill: {String(d.kill.reason ?? "")}
                      </Text>
                    )}
                  </div>
                ),
              },
              { title: "MTM", align: "right", render: (_, d) => (d.mtm ? <PnLText value={d.mtm} strong /> : "—") },
              { title: "Trades", dataIndex: "trades_today", align: "right", render: (v?: number | null) => v ?? "—" },
              { title: "Capital", dataIndex: "capital", align: "right", render: (v: string | null) => (v ? formatINR(v, { decimals: false }) : "Default") },
              { title: "Started", dataIndex: "started_at", render: (v: string | null) => <Text type="secondary" className="text-xs">{formatDateTime(v)}</Text> },
              { title: "", align: "right", render: (_, d) => <DeploymentActions dep={d} /> },
            ]}
          />
        </div>
      </QueryBoundary>
    </div>
  );
}
