import { Alert, App, Button, Form, InputNumber, Modal, Select, Switch, Typography } from "antd";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { useCreateDeployment, useRiskLimits } from "@/api/hooks";
import { formatINR } from "@/lib/format";

const { Text } = Typography;

type T_Strategy = { id: string; name: string; latest_version: number; versions?: number[] };
type T_Values = {
  version: number;
  capital?: number;
  daily_loss?: number;
  max_lots_per_order?: number;
  start: boolean;
};

/** "Deploy to paper": version, capital, tighter-only risk overrides, start now. */
export function DeployButton({ strategy, type = "default" }: { strategy: T_Strategy; type?: "default" | "primary" }) {
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<T_Values>();
  const create = useCreateDeployment();
  const limits = useRiskLimits();
  const { message } = App.useApp();
  const nav = useNavigate();
  const L = limits.data?.limits as Record<string, string | number> | undefined;
  const versions = strategy.versions ?? Array.from({ length: strategy.latest_version }, (_, i) => i + 1);

  const submit = (v: T_Values) => {
    const overrides: Record<string, number> = {};
    if (v.daily_loss) overrides.daily_loss = v.daily_loss;
    if (v.max_lots_per_order) overrides.max_lots_per_order = v.max_lots_per_order;
    create.mutate(
      {
        strategy_id: strategy.id,
        version: v.version,
        mode: "PAPER",
        capital: v.capital ?? null,
        risk_overrides: overrides,
        start: v.start,
      },
      {
        onSuccess: (d) => {
          setOpen(false);
          message.success(`Deployed to paper${v.start ? " and started" : ""}`);
          nav(`/deployments?highlight=${d.id}`);
        },
      },
    );
  };

  return (
    <>
      <Button size={type === "primary" ? "middle" : "small"} type={type} onClick={() => setOpen(true)}>
        Deploy
      </Button>
      <Modal
        open={open}
        title={`Deploy “${strategy.name}” to paper`}
        okText="Deploy to paper"
        confirmLoading={create.isPending}
        onOk={() => form.submit()}
        onCancel={() => setOpen(false)}
        destroyOnHidden
      >
        <div className="space-y-3">
          <Alert
            type="info"
            showIcon
            message="PAPER mode"
            description="Runs on the live market feed with simulated fills. No order reaches the broker. Live deployment arrives in Phase 8."
          />
          {create.error && <Alert type="error" showIcon message={create.error.message} />}
          <Form<T_Values>
            form={form}
            layout="vertical"
            requiredMark={false}
            initialValues={{ version: strategy.latest_version, start: true }}
            onFinish={submit}
          >
            <Form.Item name="version" label="Version">
              <Select options={versions.map((v) => ({ value: v, label: `v${v}` }))} />
            </Form.Item>
            <Form.Item
              name="capital"
              label="Capital allocation (₹)"
              extra={L ? `Default ${formatINR(L.deployment_capital, { decimals: false })} — used by % sizing` : undefined}
            >
              <InputNumber className="!w-full" min={1000} step={10000} />
            </Form.Item>
            <div className="grid grid-cols-2 gap-3">
              <Form.Item
                name="daily_loss"
                label="Daily loss limit (₹)"
                extra={L ? `Account default ${formatINR(L.deployment_daily_loss, { decimals: false })}; can only tighten` : undefined}
              >
                <InputNumber className="!w-full" min={100} step={500} />
              </Form.Item>
              <Form.Item
                name="max_lots_per_order"
                label="Max lots per order"
                extra={L ? `Account limit ${L.max_lots_per_order}` : undefined}
              >
                <InputNumber className="!w-full" min={1} />
              </Form.Item>
            </div>
            <Form.Item name="start" label="Start now" valuePropName="checked" className="mb-0">
              <Switch />
            </Form.Item>
          </Form>
          <Text type="secondary" className="text-xs block">
            The spec version is frozen for this deployment; later edits create new versions.
          </Text>
        </div>
      </Modal>
    </>
  );
}
