import { CopyOutlined, PlusOutlined } from "@ant-design/icons";
import { App, Button, Dropdown, Empty, Input, Select, Space, Table, Tag, Tooltip, Typography } from "antd";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import type { S } from "@/api/client";
import { useDuplicateStrategy, useStrategies, useTemplates } from "@/api/hooks";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { formatDateTime } from "@/lib/format";
import { BacktestButton } from "@/features/backtest/BacktestButton";

import { DeployButton } from "./DeployButton";

const { Text } = Typography;

function legsLabel(spec: Record<string, unknown>): string {
  const pos = spec.position as { legs?: { action: string; instrument: string }[]; bullish?: unknown[] } | undefined;
  const legs = pos?.legs ?? [];
  if (legs.length) return legs.map((l) => `${l.action === "buy" ? "B" : "S"} ${l.instrument}`).join(" · ");
  return pos?.bullish ? "Directional" : "—";
}

function NewStrategyButton() {
  const nav = useNavigate();
  const tpl = useTemplates();
  return (
    <Dropdown.Button
      type="primary"
      icon={<PlusOutlined />}
      onClick={() => nav("/strategies/new")}
      menu={{
        items: (tpl.data ?? []).map((t) => ({
          key: t.id,
          label: (
            <div className="py-0.5">
              <Text className="block text-[13px]">{String(t.spec.name)}</Text>
              <Text type="secondary" className="text-xs">
                {t.category}
              </Text>
            </div>
          ),
        })),
        onClick: (e) => nav(`/strategies/new?template=${e.key}`),
      }}
    >
      New strategy
    </Dropdown.Button>
  );
}

export default function StrategiesPage() {
  const q = useStrategies();
  const dup = useDuplicateStrategy();
  const { message } = App.useApp();
  const nav = useNavigate();
  const [search, setSearch] = useState("");
  const [tags, setTags] = useState<string[]>([]);

  const allTags = useMemo(() => [...new Set((q.data ?? []).flatMap((s) => s.tags))].sort(), [q.data]);
  const rows = useMemo(
    () =>
      (q.data ?? []).filter(
        (s) =>
          (!search || `${s.name} ${s.underlying}`.toLowerCase().includes(search.toLowerCase())) &&
          tags.every((t) => s.tags.includes(t)),
      ),
    [q.data, search, tags],
  );

  return (
    <div style={{ padding: 24 }}>
      <PageTitle title="Strategies" subtitle="Versioned strategy specs. Edits create a new version." extra={<NewStrategyButton />} />
      <div className="flex gap-2 mb-3">
        <Input.Search allowClear placeholder="Search name or underlying" className="max-w-xs" onChange={(e) => setSearch(e.target.value)} />
        <Select mode="multiple" allowClear placeholder="Tags" className="min-w-48" value={tags} onChange={setTags} options={allTags.map((t) => ({ value: t, label: t }))} />
      </div>
      <QueryBoundary isLoading={q.isLoading} error={q.error} retry={() => q.refetch()}>
        <div className="bg-white rounded-lg overflow-hidden" style={{ border: "1px solid #E4E4E7" }}>
          <Table<S["StrategyOut"]>
            rowKey="id"
            size="middle"
            dataSource={rows}
            pagination={{ pageSize: 20, hideOnSinglePage: true }}
            locale={{
              emptyText: (
                <Empty description="No strategies yet">
                  <Button type="primary" onClick={() => nav("/strategies/new")}>
                    Build one
                  </Button>
                </Empty>
              ),
            }}
            columns={[
              {
                title: "Strategy",
                render: (_, s) => (
                  <div>
                    <Link to={`/strategies/${s.id}`}>
                      <Text strong className="text-[13px]">
                        {s.name}
                      </Text>
                    </Link>
                    <div className="flex items-center gap-2">
                      <Mono>{s.id}</Mono>
                      <Text type="secondary" className="text-xs">
                        v{s.latest_version}
                      </Text>
                    </div>
                  </div>
                ),
              },
              {
                title: "Underlying",
                render: (_, s) => (
                  <Space size={4}>
                    <Text>{s.underlying}</Text>
                    <Tag className="!m-0">{s.exchange}</Tag>
                    <Tag className="!m-0">{s.timeframe}</Tag>
                  </Space>
                ),
              },
              { title: "Legs", render: (_, s) => <Text type="secondary" className="text-xs">{legsLabel(s.spec)}</Text> },
              { title: "Tags", render: (_, s) => s.tags.map((t) => <Tag key={t}>{t}</Tag>) },
              { title: "Updated", dataIndex: "updated_at", render: (v: string) => <Text type="secondary" className="text-xs">{formatDateTime(v)}</Text> },
              {
                title: "",
                align: "right",
                render: (_, s) => (
                  <Space size={4}>
                    <Button size="small" onClick={() => nav(`/strategies/${s.id}/edit`)}>
                      Edit
                    </Button>
                    <Tooltip title="Duplicate">
                      <Button
                        size="small"
                        icon={<CopyOutlined />}
                        loading={dup.isPending && dup.variables === s.id}
                        onClick={() => dup.mutate(s.id, { onSuccess: () => message.success("Duplicated") })}
                      />
                    </Tooltip>
                    <BacktestButton
                      size="small"
                      source={{ strategy_id: s.id }}
                      name={s.name}
                      underlying={s.underlying}
                      blockers={s.backtest_blockers ?? []}
                    />
                    <DeployButton strategy={s} />
                  </Space>
                ),
              },
            ]}
          />
        </div>
      </QueryBoundary>
    </div>
  );
}
