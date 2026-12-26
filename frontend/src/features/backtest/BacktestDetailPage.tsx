import { Line } from "@ant-design/plots";
import { Alert, App, Button, Drawer, Empty, Progress, Table, Tabs, Tag, Typography } from "antd";
import { useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import type { S } from "@/api/client";
import { useBacktest, useRunBacktest } from "@/api/hooks";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { PnLText } from "@/components/shared/PnLText";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { SectionCard } from "@/components/shared/SectionCard";
import { StatTile } from "@/components/shared/StatTile";
import { formatDate, formatDateTime, formatINR, formatPrice, pnlColor } from "@/lib/format";

import { BacktestStatus } from "./BacktestStatus";

const { Text } = Typography;

// ---------------------------------------------------------------- engine result shape (engine v6)

type T_Leg = {
  id: string;
  label: string;
  action: string;
  qty: number;
  entry: number;
  exit: number | null;
  exit_at: string | null;
  reason: string | null;
  pnl: number | null;
};
type T_Trade = {
  trade_day: string;
  entry_at: string;
  exit_at: string | null;
  direction: string | null;
  dte: number | null;
  spot_entry: number;
  premium: number;
  gross: number;
  costs: number;
  net: number;
  reason: string;
  margin: number;
  legs: T_Leg[];
};
type T_Summary = { trades: number; net_pnl: number; win_rate: number };
type T_Metrics = Partial<Record<string, number | null>> & { exit_reasons?: Record<string, number> };
type T_Result = {
  metrics?: T_Metrics;
  equity?: { t: string; equity: number }[];
  trades?: T_Trade[];
  breakdowns?: { monthly?: Record<string, T_Summary>; by_weekday?: Record<string, T_Summary> };
  engine_version?: number;
  skipped?: unknown[];
};

const REASONS: Record<string, string> = {
  stop: "Stop loss",
  target: "Target",
  trail: "Trailing stop",
  time: "Square-off",
  signal: "Exit signal",
  opposite_signal: "Opposite signal",
  leg_stop: "Leg stop",
  leg_target: "Leg target",
  underlying_stop: "Underlying stop",
  spot_move: "Spot move",
  expiry: "Expiry",
};
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const reason = (r: string | null | undefined) => (r ? (REASONS[r] ?? r.replaceAll("_", " ")) : "—");
const n = (v: number | null | undefined) => (typeof v === "number" ? v : null);

// ---------------------------------------------------------------- sections

function Metrics({ m }: { m: T_Metrics }) {
  const pf = n(m.profit_factor);
  return (
    <>
      <div className="grid grid-cols-4 gap-3 mb-3">
        <StatTile label="Net P&L (after costs)" value={formatINR(n(m.net_pnl), { signed: true })} color={pnlColor(n(m.net_pnl))} hint={`Gross ${formatINR(n(m.gross_pnl))} · costs ${formatINR(n(m.costs))}`} />
        <StatTile label="Trades · win rate" value={`${n(m.trades) ?? 0} · ${n(m.win_rate) ?? "—"}%`} hint={`${n(m.days_traded) ?? 0} days traded`} />
        <StatTile label="Max drawdown" value={formatINR(n(m.max_drawdown), { signed: true })} color={pnlColor(n(m.max_drawdown))} hint={`Longest losing streak ${n(m.longest_losing_streak) ?? 0}`} />
        <StatTile label="Profit factor · Sharpe" value={`${pf ?? "—"} · ${n(m.sharpe) ?? "—"}`} hint={`Sortino ${n(m.sortino) ?? "—"}`} />
      </div>
      <div className="grid grid-cols-4 gap-3 mb-5">
        <StatTile label="Avg trade" value={formatINR(n(m.avg_trade), { signed: true })} color={pnlColor(n(m.avg_trade))} />
        <StatTile label="Avg win · avg loss" value={<span className="text-[20px]">{formatINR(n(m.avg_win))} · {formatINR(n(m.avg_loss))}</span>} />
        <StatTile label="Best · worst trade" value={<span className="text-[20px]">{formatINR(n(m.best))} · {formatINR(n(m.worst))}</span>} />
        <StatTile label="Return on peak margin" value={n(m.return_on_margin_pct) === null ? "—" : `${n(m.return_on_margin_pct)}%`} hint={`Peak margin ${formatINR(n(m.peak_margin))}`} />
      </div>
    </>
  );
}

function Equity({ points }: { points: { t: string; equity: number }[] }) {
  if (!points.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No trades in this period" />;
  return (
    <Line
      data={points}
      xField="t"
      yField="equity"
      height={240}
      axis={{ x: { labelAutoHide: true }, y: { labelFormatter: (v: number) => `₹${v.toLocaleString("en-IN")}` } }}
      style={{ stroke: "#2563EB", lineWidth: 2 }}
      tooltip={{ items: [{ channel: "y", name: "Cumulative net", valueFormatter: (v: number) => `₹${v.toLocaleString("en-IN")}` }] }}
    />
  );
}

function Breakdown({ rows, label }: { rows: Record<string, T_Summary>; label: string }) {
  const data = Object.entries(rows).map(([k, v]) => ({ k, ...v }));
  return (
    <Table
      size="small"
      rowKey="k"
      pagination={false}
      dataSource={data}
      columns={[
        { title: label, dataIndex: "k" },
        { title: "Trades", dataIndex: "trades", align: "right" },
        { title: "Win rate", dataIndex: "win_rate", align: "right", render: (v: number) => `${v}%` },
        { title: "Net P&L", dataIndex: "net_pnl", align: "right", render: (v: number) => <PnLText value={v} /> },
      ]}
    />
  );
}

function Trades({ trades }: { trades: T_Trade[] }) {
  return (
    <Table<T_Trade>
      size="small"
      rowKey={(t) => t.entry_at}
      dataSource={[...trades].reverse()}
      pagination={{ pageSize: 20, hideOnSinglePage: true, showSizeChanger: false }}
      expandable={{
        expandedRowRender: (t) => (
          <Table<T_Leg>
            size="small"
            rowKey="id"
            pagination={false}
            dataSource={t.legs}
            columns={[
              { title: "Leg", dataIndex: "label", render: (v: string, l) => <span><Tag color={l.action === "buy" ? "green" : "red"}>{l.action.toUpperCase()}</Tag>{v}</span> },
              { title: "Qty", dataIndex: "qty", align: "right" },
              { title: "Entry", dataIndex: "entry", align: "right", render: (v: number) => formatPrice(v) },
              { title: "Exit", dataIndex: "exit", align: "right", render: (v: number | null) => formatPrice(v) },
              { title: "Exit at", dataIndex: "exit_at", render: (v: string | null) => v ?? "—" },
              { title: "Reason", dataIndex: "reason", render: (v: string | null) => reason(v) },
              { title: "P&L", dataIndex: "pnl", align: "right", render: (v: number | null) => <PnLText value={v} /> },
            ]}
          />
        ),
      }}
      columns={[
        { title: "Day", dataIndex: "trade_day", render: (v: string) => formatDate(v) },
        { title: "Entry", dataIndex: "entry_at", render: (v: string) => v.slice(11) },
        { title: "Exit", dataIndex: "exit_at", render: (v: string | null, t) => (v ? (v.slice(0, 10) === t.entry_at.slice(0, 10) ? v.slice(11) : v) : "—") },
        { title: "Direction", dataIndex: "direction", render: (v: string | null) => v ?? "—" },
        { title: "Spot", dataIndex: "spot_entry", align: "right", render: (v: number) => formatPrice(v) },
        { title: "Premium", dataIndex: "premium", align: "right", render: (v: number) => formatPrice(v) },
        { title: "Exit reason", dataIndex: "reason", render: (v: string) => reason(v) },
        { title: "Costs", dataIndex: "costs", align: "right", render: (v: number) => formatINR(v) },
        { title: "Net", dataIndex: "net", align: "right", render: (v: number) => <PnLText value={v} strong /> },
      ]}
    />
  );
}

function SpecDrawer({ bt, open, onClose }: { bt: S["BacktestDetail"]; open: boolean; onClose: () => void }) {
  const pre = (v: unknown) => (
    <pre className="text-xs m-0 p-3 rounded-lg overflow-auto" style={{ background: "#F4F4F5", fontFamily: "'JetBrains Mono', ui-monospace, monospace", color: "#3F3F46" }}>
      {JSON.stringify(v, null, 2)}
    </pre>
  );
  return (
    <Drawer open={open} onClose={onClose} width={640} title="Submitted spec">
      <Tabs
        items={[
          { key: "engine", label: "Sent to the engine", children: pre(bt.engine_spec) },
          { key: "indalgo", label: "IndAlgo spec (snapshot)", children: pre(bt.spec) },
        ]}
      />
    </Drawer>
  );
}

// ---------------------------------------------------------------- page

export default function BacktestDetailPage() {
  const { id } = useParams<{ id: string }>();
  const q = useBacktest(id);
  const rerun = useRunBacktest();
  const nav = useNavigate();
  const { message } = App.useApp();
  const [specOpen, setSpecOpen] = useState(false);
  const bt = q.data;
  const r = (bt?.result ?? null) as T_Result | null;
  const reasons = useMemo(() => Object.entries(r?.metrics?.exit_reasons ?? {}).sort((a, b) => b[1] - a[1]), [r]);

  const runAgain = () =>
    bt &&
    rerun.mutate(
      bt.strategy_id
        ? { strategy_id: bt.strategy_id, version: bt.strategy_version, from_date: bt.from_date, to_date: bt.to_date }
        : { spec: bt.spec, from_date: bt.from_date, to_date: bt.to_date },
      {
        onSuccess: (x) => {
          message.success("Backtest submitted");
          nav(`/backtest/${x.id}`);
        },
        onError: (e) => message.error(e.message),
      },
    );

  return (
    <div style={{ padding: 24 }}>
      <QueryBoundary isLoading={q.isLoading} error={q.error} retry={q.refetch} rows={8}>
        {bt && (
          <>
            <PageTitle
              title={bt.name}
              pageTitle={[{ title: "Backtests", link: "/backtest" }, { title: bt.name }]}
              subtitle={
                <span className="inline-flex items-center gap-1.5 flex-wrap">
                  <Mono>{bt.id}</Mono>
                  <span>·</span>
                  <span>
                    {bt.underlying} · {formatDate(bt.from_date)} → {formatDate(bt.to_date)}
                  </span>
                  <span>·</span>
                  <span>{bt.strategy_id ? `v${bt.strategy_version}` : "draft"}</span>
                  <span>·</span>
                  <span>submitted {formatDateTime(bt.created_at)}</span>
                  {r?.engine_version !== undefined && (
                    <>
                      <span>·</span>
                      <span>engine v{r.engine_version}</span>
                    </>
                  )}
                </span>
              }
              extra={
                <>
                  <BacktestStatus b={bt} />
                  {bt.strategy_id && <Button onClick={() => nav(`/strategies/${bt.strategy_id}`)}>Strategy</Button>}
                  <Button onClick={() => setSpecOpen(true)}>Spec</Button>
                  <Button loading={rerun.isPending} disabled={bt.status === "running"} onClick={runAgain}>
                    Run again
                  </Button>
                </>
              }
            />

            {bt.status === "running" && (
              <div className="bg-white rounded-lg p-6 mb-5" style={{ border: "1px solid #E4E4E7" }}>
                <Text className="block text-[15px] font-semibold mb-2">Running on the engine</Text>
                <Progress percent={bt.progress_total ? Math.round((bt.progress_done / bt.progress_total) * 100) : 0} status="active" />
                <Text type="secondary" className="text-xs block mt-1">
                  {bt.message || "Starting"} · you can leave this page; the result is saved when it finishes.
                </Text>
              </div>
            )}
            {(bt.status === "error" || bt.status === "lost") && (
              <Alert className="mb-5" type={bt.status === "lost" ? "warning" : "error"} showIcon message={bt.status === "lost" ? "The engine lost this job" : "The backtest failed"} description={bt.error} />
            )}

            {bt.status === "done" && r && (
              <>
                {r.metrics && <Metrics m={r.metrics} />}
                <div className="grid grid-cols-1 xl:grid-cols-3 gap-5 mb-5">
                  <div className="xl:col-span-2">
                    <SectionCard title="Equity curve" description="Cumulative net P&L at each trade's exit.">
                      <Equity points={r.equity ?? []} />
                    </SectionCard>
                  </div>
                  <SectionCard title="Exit reasons" description="How trades ended.">
                    {reasons.length ? (
                      <div className="space-y-2">
                        {reasons.map(([k, v]) => (
                          <div key={k} className="flex items-center justify-between">
                            <Text>{reason(k)}</Text>
                            <Text strong>{v}</Text>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No trades" />
                    )}
                  </SectionCard>
                </div>
                <div className="grid grid-cols-1 xl:grid-cols-2 gap-5 mb-5">
                  <SectionCard title="By month" description="Net after costs.">
                    <Breakdown rows={r.breakdowns?.monthly ?? {}} label="Month" />
                  </SectionCard>
                  <SectionCard title="By weekday" description="Entry day.">
                    <Breakdown
                      rows={Object.fromEntries(Object.entries(r.breakdowns?.by_weekday ?? {}).map(([k, v]) => [WEEKDAYS[Number(k)] ?? k, v]))}
                      label="Weekday"
                    />
                  </SectionCard>
                </div>
                <SectionCard title="Trades" description="Newest first; expand a row for its legs.">
                  <Trades trades={r.trades ?? []} />
                </SectionCard>
              </>
            )}
            <SpecDrawer bt={bt} open={specOpen} onClose={() => setSpecOpen(false)} />
          </>
        )}
      </QueryBoundary>
    </div>
  );
}
