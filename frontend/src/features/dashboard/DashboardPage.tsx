import { Alert, Badge, Empty, Table, Tag, Tooltip, Typography } from "antd";
import { Link } from "react-router-dom";

import type { S } from "@/api/client";
import { useBrokerStatus, useEngineState } from "@/api/hooks";
import { DeploymentActions } from "@/components/shared/DeploymentActions";
import { KillButton } from "@/components/shared/KillButton";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { PnLText } from "@/components/shared/PnLText";
import { StatTile } from "@/components/shared/StatTile";
import { OrderStatusTag, PhaseTag, SideTag } from "@/components/shared/StatusTag";
import { formatINR, formatPrice, formatTime, pnlColor, toNumber } from "@/lib/format";
import { useLive } from "@/lib/live";

const { Text } = Typography;

// ---------------------------------------------------------------- helpers

function useSnapshot(): { snap: S["EngineState"] | null; workerUp: boolean; loading: boolean } {
  const live = useLive((s) => s.snapshot);
  const liveAt = useLive((s) => s.snapshotAt);
  const q = useEngineState();
  const snap = live ?? q.data?.engine ?? null;
  const fresh = liveAt !== null && Date.now() - liveAt < 10_000;
  return { snap, workerUp: fresh || Boolean(q.data?.worker_up), loading: q.isLoading && !live };
}

function legSummary(legs: S["LegLive"][]): string {
  const open = legs.filter((l) => l.open);
  if (!open.length) return "—";
  return open.map((l) => `${l.side > 0 ? "B" : "S"} ${l.qty} ${l.symbol}`).join(" · ");
}

// ---------------------------------------------------------------- sections

function SectionTitle({ children, extra }: { children: string; extra?: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between mb-2.5">
      <Text className="text-[14px] font-semibold">{children}</Text>
      {extra}
    </div>
  );
}

function Panel({ children }: { children: React.ReactNode }) {
  return (
    <div className="bg-white rounded-lg overflow-hidden" style={{ border: "1px solid #E4E4E7" }}>
      {children}
    </div>
  );
}

function DeploymentsTable({ rows, loading }: { rows: S["DeploymentLive"][]; loading: boolean }) {
  return (
    <Table<S["DeploymentLive"]>
      size="small"
      rowKey="id"
      loading={loading}
      pagination={false}
      dataSource={rows}
      locale={{
        emptyText: (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Text type="secondary" className="text-xs">
                Nothing running. <Link to="/strategies">Deploy a strategy to paper</Link>.
              </Text>
            }
          />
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
              <div>
                <Mono>{d.id}</Mono>
              </div>
            </div>
          ),
        },
        { title: "Phase", render: (_, d) => <PhaseTag phase={d.phase} />, width: 140 },
        {
          title: "MTM",
          align: "right",
          width: 120,
          render: (_, d) => <PnLText value={d.mtm} strong />,
        },
        { title: "Trades", dataIndex: "trades_today", align: "right", width: 70 },
        {
          title: "Open legs",
          render: (_, d) => (
            <Text className="text-xs" type="secondary">
              {legSummary(d.legs)}
            </Text>
          ),
        },
        {
          title: "",
          width: 190,
          render: (_, d) => (
            <div className="flex flex-col items-end gap-1">
              <DeploymentActions dep={d} />
              {d.halt_reason && (
                <Text type="danger" className="text-xs">
                  {d.halt_reason}
                </Text>
              )}
            </div>
          ),
        },
      ]}
    />
  );
}

function PositionsTable({ rows, loading }: { rows: S["PositionOut"][]; loading: boolean }) {
  const open = rows.filter((p) => p.net_qty !== 0);
  return (
    <Table<S["PositionOut"]>
      size="small"
      rowKey={(p) => `${p.deployment_id}:${p.security_id}`}
      loading={loading}
      pagination={false}
      dataSource={open}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Flat" /> }}
      columns={[
        { title: "Instrument", dataIndex: "symbol", render: (v: string) => <Text className="text-[13px]">{v}</Text> },
        {
          title: "Qty",
          dataIndex: "net_qty",
          align: "right",
          render: (v: number) => <Text style={{ color: v < 0 ? "#DC2626" : "#16A34A" }}>{v}</Text>,
        },
        { title: "Avg", dataIndex: "avg", align: "right", render: formatPrice },
        { title: "LTP", dataIndex: "ltp", align: "right", render: formatPrice },
        { title: "Unrealised", dataIndex: "unrealised", align: "right", render: (v: string) => <PnLText value={v} /> },
      ]}
    />
  );
}

function OrderFeed() {
  const orders = useLive((s) => s.orders);
  if (!orders.length) {
    return (
      <div className="p-6">
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No order events since this page opened" />
      </div>
    );
  }
  return (
    <div className="max-h-80 overflow-auto">
      {orders.slice(0, 30).map((o, i) => (
        <div
          key={`${o.internal_id}:${o.status}:${o.at}`}
          className="flex items-center gap-2 px-4 py-2.5"
          style={{ borderBottom: i < orders.length - 1 ? "1px solid #F4F4F5" : "none" }}
        >
          <Text type="secondary" className="text-xs tabular w-16">
            {formatTime(new Date(o.at).toISOString())}
          </Text>
          <SideTag side={o.side} />
          <Text className="text-[13px] flex-1 truncate">
            {o.qty} {o.symbol}
          </Text>
          <Text type="secondary" className="text-xs">
            {o.purpose.toLowerCase()}
          </Text>
          <OrderStatusTag status={o.status} />
        </div>
      ))}
    </div>
  );
}

function HealthPanel({ workerUp }: { workerUp: boolean }) {
  const { data } = useBrokerStatus();
  const connected = useLive((s) => s.connected);
  const feed = useLive((s) => s.feed) ?? (data?.feed as Record<string, unknown> | null | undefined);
  const feedOverall = feed && typeof feed.overall === "string" ? feed.overall : null;
  const tok = data?.token;
  const rows: { label: string; ok: boolean | null; value: string }[] = [
    { label: "Trading worker", ok: workerUp, value: workerUp ? "Running" : "Not running" },
    { label: "Live stream", ok: connected, value: connected ? "Connected" : "Disconnected" },
    {
      label: "Market feed",
      ok: feedOverall === null ? null : feedOverall === "ok",
      value: feedOverall ?? "No status yet",
    },
    {
      label: "Broker token",
      ok: tok ? tok.valid : null,
      value: tok ? (tok.valid ? `Valid until ${formatTime(tok.expires_at)}` : "Expired / missing") : "Unknown",
    },
  ];
  return (
    <div>
      {rows.map((r, i) => (
        <div
          key={r.label}
          className="flex items-center justify-between px-4 py-2.5"
          style={{ borderBottom: i < rows.length - 1 ? "1px solid #F4F4F5" : "none" }}
        >
          <Text className="text-[13px]">{r.label}</Text>
          <Badge
            status={r.ok === null ? "default" : r.ok ? "success" : "error"}
            text={<Text type="secondary" className="text-xs">{r.value}</Text>}
          />
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- page

export default function DashboardPage() {
  const { snap, workerUp, loading } = useSnapshot();
  const acc = snap?.pnl.account;
  const balance = toNumber(snap?.funds.paper_balance) ?? 0;
  const blocked = toNumber(snap?.funds.blocked) ?? 0;
  const available = balance + (toNumber(acc?.realised) ?? 0) - (toNumber(acc?.charges) ?? 0) - blocked;

  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title="Dashboard"
        subtitle={snap ? `Session ${snap.day} · updated ${formatTime(snap.at)} IST` : "Waiting for the trading worker"}
        extra={<KillButton />}
      />

      {!workerUp && !loading && (
        <Alert
          className="mb-4"
          type="warning"
          showIcon
          message="The trading worker isn't running"
          description="Start it with `uv run python -m app.worker`. Deployments, P&L and the kill switch are served by the worker."
        />
      )}

      <div className="grid grid-cols-4 gap-3 mb-5">
        <StatTile
          label="Day P&L (net of charges)"
          loading={loading}
          value={formatINR(acc?.net, { signed: true })}
          color={pnlColor(acc?.net)}
          hint={acc ? `${acc.open_positions} open position${acc.open_positions === 1 ? "" : "s"}` : undefined}
        />
        <StatTile label="Realised" loading={loading} value={formatINR(acc?.realised, { signed: true })} color={pnlColor(acc?.realised)} hint={acc ? `Charges ${formatINR(acc.charges)}` : undefined} />
        <StatTile label="Unrealised" loading={loading} value={formatINR(acc?.unrealised, { signed: true })} color={pnlColor(acc?.unrealised)} />
        <StatTile
          label="Margin used / available (paper)"
          loading={loading}
          value={formatINR(blocked, { decimals: false })}
          hint={`Available ${formatINR(available, { decimals: false })}`}
        />
      </div>

      <div className="mb-5">
        <SectionTitle
          extra={
            <Link to="/deployments">
              <Text className="text-xs">All deployments →</Text>
            </Link>
          }
        >
          Running deployments
        </SectionTitle>
        <Panel>
          <DeploymentsTable rows={snap?.deployments ?? []} loading={loading} />
        </Panel>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-5">
        <div className="xl:col-span-2">
          <SectionTitle
            extra={
              snap?.pnl.unpriced.length ? (
                <Tooltip title="Marked at average price: no quote yet">
                  <Tag color="orange">{snap.pnl.unpriced.length} unpriced</Tag>
                </Tooltip>
              ) : undefined
            }
          >
            Open positions
          </SectionTitle>
          <Panel>
            <PositionsTable rows={snap?.positions ?? []} loading={loading} />
          </Panel>
        </div>
        <div className="space-y-5">
          <div>
            <SectionTitle>Health</SectionTitle>
            <Panel>
              <HealthPanel workerUp={workerUp} />
            </Panel>
          </div>
          <div>
            <SectionTitle>Order events</SectionTitle>
            <Panel>
              <OrderFeed />
            </Panel>
          </div>
        </div>
      </div>
    </div>
  );
}
