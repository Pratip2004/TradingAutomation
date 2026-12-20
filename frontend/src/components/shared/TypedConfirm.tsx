import { Alert, Input, Modal, Typography } from "antd";
import { useState, type ReactNode } from "react";

const { Text } = Typography;

/** A confirm modal that only enables OK after the user types `word` exactly. */
export function TypedConfirm({
  open,
  title,
  word,
  danger = true,
  okText,
  loading,
  children,
  onOk,
  onCancel,
}: {
  open: boolean;
  title: string;
  word: string;
  danger?: boolean;
  okText: string;
  loading?: boolean;
  children?: ReactNode;
  onOk: () => void;
  onCancel: () => void;
}) {
  const [typed, setTyped] = useState("");
  return (
    <Modal
      open={open}
      title={title}
      okText={okText}
      okButtonProps={{ danger, disabled: typed !== word, loading }}
      onOk={onOk}
      onCancel={() => {
        setTyped("");
        onCancel();
      }}
      afterClose={() => setTyped("")}
      destroyOnHidden
    >
      <div className="space-y-3">
        {children}
        <Alert
          type={danger ? "error" : "warning"}
          showIcon
          message={
            <Text>
              Type <Text code>{word}</Text> to confirm.
            </Text>
          }
        />
        <Input autoFocus value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={word} />
      </div>
    </Modal>
  );
}
