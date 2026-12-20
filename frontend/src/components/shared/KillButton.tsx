import { ThunderboltOutlined } from "@ant-design/icons";
import { App, Button, Input, Typography } from "antd";
import { useState } from "react";

import { useKill } from "@/api/hooks";

import { TypedConfirm } from "./TypedConfirm";

const { Text } = Typography;

/** The account kill switch: typed confirmation, then cancel entries + square off everything. */
export function KillButton({ block = false, size = "large" }: { block?: boolean; size?: "large" | "middle" }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("manual kill from the dashboard");
  const kill = useKill();
  const { message, modal } = App.useApp();

  return (
    <>
      <Button danger type="primary" size={size} block={block} icon={<ThunderboltOutlined />} onClick={() => setOpen(true)}>
        Kill switch
      </Button>
      <TypedConfirm
        open={open}
        title="Trigger the kill switch"
        word="KILL"
        okText="Kill everything"
        loading={kill.isPending}
        onCancel={() => setOpen(false)}
        onOk={() =>
          kill.mutate(
            { scope: "account", reason, confirm: "KILL" },
            {
              onSuccess: (r) => {
                setOpen(false);
                if (r.queued) {
                  modal.warning({
                    title: "Kill stored — the worker is not running",
                    content: "It will start killed. Check that nothing is open at the broker.",
                  });
                } else {
                  message.success("Kill switch triggered");
                }
              },
              onError: (e) => message.error(e.message),
            },
          )
        }
      >
        <Text className="block">
          Every deployment stops taking entries, working entry orders are cancelled and all open positions are squared
          off at market (short legs first, hedges last), according to the kill policy. It stays active — across restarts —
          until you reset it on the Risk page.
        </Text>
        <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason" maxLength={300} />
      </TypedConfirm>
    </>
  );
}
