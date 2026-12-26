import { Line } from "@ant-design/plots";
import { Button, Empty, Segmented, Select, Space, Table, Tag, Typography } from "antd";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import type { S } from "@/api/client";
import { useBacktests, useDeployments, useEquityCurve, useStrategy, useStrategyVersion, useTrades } from "@/api/hooks";
import { DeploymentActions } from "@/components/shared/DeploymentActions";
import { ModeBadge } from "@/components/shared/ModeBadge";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { PnLText } from "@/components/shared/PnLText";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { SectionCard } from "@/components/shared/SectionCard";
import { DeploymentStatusTag, PhaseTag, SideTag } from "@/components/shared/StatusTag";
import { formatDate, formatDateTime, formatPrice, toNumber } from "@/lib/format";
import { BacktestButton } from "@/features/backtest/BacktestButton";
import { BacktestStatus } from "@/features/backtest/BacktestStatus";

import { DeployButton } from "./DeployButton";
import { describe } from "./specText";

const { Text } = Typography;

function SpecView({ spec }: { spec: Record<string, unknown> }) {
  const [view, setView] = useState<"summary" | "json">("summary");
  return (
    <div>
      <Segmented
        size="small"
        className="mb-3"
        value={view}
        onChange={(v) => setView(v as "summary" | "json")}
        options={[
          { value: "summary", label: "Summary" },
          { value: "json", label: "JSON" },
        ]}
      />
      {view === "summary" ? (
        <div className="space-y-3">
          {describe(spec).map((s) => (
            <div key={s.title}>
              <Text className="block text-[10px] font-medium uppercase tracking-[0.09em]" style={{ color: "#A1A1AA" }}>
                {s.title}
              </Text>
              {s.lines.map((l) => (
                <Text key={l} className="block text-[13px]">
                  {l}
                </Text>
              ))}
            </div>
          ))}
        </div>
      ) : (
        <pre className="text-xs bg-zinc-50 rounded-lg p-3 overflow-auto max-h-[480px] m-0" style={{ border: "1px solid #E4E4E7" }}>
          {JSON.stringify(spec, null, 2)}
        </pre>
      )}
    </div>
  );
}

function Equity({ depId }: { depId?: string }) {
  const q = useEquityCurve(depId);
  const data = (q.data ?? []).map((p) => ({ day: p.day, value: toNumber(p.cumulative) ?? 0 }));
  if (!q.isLoading && !data.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No closed trades yet" />;
  return (
    <Line
      data={data}
      xField="day"
      yField="value"
      height={220}
      loading={q.isLoading}
      axis={{ y: { labelFormatter: (v: number) => `₹${v.toLocaleString("en-IN")}` } }}
      style={{ stroke: "#2563EB", lineWidth: 2 }}
      tooltip={{ items: [{ channel: "y", name: "Cumulative net", valueFormatter: (v: number) => `₹${v.toLocaleString("en-IN")}` }] }}
    />
  );
}

function StrategyBacktests({ strategyId }: { strategyId: string }) {
  const q = useBacktests(strategyId);
  const nav = useNavigate();
  return (
    <SectionCard title="Backtests" description="Runs of this strategy on the backtesting engine.">
      <Table<S["BacktestOut"]>
        size="small"
        rowKey="id"
        loading={q.isLoading}
        dataSource={q.data ?? []}
        pagination={{ pageSize: 5, hideOnSinglePage: true }}
        onRow={(b) => ({ onClick: () => nav(`/backtest/${b.id}`), className: "cursor-pointer" })}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No backtests yet" /> }}
        columns={[
          { title: "Version", dataIndex: "strategy_version", render: (x: number | null) => (x ? `v${x}` : "—") },
          { title: "Period", render: (_, b) => <Text className="text-xs">{formatDate(b.from_date)} → {formatDate(b.to_date)}</Text> },
          { title: "Status", render: (_, b) => <BacktestStatus b={b} /> },
          { title: "Trades", align: "right", render: (_, b) => (typeof b.summary.trades === "number" ? b.summary.trades : "—") },
          { title: "Net P&L", align: "right", render: (_, b) => (typeof b.summary.net_pnl === "number" ? <PnLText value={b.summary.net_pnl} /> : "—") },
        ]}
      />
    </SectionCard>
  );
}

export default function StrategyDetailPage() {
  const { id } = useParams<{ id: string }>();
  const nav = useNavigate();
  const st = useStrategy(id);
  const [version, setVersion] = useState<number | undefined>();
  const v = version ?? st.data?.latest_version;
  const ver = useStrategyVersion(id, v);
  const deps = useDeployments();
  const mine = useMemo(() => (deps.data ?? []).filter((d) => d.strategy_id === id), [deps.data, id]);
  const [depId, setDepId] = useState<string | undefined>();
  const selectedDep = depId ?? mine[0]?.id;
  const trades = useTrades({ deployment_id: selectedDep });

  const spec = (ver.data?.spec ?? st.data?.spec) as Record<string, unknown> | undefined;

  return (
    <div style={{ padding: 24 }}>
      <QueryBoundary isLoading={st.isLoading} error={st.error} retry={() => st.refetch()}>
        {st.data && (
          <>
            <PageTitle
              title={st.data.name}
              pageTitle={[{ title: "Strategies", link: "/strategies" }, { title: st.data.name }]}
              subtitle={
                <span className="inline-flex items-center gap-1.5">
                  <Mono>{st.data.id}</Mono>
                  <span>·</span>
                  <span>
                    {st.data.underlying} · {st.data.exchange} · {st.data.timeframe}
                  </span>
                  <span>·</span>
                  <span>Updated {formatDateTime(st.data.updated_at)}</span>
                </span>
              }
              extra={
                <>
                  <Button onClick={() => nav(`/strategies/${st.data.id}/edit`)}>Edit (new version)</Button>
                  <BacktestButton
                    source={{ strategy_id: st.data.id, version: v }}
                    name={`${st.data.name} v${v ?? st.data.latest_version}`}
                    underlying={st.data.underlying}
                    blockers={st.data.backtest_blockers ?? []}
                  />
                  <DeployButton strategy={st.data} type="primary" />
                </>
              }
            />

            <div className="grid grid-cols-1 xl:grid-cols-5 gap-5">
              <div className="xl:col-span-2">
                <SectionCard
                  title="Specification"
                  description="Immutable once saved; edits create a new version."
                  extra={
                    <Select
                      size="small"
                      value={v}
                      onChange={setVersion}
                      options={st.data.versions.map((x) => ({ value: x, label: `v${x}${x === st.data.latest_version ? " (latest)" : ""}` }))}
                    />
                  }
                >
                  {spec && <SpecView spec={spec} />}
                </SectionCard>
              </div>

              <div className="xl:col-span-3 space-y-5">
                <SectionCard title="Deployments" description="Paper runs of this strategy.">
                  <Table<S["DeploymentOut"]>
                    size="small"
                    rowKey="id"
                    pagination={false}
                    dataSource={mine}
                    loading={deps.isLoading}
                    locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Not deployed yet" /> }}
                    rowClassName={(d) => (d.id === selectedDep ? "bg-zinc-50" : "")}
                    onRow={(d) => ({ onClick: () => setDepId(d.id), className: "cursor-pointer" })}
                    columns={[
                      { title: "Deployment", render: (_, d) => <Mono>{d.id}</Mono> },
                      { title: "Mode", render: (_, d) => <ModeBadge mode={d.mode} /> },
                      { title: "Version", render: (_, d) => <Tag>v{d.version}</Tag> },
                      {
                        title: "Status",
                        render: (_, d) => (
                          <Space size={2}>
                            <DeploymentStatusTag status={d.status} />
                            {d.phase && <PhaseTag phase={d.phase} />}
                          </Space>
                        ),
                      },
                      { title: "MTM", align: "right", render: (_, d) => (d.mtm ? <PnLText value={d.mtm} /> : "—") },
                      { title: "", align: "right", render: (_, d) => <DeploymentActions dep={d} /> },
                    ]}
                  />
                </SectionCard>

                <SectionCard title="Equity curve" description="Cumulative realised P&L net of charges, per day, for the selected deployment.">
                  <Equity depId={selectedDep} />
                </SectionCard>

                <SectionCard title="Trade log" description="Fills of the selected deployment.">
                  <Table<S["TradeOut"]>
                    size="small"
                    rowKey={(t) => `${t.order_id}:${t.ts}`}
                    loading={trades.isLoading}
                    dataSource={selectedDep ? (trades.data ?? []) : []}
                    pagination={{ pageSize: 15, hideOnSinglePage: true }}
                    locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No fills yet" /> }}
                    columns={[
                      { title: "Time", dataIndex: "ts", render: (x: string) => <Text className="text-xs">{formatDateTime(x)}</Text> },
                      { title: "Leg", dataIndex: "leg_id" },
                      { title: "Side", dataIndex: "side", render: (x: string) => <SideTag side={x} /> },
                      { title: "Instrument", dataIndex: "symbol" },
                      { title: "Qty", dataIndex: "qty", align: "right" },
                      { title: "Price", dataIndex: "price", align: "right", render: formatPrice },
                    ]}
                  />
                </SectionCard>
                {!mine.length && (
                  <Text type="secondary" className="text-xs block">
                    Deploy this strategy to paper to see its runtime, trades and equity here. <Link to="/deployments">Deployments →</Link>
                  </Text>
                )}
                <StrategyBacktests strategyId={st.data.id} />
              </div>
            </div>
          </>
        )}
      </QueryBoundary>
    </div>
  );
}
