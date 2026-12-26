import { Alert, App, Button, DatePicker, Modal, Space, Tooltip, Typography } from "antd";
import dayjs, { type Dayjs } from "dayjs";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { useBacktestDataCheck, useBacktestHealth, useRunBacktest, type Spec } from "@/api/hooks";
import { IST } from "@/lib/format";

const { Text } = Typography;

type T_Source = { strategy_id: string; version?: number } | { spec: Spec };

const PRESETS: { label: string; months: number }[] = [
  { label: "1 month", months: 1 },
  { label: "3 months", months: 3 },
  { label: "6 months", months: 6 },
  { label: "1 year", months: 12 },
];

const yesterday = () => dayjs().tz(IST).subtract(1, "day").startOf("day");

/** Reasons the button is disabled: the engine is down, or the spec can't be backtested. */
export function useBacktestBlock(blockers: string[]): string[] | null {
  const health = useBacktestHealth();
  if (health.isLoading) return ["Checking the backtest engine…"];
  if (!health.data?.reachable) {
    return [`The backtest engine is unreachable${health.data?.url ? ` at ${health.data.url}` : ""}. Start it, then try again.`];
  }
  return blockers.length ? blockers : null;
}

/** "Backtest": shown everywhere, disabled with the reason when the engine is down or the spec
 *  isn't backtestable. Opens a period picker, then submits and opens the run. */
export function BacktestButton({
  source,
  name,
  underlying,
  blockers = [],
  size,
  type = "default",
}: {
  source: T_Source;
  name: string;
  underlying: string;
  blockers?: string[];
  size?: "small" | "middle";
  type?: "default" | "primary";
}) {
  const block = useBacktestBlock(blockers);
  const [open, setOpen] = useState(false);
  const button = (
    <Button size={size} type={type} disabled={Boolean(block)} onClick={() => setOpen(true)}>
      Backtest
    </Button>
  );
  return (
    <>
      {block ? (
        <Tooltip
          title={
            block.length === 1 ? block[0] : <ul className="list-disc pl-4 m-0">{block.map((b) => <li key={b}>{b}</li>)}</ul>
          }
        >
          {/* a disabled button swallows hover: wrap it */}
          <span className="inline-block">{button}</span>
        </Tooltip>
      ) : (
        button
      )}
      {open && <RunModal source={source} name={name} underlying={underlying} onClose={() => setOpen(false)} />}
    </>
  );
}

function RunModal({
  source,
  name,
  underlying,
  onClose,
}: {
  source: T_Source;
  name: string;
  underlying: string;
  onClose: () => void;
}) {
  const [range, setRange] = useState<[Dayjs, Dayjs]>([yesterday().subtract(3, "month"), yesterday()]);
  const from_date = range[0].format("YYYY-MM-DD");
  const to_date = range[1].format("YYYY-MM-DD");
  const health = useBacktestHealth();
  const data = useBacktestDataCheck({ underlying, from_date, to_date });
  const run = useRunBacktest();
  const nav = useNavigate();
  const { message } = App.useApp();

  const submit = () =>
    run.mutate(
      { ...source, from_date, to_date } as Parameters<typeof run.mutate>[0],
      {
        onSuccess: (bt) => {
          message.success("Backtest submitted");
          onClose();
          nav(`/backtest/${bt.id}`);
        },
      },
    );

  const missing = data.data ? Math.max(0, data.data.weekdays - data.data.option_days) : 0;
  return (
    <Modal
      open
      title={`Backtest · ${name}`}
      onCancel={onClose}
      okText="Run backtest"
      onOk={submit}
      confirmLoading={run.isPending}
      destroyOnHidden
    >
      <div className="space-y-4">
        <div>
          <Text className="block text-xs mb-1" type="secondary">
            Period (IST trading days)
          </Text>
          <DatePicker.RangePicker
            value={range}
            allowClear={false}
            disabledDate={(d) => d.isAfter(yesterday().add(1, "day"))}
            onChange={(v) => v?.[0] && v[1] && setRange([v[0], v[1]])}
            className="w-full"
          />
          <Space size={4} className="mt-2" wrap>
            {PRESETS.map((p) => (
              <Button key={p.label} size="small" onClick={() => setRange([yesterday().subtract(p.months, "month"), yesterday()])}>
                {p.label}
              </Button>
            ))}
          </Space>
        </div>

        {data.data && (
          <Text type="secondary" className="text-xs block">
            The engine already has option data for {data.data.option_days} of {data.data.weekdays} weekdays
            {missing > 0 ? `; it fetches the other ${missing} from Breeze while running (slower).` : "."}
          </Text>
        )}
        {health.data?.breeze_connected === false && missing > 0 && (
          <Alert
            type="warning"
            showIcon
            message="Breeze isn't connected on the engine"
            description="Days that aren't cached locally can't be fetched; log in to Breeze in the engine first or pick a cached period."
          />
        )}
        {run.error && <Alert type="error" showIcon message="Not submitted" description={run.error.message} />}
        <Text type="secondary" className="text-xs block">
          Execution and sizing settings are IndAlgo-only and aren't sent; costs use the spec's ₹/order brokerage.
        </Text>
      </div>
    </Modal>
  );
}
