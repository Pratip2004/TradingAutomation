import { App, Button, Popconfirm, Space, Tooltip, Typography } from "antd";

import type { DeploymentAction } from "@/api/hooks";
import { useDeploymentAction } from "@/api/hooks";

const { Text } = Typography;

type T_Dep = { id: string; status: string; phase?: string | null; mode: string; legs?: { open: boolean }[] };

/** Lifecycle buttons for one deployment. Stopping with open legs squares them off (confirmed). */
export function DeploymentActions({ dep, size = "small" }: { dep: T_Dep; size?: "small" | "middle" }) {
  const act = useDeploymentAction();
  const { message } = App.useApp();
  const run = (action: DeploymentAction) =>
    act.mutate(
      { id: dep.id, action },
      {
        onSuccess: () => message.success(`${action} sent`),
        onError: (e) => message.error(e.message),
      },
    );
  const openLegs = (dep.legs ?? []).filter((l) => l.open).length;
  const busy = act.isPending;

  return (
    <Space size={4}>
      {(dep.status === "CREATED" || dep.status === "STOPPED") && (
        <Button size={size} type="primary" ghost loading={busy} onClick={() => run("start")}>
          Start
        </Button>
      )}
      {dep.status === "RUNNING" && (
        <Button size={size} loading={busy} onClick={() => run("pause")}>
          Pause
        </Button>
      )}
      {dep.status === "PAUSED" && (
        <Button size={size} type="primary" ghost loading={busy} onClick={() => run("resume")}>
          Resume
        </Button>
      )}
      {dep.status === "HALTED" && (
        <Tooltip title="Allowed once the kill is reset and the deployment is flat">
          <Button size={size} loading={busy} onClick={() => run("unhalt")}>
            Un-halt
          </Button>
        </Tooltip>
      )}
      {dep.status !== "STOPPED" && dep.status !== "CREATED" && (
        <Popconfirm
          title={`Stop this ${dep.mode} deployment?`}
          description={
            openLegs ? (
              <Text className="text-xs">
                {openLegs} open leg{openLegs > 1 ? "s" : ""} will be squared off at market.
              </Text>
            ) : (
              <Text className="text-xs">No open positions. It won't take new entries.</Text>
            )
          }
          okText={openLegs ? "Square off & stop" : "Stop"}
          okButtonProps={{ danger: true }}
          onConfirm={() => run("stop")}
        >
          <Button size={size} danger loading={busy}>
            Stop
          </Button>
        </Popconfirm>
      )}
    </Space>
  );
}
