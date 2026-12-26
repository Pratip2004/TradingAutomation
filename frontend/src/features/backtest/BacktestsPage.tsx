import { DeleteOutlined } from "@ant-design/icons";
import { App, Button, Empty, Popconfirm, Table, Typography } from "antd";
import { useNavigate } from "react-router-dom";

import type { S } from "@/api/client";
import { useBacktests, useDeleteBacktest } from "@/api/hooks";
import { PageTitle } from "@/components/shared/PageTitle";
import { PnLText } from "@/components/shared/PnLText";
import { QueryBoundary } from "@/components/shared/QueryBoundary";
import { formatDate, formatDateTime } from "@/lib/format";

import { BacktestStatus, EngineHealthTag } from "./BacktestStatus";

const { Text } = Typography;

const num = (v: unknown): number | null => (typeof v === "number" ? v : null);

export default function BacktestsPage() {
  const list = useBacktests();
  const del = useDeleteBacktest();
  const nav = useNavigate();
  const { message } = App.useApp();

  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title="Backtests"
        pageTitle={[{ title: "Backtests" }]}
        subtitle="Strategies run on your backtesting engine. Results are stored here once the engine finishes."
        extra={<EngineHealthTag />}
      />
      <QueryBoundary isLoading={list.isLoading} error={list.error} retry={list.refetch} rows={6}>
        {(list.data ?? []).length === 0 ? (
          <div className="bg-white rounded-lg p-10" style={{ border: "1px solid #E4E4E7" }}>
            <Empty description="No backtests yet">
              <Button type="primary" onClick={() => nav("/strategies")}>
                Pick a strategy to backtest
              </Button>
            </Empty>
          </div>
        ) : (
          <div className="bg-white rounded-lg" style={{ border: "1px solid #E4E4E7" }}>
            <Table<S["BacktestOut"]>
              size="small"
              rowKey="id"
              dataSource={list.data ?? []}
              pagination={{ pageSize: 25, hideOnSinglePage: true }}
              onRow={(b) => ({ onClick: () => nav(`/backtest/${b.id}`), className: "cursor-pointer" })}
              columns={[
                {
                  title: "Strategy",
                  render: (_, b) => (
                    <span>
                      <Text strong>{b.name}</Text>
                      <Text type="secondary" className="text-xs block">
                        {b.underlying}
                        {b.strategy_version ? ` · v${b.strategy_version}` : " · draft"}
                      </Text>
                    </span>
                  ),
                },
                {
                  title: "Period",
                  render: (_, b) => (
                    <Text className="text-xs">
                      {formatDate(b.from_date)} → {formatDate(b.to_date)}
                    </Text>
                  ),
                },
                { title: "Status", width: 150, render: (_, b) => <BacktestStatus b={b} /> },
                { title: "Net P&L", align: "right", render: (_, b) => (num(b.summary.net_pnl) === null ? "—" : <PnLText value={num(b.summary.net_pnl)} />) },
                { title: "Trades", align: "right", render: (_, b) => num(b.summary.trades) ?? "—" },
                { title: "Win rate", align: "right", render: (_, b) => (num(b.summary.win_rate) === null ? "—" : `${num(b.summary.win_rate)}%`) },
                { title: "Max DD", align: "right", render: (_, b) => (num(b.summary.max_drawdown) === null ? "—" : <PnLText value={num(b.summary.max_drawdown)} />) },
                { title: "Submitted", dataIndex: "created_at", render: (v: string) => <Text type="secondary" className="text-xs">{formatDateTime(v)}</Text> },
                {
                  title: "",
                  align: "right",
                  width: 48,
                  render: (_, b) => (
                    <span onClick={(e) => e.stopPropagation()}>
                      <Popconfirm
                        title="Delete this backtest?"
                        description="Only IndAlgo's copy is removed; the engine keeps its saved run."
                        onConfirm={() => del.mutate(b.id, { onSuccess: () => message.success("Deleted") })}
                      >
                        <Button size="small" type="text" icon={<DeleteOutlined />} aria-label="Delete" />
                      </Popconfirm>
                    </span>
                  ),
                },
              ]}
            />
          </div>
        )}
      </QueryBoundary>
    </div>
  );
}
