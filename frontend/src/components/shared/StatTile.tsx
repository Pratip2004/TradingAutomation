import { Skeleton, Typography } from "antd";
import type { ReactNode } from "react";

const { Text } = Typography;

export function StatTile({
  label,
  value,
  color,
  hint,
  loading,
}: {
  label: string;
  value: ReactNode;
  color?: string;
  hint?: ReactNode;
  loading?: boolean;
}) {
  return (
    <div className="bg-white rounded-lg p-4" style={{ border: "1px solid #E4E4E7" }}>
      {loading ? (
        <Skeleton.Input active size="large" />
      ) : (
        <Text className="block text-[28px] font-semibold leading-tight" style={{ color: color ?? "#18181B" }}>
          {value}
        </Text>
      )}
      <Text type="secondary" className="text-xs block mt-1">
        {label}
      </Text>
      {hint && (
        <Text className="text-xs block" style={{ color: "#A1A1AA" }}>
          {hint}
        </Text>
      )}
    </div>
  );
}
