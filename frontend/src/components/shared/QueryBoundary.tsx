import { Alert, Button, Skeleton } from "antd";
import type { ReactNode } from "react";

export function QueryBoundary({
  isLoading,
  error,
  retry,
  children,
  rows = 4,
}: {
  isLoading: boolean;
  error: unknown;
  retry?: () => void;
  children: ReactNode;
  rows?: number;
}) {
  if (isLoading) return <Skeleton active paragraph={{ rows }} />;
  if (error) {
    return (
      <Alert
        type="error"
        showIcon
        message="Couldn't load this"
        description={error instanceof Error ? error.message : String(error)}
        action={retry && <Button size="small" onClick={retry}>Retry</Button>}
      />
    );
  }
  return <>{children}</>;
}
