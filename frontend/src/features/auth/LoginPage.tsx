import { Alert, Button, Form, Input, Typography } from "antd";
import { useLocation, useNavigate } from "react-router-dom";

import { useLogin } from "@/api/hooks";

const { Title, Text } = Typography;

type T_Values = { username: string; password: string };

export default function LoginPage() {
  const login = useLogin();
  const nav = useNavigate();
  const loc = useLocation();
  const from = (loc.state as { from?: string } | null)?.from ?? "/";

  return (
    <div className="min-h-screen flex items-center justify-center px-4" style={{ background: "#FAFAFA" }}>
      <div className="w-full max-w-sm bg-white rounded-2xl p-8 shadow-sm border border-gray-100">
        <Title level={4} className="!mb-1">
          IndAlgo
        </Title>
        <Text type="secondary" className="text-xs block mb-6">
          Sign in to your trading console.
        </Text>
        {login.error && <Alert className="mb-4" type="error" showIcon message={login.error.message} />}
        <Form<T_Values>
          layout="vertical"
          requiredMark={false}
          onFinish={(v) => login.mutate(v, { onSuccess: () => nav(from, { replace: true }) })}
        >
          <Form.Item name="username" label="Username" rules={[{ required: true }]}>
            <Input autoFocus autoComplete="username" />
          </Form.Item>
          <Form.Item name="password" label="Password" rules={[{ required: true }]}>
            <Input.Password autoComplete="current-password" />
          </Form.Item>
          <Form.Item className="mb-0">
            <Button type="primary" htmlType="submit" loading={login.isPending} block>
              Sign in
            </Button>
          </Form.Item>
        </Form>
      </div>
    </div>
  );
}
