import { Divider, Typography } from "antd";
import type { ReactNode } from "react";

const { Text } = Typography;

export function SectionCard({
  title,
  description,
  children,
  danger = false,
  extra,
}: {
  title: string;
  description?: string;
  children: ReactNode;
  danger?: boolean;
  extra?: ReactNode;
}) {
  return (
    <div
      className={`bg-white rounded-2xl p-6 shadow-sm ${danger ? "border border-red-100" : "border border-gray-100"}`}
    >
      <div className="flex items-start justify-between gap-4">
        <div>
          <Text className={`block text-[15px] font-semibold ${danger ? "!text-red-600" : ""}`}>{title}</Text>
          {description && (
            <Text type="secondary" className="text-xs block mb-1">
              {description}
            </Text>
          )}
        </div>
        {extra}
      </div>
      <Divider className="my-4" />
      {children}
    </div>
  );
}
