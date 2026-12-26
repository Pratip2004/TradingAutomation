import { App, Button, Descriptions, Table, Tag, Typography } from "antd";
import { useState } from "react";

import type { S } from "@/api/client";
import { useBacktestHealth, useBacktestHealthCheck, useBrokerStatus, useMarketStatus, useMe, useNotifyStatus, useNotifyTest, useRegenerateToken } from "@/api/hooks";
import { ModeBadge } from "@/components/shared/ModeBadge";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { SectionCard } from "@/components/shared/SectionCard";
import { TypedConfirm } from "@/components/shared/TypedConfirm";
import { formatDateTime, formatTime } from "@/lib/format";

const { Text } = Typography;

// ---------------------------------------------------------------- helpers

function left(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds <= 0) return "expired";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m`;
}

const Ok = ({ ok, yes, no }: { ok: boolean; yes: string; no: string }) => <Tag color={ok ? "green" : "red"}>{ok ? yes : no}</Tag>;

// ---------------------------------------------------------------- sections

function RegenerateToken() {
  const [open, setOpen] = useState(false);
  const regen = useRegenerateToken();
  const status = useBrokerStatus();
  const { message } = App.useApp();
  return (
    <>
      <Button disabled={!status.data?.worker_up} onClick={() => setOpen(true)}>
        Regenerate token
      </Button>
      <TypedConfirm
        open={open}
        title="Regenerate the INDstocks access token"
        word="REGENERATE"
        okText="Regenerate"
        danger={false}
        loading={regen.isPending}
        onCancel={() => setOpen(false)}
        onOk={() =>
          regen.mutate(undefined, {
            onSuccess: (r) => {
              setOpen(false);
              if (!r.started) message.info(r.reason ?? "A regeneration is already running");
              else message.success(r.finished ? "New token generated" : "Generating… this can take up to 30 s");
              setTimeout(() => void status.refetch(), r.finished ? 0 : 35_000);
            },
            onError: (e) => message.error(e.message),
          })
        }
      >
        <Text className="block">
          Only one token is valid at a time: this invalidates the current one, including any token copied from the INDstocks
          dashboard. It runs in the worker (at most once a minute; TOTP lockouts are guarded). The token is never shown.
        </Text>
      </TypedConfirm>
    </>
  );
}

function BrokerSection({ s }: { s: S["BrokerStatus"] }) {
  const t = s.token;
  return (
    <SectionCard title="Broker connection" description="INDstocks API token and the trading worker. Tokens expire at 07:00 IST and regenerate at 07:05." extra={<RegenerateToken />}>
      <Descriptions size="small" column={2} colon={false} styles={{ label: { color: "#71717A", width: 160 } }}>
        <Descriptions.Item label="Token">{t ? <Ok ok={t.valid} yes="valid" no={t.has_token ? "expired" : "missing"} /> : <Text type="secondary">not available to the API</Text>}</Descriptions.Item>
        <Descriptions.Item label="Time left">{left(t?.seconds_left)}</Descriptions.Item>
        <Descriptions.Item label="Expires">{formatDateTime(t?.expires_at)}</Descriptions.Item>
        <Descriptions.Item label="Generated">{formatDateTime(t?.generated_at)}</Descriptions.Item>
        <Descriptions.Item label="Worker">
          <Ok ok={s.worker_up} yes="running" no="down" />
        </Descriptions.Item>
        <Descriptions.Item label="Heartbeat">{s.worker_heartbeat ? formatTime(s.worker_heartbeat) : "—"}</Descriptions.Item>
      </Descriptions>
      {s.feed && (
        <>
          <Text className="block text-[13px] font-medium mt-4 mb-1">Price feed (last change)</Text>
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {Object.entries(s.feed)
              .filter(([k]) => k !== "type")
              .map(([k, v]) => (
                <Text key={k} className="text-xs">
                  <Text type="secondary" className="text-xs">
                    {k}:
                  </Text>{" "}
                  {typeof v === "object" ? JSON.stringify(v) : String(v)}
                </Text>
              ))}
          </div>
        </>
      )}
    </SectionCard>
  );
}

function TradingSection({ s, me }: { s: S["BrokerStatus"]; me?: S["Me"] }) {
  return (
    <SectionCard title="Trading mode & static IP" description="Live trading needs LIVE_TRADING_ENABLED=true in .env and a typed promotion per deployment (Phase 8).">
      <Descriptions size="small" column={1} colon={false} styles={{ label: { color: "#71717A", width: 200 } }}>
        <Descriptions.Item label="Mode">
          <ModeBadge mode={s.live_trading_enabled ? "LIVE" : "PAPER"} />
          <Text type="secondary" className="text-xs ml-2">
            {s.live_trading_enabled ? "Live switch is ON in env; deployments still default to paper." : "Paper only: no order reaches the broker."}
          </Text>
        </Descriptions.Item>
        <Descriptions.Item label="Whitelisted static IP">
          {s.whitelisted_ip ? <Mono>{s.whitelisted_ip}</Mono> : <Text type="secondary">not set (WHITELISTED_STATIC_IP)</Text>}
        </Descriptions.Item>
        <Descriptions.Item label="IP check">
          <Text type="secondary" className="text-xs">
            Verifying the current public IP against the whitelist arrives with live enablement (Phase 8). Paper mode works from any IP.
          </Text>
        </Descriptions.Item>
        <Descriptions.Item label="Signed in as">
          {me ? (
            <>
              <Mono>{me.username}</Mono>
              <Text type="secondary" className="text-xs ml-2">
                env {me.app_env}
              </Text>
            </>
          ) : (
            "—"
          )}
        </Descriptions.Item>
      </Descriptions>
    </SectionCard>
  );
}

function SessionsSection() {
  const status = useMarketStatus();
  return (
    <SectionCard title="Market sessions" description="Today's sessions from the exchange calendar (MCX close follows US DST). Holiday editing arrives in a later phase.">
      <Table<S["MarketStatus"]>
        size="small"
        rowKey="exchange"
        pagination={false}
        loading={status.isLoading}
        dataSource={status.data ?? []}
        columns={[
          { title: "Exchange", dataIndex: "exchange", render: (v: string) => <Mono>{v}</Mono> },
          { title: "Now", dataIndex: "label", render: (v: string, r) => <Tag color={r.state === "open" || r.state === "evening" ? "green" : r.state === "pre_open" ? "gold" : undefined}>{v}</Tag> },
          { title: "Opens", dataIndex: "opens_at", render: (v: string | null) => (v ? formatTime(v) : "—") },
          { title: "Closes", dataIndex: "closes_at", render: (v: string | null) => (v ? formatTime(v) : "—") },
        ]}
      />
    </SectionCard>
  );
}

function BacktestSection() {
  const h = useBacktestHealth();
  const check = useBacktestHealthCheck();
  const { message } = App.useApp();
  const d = h.data;
  return (
    <SectionCard
      title="Backtest engine"
      description="Your separate backtesting server. Backtest buttons are disabled while it's unreachable (checked every 30 s)."
      extra={
        <Button
          loading={check.isPending}
          onClick={() =>
            check.mutate(undefined, {
              onSuccess: (x) => (x.reachable ? message.success(`Engine reachable (${x.latency_ms} ms)`) : message.error(x.error ?? "Engine unreachable")),
            })
          }
        >
          Test connection
        </Button>
      }
    >
      <QueryBoundary isLoading={h.isLoading} error={h.error} rows={2}>
        {d && (
          <Descriptions size="small" column={2} colon={false} styles={{ label: { color: "#71717A", width: 160 } }}>
            <Descriptions.Item label="Engine">
              <Ok ok={d.reachable} yes={`reachable · ${d.latency_ms} ms`} no="unreachable" />
            </Descriptions.Item>
            <Descriptions.Item label="Breeze (engine data)">
              {d.breeze_connected === null ? <Text type="secondary">—</Text> : <Ok ok={d.breeze_connected} yes="connected" no="not connected" />}
            </Descriptions.Item>
            <Descriptions.Item label="URL">
              <Mono>{d.url}</Mono>
            </Descriptions.Item>
            <Descriptions.Item label="Last error">{d.error ? <Text type="secondary" className="text-xs">{d.error}</Text> : <Text type="secondary">—</Text>}</Descriptions.Item>
          </Descriptions>
        )}
      </QueryBoundary>
      <Text type="secondary" className="text-xs block mt-3">
        Change it with <Text code>BACKTEST_ENGINE_URL</Text> / <Text code>BACKTEST_ENGINE_HEALTH_PATH</Text> in .env and restart the API. Only NIFTY and SENSEX strategies on spot can be backtested.
      </Text>
    </SectionCard>
  );
}

function NotifySection() {
  const st = useNotifyStatus();
  const test = useNotifyTest();
  const { message } = App.useApp();
  const n = st.data;
  const cats = n ? Object.entries(n.categories) : [];
  return (
    <SectionCard
      title="Telegram & MCP"
      description="Alerts are stored first, then sent by the notifier process. Tokens and keys live in .env and are never shown."
      extra={
        <Button
          loading={test.isPending}
          onClick={() =>
            test.mutate(undefined, {
              onSuccess: () => message.success(n?.telegram_active ? "Test alert queued: check Telegram" : "Test alert queued (stored; Telegram is off)"),
              onError: (e) => message.error(e.message),
            })
          }
        >
          Send test alert
        </Button>
      }
    >
      <QueryBoundary isLoading={st.isLoading} error={st.error} rows={3}>
        {n && (
          <Descriptions size="small" column={2} colon={false} styles={{ label: { color: "#71717A", width: 160 } }}>
            <Descriptions.Item label="Notifier">
              <Ok ok={n.notifier_up} yes="running" no="down" />
            </Descriptions.Item>
            <Descriptions.Item label="Queue">{n.queue_length} waiting</Descriptions.Item>
            <Descriptions.Item label="Telegram">
              {n.telegram_active ? (
                <Tag color="green">active · {n.chat_count} chat(s)</Tag>
              ) : n.telegram_configured ? (
                <Tag color="gold">configured, notifier not using it</Tag>
              ) : (
                <Tag>not configured</Tag>
              )}
            </Descriptions.Item>
            <Descriptions.Item label="Alert types">
              <span className="flex flex-wrap gap-1">
                {cats.map(([k, on]) => (
                  <Tag key={k} color={on ? "blue" : undefined}>
                    {k}
                    {on ? "" : " (muted)"}
                  </Tag>
                ))}
              </span>
            </Descriptions.Item>
            <Descriptions.Item label="MCP server">
              {n.mcp_enabled ? <Tag color="green">enabled</Tag> : <Tag>disabled (no MCP_API_KEY)</Tag>}
            </Descriptions.Item>
            <Descriptions.Item label="MCP URL">
              <Mono>{`http://127.0.0.1:8001${n.mcp_path}`}</Mono>
            </Descriptions.Item>
          </Descriptions>
        )}
      </QueryBoundary>
      {n && !n.telegram_configured && (
        <Text type="secondary" className="text-xs block mt-3">
          Set up with <Text code>uv run indalgo telegram setup</Text>, then <Text code>indalgo telegram whoami</Text> for your chat id (see the runbook).
        </Text>
      )}
    </SectionCard>
  );
}

// ---------------------------------------------------------------- page

export default function SettingsPage() {
  const broker = useBrokerStatus();
  const me = useMe();
  return (
    <div className="max-w-4xl mx-auto px-4 py-8 space-y-6">
      <PageTitle title="Settings" subtitle="Connections and environment. Secrets live in .env and are never shown here." />
      <QueryBoundary isLoading={broker.isLoading} error={broker.error} retry={() => broker.refetch()} rows={6}>
        {broker.data && (
          <>
            <BrokerSection s={broker.data} />
            <div className="mt-6">
              <TradingSection s={broker.data} me={me.data} />
            </div>
          </>
        )}
      </QueryBoundary>
      <SessionsSection />
      <NotifySection />
      <BacktestSection />
    </div>
  );
}
