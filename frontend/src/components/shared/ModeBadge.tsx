import { Tag } from "antd";

export function ModeBadge({ mode }: { mode: string }) {
  const live = mode === "LIVE";
  return (
    <Tag color={live ? "red" : "blue"} className="!m-0 font-semibold tracking-wide">
      {live ? "LIVE" : "PAPER"}
    </Tag>
  );
}
