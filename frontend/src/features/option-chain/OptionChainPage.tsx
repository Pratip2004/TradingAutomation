import { Alert, Button, Dropdown, Empty, Segmented, Select, Table, Tag, Tooltip, Typography } from "antd";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import type { S } from "@/api/client";
import { useExpiries, useOptionChain, useUnderlyings } from "@/api/hooks";
import { PageTitle } from "@/components/shared/PageTitle";
import { StatTile } from "@/components/shared/StatTile";
import { encodeChainLeg, type ChainLeg } from "@/features/strategies/builder/model";
import { formatDate, formatNumber, formatPrice, toNumber } from "@/lib/format";

const { Text } = Typography;

// ---------------------------------------------------------------- types & helpers

type T_Row = S["ChainRow"];
type T_Leg = S["ChainLeg"];
type T_Basket = (ChainLeg & { strike: string })[];

const MONO = { fontFamily: "'JetBrains Mono', ui-monospace, monospace", fontSize: 12 };

/** Weekly if any two consecutive option expiries are ≤ 8 days apart; n = position in that list. */
function expiryRule(expiries: string[], chosen: string): { by: "weekly" | "monthly"; n: number } | null {
  const i = expiries.indexOf(chosen);
  if (i < 0 || i > 3) return null;
  const days = expiries.map((e) => new Date(`${e}T00:00:00Z`).getTime() / 86_400_000);
  const weekly = days.some((d, j) => j > 0 && d - days[j - 1]! <= 8);
  return { by: weekly ? "weekly" : "monthly", n: i };
}

function oiChange(v: number | null | undefined) {
  if (v === null || v === undefined) return <Text type="secondary">—</Text>;
  return <Text style={{ color: v > 0 ? "#16A34A" : v < 0 ? "#DC2626" : undefined }}>{`${v > 0 ? "+" : ""}${formatNumber(v)}`}</Text>;
}

// ---------------------------------------------------------------- page

export default function OptionChainPage() {
  const nav = useNavigate();
  const underlyings = useUnderlyings();
  const [pick, setPick] = useState("NIFTY|NSE");
  const [symbol, exchange] = pick.split("|") as [string, string];
  const [expiryChoice, setExpiry] = useState<string | undefined>();
  const [strikes, setStrikes] = useState(10);
  const [basket, setBasket] = useState<T_Basket>([]);

  const expiries = useExpiries(symbol, exchange);
  const options = (expiries.data?.options ?? []) as string[];
  const expiry = expiryChoice && options.includes(expiryChoice) ? expiryChoice : options[0];
  const chain = useOptionChain({ underlying: symbol, exchange, expiry, strikes });

  const rows = useMemo(() => chain.data?.rows ?? [], [chain.data]);
  const ltp = toNumber(chain.data?.underlying_ltp);
  const atmIndex = useMemo(() => {
    if (ltp === null || !rows.length) return -1;
    let best = 0;
    rows.forEach((r, i) => {
      if (Math.abs(Number(r.strike) - ltp) < Math.abs(Number(rows[best]!.strike) - ltp)) best = i;
    });
    return best;
  }, [rows, ltp]);
  const rule = expiry ? expiryRule(options, expiry) : null;

  const add = (row: T_Row, i: number, instrument: "CE" | "PE", action: "buy" | "sell") => {
    if (!rule) return;
    setBasket((b) => [...b, { action, instrument, offset: i - atmIndex, expiry: rule.by, n: rule.n, strike: row.strike }]);
  };

  const openBuilder = () => {
    const q = new URLSearchParams({ underlying: symbol, exchange });
    for (const l of basket) q.append("leg", encodeChainLeg(l));
    nav(`/strategies/new?${q.toString()}`);
  };

  const ltpCell = (leg: T_Leg | null | undefined, row: T_Row, i: number, instrument: "CE" | "PE") => {
    if (!leg) return <Text type="secondary">—</Text>;
    const can = rule !== null && atmIndex >= 0;
    return (
      <Dropdown
        trigger={["click"]}
        disabled={!can}
        menu={{
          items: [
            { key: "buy", label: `Buy ${row.strike} ${instrument}` },
            { key: "sell", label: `Sell ${row.strike} ${instrument}` },
          ],
          onClick: ({ key }) => add(row, i, instrument, key as "buy" | "sell"),
        }}
      >
        <Tooltip title={can ? "Add to a new strategy" : "Only the next 4 expiries can be used in a strategy"}>
          <Button size="small" type="link" className="!px-0 font-semibold">
            {formatPrice(leg.ltp)}
          </Button>
        </Tooltip>
      </Dropdown>
    );
  };

  const itm = (row: T_Row, side: "ce" | "pe") =>
    ltp !== null && (side === "ce" ? Number(row.strike) < ltp : Number(row.strike) > ltp);
  const shade = (row: T_Row, side: "ce" | "pe") => ({ style: itm(row, side) ? { background: "#FFFBEB" } : undefined });

  const underlyingOptions = (underlyings.data ?? []).map((u) => ({ value: `${u.symbol}|${u.exchange}`, label: `${u.symbol} · ${u.exchange}` }));
  if (!underlyingOptions.some((o) => o.value === pick)) underlyingOptions.unshift({ value: pick, label: pick.replace("|", " · ") });

  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title="Option chain"
        subtitle="Read-only broker data, refreshed every 15 s. Click an LTP to add that strike to a new strategy."
        extra={
          <>
            <Select className="!w-[200px]" showSearch value={pick} options={underlyingOptions} loading={underlyings.isLoading} onChange={(v) => { setPick(v); setExpiry(undefined); setBasket([]); }} />
            <Select
              className="!w-[150px]"
              value={expiry}
              loading={expiries.isLoading}
              placeholder="Expiry"
              options={options.map((e) => ({ value: e, label: formatDate(e) }))}
              onChange={(e) => { setExpiry(e); setBasket([]); }}
            />
            <Segmented value={strikes} options={[5, 10, 20, 30].map((n) => ({ value: n, label: `±${n}` }))} onChange={(v) => setStrikes(Number(v))} />
          </>
        }
      />

      <div className="grid grid-cols-4 gap-3 mb-5">
        <StatTile label={`${symbol} LTP`} value={formatPrice(chain.data?.underlying_ltp)} />
        <StatTile label="PCR (OI)" value={chain.data?.pcr ? Number(chain.data.pcr).toFixed(2) : "—"} />
        <StatTile label="Lot size" value={chain.data?.lot_size ?? expiries.data?.lot_size ?? "—"} />
        <StatTile label="Strike step" value={expiries.data?.strike_step ? formatPrice(expiries.data.strike_step) : "—"} />
      </div>

      {basket.length > 0 && (
        <div className="flex items-center gap-2 flex-wrap bg-blue-50 border border-blue-100 rounded-xl p-3 mb-4">
          <Text className="text-[13px] font-medium">New strategy legs:</Text>
          {basket.map((l, i) => (
            <Tag key={i} closable color={l.action === "sell" ? "red" : "green"} onClose={() => setBasket((b) => b.filter((_, j) => j !== i))}>
              {l.action.toUpperCase()} {l.strike} {l.instrument} (ATM{l.offset >= 0 ? "+" : ""}{l.offset})
            </Tag>
          ))}
          <div className="flex-1" />
          <Button size="small" onClick={() => setBasket([])}>
            Clear
          </Button>
          <Button size="small" type="primary" onClick={openBuilder}>
            Open in builder
          </Button>
        </div>
      )}

      {chain.error && <Alert type="error" showIcon className="mb-4" message={chain.error.message} />}
      <Table<T_Row>
        size="small"
        bordered
        rowKey="strike"
        loading={chain.isLoading}
        dataSource={rows}
        pagination={false}
        scroll={{ y: "calc(100vh - 380px)" }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={expiry ? "No chain data" : "Pick an expiry"} /> }}
        rowClassName={(_, i) => (i === atmIndex ? "font-semibold" : "")}
        columns={[
          {
            title: "CALLS",
            align: "center",
            children: [
              { title: "OI", align: "right", onCell: (r) => shade(r, "ce"), render: (_, r) => formatNumber(r.ce?.oi) },
              { title: "ΔOI", align: "right", onCell: (r) => shade(r, "ce"), render: (_, r) => oiChange(r.ce?.oi_change) },
              { title: "Volume", align: "right", onCell: (r) => shade(r, "ce"), render: (_, r) => formatNumber(r.ce?.volume) },
              { title: "IV", align: "right", onCell: (r) => shade(r, "ce"), render: (_, r) => (r.ce?.iv ? Number(r.ce.iv).toFixed(1) : "—") },
              { title: "Δ", align: "right", onCell: (r) => shade(r, "ce"), render: (_, r) => (r.ce?.delta ? Number(r.ce.delta).toFixed(2) : "—") },
              { title: "LTP", align: "right", onCell: (r) => shade(r, "ce"), render: (_, r, i) => ltpCell(r.ce, r, i, "CE") },
            ],
          },
          {
            title: "Strike",
            dataIndex: "strike",
            align: "center",
            width: 110,
            onCell: (_, i) => ({ style: { background: i === atmIndex ? "#DBEAFE" : "#F4F4F5" } }),
            render: (s: string) => <span style={{ ...MONO, color: "#18181B", fontWeight: 600 }}>{formatPrice(s)}</span>,
          },
          {
            title: "PUTS",
            align: "center",
            children: [
              { title: "LTP", align: "right", onCell: (r) => shade(r, "pe"), render: (_, r, i) => ltpCell(r.pe, r, i, "PE") },
              { title: "Δ", align: "right", onCell: (r) => shade(r, "pe"), render: (_, r) => (r.pe?.delta ? Number(r.pe.delta).toFixed(2) : "—") },
              { title: "IV", align: "right", onCell: (r) => shade(r, "pe"), render: (_, r) => (r.pe?.iv ? Number(r.pe.iv).toFixed(1) : "—") },
              { title: "Volume", align: "right", onCell: (r) => shade(r, "pe"), render: (_, r) => formatNumber(r.pe?.volume) },
              { title: "ΔOI", align: "right", onCell: (r) => shade(r, "pe"), render: (_, r) => oiChange(r.pe?.oi_change) },
              { title: "OI", align: "right", onCell: (r) => shade(r, "pe"), render: (_, r) => formatNumber(r.pe?.oi) },
            ],
          },
        ]}
      />
      <Text type="secondary" className="text-xs block mt-2">
        Shaded cells are in the money. The highlighted strike is ATM from the underlying LTP; strategy legs use ATM offsets, so
        strikes are re-resolved at entry time.
      </Text>
    </div>
  );
}
