import { Progress, Tag, Tooltip } from "antd";

import type { S } from "@/api/client";
import { useBacktestHealth } from "@/api/hooks";

const STATUS_COLOR: Record<string, string> = { running: "processing", done: "green", error: "red", lost: "orange" };

export function BacktestStatus({ b }: { b: Pick<S["BacktestOut"], "status" | "progress_done" | "progress_total" | "message" | "error"> }) {
  if (b.status === "running") {
    const pct = b.progress_total ? Math.round((b.progress_done / b.progress_total) * 100) : 0;
    return (
      <Tooltip title={b.message}>
        <Progress percent={pct} size="small" status="active" className="m-0 w-28" />
      </Tooltip>
    );
  }
  const tag = <Tag color={STATUS_COLOR[b.status] ?? "default"}>{b.status}</Tag>;
  return b.error ? <Tooltip title={b.error}>{tag}</Tooltip> : tag;
}

/** Health pill for the engine (shared with Settings). */
export function EngineHealthTag() {
  const h = useBacktestHealth();
  if (h.isLoading) return <Tag>checking engine…</Tag>;
  if (!h.data?.reachable) {
    return (
      <Tooltip title={h.data?.error ?? "unreachable"}>
        <Tag color="red">engine unreachable</Tag>
      </Tooltip>
    );
  }
  return (
    <Tag color="green">
      engine up · {h.data.latency_ms} ms{h.data.breeze_connected === false ? " · Breeze offline" : ""}
    </Tag>
  );
}
