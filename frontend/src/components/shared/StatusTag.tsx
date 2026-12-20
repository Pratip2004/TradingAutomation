import { Tag } from "antd";

const PHASE: Record<string, string> = {
  IDLE: "default",
  WAITING_ENTRY: "processing",
  ENTERING: "gold",
  IN_POSITION: "green",
  EXITING: "orange",
  DONE: "default",
  PAUSED: "warning",
  HALTED: "red",
};

const STATUS: Record<string, string> = {
  CREATED: "default",
  RUNNING: "green",
  PAUSED: "warning",
  STOPPED: "default",
  HALTED: "red",
};

const ORDER: Record<string, string> = {
  NEW: "default",
  SUBMITTED: "processing",
  OPEN: "processing",
  PARTIAL: "gold",
  FILLED: "green",
  CANCELLED: "default",
  REJECTED: "red",
  EXPIRED: "default",
  UNKNOWN: "orange",
};

const label = (s: string) => s.replace(/_/g, " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());

export function PhaseTag({ phase }: { phase?: string | null }) {
  if (!phase) return <Tag>Not running</Tag>;
  return <Tag color={PHASE[phase] ?? "default"}>{label(phase)}</Tag>;
}

export function DeploymentStatusTag({ status }: { status: string }) {
  return <Tag color={STATUS[status] ?? "default"}>{label(status)}</Tag>;
}

export function OrderStatusTag({ status }: { status: string }) {
  return <Tag color={ORDER[status] ?? "default"}>{label(status)}</Tag>;
}

export function SideTag({ side }: { side: string | number }) {
  const buy = side === "BUY" || side === 1;
  return <Tag color={buy ? "green" : "red"}>{buy ? "BUY" : "SELL"}</Tag>;
}
