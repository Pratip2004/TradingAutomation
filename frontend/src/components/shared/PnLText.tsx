import { Typography } from "antd";

import { formatINR, pnlColor } from "@/lib/format";

const { Text } = Typography;

export function PnLText({ value, strong = false }: { value: string | number | null | undefined; strong?: boolean }) {
  return (
    <Text strong={strong} style={{ color: pnlColor(value), fontVariantNumeric: "tabular-nums" }}>
      {formatINR(value, { signed: true })}
    </Text>
  );
}
