import { Alert, App, Button, Form, Input, InputNumber, Select, Switch, Table, Tag, Tooltip, Typography } from "antd";
import { useState } from "react";

import type { S } from "@/api/client";
import { useEngineState, useKillEvents, useKillReset, useRiskLimits, useRiskPolicies, useSaveRiskLimits } from "@/api/hooks";
import { KillButton } from "@/components/shared/KillButton";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { SectionCard } from "@/components/shared/SectionCard";
import { TypedConfirm } from "@/components/shared/TypedConfirm";
import { formatDateTime, formatINR } from "@/lib/format";
import { useLive } from "@/lib/live";

const { Text } = Typography;

// ---------------------------------------------------------------- types & constants

type T_Limits = {
  account_daily_loss: number;
  deployment_daily_loss: number;
  deployment_capital: number;
  max_lots_per_order: number;
  max_open_positions: number;
  max_open_positions_per_deployment: number;
  max_open_orders: number;
  max_open_orders_per_deployment: number;
  per_trade_risk_pct: number;
  margin_buffer_pct: number;
  price_band_pct: number;
  max_consecutive_rejections: number;
  kill_policy: string;
  kill_include_manual: boolean;
};
type T_Caps = { daily_loss: string; open_positions: number; lots_per_order: number; max_ops: number };

const POLICY_TEXT: Record<string, string> = {
  square_off_all: "Cancel working orders, then square off every strategy position (shorts first, hedges last).",
  cancel_open_orders: "Cancel working orders only; positions stay open and are managed by hand.",
  flatten_strategy_only: "A deployment kill flattens that deployment only; the account kill squares off everything.",
};

// ---------------------------------------------------------------- helpers

function toForm(l: Record<string, unknown>): T_Limits {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(l)) out[k] = typeof v === "string" && !Number.isNaN(Number(v)) ? Number(v) : v;
  return out as T_Limits;
}

// ---------------------------------------------------------------- sub-components

function LimitsForm({ data }: { data: S["LimitsOut"] }) {
  const [form] = Form.useForm<T_Limits>();
  const save = useSaveRiskLimits();
  const policies = useRiskPolicies();
  const { message } = App.useApp();
  const caps = data.hard_caps as T_Caps;
  const policy = Form.useWatch("kill_policy", form);
  const capLoss = Number(caps.daily_loss);

  const submit = (v: T_Limits) =>
    save.mutate(v, {
      onSuccess: (r) => {
        form.setFieldsValue(toForm(r.limits));
        if (!r.applied) message.warning("Saved. The worker isn't running; it loads them on start.");
        else if (r.notes.length) message.warning(r.notes.join(" · "));
        else message.success("Limits saved and applied");
      },
      onError: (e) => message.error(e.message),
    });

  return (
    <Form<T_Limits> form={form} layout="vertical" requiredMark={false} initialValues={toForm(data.limits)} onFinish={submit}>
      <div className="space-y-6">
        <SectionCard title="Daily loss & capital" description={`A breach triggers the kill switch for that scope. Hard cap ${formatINR(capLoss, { decimals: false })} (env).`}>
          {data.notes.length > 0 && <Alert type="warning" showIcon className="mb-4" message="Clamped to the hard caps" description={data.notes.join(" · ")} />}
          <div className="grid grid-cols-3 gap-x-4">
            <Form.Item name="account_daily_loss" label="Account daily loss (₹)" rules={[{ required: true }]}>
              <InputNumber className="!w-full" min={100} max={capLoss} step={500} />
            </Form.Item>
            <Form.Item name="deployment_daily_loss" label="Per-deployment daily loss (₹)" extra="Default; a deployment can only tighten it." rules={[{ required: true }]}>
              <InputNumber className="!w-full" min={100} max={capLoss} step={500} />
            </Form.Item>
            <Form.Item name="deployment_capital" label="Default deployment capital (₹)" extra="Used by % sizing." rules={[{ required: true }]}>
              <InputNumber className="!w-full" min={1000} step={10000} />
            </Form.Item>
          </div>
        </SectionCard>

        <SectionCard title="Positions & orders" description="Counted per account and per deployment, before every order.">
          <div className="grid grid-cols-3 gap-x-4">
            <Form.Item name="max_lots_per_order" label="Max lots per order" extra={`Hard cap ${caps.lots_per_order}`}>
              <InputNumber className="!w-full" min={1} max={caps.lots_per_order} />
            </Form.Item>
            <Form.Item name="max_open_positions" label="Max open positions (account)" extra={`Hard cap ${caps.open_positions}`}>
              <InputNumber className="!w-full" min={1} max={caps.open_positions} />
            </Form.Item>
            <Form.Item name="max_open_positions_per_deployment" label="Max open positions / deployment">
              <InputNumber className="!w-full" min={1} max={caps.open_positions} />
            </Form.Item>
            <Form.Item name="max_open_orders" label="Max open orders (account)">
              <InputNumber className="!w-full" min={1} />
            </Form.Item>
            <Form.Item name="max_open_orders_per_deployment" label="Max open orders / deployment">
              <InputNumber className="!w-full" min={1} />
            </Form.Item>
            <Form.Item label="Order rate (place + modify + cancel)" extra="Global token bucket, below SEBI's 10/s retail threshold.">
              <Input disabled value={`${caps.max_ops} orders / second`} />
            </Form.Item>
          </div>
        </SectionCard>

        <SectionCard title="Order checks & kill policy" description="Pre-trade sanity checks and what the kill switch does.">
          <div className="grid grid-cols-4 gap-x-4">
            <Form.Item name="per_trade_risk_pct" label="Per-trade risk (%)" extra="Ceiling for risk-% sizing.">
              <InputNumber className="!w-full" min={0.1} max={10} step={0.25} />
            </Form.Item>
            <Form.Item name="margin_buffer_pct" label="Margin buffer (%)" extra="Over the broker's /margin.">
              <InputNumber className="!w-full" min={0} max={100} />
            </Form.Item>
            <Form.Item name="price_band_pct" label="Limit price band (%)" extra="LIMIT within ±X% of LTP.">
              <InputNumber className="!w-full" min={0.1} max={50} step={0.5} />
            </Form.Item>
            <Form.Item name="max_consecutive_rejections" label="Kill after N rejections" extra="Broker rejections in a row.">
              <InputNumber className="!w-full" min={1} />
            </Form.Item>
          </div>
          <div className="grid grid-cols-3 gap-x-4">
            <Form.Item name="kill_policy" label="Kill policy" extra={policy ? POLICY_TEXT[policy] : undefined} className="col-span-2">
              <Select loading={policies.isLoading} options={(policies.data ?? []).map((p) => ({ value: p, label: p.replaceAll("_", " ") }))} />
            </Form.Item>
            <Form.Item name="kill_include_manual" label="Include manual positions" valuePropName="checked" extra="Not supported yet: manual positions are never touched.">
              <Switch disabled />
            </Form.Item>
          </div>
          <Form.Item className="mb-0">
            <Button type="primary" htmlType="submit" loading={save.isPending}>
              Save limits
            </Button>
          </Form.Item>
        </SectionCard>
      </div>
    </Form>
  );
}

function KillHistory() {
  const events = useKillEvents();
  return (
    <SectionCard title="Kill history" description="Every trigger and reset, newest first. The latest event per scope is the current state.">
      <Table<S["KillEventOut"]>
        size="small"
        rowKey={(r) => `${r.scope}-${r.at}-${String(r.active)}`}
        loading={events.isLoading}
        dataSource={events.data ?? []}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        columns={[
          { title: "When", dataIndex: "at", width: 170, render: (v: string) => formatDateTime(v) },
          { title: "Scope", dataIndex: "scope", width: 140, render: (v: string) => <Mono>{v}</Mono> },
          { title: "Event", dataIndex: "active", width: 90, render: (a: boolean) => (a ? <Tag color="red">KILL</Tag> : <Tag color="green">RESET</Tag>) },
          { title: "Source", dataIndex: "source", width: 100 },
          { title: "Policy", dataIndex: "policy", width: 150, render: (v: string | null) => v?.replaceAll("_", " ") ?? "—" },
          { title: "Reason", dataIndex: "reason" },
        ]}
      />
    </SectionCard>
  );
}

function ResetButton({ scope }: { scope: string }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("manual reset from the Risk page");
  const reset = useKillReset();
  const { message } = App.useApp();
  return (
    <>
      <Button danger onClick={() => setOpen(true)}>
        Reset {scope === "account" ? "kill" : scope}
      </Button>
      <TypedConfirm
        open={open}
        title={`Reset the kill switch (${scope})`}
        word="RESET"
        okText="Reset"
        danger={false}
        loading={reset.isPending}
        onCancel={() => setOpen(false)}
        onOk={() =>
          reset.mutate(
            { scope, reason, confirm: "RESET" },
            {
              onSuccess: () => {
                setOpen(false);
                message.success("Kill switch reset. Halted deployments stay halted until you un-halt them.");
              },
              onError: (e) => message.error(e.message),
            },
          )
        }
      >
        <Text className="block">New entries are allowed again. Check positions and the broker order book first.</Text>
        <Input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} />
      </TypedConfirm>
    </>
  );
}

function DangerZone() {
  const engine = useEngineState();
  const live = useLive((s) => s.snapshot?.kill);
  const kill = live ?? engine.data?.engine?.kill;
  const scopes = kill?.scopes ?? [];
  return (
    <SectionCard title="Danger zone" description="Kill switch: blocks entries, cancels working orders and flattens per the policy. Persists across restarts." danger>
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-4 bg-red-50 border border-red-100 rounded-xl p-4 flex-wrap">
          <div>
            <Text className="block text-sm font-medium">Kill all</Text>
            <Text type="secondary" className="text-xs">
              {kill?.active ? `Active since ${formatDateTime(kill.since)}: ${kill.reason ?? ""}` : "Not active."}
            </Text>
          </div>
          <KillButton size="middle" />
        </div>
        <div className="flex items-center justify-between gap-4 bg-red-50 border border-red-100 rounded-xl p-4 flex-wrap">
          <div>
            <Text className="block text-sm font-medium">Reset kill</Text>
            <Text type="secondary" className="text-xs">
              {scopes.length ? (
                <>
                  Active scopes: {scopes.map((s) => <Mono key={s}>{s}</Mono>)}
                </>
              ) : (
                "Nothing to reset."
              )}
            </Text>
          </div>
          <div className="flex gap-2 flex-wrap">
            {scopes.length ? (
              scopes.map((s) => <ResetButton key={s} scope={s} />)
            ) : (
              <Tooltip title="No kill is active">
                <Button danger disabled>
                  Reset kill
                </Button>
              </Tooltip>
            )}
          </div>
        </div>
      </div>
    </SectionCard>
  );
}

// ---------------------------------------------------------------- page

export default function RiskPage() {
  const limits = useRiskLimits();
  return (
    <div className="max-w-4xl mx-auto px-4 py-8 space-y-6">
      <PageTitle title="Risk" subtitle="Account guardrails. Values are clamped to the env hard caps; raising a cap means editing .env and restarting." />
      <QueryBoundary isLoading={limits.isLoading} error={limits.error} retry={() => limits.refetch()} rows={8}>
        {limits.data && <LimitsForm data={limits.data} />}
      </QueryBoundary>
      <KillHistory />
      <DangerZone />
    </div>
  );
}
