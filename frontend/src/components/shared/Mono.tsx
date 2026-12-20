import { Typography } from "antd";
import type { ReactNode } from "react";

const { Text } = Typography;

export const MONO = "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace";

export function Mono({ children, copyable = false }: { children: ReactNode; copyable?: boolean }) {
  return (
    <Text copyable={copyable} style={{ fontFamily: MONO, fontSize: 12, color: "#3F3F46" }}>
      {children}
    </Text>
  );
}
